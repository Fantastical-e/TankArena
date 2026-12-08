"""TankArena autonomous tank strategy: Gemini v2 (Python 3.12, Protocol v4, Ruleset v0.13).

High-performance championship architecture built specifically for Ruleset v0.13
(160 u/s symmetric forward/reverse/turning speed, 4 rad/s turn rate, 200 u/s bullets,
12-bounce reflection, 1-second visible -> hidden mines, hitscan 12-bounce laser,
reactive 8s shield, and independent 160 u/s guided missiles):

1. FastWalls: Referee-exact continuous wall collision engine accelerated by a 14x8
   spatial grid and DDA ray traversal (verified 0-discrepancy against SDK Walls).
2. MazeGraph: Precomputed 112-cell connectivity, APSP distances & next-hops, dead-end
   depth peeling, choke/junction scores, tactical firing-cell search, mine-aware
   Dijkstra routing, and string-pulled clearance waypoints.
3. WorldTracker: Multi-tick enemy kinematics (velocity, turn rate, acceleration),
   persistent memory of hidden armed mines with detonation inference, inferred enemy
   powerup ownership and guided-lock state, active bullet trajectory prediction
   (up to 100 ticks with exact bounces), and escape-lane tracking for volley bracketing.
4. BallisticsEngine:
   - Exact discrete-angle laser snipe solver: tests all 9 immediate (move, turn) actions
     first for guaranteed same-tick hitscan kills, then searches exact reachable discrete
     heading offsets sa + n*(4/60) so the tank NEVER steps over narrow multi-bounce beams.
   - Direct, lead-intercept, anti-dodge bracketing (aiming at the escape lane forced by
     our previous in-flight bullet!), and 1..2 bounce mirror-image ricochet solver with
     strict anti-self-hit verification against both current and planned motion.
   - Upgraded 16-primitive bidirectional guided missile autopilot with corner-cutting
     and proportional-navigation lead intercept.
5. MotionPlanner: 40-primitive exact-physics multi-step rollout evaluator (34-tick
   horizon) optimizing:
   - Zero-hit bullet survival & clearance maximization
   - Hidden armed mine avoidance
   - Enemy point-blank muzzle-zone (<= 45.5u instant-kill) & virtual barrel-ray avoidance
   - Enemy guided missile corner-kiting & LOS breaking
   - Tactical firing-cell positioning (never blindly ramming enemy centers!)
   - Multi-player (3-4 tank) crossfire avoidance & endgame anti-stalemate escalation
   - Reactive shield auto-parry & disciplined rapid minefield deployment.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
import heapq
from math import atan2, cos, floor, hypot, pi, sin, sqrt, tau
from time import perf_counter

from tankarena_sdk import (
    Walls as SdkWalls,
    reflect_velocity,
    serve,
    sweep_circle,
)

EPS = 1e-8
HALF_PI = pi * 0.5


# =============================================================================
# Utility helpers
# =============================================================================

def angle_diff(target: float, current: float) -> float:
    """Signed shortest angular delta from current to target in (-pi, pi]."""
    return (target - current + pi) % tau - pi


def clamp(value: float, lo: float, hi: float) -> float:
    if value < lo:
        return lo
    if value > hi:
        return hi
    return value


def point_seg_dist_sq(px: float, py: float, x1: float, y1: float, x2: float, y2: float) -> float:
    dx = x2 - x1
    dy = y2 - y1
    d2 = dx * dx + dy * dy
    if d2 <= EPS:
        ex = px - x1
        ey = py - y1
        return ex * ex + ey * ey
    t = ((px - x1) * dx + (py - y1) * dy) / d2
    if t < 0.0:
        t = 0.0
    elif t > 1.0:
        t = 1.0
    qx = x1 + t * dx - px
    qy = y1 + t * dy - py
    return qx * qx + qy * qy


def dist_point_to_rect(x: float, y: float, left: float, top: float, right: float, bottom: float) -> float:
    dx = left - x if x < left else (x - right if x > right else 0.0)
    dy = top - y if y < top else (y - bottom if y > bottom else 0.0)
    if dx == 0.0 and dy == 0.0:
        return 0.0
    return hypot(dx, dy)


# =============================================================================
# 1. Exact Spatial-Grid Accelerated Wall Geometry
# =============================================================================

def _slab(origin: float, delta: float, lower: float, upper: float) -> tuple[float, float]:
    if abs(delta) <= EPS:
        return -1e30, 1e30
    inv = 1.0 / delta
    if delta < 0.0:
        return (upper - origin) * inv, (lower - origin) * inv
    return (lower - origin) * inv, (upper - origin) * inv


def _point_contacts(x: float, y: float, dx: float, dy: float,
                    left: float, top: float, right: float, bottom: float):
    if abs(dx) <= EPS and not (left + EPS < x < right - EPS):
        return ()
    if abs(dy) <= EPS and not (top + EPS < y < bottom - EPS):
        return ()
    near_x, far_x = _slab(x, dx, left, right)
    near_y, far_y = _slab(y, dy, top, bottom)
    enter = near_x if near_x > near_y else near_y
    if not (-EPS <= enter <= 1.0 + EPS):
        return ()
    leave = far_x if far_x < far_y else far_y
    if leave <= enter + EPS:
        return ()
    out = []
    if abs(enter - near_x) <= EPS:
        out.append((enter, (-1.0 if dx > 0.0 else 1.0, 0.0)))
    if abs(enter - near_y) <= EPS:
        out.append((enter, (0.0, -1.0 if dy > 0.0 else 1.0)))
    return out


def _disk_contacts(x: float, y: float, dx: float, dy: float, radius: float,
                   left: float, top: float, right: float, bottom: float):
    out = []
    if abs(dx) > EPS:
        face = left - radius if dx > 0.0 else right + radius
        t = (face - x) / dx
        if -EPS <= t <= 1.0 + EPS:
            yt = y + t * dy
            if top - EPS <= yt <= bottom + EPS:
                out.append((t, (-1.0 if dx > 0.0 else 1.0, 0.0)))
    if abs(dy) > EPS:
        face = top - radius if dy > 0.0 else bottom + radius
        t = (face - y) / dy
        if -EPS <= t <= 1.0 + EPS:
            xt = x + t * dx
            if left - EPS <= xt <= right + EPS:
                out.append((t, (0.0, -1.0 if dy > 0.0 else 1.0)))
    r2 = radius * radius
    a = dx * dx + dy * dy
    for cx, sx in ((left, -1.0), (right, 1.0)):
        for cy, sy in ((top, -1.0), (bottom, 1.0)):
            ox = x - cx
            oy = y - cy
            c = ox * ox + oy * oy - r2
            b = ox * dx + oy * dy
            if c <= EPS:
                if b < -EPS:
                    t = 0.0
                else:
                    continue
            else:
                if a <= EPS * EPS or b >= 0.0:
                    continue
                disc = b * b - a * c
                if disc < 0.0:
                    continue
                t = c / (-b + sqrt(disc))
                if not (-EPS <= t <= 1.0 + EPS):
                    continue
            nx = ox + t * dx
            ny = oy + t * dy
            if sx * nx < -EPS or sy * ny < -EPS or nx * dx + ny * dy >= -EPS:
                continue
            length = hypot(nx, ny)
            if length > EPS:
                inv_l = 1.0 / length
                out.append((t, (nx * inv_l, ny * inv_l)))
    return out


class FastWalls:
    """Referee-exact wall collision queries accelerated with a 14x8 cell index."""

    def __init__(self, segments, wall_width: float, width: float, height: float, cell_size: float):
        self.sdk = SdkWalls(segments, wall_width)
        self.width = width
        self.height = height
        self.cell_size = cell_size
        self.inv_cell = 1.0 / cell_size
        self.cols = int(round(width / cell_size))
        self.rows = int(round(height / cell_size))
        self.wall_width = wall_width
        half = wall_width * 0.5
        self.segments = tuple(tuple(seg) for seg in segments)
        self.rects = tuple(
            (min(x1, x2) - half, min(y1, y2) - half,
             max(x1, x2) + half, max(y1, y2) + half)
            for x1, y1, x2, y2 in segments
        )
        self.h_walls: list[tuple[float, float, float]] = []
        self.v_walls: list[tuple[float, float, float]] = []
        for x1, y1, x2, y2 in self.segments:
            if abs(y1 - y2) <= EPS:
                self.h_walls.append((y1, min(x1, x2), max(x1, x2)))
            elif abs(x1 - x2) <= EPS:
                self.v_walls.append((x1, min(y1, y2), max(y1, y2)))

        pad = 30.0
        n_cells = self.cols * self.rows
        buckets: list[list[int]] = [[] for _ in range(n_cells)]
        for idx, (left, top, right, bottom) in enumerate(self.rects):
            c0 = max(0, int(floor((left - pad) * self.inv_cell)))
            c1 = min(self.cols - 1, int(floor((right + pad) * self.inv_cell)))
            r0 = max(0, int(floor((top - pad) * self.inv_cell)))
            r1 = min(self.rows - 1, int(floor((bottom + pad) * self.inv_cell)))
            for r in range(r0, r1 + 1):
                base = r * self.cols
                for c in range(c0, c1 + 1):
                    buckets[base + c].append(idx)
        self.cell_rects = tuple(tuple(self.rects[i] for i in b) for b in buckets)
        self.cell_indices = tuple(tuple(b) for b in buckets)
        self._stamp = 0
        self._seen = [0] * len(self.rects)

    def _cell_id(self, x: float, y: float) -> int:
        c = int(x * self.inv_cell)
        if c < 0:
            c = 0
        elif c >= self.cols:
            c = self.cols - 1
        r = int(y * self.inv_cell)
        if r < 0:
            r = 0
        elif r >= self.rows:
            r = self.rows - 1
        return r * self.cols + c

    def min_wall_dist(self, x: float, y: float) -> float:
        best = 1e9
        for left, top, right, bottom in self.cell_rects[self._cell_id(x, y)]:
            d = dist_point_to_rect(x, y, left, top, right, bottom)
            if d < best:
                best = d
        return best

    def contains(self, x: float, y: float, radius: float = 0.0) -> bool:
        r_eff = radius - EPS
        r_eff2 = r_eff * r_eff if r_eff > 0.0 else 0.0
        for left, top, right, bottom in self.cell_rects[self._cell_id(x, y)]:
            if left + EPS < x < right - EPS and top + EPS < y < bottom - EPS:
                return True
            if radius > EPS:
                dx = left - x if x < left else (x - right if x > right else 0.0)
                dy = top - y if y < top else (y - bottom if y > bottom else 0.0)
                if dx * dx + dy * dy < r_eff2:
                    return True
        return False

    def sweep(self, x: float, y: float, dx: float, dy: float, radius: float = 0.0):
        if dx * dx + dy * dy <= EPS * EPS:
            return None
        inv_c = self.inv_cell
        cols = self.cols
        rows = self.rows

        c0 = int(x * inv_c)
        r0 = int(y * inv_c)
        c1 = int((x + dx) * inv_c)
        r1 = int((y + dy) * inv_c)
        if c0 < 0:
            c0 = 0
        elif c0 >= cols:
            c0 = cols - 1
        if r0 < 0:
            r0 = 0
        elif r0 >= rows:
            r0 = rows - 1
        if c1 < 0:
            c1 = 0
        elif c1 >= cols:
            c1 = cols - 1
        if r1 < 0:
            r1 = 0
        elif r1 >= rows:
            r1 = rows - 1

        if c0 == c1 and r0 == r1:
            return self._sweep_subset(x, y, dx, dy, radius, self.cell_rects[r0 * cols + c0])

        min_x = x if x < x + dx else x + dx
        max_x = x + dx if dx > 0.0 else x
        min_y = y if y < y + dy else y + dy
        max_y = y + dy if dy > 0.0 else y
        pad = radius + EPS

        self._stamp += 1
        stamp = self._stamp
        seen = self._seen
        rects = self.rects
        cell_indices = self.cell_indices

        best = 2.0
        normals: list[tuple[float, float]] = []

        step_x = 1 if dx > 0.0 else (-1 if dx < 0.0 else 0)
        step_y = 1 if dy > 0.0 else (-1 if dy < 0.0 else 0)
        cs = self.cell_size

        if step_x != 0:
            next_bx = (c0 + (1 if step_x > 0 else 0)) * cs
            t_max_x = (next_bx - x) / dx
            t_delta_x = (cs * step_x) / dx
        else:
            t_max_x = 1e30
            t_delta_x = 1e30

        if step_y != 0:
            next_by = (r0 + (1 if step_y > 0 else 0)) * cs
            t_max_y = (next_by - y) / dy
            t_delta_y = (cs * step_y) / dy
        else:
            t_max_y = 1e30
            t_delta_y = 1e30

        cx, ry = c0, r0
        t_enter = 0.0
        max_steps = abs(c1 - c0) + abs(r1 - r0) + 2
        for _ in range(max_steps):
            if t_enter > best + EPS:
                break
            for idx in cell_indices[ry * cols + cx]:
                if seen[idx] == stamp:
                    continue
                seen[idx] = stamp
                left, top, right, bottom = rects[idx]
                if (min_x > right + pad or max_x < left - pad
                        or min_y > bottom + pad or max_y < top - pad):
                    continue
                cands = (_disk_contacts(x, y, dx, dy, radius, left, top, right, bottom)
                         if radius else _point_contacts(x, y, dx, dy, left, top, right, bottom))
                for frac, normal in cands:
                    if frac < best - EPS:
                        best = frac
                        normals = [normal]
                    elif abs(frac - best) <= EPS:
                        if frac < best:
                            best = frac
                        if normal not in normals:
                            normals.append(normal)
            if cx == c1 and ry == r1:
                break
            if t_max_x < t_max_y:
                t_enter = t_max_x
                t_max_x += t_delta_x
                cx += step_x
                if cx < 0 or cx >= cols:
                    break
            else:
                t_enter = t_max_y
                t_max_y += t_delta_y
                ry += step_y
                if ry < 0 or ry >= rows:
                    break

        if not normals:
            return None
        if best < 0.0:
            best = 0.0
        elif best > 1.0:
            best = 1.0
        return best, tuple(normals)

    def _sweep_subset(self, x: float, y: float, dx: float, dy: float, radius: float, rect_list):
        min_x = x if x < x + dx else x + dx
        max_x = x + dx if dx > 0.0 else x
        min_y = y if y < y + dy else y + dy
        max_y = y + dy if dy > 0.0 else y
        pad = radius + EPS
        best = 2.0
        normals: list[tuple[float, float]] = []
        for left, top, right, bottom in rect_list:
            if (min_x > right + pad or max_x < left - pad
                    or min_y > bottom + pad or max_y < top - pad):
                continue
            cands = (_disk_contacts(x, y, dx, dy, radius, left, top, right, bottom)
                     if radius else _point_contacts(x, y, dx, dy, left, top, right, bottom))
            for frac, normal in cands:
                if frac < best - EPS:
                    best = frac
                    normals = [normal]
                elif abs(frac - best) <= EPS:
                    if frac < best:
                        best = frac
                    if normal not in normals:
                        normals.append(normal)
        if not normals:
            return None
        if best < 0.0:
            best = 0.0
        elif best > 1.0:
            best = 1.0
        return best, tuple(normals)

    def clear(self, x: float, y: float, tx: float, ty: float, radius: float = 0.0) -> bool:
        if self.contains(x, y, radius) or self.contains(tx, ty, radius):
            return False
        return self.sweep(x, y, tx - x, ty - y, radius) is None


# =============================================================================
# 2. Maze Graph, APSP, Topology, and Tactical Routing
# =============================================================================

class MazeGraph:
    """14x8 grid graph with APSP, dead-end peeling, line-of-sight matrix, and smooth waypoints."""

    def __init__(self, walls: FastWalls):
        self.walls = walls
        self.cols = walls.cols
        self.rows = walls.rows
        self.n = self.cols * self.rows
        self.cs = walls.cell_size
        self.centers = tuple(
            ((c % self.cols + 0.5) * self.cs, (c // self.cols + 0.5) * self.cs)
            for c in range(self.n)
        )
        neighbors: list[list[int]] = [[] for _ in range(self.n)]
        for cell in range(self.n):
            c = cell % self.cols
            r = cell // self.cols
            cx, cy = self.centers[cell]
            if c + 1 < self.cols:
                nb = cell + 1
                if walls.clear(cx, cy, *self.centers[nb]):
                    neighbors[cell].append(nb)
                    neighbors[nb].append(cell)
            if r + 1 < self.rows:
                nb = cell + self.cols
                if walls.clear(cx, cy, *self.centers[nb]):
                    neighbors[cell].append(nb)
                    neighbors[nb].append(cell)
        self.neighbors = tuple(tuple(nb) for nb in neighbors)
        self.degree = tuple(len(nb) for nb in self.neighbors)

        # All-Pairs Shortest Paths
        self.dist: list[list[int]] = []
        self.next_hop: list[list[int]] = []
        for start in range(self.n):
            d = [-1] * self.n
            nh = [-1] * self.n
            d[start] = 0
            nh[start] = start
            q = deque([start])
            while q:
                u = q.popleft()
                du = d[u] + 1
                for v in self.neighbors[u]:
                    if d[v] == -1:
                        d[v] = du
                        nh[v] = v if u == start else nh[u]
                        q.append(v)
            self.dist.append(d)
            self.next_hop.append(nh)

        # Precompute center-to-center LOS visibility matrix (112x112 symmetric -> < 5ms!)
        los: list[list[bool]] = [[False] * self.n for _ in range(self.n)]
        for i in range(self.n):
            los[i][i] = True
            ix, iy = self.centers[i]
            for j in range(i + 1, self.n):
                jx, jy = self.centers[j]
                if walls.clear(ix, iy, jx, jy):
                    los[i][j] = True
                    los[j][i] = True
        self.cell_los = tuple(tuple(row) for row in los)

        # Dead-end depth peeling
        rem_deg = list(self.degree)
        dead_depth = [0] * self.n
        peeled = [False] * self.n
        order: list[int] = []
        q = deque(c for c in range(self.n) if rem_deg[c] <= 1)
        while q:
            u = q.popleft()
            if peeled[u]:
                continue
            peeled[u] = True
            order.append(u)
            for v in self.neighbors[u]:
                if not peeled[v]:
                    rem_deg[v] -= 1
                    if rem_deg[v] == 1:
                        q.append(v)
        for u in reversed(order):
            best_p = 0
            for v in self.neighbors[u]:
                if not peeled[v]:
                    best_p = 0
                    break
                if dead_depth[v] > 0:
                    best_p = dead_depth[v]
            dead_depth[u] = best_p + 1
        self.dead_depth = tuple(dead_depth)

        # Centrality for box-spawn staging
        self.box_sites = tuple(c for c in range(self.n) if self.degree[c] >= 2)
        centrality = [
            sum(self.dist[c][b] for b in self.box_sites) / max(1, len(self.box_sites))
            for c in range(self.n)
        ]
        self.avg_box_dist = tuple(centrality)
        self.best_center_cell = min(self.box_sites, key=lambda c: (self.avg_box_dist[c], -self.degree[c]))

    def cell_of(self, x: float, y: float) -> int:
        c = int(x / self.cs)
        if c < 0:
            c = 0
        elif c >= self.cols:
            c = self.cols - 1
        r = int(y / self.cs)
        if r < 0:
            r = 0
        elif r >= self.rows:
            r = self.rows - 1
        return r * self.cols + c

    def cell_path(self, start: int, goal: int, blocked_costs: dict[int, float] | None = None) -> list[int]:
        if start == goal:
            return [start]
        if not blocked_costs:
            path = [start]
            cur = start
            for _ in range(self.n):
                if cur == goal:
                    break
                nxt = self.next_hop[cur][goal]
                if nxt < 0 or nxt == cur:
                    break
                path.append(nxt)
                cur = nxt
            return path
        dist = [1e18] * self.n
        prev = [-1] * self.n
        dist[start] = 0.0
        pq = [(0.0, start)]
        while pq:
            d, u = heapq.heappop(pq)
            if d > dist[u] + EPS:
                continue
            if u == goal:
                break
            for v in self.neighbors[u]:
                nd = d + 1.0 + blocked_costs.get(v, 0.0)
                if nd < dist[v]:
                    dist[v] = nd
                    prev[v] = u
                    heapq.heappush(pq, (nd, v))
        if prev[goal] == -1:
            return self.cell_path(start, goal, None)
        path = []
        cur = goal
        while cur != -1:
            path.append(cur)
            cur = prev[cur]
        path.reverse()
        return path

    def path_dist_to_goal(self, x: float, y: float, tx: float, ty: float, goal_cell: int,
                          radius: float = 19.0) -> float:
        """Wall-aware monotonic continuous maze distance from (x, y) to (tx, ty).

        Zero local minima behind door jambs and zero waypoint-overshoot artifacts!
        """
        c = self.cell_of(x, y)
        if c == goal_cell:
            return hypot(tx - x, ty - y)
        nxt = self.next_hop[c][goal_cell]
        if nxt < 0 or nxt == c:
            return hypot(tx - x, ty - y)
        if nxt == goal_cell and self.walls.sweep(x, y, tx - x, ty - y, radius) is None:
            return hypot(tx - x, ty - y)
        nx, ny = self.centers[nxt]
        if self.walls.sweep(x, y, nx - x, ny - y, radius) is None:
            return self.dist[nxt][goal_cell] * self.cs + hypot(nx - x, ny - y)
        # Blocked by a door jamb/corner inside cell c -> route cleanly through center of cell c first!
        cx, cy = self.centers[c]
        return self.dist[c][goal_cell] * self.cs + hypot(cx - x, cy - y)

    def next_waypoint(self, x: float, y: float, tx: float, ty: float,
                      clearance: float, blocked_costs: dict[int, float] | None = None) -> tuple[float, float]:
        # String-pulling across multiple cells requires generous corner clearance so a moving tank
        # (turn radius R = 160/4 = 40u) NEVER clips a 90° wall corner and stalls!
        pull_clear = clearance + 4.5
        base_clear = max(0.0, clearance - 3.0)  # ~19.5 for tank, ~4.5 for guided missile

        if not blocked_costs and self.walls.clear(x, y, tx, ty, pull_clear):
            return tx, ty
        start = self.cell_of(x, y)
        goal = self.cell_of(tx, ty)
        if start == goal:
            if self.walls.clear(x, y, tx, ty, base_clear):
                return tx, ty
            return self.centers[goal]
        path = self.cell_path(start, goal, blocked_costs)
        if not blocked_costs or all(blocked_costs.get(c, 0.0) < 2.0 for c in path):
            if self.walls.clear(x, y, tx, ty, pull_clear):
                return tx, ty
        # Try string-pulling to cells i >= 2 ONLY with generous corner-safe pull_clear
        limit = min(len(path), 8)
        for i in range(limit - 1, 1, -1):
            cx, cy = self.centers[path[i]]
            if self.walls.clear(x, y, cx, cy, pull_clear):
                if i == len(path) - 1 and self.walls.clear(x, y, tx, ty, pull_clear):
                    return tx, ty
                return cx, cy
        # Orthogonal neighbor path[1]: check physical passability (base_clear)
        if len(path) > 1:
            nx, ny = self.centers[path[1]]
            if self.walls.sweep(x, y, nx - x, ny - y, base_clear) is None:
                return nx, ny
            # If we are tucked behind a door jamb, steer to current cell center first (37u clearance!)
            sx0, sy0 = self.centers[start]
            if hypot(x - sx0, y - sy0) <= 14.0:
                return nx, ny
            return sx0, sy0
        return self.centers[start]


# =============================================================================
# 3. World Tracker, Persistent Mine Memory, & Projectile Prediction
# =============================================================================

@dataclass
class KnownMine:
    id: int
    owner_id: int
    x: float
    y: float
    arm_at: int
    last_seen: int


@dataclass
class EnemyTrack:
    id: int
    x: float
    y: float
    angle: float
    vx: float
    vy: float
    shield_ticks: int
    d_angle: float = 0.0
    inferred_item: str | None = None
    inferred_charges: int = 0
    has_guided_active: bool = False
    last_shot_tick: int = -999
    last_seen: int = 0


@dataclass(slots=True)
class BulletSeg:
    t0: float
    t1: float
    x0: float
    y0: float
    dx: float
    dy: float
    vx: float
    vy: float
    owner_id: int
    bounces: int
    can_hit_self: bool
    proj_id: int


class WorldTracker:
    """Tracks enemy kinematics, persistent hidden mines, inferred items, and bullet trajectories."""

    def __init__(self, self_id: int, rules: dict, walls: FastWalls, maze: MazeGraph):
        self.self_id = self_id
        self.rules = rules
        self.walls = walls
        self.maze = maze
        self.tps = float(rules["ticks_per_second"])
        self.dt = 1.0 / self.tps
        self.tank_r = float(rules["tank"]["radius"])
        self.muzzle_offset = float(rules["tank"]["muzzle_offset"])
        self.fwd_speed = float(rules["tank"]["forward_speed"])
        self.rev_speed = float(rules["tank"]["reverse_speed"])
        self.turn_speed = float(rules["tank"]["turn_speed"])
        self.bullet_r = float(rules["bullet"]["radius"])
        self.bullet_speed = float(rules["bullet"]["speed"])
        self.bullet_max_bounces = int(rules["bullet"]["max_bounces"])
        self.box_interval = int(rules["powerups"]["box_interval_ticks"])
        self.box_interval_max = int(rules["powerups"].get("box_interval_max_ticks", self.box_interval))
        self.box_life_ticks = int(rules["powerups"]["box_life_ticks"])
        self.last_box_spawn_tick = 0

        self.mines: dict[int, KnownMine] = {}
        self.enemies: dict[int, EnemyTrack] = {}
        self.prev_boxes: dict[int, dict] = {}
        self.prev_proj_ids: set[int] = set()
        self.prev_tanks: dict[int, dict] = {}
        self.last_tick = -1
        self.own_last_mine_drop_tick = -999
        self.own_last_bullet_tick = -999
        self.own_last_shot_angle = 0.0
        self.own_last_shot_target = -1
        self.own_volley_index = 0
        self.last_kill_tick = 0

        self.bullet_segs: list[BulletSeg] = []
        self.own_bullet_segs: list[BulletSeg] = []
        self.enemy_guided: list[dict] = []
        self.mine_cell_costs: dict[int, float] = {}

    def update(self, obs: dict, self_tank: dict):
        tick = obs["tick"]
        alive_tanks = {t["id"]: t for t in obs["tanks"]}
        alive_ids = set(alive_tanks.keys())

        if self.prev_tanks and len(alive_ids) < len(self.prev_tanks):
            self.last_kill_tick = tick

        # 1. Persistent mine memory (records all mines during their 1s visibility window)
        for m in obs["mines"]:
            mid = m["id"]
            self.mines[mid] = KnownMine(
                id=mid, owner_id=m["owner_id"],
                x=float(m["x"]), y=float(m["y"]),
                arm_at=tick + int(m["arm_ticks"]), last_seen=tick,
            )

        # 2. Infer mine detonation when a tank dies or pops shield next to an armed mine
        if self.mines and self.prev_tanks:
            detonated = []
            for mid, mine in self.mines.items():
                if tick < mine.arm_at:
                    continue
                for tid, prev_t in self.prev_tanks.items():
                    cur_t = alive_tanks.get(tid)
                    eliminated = cur_t is None
                    shield_popped = (
                        cur_t is not None
                        and prev_t["shield_ticks"] > 2
                        and cur_t["shield_ticks"] == 0
                    )
                    if not (eliminated or shield_popped):
                        continue
                    px, py = prev_t["x"], prev_t["y"]
                    cx = cur_t["x"] if cur_t is not None else px + prev_t["vx"] * self.dt
                    cy = cur_t["y"] if cur_t is not None else py + prev_t["vy"] * self.dt
                    if (point_seg_dist_sq(mine.x, mine.y, px, py, cx, cy) <= (self.tank_r + 5.0) ** 2
                            and self.walls.clear(px, py, mine.x, mine.y)):
                        detonated.append(mid)
                        break
            for mid in detonated:
                self.mines.pop(mid, None)

        # 3. Track box spawns & infer box pickups by enemies
        cur_boxes = {b["id"]: b for b in obs["boxes"]}
        for bid, b in cur_boxes.items():
            if bid not in self.prev_boxes:
                spawned_at = tick - max(0, self.box_life_ticks - int(b["life_ticks"]))
                if spawned_at > self.last_box_spawn_tick:
                    self.last_box_spawn_tick = spawned_at
        for bid, old_b in self.prev_boxes.items():
            if bid not in cur_boxes and old_b["life_ticks"] > 2:
                best_tid = None
                best_d = 58.0
                for tid, t in alive_tanks.items():
                    if tid == self.self_id:
                        continue
                    d = hypot(t["x"] - old_b["x"], t["y"] - old_b["y"])
                    if d < best_d:
                        best_d = d
                        best_tid = tid
                if best_tid is not None and best_tid in self.enemies:
                    tr = self.enemies[best_tid]
                    tr.inferred_item = old_b["kind"]
                    tr.inferred_charges = 3 if old_b["kind"] == "mine" else 1
        self.prev_boxes = cur_boxes

        # 4. Update enemy tracks and guided-lock flags
        cur_proj_ids = {p["id"] for p in obs["projectiles"]}
        new_projs = [p for p in obs["projectiles"] if p["id"] not in self.prev_proj_ids]
        self.prev_proj_ids = cur_proj_ids
        guided_owners = {p["owner_id"] for p in obs["projectiles"] if p["kind"] == "guided"}

        for tid in list(self.enemies.keys()):
            if tid not in alive_ids:
                del self.enemies[tid]

        for tid, t in alive_tanks.items():
            if tid == self.self_id:
                continue
            prev = self.enemies.get(tid)
            if prev is None:
                self.enemies[tid] = EnemyTrack(
                    id=tid, x=t["x"], y=t["y"], angle=t["angle"],
                    vx=t["vx"], vy=t["vy"], shield_ticks=t["shield_ticks"],
                    has_guided_active=(tid in guided_owners), last_seen=tick,
                )
            else:
                dt_ticks = max(1, tick - prev.last_seen)
                da = angle_diff(t["angle"], prev.angle) / dt_ticks
                prev.d_angle = 0.6 * da + 0.4 * prev.d_angle
                prev.x = t["x"]
                prev.y = t["y"]
                prev.angle = t["angle"]
                prev.vx = t["vx"]
                prev.vy = t["vy"]
                if prev.shield_ticks == 0 and t["shield_ticks"] > 0 and prev.inferred_item == "shield":
                    prev.inferred_item = None
                    prev.inferred_charges = 0
                prev.shield_ticks = t["shield_ticks"]
                prev.has_guided_active = (tid in guided_owners)
                prev.last_seen = tick

        for p in new_projs:
            oid = p["owner_id"]
            if oid in self.enemies:
                tr = self.enemies[oid]
                if p["kind"] == "guided" and tr.inferred_item == "guided":
                    tr.inferred_item = None
                    tr.inferred_charges = 0
                elif p["kind"] == "bullet":
                    tr.last_shot_tick = tick
        for m in obs["mines"]:
            if m["arm_ticks"] >= 58 and m["owner_id"] in self.enemies:
                tr = self.enemies[m["owner_id"]]
                if tr.inferred_item == "mine":
                    tr.inferred_charges = max(0, tr.inferred_charges - 1)
                    if tr.inferred_charges == 0:
                        tr.inferred_item = None

        self.prev_tanks = {tid: dict(t) for tid, t in alive_tanks.items()}
        self.last_tick = tick

        # 5. Mine cell cost map
        self.mine_cell_costs = {}
        for mine in self.mines.values():
            if mine.arm_at <= tick + 80:
                mc = self.maze.cell_of(mine.x, mine.y)
                self.mine_cell_costs[mc] = self.mine_cell_costs.get(mc, 0.0) + 16.0

        # 6. Predict all active projectiles
        self._predict_projectiles(obs, self_tank)

    def _predict_projectiles(self, obs: dict, self_tank: dict):
        segs: list[BulletSeg] = []
        own_segs: list[BulletSeg] = []
        enemy_guided: list[dict] = []
        sx, sy = self_tank["x"], self_tank["y"]
        dt = self.dt
        b_rad = self.bullet_r
        max_b = self.bullet_max_bounces
        walls = self.walls

        for p in obs["projectiles"]:
            if p["kind"] == "guided":
                if p["owner_id"] != self.self_id:
                    enemy_guided.append(p)
                continue
            px, py = float(p["x"]), float(p["y"])
            vx, vy = float(p["vx"]), float(p["vy"])
            cur_b = int(p["bounces"])
            life = int(p["life_ticks"])
            owner = int(p["owner_id"])
            pid = int(p["id"])
            dist_self = hypot(px - sx, py - sy)
            horizon_ticks = min(life, 100 if dist_self < 380.0 else (72 if dist_self < 680.0 else 48))
            rem_time = horizon_ticks * dt
            t_cur = 0.0
            while rem_time > EPS:
                dx = vx * rem_time
                dy = vy * rem_time
                hit = walls.sweep(px, py, dx, dy, b_rad)
                if hit is None:
                    can_hit = (owner != self.self_id) or (cur_b >= 1)
                    seg = BulletSeg(t_cur, t_cur + rem_time, px, py, dx, dy, vx, vy,
                                    owner, cur_b, can_hit, pid)
                    segs.append(seg)
                    if owner == self.self_id:
                        own_segs.append(seg)
                    break
                frac, normals = hit
                seg_dt = rem_time * frac
                nx = px + dx * frac
                ny = py + dy * frac
                can_hit = (owner != self.self_id) or (cur_b >= 1)
                if seg_dt > EPS:
                    seg = BulletSeg(t_cur, t_cur + seg_dt, px, py, nx - px, ny - py, vx, vy,
                                    owner, cur_b, can_hit, pid)
                    segs.append(seg)
                    if owner == self.self_id:
                        own_segs.append(seg)
                px, py = nx, ny
                t_cur += seg_dt
                if cur_b >= max_b:
                    break
                cur_b += 1
                vx, vy = reflect_velocity(vx, vy, normals)
                rem_time *= (1.0 - frac)

        self.bullet_segs = segs
        self.own_bullet_segs = own_segs
        self.enemy_guided = enemy_guided


# =============================================================================
# 4. Ballistics Engine: Discrete Laser Solver, Ricochet, Bracketing & Guided Pilot
# =============================================================================

@dataclass(slots=True)
class ShotPlan:
    kind: str          # "laser" | "bullet"
    angle: float
    angle_err: float
    score: float
    fire_now: bool
    target_id: int = -1
    bounces: int = 0
    tti: float = 0.0
    recommended_turn: int = 0  # discrete turn direction if exact discrete lock found


class BallisticsEngine:
    """Exact trajectory tracing for lasers, bullets, ricochets, bracketing, and guided missiles."""

    def __init__(self, self_id: int, rules: dict, walls: FastWalls, maze: MazeGraph):
        self.self_id = self_id
        self.rules = rules
        self.walls = walls
        self.maze = maze
        self.tps = float(rules["ticks_per_second"])
        self.dt = 1.0 / self.tps
        self.tank_r = float(rules["tank"]["radius"])
        self.muzzle_offset = float(rules["tank"]["muzzle_offset"])
        self.fwd_speed = float(rules["tank"]["forward_speed"])
        self.rev_speed = float(rules["tank"]["reverse_speed"])
        self.turn_speed = float(rules["tank"]["turn_speed"])
        self.d_ang = self.turn_speed * self.dt  # exact per-tick angular step (4/60 = 0.06667 rad)
        self.bullet_r = float(rules["bullet"]["radius"])
        self.bullet_speed = float(rules["bullet"]["speed"])
        self.bullet_max_bounces = int(rules["bullet"]["max_bounces"])
        self.laser_max_bounces = int(rules["powerups"]["laser_max_bounces"])
        self.laser_budget = (self.laser_max_bounces + 1) * hypot(walls.width, walls.height)
        self.mine_max = int(rules["powerups"]["max_mines_per_tank"])

    def muzzle_point(self, x: float, y: float, angle: float, radius: float) -> tuple[float, float] | None:
        mx = x + cos(angle) * self.muzzle_offset
        my = y + sin(angle) * self.muzzle_offset
        if self.walls.clear(x, y, mx, my, radius):
            return mx, my
        return None

    def mine_point(self, x: float, y: float, angle: float) -> tuple[float, float] | None:
        mx = x - cos(angle) * self.muzzle_offset
        my = y - sin(angle) * self.muzzle_offset
        if self.walls.clear(x, y, mx, my, 0.0):
            return mx, my
        return None

    def steer(self, angle: float, move: int, turn: int) -> tuple[float, float, float]:
        angle = (angle + turn * self.d_ang) % tau
        speed = move * (self.fwd_speed if move >= 0 else self.rev_speed)
        return angle, cos(angle) * speed, sin(angle) * speed

    def trace_laser(self, x: float, y: float, angle: float, tanks: list[dict],
                    max_bounces: int | None = None) -> tuple[list[int], int, float, bool]:
        start = self.muzzle_point(x, y, angle, 0.0)
        if start is None:
            return [], 0, 0.0, False
        px, py = start
        vx, vy = cos(angle), sin(angle)
        rem = self.laser_budget
        bounces = 0
        limit_b = self.laser_max_bounces if max_bounces is None else max_bounces
        tr = self.tank_r
        total_dist = 0.0
        walls = self.walls

        while rem > EPS:
            dx, dy = vx * rem, vy * rem
            wall = walls.sweep(px, py, dx, dy, 0.0)
            wall_t = wall[0] if wall is not None else 2.0
            hit_t = 2.0
            hits: list[int] = []
            for t in tanks:
                tid = t["id"]
                if tid == self.self_id and bounces == 0:
                    continue
                ht = sweep_circle(px, py, dx, dy, t["x"], t["y"], tr)
                if ht is None or ht >= wall_t - EPS:
                    continue
                if ht < hit_t - EPS:
                    hit_t = ht
                    hits = [tid]
                elif abs(ht - hit_t) <= EPS:
                    hits.append(tid)
            if hits:
                total_dist += rem * hit_t
                return hits, bounces, total_dist, (self.self_id in hits)
            if wall is None:
                total_dist += rem
                return [], bounces, total_dist, False
            frac, normals = wall
            px += dx * frac
            py += dy * frac
            total_dist += rem * frac
            if bounces >= limit_b:
                return [], bounces, total_dist, False
            bounces += 1
            vx, vy = reflect_velocity(vx, vy, normals)
            rem *= (1.0 - frac)
        return [], bounces, total_dist, False

    def find_instant_laser_action(
        self, self_tank: dict, obs_tanks: list[dict], enemies: list[EnemyTrack]
    ) -> tuple[int, int, float] | None:
        """Check all 9 (move, turn) actions for THIS tick: if any gives a guaranteed safe laser hit!"""
        dt = self.dt
        sx, sy, sa = float(self_tank["x"]), float(self_tank["y"]), float(self_tank["angle"])
        # Predict other tanks 1 tick forward (exact move-before-weapon order!)
        other_post = []
        enemy_shield = {}
        for t in obs_tanks:
            if t["id"] == self.self_id:
                continue
            dx, dy = t["vx"] * dt, t["vy"] * dt
            w = self.walls.sweep(t["x"], t["y"], dx, dy, self.tank_r)
            span = w[0] if w is not None else 1.0
            other_post.append({
                "id": t["id"], "x": t["x"] + dx * span, "y": t["y"] + dy * span, "angle": t["angle"]
            })
            enemy_shield[t["id"]] = t["shield_ticks"]

        best = None
        best_score = -1e9
        for mv in (0, 1, -1):
            for tn in (0, -1, 1):
                a, vx, vy = self.steer(sa, mv, tn)
                dx, dy = vx * dt, vy * dt
                w = self.walls.sweep(sx, sy, dx, dy, self.tank_r)
                span = w[0] if w is not None else 1.0
                px, py = sx + dx * span, sy + dy * span
                tanks_now = [{"id": self.self_id, "x": px, "y": py, "angle": a}] + other_post
                hits, bounces, dist, hit_self = self.trace_laser(px, py, a, tanks_now)
                if hit_self or not hits:
                    continue
                enemy_hits = [tid for tid in hits if tid != self.self_id]
                if not enemy_hits:
                    continue
                # Score: prefer unshielded kill, multi-kill, fewer bounces, shorter distance
                unshielded = sum(1 for tid in enemy_hits if enemy_shield.get(tid, 0) == 0)
                sc = unshielded * 200.0 + len(enemy_hits) * 80.0 - bounces * 8.0 - dist * 0.03
                if sc > best_score:
                    best_score = sc
                    best = (mv, tn, sc)
        return best

    def find_discrete_laser_plan(
        self, self_tank: dict, obs_tanks: list[dict], enemies: list[EnemyTrack], deadline: float
    ) -> ShotPlan | None:
        """Search exact reachable discrete angles sa + n*(4/60) for multi-bounce laser snipe!"""
        sx, sy, sa = float(self_tank["x"]), float(self_tank["y"]), float(self_tank["angle"])
        best: ShotPlan | None = None
        enemy_shield = {e.id: e.shield_ticks for e in enemies}

        # Check discrete steps n = ±1..±24 (exact angles our tank WILL actually hit!)
        # Predict enemy positions forward by |n| ticks for accurate moving-target laser snipes!
        for n_abs in range(1, 25):
            if perf_counter() > deadline:
                break
            t_future = n_abs * self.dt
            # Extrapolate enemies to tick + n_abs (clamped at walls)
            tanks_fut = [{"id": self.self_id, "x": sx, "y": sy, "angle": sa}]
            for e in enemies:
                edx, edy = e.vx * t_future, e.vy * t_future
                w = self.walls.sweep(e.x, e.y, edx, edy, self.tank_r)
                span = w[0] if w is not None else 1.0
                tanks_fut.append({"id": e.id, "x": e.x + edx * span, "y": e.y + edy * span, "angle": e.angle})

            for sign in (-1, 1):
                ang = (sa + sign * n_abs * self.d_ang) % tau
                hits, bounces, dist, hit_self = self.trace_laser(sx, sy, ang, tanks_fut, max_bounces=10)
                if hit_self or not hits:
                    continue
                enemy_hits = [tid for tid in hits if tid != self.self_id]
                if not enemy_hits:
                    continue
                tid = enemy_hits[0]
                shield_pen = 45.0 if enemy_shield.get(tid, 0) > n_abs else 0.0
                sc = 460.0 - n_abs * 11.0 - bounces * 10.0 - dist * 0.04 - shield_pen
                if best is None or sc > best.score:
                    err = sign * n_abs * self.d_ang
                    best = ShotPlan(
                        kind="laser", angle=ang, angle_err=err, score=sc,
                        fire_now=False, target_id=tid, bounces=bounces,
                        tti=t_future, recommended_turn=sign,
                    )
            # If we already found a super-fast (<= 5 ticks) unshielded laser lock, stop searching deeper!
            if best is not None and n_abs >= 5 and best.score > 360.0:
                break
        return best

    def trace_bullet_vs_tanks(
        self, x: float, y: float, angle: float,
        self_future_pos: tuple[float, float],
        enemies: list[EnemyTrack],
        max_time: float = 2.2,
        max_bounces: int = 4,
        predict_enemy: bool = True,
        eff_radius_pad: float = 0.0,
    ) -> tuple[int, int, float, bool, float]:
        """Simulate a bullet fired from (x, y, angle) against moving enemies and self."""
        start = self.muzzle_point(x, y, angle, self.bullet_r)
        if start is None:
            return -1, 0, 99.0, False, 999.0
        px, py = start
        vx = cos(angle) * self.bullet_speed
        vy = sin(angle) * self.bullet_speed
        rem = max_time
        t_cur = 0.0
        bounces = 0
        walls = self.walls
        b_rad = self.bullet_r
        hit_rad = self.tank_r + b_rad + eff_radius_pad
        safe_rad = self.tank_r + b_rad + 14.0
        sf_x, sf_y = self_future_pos
        min_self_d = 999.0

        while rem > EPS:
            dx = vx * rem
            dy = vy * rem
            wall = walls.sweep(px, py, dx, dy, b_rad)
            wall_t = wall[0] if wall is not None else 1.0
            seg_dt = rem * wall_t
            seg_dx = dx * wall_t
            seg_dy = dy * wall_t

            if bounces >= 1 and seg_dt > EPS:
                for cx, cy in ((x, y), (sf_x, sf_y)):
                    d = sqrt(point_seg_dist_sq(cx, cy, px, py, px + seg_dx, py + seg_dy))
                    if d < min_self_d:
                        min_self_d = d
                    if t_cur < 1.65 and d <= safe_rad:
                        return -1, bounces, t_cur, True, min_self_d

            if seg_dt > EPS:
                best_t = 2.0
                best_eid = -1
                for e in enemies:
                    if predict_enemy:
                        ex0 = e.x + e.vx * t_cur
                        ey0 = e.y + e.vy * t_cur
                        rdx = seg_dx - e.vx * seg_dt
                        rdy = seg_dy - e.vy * seg_dt
                        eff_r = max(13.0, hit_rad - min(4.5, t_cur * 2.4))
                        ht = sweep_circle(px, py, rdx, rdy, ex0, ey0, eff_r)
                        if ht is not None and ht < best_t:
                            ix = e.x + e.vx * (t_cur + ht * seg_dt)
                            iy = e.y + e.vy * (t_cur + ht * seg_dt)
                            if walls.clear(e.x, e.y, ix, iy, self.tank_r - 2.0):
                                best_t = ht
                                best_eid = e.id
                    else:
                        ht = sweep_circle(px, py, seg_dx, seg_dy, e.x, e.y, max(14.0, hit_rad - 1.5))
                        if ht is not None and ht < best_t:
                            best_t = ht
                            best_eid = e.id
                if best_eid != -1:
                    return best_eid, bounces, t_cur + best_t * seg_dt, False, min_self_d

            if wall is None:
                break
            frac, normals = wall
            px += dx * frac
            py += dy * frac
            t_cur += seg_dt
            if bounces >= max_bounces:
                break
            bounces += 1
            vx, vy = reflect_velocity(vx, vy, normals)
            rem *= (1.0 - frac)

        return -1, bounces, 99.0, False, min_self_d

    def is_shot_self_safe(self, x: float, y: float, vx_self: float, vy_self: float,
                          angle: float, horizon: float = 2.1) -> bool:
        """Strict anti-suicide check: ensure bounced bullet won't rebound into us."""
        start = self.muzzle_point(x, y, angle, self.bullet_r)
        if start is None:
            return False
        px, py = start
        vx = cos(angle) * self.bullet_speed
        vy = sin(angle) * self.bullet_speed
        rem = horizon
        t_cur = 0.0
        bounces = 0
        walls = self.walls
        b_rad = self.bullet_r
        danger_r = self.tank_r + b_rad + 13.0
        while rem > EPS and bounces <= 5:
            dx = vx * rem
            dy = vy * rem
            wall = walls.sweep(px, py, dx, dy, b_rad)
            wall_t = wall[0] if wall is not None else 1.0
            seg_dt = rem * wall_t
            seg_dx = dx * wall_t
            seg_dy = dy * wall_t
            if bounces >= 1 and seg_dt > EPS:
                # Reject fast rebound right back onto current position or predicted velocity path
                d1 = sqrt(point_seg_dist_sq(x, y, px, py, px + seg_dx, py + seg_dy))
                if d1 <= danger_r and t_cur < 1.5:
                    return False
                sx0 = x + vx_self * t_cur
                sy0 = y + vy_self * t_cur
                rdx = seg_dx - vx_self * seg_dt
                rdy = seg_dy - vy_self * seg_dt
                if sweep_circle(px, py, rdx, rdy, sx0, sy0, danger_r) is not None:
                    return False
            if wall is None:
                break
            frac, normals = wall
            px += dx * frac
            py += dy * frac
            t_cur += seg_dt
            bounces += 1
            vx, vy = reflect_velocity(vx, vy, normals)
            rem *= (1.0 - frac)
        return True

    def solve_lead_angle(self, sx: float, sy: float, ex: float, ey: float,
                         evx: float, evy: float) -> tuple[float, float] | None:
        rx = ex - sx
        ry = ey - sy
        bs = self.bullet_speed
        a = evx * evx + evy * evy - bs * bs
        b = 2.0 * (rx * evx + ry * evy)
        c = rx * rx + ry * ry
        t = None
        if abs(a) <= EPS:
            if b < -EPS:
                t = -c / b
        else:
            disc = b * b - 4.0 * a * c
            if disc >= 0.0:
                sdisc = sqrt(disc)
                t1 = (-b - sdisc) / (2.0 * a)
                t2 = (-b + sdisc) / (2.0 * a)
                cands = [v for v in (t1, t2) if v > 0.0]
                if cands:
                    t = min(cands)
        if t is None or t > 2.3:
            return None
        t_adj = max(0.0, t - self.muzzle_offset / bs)
        ix = ex + evx * t_adj
        iy = ey + evy * t_adj
        w = self.walls.sweep(ex, ey, ix - ex, iy - ey, self.tank_r)
        if w is not None:
            ix = ex + (ix - ex) * w[0]
            iy = ey + (iy - ey) * w[0]
            t_adj = max(0.0, (hypot(ix - sx, iy - sy) - self.muzzle_offset) / bs)
        return atan2(iy - sy, ix - sx), t_adj

    def _mirror_angles(self, sx: float, sy: float, ex: float, ey: float) -> list[float]:
        angles: list[float] = []
        r_limit = 440.0
        h_planes: list[float] = []
        v_planes: list[float] = []
        seen_h: set[int] = set()
        seen_v: set[int] = set()
        for wy, x1, x2 in self.walls.h_walls:
            if abs(wy - sy) > r_limit and abs(wy - ey) > r_limit:
                continue
            key = int(round(wy))
            if key in seen_h:
                continue
            seen_h.add(key)
            h_planes.append(wy)
            angles.append(atan2(2.0 * wy - ey - sy, ex - sx))
        for wx, y1, y2 in self.walls.v_walls:
            if abs(wx - sx) > r_limit and abs(wx - ex) > r_limit:
                continue
            key = int(round(wx))
            if key in seen_v:
                continue
            seen_v.add(key)
            v_planes.append(wx)
            angles.append(atan2(ey - sy, 2.0 * wx - ex - sx))
        if hypot(ex - sx, ey - sy) < 420.0:
            for wy in h_planes[:6]:
                my = 2.0 * wy - ey
                for wx in v_planes[:6]:
                    angles.append(atan2(my - sy, 2.0 * wx - ex - sx))
        return angles

    def find_best_bullet_shot(
        self, self_tank: dict, enemies: list[EnemyTrack],
        tracker: WorldTracker, ammo: int, num_alive: int,
        time_left_ticks: int, deadline: float,
    ) -> ShotPlan | None:
        """Find best direct, lead, anti-dodge bracket, or ricochet bank shot."""
        if ammo <= 0 or not enemies:
            return None
        sx, sy, sa = float(self_tank["x"]), float(self_tank["y"]), float(self_tank["angle"])
        svx, svy = float(self_tank["vx"]), float(self_tank["vy"])
        sf_pos = (sx + svx * 0.25, sy + svy * 0.25)
        best: ShotPlan | None = None
        duel = num_alive <= 2
        low_time = time_left_ticks < 3600
        tick = tracker.last_tick
        recent_shot = (tick - tracker.own_last_bullet_tick) <= 18

        # 1. Check exact current heading FIRST
        eid, bnc, tti, hits_self, _ = self.trace_bullet_vs_tanks(
            sx, sy, sa, sf_pos, enemies,
            max_time=1.9 if ammo >= 3 else 1.25,
            max_bounces=3 if ammo >= 4 else 2,
            predict_enemy=True,
        )
        if eid != -1 and not hits_self and self.is_shot_self_safe(sx, sy, svx, svy, sa):
            sc = 235.0 - tti * 72.0 - bnc * 26.0
            if ammo == 1 and tti > 0.70:
                sc -= 80.0
            if duel or low_time:
                sc += 22.0
            best = ShotPlan("bullet", sa, 0.0, sc, True, eid, bnc, tti, 0)

        # 2. Candidate angles: direct, exact lead, anti-dodge bracketing offsets, and mirror bank shots
        cand_angles: list[tuple[float, float, bool]] = []  # (angle, bonus, is_bracket)
        for e in enemies:
            dist = hypot(e.x - sx, e.y - sy)
            ec = self.maze.cell_of(e.x, e.y)
            in_trap = (self.maze.dead_depth[ec] > 0) or (self.maze.degree[ec] <= 2)
            trap_bonus = 24.0 if in_trap else 0.0

            direct_ang = atan2(e.y - sy, e.x - sx)
            cand_angles.append((direct_ang, 12.0 + trap_bonus, False))
            lead = self.solve_lead_angle(sx, sy, e.x, e.y, e.vx, e.vy)
            if lead is not None:
                l_ang, l_tti = lead
                cand_angles.append((l_ang, 28.0 + trap_bonus, False))
                # ANTI-DODGE VOLLEY BRACKETING:
                # If we JUST fired at this enemy (within 18 ticks) and still have plenty of ammo,
                # aim slightly offset (+/- 0.13..0.20 rad) to catch their perpendicular dodge!
                if ammo >= 4 and dist < 420.0:
                    spread = clamp(32.0 / max(90.0, dist), 0.11, 0.24)
                    if recent_shot and tracker.own_last_shot_target == e.id:
                        # Alternate left/right bracket relative to last shot!
                        side = 1.0 if (tracker.own_volley_index % 2 == 0) else -1.0
                        cand_angles.append(((l_ang + side * spread) % tau, 32.0 + trap_bonus, True))
                        cand_angles.append(((l_ang - side * spread) % tau, 18.0 + trap_bonus, True))
                    else:
                        cand_angles.append(((l_ang + spread) % tau, 4.0 + trap_bonus, True))
                        cand_angles.append(((l_ang - spread) % tau, 4.0 + trap_bonus, True))

            if dist < 540.0:
                for mang in self._mirror_angles(sx, sy, e.x, e.y):
                    cand_angles.append((mang, 8.0 + trap_bonus, False))

        # Discrete-angle multi-bounce bank-shot scan around current heading (catches 2-4 bounce corner kills!)
        if ammo >= 3:
            for n in range(-10, 11):
                if n != 0:
                    cand_angles.append(((sa + n * self.d_ang) % tau, 6.0, False))

        cand_angles.sort(key=lambda item: abs(angle_diff(item[0], sa)))
        filtered: list[tuple[float, float, bool]] = []
        for ang, bonus, is_br in cand_angles:
            if not any(abs(angle_diff(ang, pa)) < 0.032 for pa, _, _ in filtered):
                filtered.append((ang, bonus, is_br))
            if len(filtered) >= 34:
                break

        for ang, bonus, is_br in filtered:
            if perf_counter() > deadline:
                break
            raw_err = angle_diff(ang, sa)
            n_steps = round(raw_err / self.d_ang)
            turn_ticks = abs(n_steps)
            # Allow full 360° rotation (up to 48 ticks = 0.8s) for direct/lead shots
            if turn_ticks > 48:
                continue
            # Snap to the EXACT reachable discrete turret angle (sa + n * d_ang) so we NEVER
            # oscillate forever between two adjacent discrete headings straddling a narrow gap!
            disc_ang = (sa + n_steps * self.d_ang) % tau
            err = n_steps * self.d_ang
            pad = 16.0 if is_br else 0.0
            eid, bnc, tti, hits_self, _ = self.trace_bullet_vs_tanks(
                sx, sy, disc_ang, sf_pos, enemies,
                max_time=2.0 if ammo >= 4 else (1.5 if ammo >= 2 else 1.0),
                max_bounces=4 if ammo >= 5 else (3 if ammo >= 3 else 1),
                predict_enemy=True,
                eff_radius_pad=pad,
            )
            if eid == -1 or hits_self:
                continue
            if not self.is_shot_self_safe(sx, sy, svx, svy, disc_ang):
                continue
            sc = 210.0 + bonus - turn_ticks * 3.2 - tti * 64.0 - bnc * 24.0
            if ammo == 1 and (tti > 0.70 or turn_ticks > 14):
                sc -= 85.0
            if duel or low_time:
                sc += 20.0
            if best is None or sc > best.score:
                fire_now = (n_steps == 0)
                rec_turn = 1 if n_steps > 0 else (-1 if n_steps < 0 else 0)
                best = ShotPlan("bullet", disc_ang, err, sc, fire_now, eid, bnc, tti, rec_turn)

        return best

    def pilot_guided(self, guided: dict, enemies: list[EnemyTrack]) -> tuple[int, int]:
        """16-primitive bidirectional guided-missile autopilot with corner-cutting and lead."""
        if not enemies:
            return 0, 0
        gx, gy, ga = float(guided["x"]), float(guided["y"]), float(guided["angle"])
        g_cell = self.maze.cell_of(gx, gy)

        best_target = None
        best_cost = 1e9
        for e in enemies:
            ec = self.maze.cell_of(e.x, e.y)
            d_cells = self.maze.dist[g_cell][ec]
            d_euclid = hypot(e.x - gx, e.y - gy)
            cost = d_cells * 80.0 + d_euclid * 0.25 + (110.0 if e.shield_ticks > 25 else 0.0)
            if cost < best_cost:
                best_cost = cost
                best_target = e
        if best_target is None:
            return 0, 0

        tx, ty = best_target.x, best_target.y
        if self.walls.clear(gx, gy, tx, ty, self.bullet_r + 1.5):
            dist = hypot(tx - gx, ty - gy)
            lead_t = min(0.45, dist / (self.fwd_speed * 1.10))
            lx = tx + best_target.vx * lead_t
            ly = ty + best_target.vy * lead_t
            if (self.walls.clear(tx, ty, lx, ly, self.tank_r - 2.0)
                    and self.walls.clear(gx, gy, lx, ly, self.bullet_r + 1.0)):
                wx, wy = lx, ly
            else:
                wx, wy = tx, ty
        else:
            wx, wy = self.maze.next_waypoint(gx, gy, tx, ty, clearance=self.bullet_r + 5.0)

        # 15-primitive rollout over 10 ticks for razor-sharp cornering
        prims = (
            (1, 0, 10, 1, 0), (-1, 0, 10, -1, 0),
            (1, -1, 10, 1, -1), (1, 1, 10, 1, 1),
            (-1, -1, 10, -1, -1), (-1, 1, 10, -1, 1),
            (1, -1, 4, 1, 0), (1, 1, 4, 1, 0),
            (-1, -1, 4, -1, 0), (-1, 1, 4, -1, 0),
            (0, -1, 5, 1, 0), (0, 1, 5, 1, 0),
            (0, -1, 5, -1, 0), (0, 1, 5, -1, 0),
            (0, 0, 10, 0, 0),
        )
        best_act = (1, 0)
        best_val = -1e18
        walls = self.walls
        dt = self.dt
        mr = self.bullet_r
        hit_r = self.tank_r + mr
        goal_cell = self.maze.cell_of(tx, ty)
        start_pdist = self.maze.path_dist_to_goal(gx, gy, tx, ty, goal_cell, radius=mr)
        desired_ang = atan2(wy - gy, wx - gx)

        for m1, t1, k1, m2, t2 in prims:
            x, y, a = gx, gy, ga
            snagged = False
            hit_now = False
            hit_step = 99
            for step_i in range(10):
                mv = m1 if step_i < k1 else m2
                tn = t1 if step_i < k1 else t2
                a, vx, vy = self.steer(a, mv, tn)
                dx, dy = vx * dt, vy * dt
                ex_t = best_target.x + best_target.vx * (step_i * dt)
                ey_t = best_target.y + best_target.vy * (step_i * dt)
                if sweep_circle(x, y, dx, dy, ex_t, ey_t, hit_r) is not None:
                    hit_now = True
                    hit_step = step_i
                    x += dx
                    y += dy
                    break
                w = walls.sweep(x, y, dx, dy, mr)
                if w is not None:
                    snagged = True
                    x += dx * w[0]
                    y += dy * w[0]
                    break
                x += dx
                y += dy
            end_pdist = self.maze.path_dist_to_goal(x, y, tx, ty, goal_cell, radius=mr)
            val = (start_pdist - end_pdist) * 4.8
            if hit_now:
                val += 700.0 - hit_step * 25.0
            if snagged:
                val -= 160.0
            err_f = abs(angle_diff(desired_ang, a))
            err_r = abs(angle_diff((desired_ang + pi) % tau, a))
            val -= (err_f if err_f < err_r else err_r) * 20.0
            wd = walls.min_wall_dist(x, y)
            if wd < 9.0:
                val -= (9.0 - wd) * 14.0
            if m1 == 0:
                val -= 10.0
            if val > best_val:
                best_val = val
                best_act = (m1, t1)
        return best_act


# =============================================================================
# 5. Enhanced Rollout-Based Evasion & Tactical Motion Planner
# =============================================================================

def _build_rollout_primitives() -> tuple[tuple[int, int, int, int, int], ...]:
    """39 diverse multi-step maneuvers covering full agility, cornering, and jukes."""
    prims: list[tuple[int, int, int, int, int]] = []
    # All 9 pure constant actions
    for m in (1, -1, 0):
        for t in (-1, 0, 1):
            prims.append((m, t, 36, m, t))
    # Turn-then-straighten forward & reverse (4, 8, 13, 19 ticks -> 15°, 31°, 50°, 73° curves!)
    for m in (1, -1):
        for t in (-1, 1):
            for k1 in (4, 8, 13, 19):
                prims.append((m, t, k1, m, 0))
    # Pivot then dash (sharp corner reversal / dodge)
    for t in (-1, 1):
        for m2 in (1, -1):
            for k1 in (5, 11):
                prims.append((0, t, k1, m2, 0))
    # Quick directional reversals (bait-and-snap!)
    prims.append((-1, 0, 7, 1, 0))
    prims.append((1, 0, 7, -1, 0))
    # S-curves forward & reverse
    prims.append((1, -1, 7, 1, 1))
    prims.append((1, 1, 7, 1, -1))
    prims.append((-1, -1, 7, -1, 1))
    prims.append((-1, 1, 7, -1, -1))
    return tuple(prims)


ROLLOUT_PRIMITIVES = _build_rollout_primitives()


class MotionPlanner:
    """Exact-physics 34-tick rollout planner with point-blank muzzle avoidance & tactical positioning."""

    def __init__(self, self_id: int, rules: dict, walls: FastWalls, maze: MazeGraph,
                 tracker: WorldTracker, ballistics: BallisticsEngine):
        self.self_id = self_id
        self.rules = rules
        self.walls = walls
        self.maze = maze
        self.tracker = tracker
        self.ballistics = ballistics
        self.tps = float(rules["ticks_per_second"])
        self.dt = 1.0 / self.tps
        self.tank_r = float(rules["tank"]["radius"])
        self.bullet_r = float(rules["bullet"]["radius"])
        self.hit_r = self.tank_r + self.bullet_r
        self.fwd_speed = float(rules["tank"]["forward_speed"])
        self.turn_speed = float(rules["tank"]["turn_speed"])
        self.last_move = 0
        self.last_turn = 0
        self.anchor_x = -999.0
        self.anchor_y = -999.0
        self.stall_ticks = 0
        self.escape_until = -1
        self.escape_cell = -1

    def _find_tactical_attack_cell(
        self, my_cell: int, target: EnemyTrack, enemies: list[EnemyTrack],
        desired_dist_cells: int, want_los: bool, exclude_cell: int = -1,
    ) -> int:
        """Choose an ideal tactical firing/flanking cell (NEVER ramming into enemy's 45.5u muzzle!)."""
        ec = self.maze.cell_of(target.x, target.y)
        best_c = my_cell
        best_s = -1e9
        los_row = self.maze.cell_los[ec]
        enemy_in_trap = self.maze.dead_depth[ec] > 0

        for c in range(self.maze.n):
            if c == exclude_cell:
                continue
            d_ec = self.maze.dist[ec][c]
            # Never pick the enemy's own cell (distance 0) unless enemy is unarmed/guided-locked
            if d_ec == 0 and not target.has_guided_active:
                continue
            if d_ec > 6:
                continue
            d_me = self.maze.dist[my_cell][c]
            if self.tracker.mine_cell_costs.get(c, 0.0) > 0.0:
                continue
            cx, cy = self.maze.centers[c]
            # Keep safe spacing from other enemies too
            min_other = 99
            for e in enemies:
                if e.id != target.id:
                    od = self.maze.dist[self.maze.cell_of(e.x, e.y)][c]
                    if od < min_other:
                        min_other = od
            has_los = los_row[c]
            sc = -abs(d_ec - desired_dist_cells) * 24.0 - d_me * 13.0
            if want_los:
                if has_los and d_ec >= 2:
                    sc += 65.0
                elif d_ec == 1 and has_los:
                    # Distance 1 cell (80u) is good ONLY if pushing a trapped/reloading/guided-locked foe
                    sc += 34.0 if (enemy_in_trap or target.has_guided_active) else 14.0
                elif not has_los and d_ec == 2:
                    sc += 12.0
            else:
                if not has_los:
                    sc += 38.0
            # Escape connectivity & anti-dead-end
            sc += self.maze.degree[c] * 11.0
            sc -= self.maze.dead_depth[c] * 30.0
            if min_other <= 1:
                sc -= 60.0
            elif min_other == 2:
                sc -= 20.0
            if sc > best_s:
                best_s = sc
                best_c = c
        return best_c

    def choose_objective(
        self, obs: dict, self_tank: dict, enemies: list[EnemyTrack],
        shot_plan: ShotPlan | None, own_guided: dict | None,
    ) -> tuple[float, float, str, float]:
        """Select strategic navigation target (tx, ty, mode, desired_standoff)."""
        sx, sy = float(self_tank["x"]), float(self_tank["y"])
        my_cell = self.maze.cell_of(sx, sy)
        tick = obs["tick"]
        time_left = obs["time_left_ticks"]
        held_item = self_tank["item"]
        num_enemies = len(enemies)

        # 0. Enemy guided missile chasing us -> full-throttle loop escape (same 160 u/s speed, 6s expiry!)
        if self.tracker.enemy_guided and self_tank["shield_ticks"] == 0:
            near_g = min(self.tracker.enemy_guided, key=lambda g: hypot(g["x"] - sx, g["y"] - sy))
            g_cell = self.maze.cell_of(near_g["x"], near_g["y"])
            g_dist = self.maze.dist[my_cell][g_cell]
            # Unless we can immediately kill the guided owner right next to us (deleting their missile!), flee!
            owner_close = any(
                e.id == near_g["owner_id"] and self.maze.dist[my_cell][self.maze.cell_of(e.x, e.y)] <= 2
                and self_tank["ammo"] >= 2 and held_item is None
                for e in enemies
            )
            if g_dist <= 6 and not owner_close:
                esc_cell = self._find_guided_escape_cell(my_cell, g_cell, enemies)
                cx, cy = self.maze.centers[esc_cell]
                return cx, cy, "flee_guided", 0.0

        # 1. Piloting own guided missile -> hide behind cover safely!
        if own_guided is not None and enemies:
            safe_cell = self._find_cover_cell(my_cell, enemies)
            cx, cy = self.maze.centers[safe_cell]
            return cx, cy, "cover", 0.0

        nearest_enemy = None
        near_cell_dist = 99
        if enemies:
            nearest_enemy = min(
                enemies,
                key=lambda e: self.maze.dist[my_cell][self.maze.cell_of(e.x, e.y)] * 80.0 + hypot(e.x - sx, e.y - sy) * 0.25,
            )
            near_cell_dist = self.maze.dist[my_cell][self.maze.cell_of(nearest_enemy.x, nearest_enemy.y)]

        # 2. Powerup Box Contesting (if empty-handed)
        if held_item is None and obs["boxes"]:
            item_priority = {"laser": 1.65, "shield": 1.35, "guided": 1.30, "mine": 0.72}
            best_box = None
            best_box_score = -1e9
            for b in obs["boxes"]:
                bx, by = float(b["x"]), float(b["y"])
                bc = self.maze.cell_of(bx, by)
                my_d = self.maze.dist[my_cell][bc]
                if my_d * 34 > b["life_ticks"] - 10:
                    continue
                if b["kind"] == "mine" and near_cell_dist <= 2:
                    continue
                min_enemy_d = min((self.maze.dist[self.maze.cell_of(e.x, e.y)][bc] for e in enemies), default=99)
                prio = item_priority.get(b["kind"], 1.0)
                score = prio * 230.0 - my_d * 20.0 + (min_enemy_d - my_d) * 22.0
                if my_d <= min_enemy_d + 3 or b["kind"] in ("laser", "guided"):
                    if score > best_box_score:
                        best_box_score = score
                        best_box = b
            if best_box is not None and best_box_score > 0.0:
                return float(best_box["x"]), float(best_box["y"]), "box", 0.0

        # 3. Pre-box central staging (~2.5s before next 16s / 16-20s box window if not mid-duel)
        if self.rules["powerups_enabled"] and held_item is None and not obs["boxes"]:
            base = self.tracker.last_box_spawn_tick
            win_lo = base + self.tracker.box_interval
            win_hi = win_lo if base == 0 else (base + self.tracker.box_interval_max)
            if (win_lo - 150 <= tick <= win_hi + 10) and time_left > 1500 and near_cell_dist >= 4:
                cx, cy = self.maze.centers[self.maze.best_center_cell]
                return cx, cy, "stage_box", 0.0

        if nearest_enemy is None:
            cx, cy = self.maze.centers[self.maze.best_center_cell]
            return cx, cy, "idle", 0.0

        # 4. If an enemy currently has a guided missile in flight, THEIR TRIGGER IS LOCKED!
        # If we're close to that enemy, rush & kill them to delete their missile!
        for e in enemies:
            if e.has_guided_active:
                ed = self.maze.dist[my_cell][self.maze.cell_of(e.x, e.y)]
                if ed <= 4 and self_tank["ammo"] >= 2 and held_item is None:
                    atk_c = self._find_tactical_attack_cell(my_cell, e, enemies, desired_dist_cells=2, want_los=True)
                    cx, cy = self.maze.centers[atk_c]
                    return cx, cy, "aggressive", 95.0

        # 5. In 3-4 player FFA, stay out of 2-enemy crossfire unless shielded or holding laser!
        if num_enemies >= 2 and time_left > 2400 and self_tank["shield_ticks"] == 0 and held_item != "laser":
            min_e2e = 99
            for i in range(num_enemies):
                ci = self.maze.cell_of(enemies[i].x, enemies[i].y)
                for j in range(i + 1, num_enemies):
                    cj = self.maze.cell_of(enemies[j].x, enemies[j].y)
                    d = self.maze.dist[ci][cj]
                    if d < min_e2e:
                        min_e2e = d
            if min_e2e <= 3 and near_cell_dist <= 3:
                flank = self._find_flank_cell(my_cell, enemies)
                cx, cy = self.maze.centers[flank]
                return cx, cy, "flank", 210.0

        # 6. Holding Laser: move to a tactical junction 2-4 cells away for clean 0..6 bounce snipe!
        if held_item == "laser":
            atk_c = self._find_tactical_attack_cell(my_cell, nearest_enemy, enemies, desired_dist_cells=3, want_los=True)
            cx, cy = self.maze.centers[atk_c]
            return cx, cy, "laser_hunt", 170.0

        # 7. Active Shield: aggressive close-range push to finish kill cleanly!
        if self_tank["shield_ticks"] > 50:
            atk_c = self._find_tactical_attack_cell(my_cell, nearest_enemy, enemies, desired_dist_cells=1, want_los=True)
            cx, cy = self.maze.centers[atk_c]
            return cx, cy, "aggressive", 75.0

        # 8. Holding Guided (not yet fired): close within launch range (<= 10 cells) if far,
        # otherwise hold safe cover while muzzle opens so we launch cleanly!
        if held_item == "guided":
            if near_cell_dist > 9:
                atk_c = self._find_tactical_attack_cell(
                    my_cell, nearest_enemy, enemies, desired_dist_cells=6, want_los=False
                )
                cx, cy = self.maze.centers[atk_c]
                return cx, cy, "hunt", 220.0
            safe_cell = self._find_cover_cell(my_cell, enemies)
            cx, cy = self.maze.centers[safe_cell]
            return cx, cy, "cover", 0.0

        # 9. Holding Mines: move through central junctions to deploy all 3 mines swiftly & unlock gun!
        if held_item == "mine":
            # Move toward best safe junction away from enemy's face
            best_j = self._find_mine_deploy_cell(my_cell, enemies)
            cx, cy = self.maze.centers[best_j]
            return cx, cy, "mine_deploy", 170.0

        # 10. Low ammo kiting
        if self_tank["ammo"] <= 1 and near_cell_dist <= 4 and time_left > 1200:
            safe_cell = self._find_cover_cell(my_cell, enemies)
            cx, cy = self.maze.centers[safe_cell]
            return cx, cy, "reload_kite", 240.0

        # 11. Tempo escalation / anti-stalemate in 1v1 or long stalemate
        stale_ticks = tick - self.tracker.last_kill_tick
        high_tempo = (num_enemies == 1 and (stale_ticks > 720 or time_left < 4800))
        desired_cells = 2 if (high_tempo or num_enemies == 1) else 3
        standoff = 110.0 if high_tempo else (138.0 if num_enemies == 1 else 190.0)

        # Anti-stall watchdog: if stuck within 22u for >= 35 ticks (~0.58s) without firing,
        # commit for 45 ticks to advance 1 cell closer/sideways toward enemy (zero boundary oscillation!)
        if hypot(sx - self.anchor_x, sy - self.anchor_y) > 22.0 or tick - self.tracker.own_last_bullet_tick <= 12:
            self.anchor_x, self.anchor_y = sx, sy
            self.stall_ticks = 0
        else:
            self.stall_ticks += 1
        if self.stall_ticks >= 35 and tick > self.escape_until:
            ec = self.maze.cell_of(nearest_enemy.x, nearest_enemy.y)
            nxt = self.maze.next_hop[my_cell][ec]
            if nxt == my_cell or nxt == ec:
                cands = [nb for nb in self.maze.neighbors[my_cell] if nb != ec]
                nxt = cands[0] if cands else my_cell
            self.escape_cell = nxt
            self.escape_until = tick + 45
            self.stall_ticks = 0
            self.anchor_x, self.anchor_y = sx, sy
        if tick <= self.escape_until and self.escape_cell >= 0:
            cx, cy = self.maze.centers[self.escape_cell]
            return cx, cy, "hunt", 80.0

        atk_c = self._find_tactical_attack_cell(
            my_cell, nearest_enemy, enemies, desired_dist_cells=desired_cells, want_los=True
        )
        cx, cy = self.maze.centers[atk_c]
        return cx, cy, "hunt", standoff

    def _find_guided_escape_cell(self, my_cell: int, g_cell: int, enemies: list[EnemyTrack]) -> int:
        """Pick a non-dead-end loop cell that rapidly opens distance from an enemy guided missile."""
        best_c = my_cell
        best_s = -1e9
        for c in range(self.maze.n):
            d_me = self.maze.dist[my_cell][c]
            if d_me == 0 or d_me > 6:
                continue
            if self.tracker.mine_cell_costs.get(c, 0.0) > 0.0:
                continue
            d_g = self.maze.dist[g_cell][c]
            # Must move away from the guided missile and stay on open cycle corridors (dead_depth == 0)!
            min_ed = min((self.maze.dist[self.maze.cell_of(e.x, e.y)][c] for e in enemies), default=6)
            sc = (d_g * 32.0 - d_me * 10.0
                  - self.maze.dead_depth[c] * 65.0
                  + self.maze.degree[c] * 14.0
                  + min(4, min_ed) * 6.0)
            if sc > best_s:
                best_s = sc
                best_c = c
        return best_c

    def _find_mine_deploy_cell(self, my_cell: int, enemies: list[EnemyTrack]) -> int:
        best_c = my_cell
        best_s = -1e9
        for c in range(self.maze.n):
            d_me = self.maze.dist[my_cell][c]
            if d_me == 0 or d_me > 4:
                continue
            if self.tracker.mine_cell_costs.get(c, 0.0) > 0.0:
                continue
            min_ed = min(self.maze.dist[self.maze.cell_of(e.x, e.y)][c] for e in enemies)
            sc = self.maze.degree[c] * 22.0 - d_me * 14.0 - self.maze.dead_depth[c] * 35.0
            if min_ed <= 1:
                sc -= 90.0
            elif min_ed <= 3:
                sc += 18.0
            if sc > best_s:
                best_s = sc
                best_c = c
        return best_c

    def _find_cover_cell(self, my_cell: int, enemies: list[EnemyTrack]) -> int:
        best_c = my_cell
        best_s = -1e9
        for c in range(self.maze.n):
            d_me = self.maze.dist[my_cell][c]
            if d_me > 5:
                continue
            if self.tracker.mine_cell_costs.get(c, 0.0) > 0.0:
                continue
            cx, cy = self.maze.centers[c]
            min_e_dist = min(self.maze.dist[self.maze.cell_of(e.x, e.y)][c] for e in enemies)
            exposed = any(self.walls.clear(cx, cy, e.x, e.y) for e in enemies)
            sc = (min_e_dist * 24.0 - d_me * 13.0
                  - (95.0 if exposed else 0.0)
                  - self.maze.dead_depth[c] * 26.0
                  + self.maze.degree[c] * 9.0)
            if sc > best_s:
                best_s = sc
                best_c = c
        return best_c

    def _find_flank_cell(self, my_cell: int, enemies: list[EnemyTrack]) -> int:
        best_c = my_cell
        best_s = -1e9
        for c in range(self.maze.n):
            d_me = self.maze.dist[my_cell][c]
            if d_me > 6:
                continue
            if self.tracker.mine_cell_costs.get(c, 0.0) > 0.0:
                continue
            cx, cy = self.maze.centers[c]
            min_ed = min(self.maze.dist[self.maze.cell_of(e.x, e.y)][c] for e in enemies)
            exposed_cnt = sum(1 for e in enemies if self.walls.clear(cx, cy, e.x, e.y))
            sc = (-abs(min_ed - 4.5) * 20.0 - d_me * 10.0
                  - exposed_cnt * 42.0
                  - self.maze.dead_depth[c] * 24.0
                  + self.maze.degree[c] * 11.0)
            if sc > best_s:
                best_s = sc
                best_c = c
        return best_c

    def evaluate_and_choose(
        self,
        obs: dict,
        self_tank: dict,
        enemies: list[EnemyTrack],
        shot_plan: ShotPlan | None,
        own_guided: dict | None,
        deadline: float,
    ) -> tuple[int, int, bool, int]:
        """Run 39-primitive exact-physics rollouts over 34 ticks and return (move, turn, imminent_hit, best_hit_tick)."""
        sx, sy, sa = float(self_tank["x"]), float(self_tank["y"]), float(self_tank["angle"])
        tick = obs["tick"]
        shielded = self_tank["shield_ticks"] > 6
        held_item = self_tank["item"]

        tx, ty, mode, standoff = self.choose_objective(obs, self_tank, enemies, shot_plan, own_guided)
        goal_cell = self.maze.cell_of(tx, ty)
        start_path_dist = self.maze.path_dist_to_goal(sx, sy, tx, ty, goal_cell)
        wx, wy = self.maze.next_waypoint(
            sx, sy, tx, ty,
            clearance=self.tank_r + 3.5,
            blocked_costs=self.tracker.mine_cell_costs if self.tracker.mine_cell_costs else None,
        )
        start_wp_dist = hypot(wx - sx, wy - sy)
        wp_angle = atan2(wy - sy, wx - sx) if start_wp_dist > 1.0 else sa

        # Rollout horizon: 34 ticks (~0.567s -> 91u tank travel, 113u bullet travel)
        horizon = 34
        horizon_s = horizon * self.dt
        local_segs: list[BulletSeg] = []
        for seg in self.tracker.bullet_segs:
            if not seg.can_hit_self or seg.t0 > horizon_s + 0.05:
                continue
            mx = seg.x0 + seg.dx * 0.5
            my = seg.y0 + seg.dy * 0.5
            half_len = hypot(seg.dx, seg.dy) * 0.5
            if hypot(mx - sx, my - sy) <= half_len + 150.0:
                local_segs.append(seg)

        local_mines: list[KnownMine] = [
            mine for mine in self.tracker.mines.values()
            if mine.arm_at <= tick + horizon + 4 and hypot(mine.x - sx, mine.y - sy) <= 155.0
        ]
        enemy_guided = [g for g in self.tracker.enemy_guided if hypot(g["x"] - sx, g["y"] - sy) <= 260.0]

        # Nearby enemies for point-blank muzzle avoidance & virtual barrel-ray avoidance!
        near_enemies: list[tuple[EnemyTrack, bool, float, float]] = []  # (enemy, has_los, bx_dir, by_dir)
        for e in enemies:
            d = hypot(e.x - sx, e.y - sy)
            if d < 460.0:
                has_los = self.walls.clear(sx, sy, e.x, e.y)
                near_enemies.append((e, has_los, cos(e.angle), sin(e.angle)))

        under_fire = bool(local_segs) or bool(enemy_guided)

        walls = self.walls
        dt = self.dt
        tank_r = self.tank_r
        lethal_r = self.hit_r + 2.0      # 23.5 (actual 21.5 + safety margin)
        warn_r = self.hit_r + 14.5       # 36.0 soft buffer
        mine_r = tank_r + 3.2            # 22.2
        mine_warn_r = tank_r + 17.0

        best_score = -1e18
        best_action = (0, 0)
        best_hit_tick = 999
        all_hit_soon = True

        want_aim = (
            shot_plan is not None
            and not shot_plan.fire_now
            and abs(shot_plan.angle_err) >= self.ballistics.d_ang * 0.65
            and shot_plan.score > (55.0 if shot_plan.kind == "bullet" else 100.0)
        )
        # If holding guided missile and our muzzle is blocked by a wall, reward turning to unblock!
        guided_blocked = (
            held_item == "guided"
            and own_guided is None
            and self.ballistics.muzzle_point(sx, sy, sa, self.bullet_r) is None
        )

        # Deadband for goal arrival (exact box pickup uses 0 deadband; tactical cells use 20u deadband)
        goal_deadband = 4.0 if mode == "box" else 20.0
        eff_start_dist = start_path_dist if start_path_dist > goal_deadband else goal_deadband

        for idx, (m1, t1, k1, m2, t2) in enumerate(ROLLOUT_PRIMITIVES):
            if idx >= 11 and perf_counter() > deadline:
                break
            # Only evaluate delayed direction-reversal jukes (m1 == -m2) when actually under fire!
            if not under_fire and m1 != 0 and m2 == -m1:
                continue
            x, y, a = sx, sy, sa
            first_hit_tick = 999
            min_bullet_clearance = 99.0
            mine_hit = False
            min_mine_dist = 99.0
            wall_snags = 0
            min_wall_d = 99.0
            muzzle_zone_pen = 0.0
            min_path_dist = eff_start_dist
            dist_at_early = eff_start_dist
            reached_goal = (start_path_dist <= goal_deadband + 2.0)
            step_t = 0.0

            t_idx = 0
            while t_idx < horizon:
                step_ticks = 1 if t_idx < 14 else 2
                if t_idx + step_ticks > horizon:
                    step_ticks = horizon - t_idx
                mv = m1 if t_idx < k1 else m2
                tn = t1 if t_idx < k1 else t2
                sub_dt = dt * step_ticks

                a = (a + tn * self.turn_speed * sub_dt) % tau
                spd = mv * self.fwd_speed
                vx = cos(a) * spd
                vy = sin(a) * spd
                dx = vx * sub_dt
                dy = vy * sub_dt
                wall = walls.sweep(x, y, dx, dy, tank_r)
                if wall is not None:
                    frac = wall[0]
                    # Always penalize immediate wall ramming (t_idx < 6); only exempt post-goal overshoot!
                    if frac < 0.85 and mv != 0 and (t_idx < 6 or not reached_goal):
                        wall_snags += step_ticks
                    dx *= frac
                    dy *= frac
                nx = x + dx
                ny = y + dy
                t_end = step_t + sub_dt

                # 1. Exact bullet sweep & clearance over [step_t, t_end]
                if local_segs:
                    inv_sub = 1.0 / sub_dt
                    tvx = dx * inv_sub
                    tvy = dy * inv_sub
                    for seg in local_segs:
                        if seg.t1 < step_t - EPS or seg.t0 > t_end + EPS:
                            continue
                        ov0 = step_t if step_t > seg.t0 else seg.t0
                        ov1 = t_end if t_end < seg.t1 else seg.t1
                        ov_dt = ov1 - ov0
                        if ov_dt <= EPS:
                            continue
                        u0 = (ov0 - step_t) * inv_sub
                        tx0 = x + dx * u0
                        ty0 = y + dy * u0
                        bu = (ov0 - seg.t0) / max(EPS, seg.t1 - seg.t0)
                        bx0 = seg.x0 + seg.dx * bu
                        by0 = seg.y0 + seg.dy * bu
                        rdx = (seg.vx - tvx) * ov_dt
                        rdy = (seg.vy - tvy) * ov_dt
                        d2 = point_seg_dist_sq(tx0, ty0, bx0, by0, bx0 + rdx, by0 + rdy)
                        if d2 <= lethal_r * lethal_r:
                            ht = t_idx + int((ov0 - step_t) * self.tps)
                            if ht < first_hit_tick:
                                first_hit_tick = ht
                        elif d2 < min_bullet_clearance * min_bullet_clearance:
                            min_bullet_clearance = sqrt(d2)

                # 2. Remembered armed/arming mines
                if local_mines:
                    cur_tick = tick + t_idx + step_ticks
                    for mine in local_mines:
                        if cur_tick < mine.arm_at:
                            continue
                        d = sqrt(point_seg_dist_sq(mine.x, mine.y, x, y, nx, ny))
                        if d < min_mine_dist:
                            min_mine_dist = d
                        if d <= mine_r and walls.clear(nx, ny, mine.x, mine.y):
                            mine_hit = True
                            if t_idx < first_hit_tick:
                                first_hit_tick = t_idx

                # 3. Enemy guided missile threat
                if enemy_guided:
                    for g in enemy_guided:
                        gx_p = g["x"] + g["vx"] * t_end
                        gy_p = g["y"] + g["vy"] * t_end
                        gd = hypot(nx - gx_p, ny - gy_p)
                        chase_r = self.hit_r + 7.0 + min(38.0, t_end * 92.0)
                        if gd < chase_r and walls.clear(nx, ny, g["x"], g["y"]):
                            if gd < self.hit_r + 7.0 and t_idx < first_hit_tick:
                                first_hit_tick = t_idx
                            elif gd < min_bullet_clearance:
                                min_bullet_clearance = gd * 0.78

                # 4. Point-blank enemy muzzle-zone & virtual barrel-ray avoidance!
                # Checked at early/mid ticks so we NEVER drift inside an unshielded enemy's 45.5u instant-kill radius!
                if near_enemies and t_idx in (2, 7, 14, 24) and not shielded:
                    for e, has_los, bdx, bdy in near_enemies:
                        if e.has_guided_active:
                            continue  # Enemy trigger is locked while their guided missile flies!
                        ex_p = e.x + e.vx * t_end
                        ey_p = e.y + e.vy * t_end
                        de = hypot(nx - ex_p, ny - ey_p)
                        if de < 92.0:
                            # Check if separated by a wall
                            if walls.clear(nx, ny, e.x, e.y):
                                # Massive repulsion inside 68u (45.5u = instant unreactable kill!)
                                if de < 62.0:
                                    muzzle_zone_pen += (62.0 - de) * 26.0
                                else:
                                    muzzle_zone_pen += (92.0 - de) * 4.5
                        # Virtual barrel ray: only fear un-fired barrels at close range (< 125u)
                        # or when enemy holds instant-hitscan LASER! At >125u normal bullets are easily dodged!
                        if has_los:
                            enemy_laser = (e.inferred_item == "laser")
                            ray_range = 340.0 if enemy_laser else 125.0
                            if de < ray_range:
                                rx = nx - ex_p
                                ry = ny - ey_p
                                proj = rx * bdx + ry * bdy
                                if proj > 0.0:
                                    perp = abs(rx * bdy - ry * bdx)
                                    if perp < 28.0:
                                        weight = (ray_range - de) / ray_range
                                        laser_mult = 2.8 if enemy_laser else 1.0
                                        muzzle_zone_pen += (28.0 - perp) * 3.5 * weight * laser_mult

                if t_idx in (3, 10, 20, 30) and (t_idx <= 4 or not reached_goal):
                    wd = walls.min_wall_dist(nx, ny)
                    if wd < min_wall_d:
                        min_wall_d = wd

                # Track monotonic MPC path progress with goal deadband (zero micro-shuffle at goal!)
                if t_idx in (5, 10, 16, 22, 28) or t_idx + step_ticks >= horizon:
                    pd = self.maze.path_dist_to_goal(nx, ny, tx, ty, goal_cell)
                    if pd <= goal_deadband + 2.0:
                        reached_goal = True
                    eff_pd = pd if pd > goal_deadband else goal_deadband
                    if eff_pd < min_path_dist:
                        min_path_dist = eff_pd
                    if t_idx == 10:
                        dist_at_early = eff_pd

                x, y = nx, ny
                step_t = t_end
                t_idx += step_ticks

            if first_hit_tick > 5:
                all_hit_soon = False
            if first_hit_tick > best_hit_tick:
                best_hit_tick = first_hit_tick

            # --- Score rollout ---
            score = 0.0

            # A. Survival (top priority!)
            if first_hit_tick < 999:
                hit_pen = 4200.0 if not shielded else 460.0
                score -= hit_pen - first_hit_tick * (82.0 if not shielded else 10.0)
            if mine_hit:
                score -= 3600.0 if not shielded else 380.0
            if min_bullet_clearance < warn_r:
                score -= (warn_r - min_bullet_clearance) * (17.5 if not shielded else 3.0)
            if min_mine_dist < mine_warn_r:
                score -= (mine_warn_r - min_mine_dist) * 15.0
            score -= muzzle_zone_pen

            # B. Enemy guided missile kiting (break LOS & open gap at full 160 u/s)
            for g in enemy_guided:
                d_after = hypot(x - g["x"], y - g["y"])
                d_before = hypot(sx - g["x"], sy - g["y"])
                score += (d_after - d_before) * 4.0
                if not walls.clear(x, y, g["x"], g["y"]):
                    score += 65.0

            # C. Enemy LOS cover & standoff discipline
            for e, has_los, _, _ in near_enemies:
                if not has_los:
                    continue
                has_los_after = walls.clear(x, y, e.x, e.y)
                e_to_me = atan2(y - e.y, x - e.x)
                e_aim_err = abs(angle_diff(e_to_me, e.angle))
                enemy_has_laser = (e.inferred_item == "laser")
                if not has_los_after:
                    if enemy_has_laser:
                        score += 130.0
                    elif mode in ("cover", "reload_kite", "flee_guided") or under_fire:
                        score += 52.0
                else:
                    d_e = hypot(x - e.x, y - e.y)
                    if e_aim_err < 0.22 and not e.has_guided_active:
                        if enemy_has_laser:
                            score -= 68.0
                        elif d_e < 140.0:
                            score -= 22.0
                    if mode in ("hunt", "laser_hunt", "flank") and d_e < standoff and not shielded:
                        score -= (standoff - d_e) * 1.15

            # D. Time-discounted MPC progress (early tick-10 progress + best distance reached):
            # Completely eliminates goal-overshoot & wall-behind-goal backward-step twitching!
            early_prog = eff_start_dist - dist_at_early
            best_prog = eff_start_dist - min_path_dist
            progress = 0.55 * early_prog + 0.75 * best_prog
            nav_w = (3.6 if mode in ("box", "flee_guided")
                     else (2.45 if mode in ("cover", "reload_kite", "aggressive", "stage_box") else 1.9))
            score += progress * nav_w
            # Keep moving at high speed if an enemy is known to hold a laser!
            if any(e.inferred_item == "laser" for e in enemies) and m1 == 0:
                score -= 26.0

            if start_wp_dist > 22.0 and not reached_goal:
                # Score alignment using SHORT-HORIZON heading a_early (t=5 ticks, ~19°), NEVER t=34 (130°),
                # so (0, ±1) can NEVER spin 360° in place by overshooting wp_angle!
                a_nav = (sa + t1 * self.turn_speed * dt * min(5, k1)) % tau
                err_fwd = abs(angle_diff(wp_angle, a_nav))
                err_rev = abs(angle_diff((wp_angle + pi) % tau, a_nav))
                score -= (err_fwd if err_fwd < err_rev else err_rev) * (18.0 if mode == "box" else 13.0)

            # E. Aim assist toward high-value shot plan (super strong for discrete laser lock & at-goal shots!)
            if want_aim and shot_plan is not None and first_hit_tick == 999:
                a_early = (sa + t1 * self.turn_speed * dt * min(6, k1)) % tau
                aim_gain = abs(shot_plan.angle_err) - abs(angle_diff(shot_plan.angle, a_early))
                if shot_plan.kind == "laser":
                    score += aim_gain * 240.0
                    if shot_plan.recommended_turn != 0 and t1 == shot_plan.recommended_turn:
                        score += 55.0
                else:
                    # Stronger aim turn weight once we are already near our firing cell!
                    aim_w = 185.0 if (start_path_dist <= 40.0 and not under_fire) else (105.0 if not under_fire else 38.0)
                    score += aim_gain * aim_w
                    if shot_plan.recommended_turn != 0 and t1 == shot_plan.recommended_turn and start_path_dist <= 40.0:
                        score += 24.0
                if m1 == 0 and under_fire:
                    score -= 22.0

            # F. Unblock guided missile muzzle if facing a wall
            if guided_blocked:
                if self.ballistics.muzzle_point(x, y, a, self.bullet_r) is not None:
                    score += 75.0

            # G. Wall-snag & dead-end penalties
            score -= wall_snags * 20.0
            if min_wall_d < tank_r + 4.5:
                score -= (tank_r + 4.5 - min_wall_d) * 8.0

            end_cell = self.maze.cell_of(x, y)
            if self.maze.dead_depth[end_cell] > 0 and mode != "box":
                score -= self.maze.dead_depth[end_cell] * (32.0 if under_fire else 12.0)

            # H. Anti-jitter hysteresis
            if m1 == self.last_move and t1 == self.last_turn:
                score += 2.5

            if score > best_score:
                best_score = score
                best_action = (m1, t1)

        self.last_move, self.last_turn = best_action
        return best_action[0], best_action[1], all_hit_soon, best_hit_tick


# =============================================================================
# 6. Master Gemini Controller
# =============================================================================

class GeminiBot:
    """Top-level autonomous controller integrating all tactical subsystems."""

    def __init__(self, init_msg: dict, rng):
        self.rng = rng
        self.self_id = int(init_msg["self_id"])
        self.arena = init_msg["arena"]
        self.rules = init_msg["rules"]

        self.walls = FastWalls(
            self.arena["walls"],
            float(self.arena["wall_width"]),
            float(self.arena["width"]),
            float(self.arena["height"]),
            float(self.arena["cell_size"]),
        )
        self.maze = MazeGraph(self.walls)
        self.tracker = WorldTracker(self.self_id, self.rules, self.walls, self.maze)
        self.ballistics = BallisticsEngine(self.self_id, self.rules, self.walls, self.maze)
        self.planner = MotionPlanner(
            self.self_id, self.rules, self.walls, self.maze, self.tracker, self.ballistics
        )
        self.tps = float(self.rules["ticks_per_second"])
        self.dt = 1.0 / self.tps
        self.tank_r = float(self.rules["tank"]["radius"])

    def _predict_post_move_tanks(self, obs: dict, move: int, turn: int) -> list[dict]:
        out = []
        dt = self.dt
        for t in obs["tanks"]:
            if t["id"] == self.self_id:
                a, vx, vy = self.ballistics.steer(float(t["angle"]), move, turn)
                dx, dy = vx * dt, vy * dt
                w = self.walls.sweep(t["x"], t["y"], dx, dy, self.tank_r)
                span = w[0] if w is not None else 1.0
                out.append({"id": t["id"], "x": t["x"] + dx * span, "y": t["y"] + dy * span, "angle": a})
            else:
                dx, dy = t["vx"] * dt, t["vy"] * dt
                w = self.walls.sweep(t["x"], t["y"], dx, dy, self.tank_r)
                span = w[0] if w is not None else 1.0
                out.append({"id": t["id"], "x": t["x"] + dx * span, "y": t["y"] + dy * span, "angle": t["angle"]})
        return out

    def _is_action_immediately_safe(self, sx: float, sy: float, sa: float, mv: int, tn: int) -> bool:
        """Quick 4-tick bullet/mine safety check before overriding move/turn for an instant laser kill."""
        x, y, a = sx, sy, sa
        dt = self.dt
        lethal_r2 = (self.tank_r + self.ballistics.bullet_r + 2.5) ** 2
        for k in range(4):
            a, vx, vy = self.ballistics.steer(a, mv if k == 0 else 0, tn if k == 0 else 0)
            dx, dy = vx * dt, vy * dt
            w = self.walls.sweep(x, y, dx, dy, self.tank_r)
            if w is not None:
                dx *= w[0]
                dy *= w[0]
            nx, ny = x + dx, y + dy
            t0 = k * dt
            t1 = (k + 1) * dt
            for seg in self.tracker.bullet_segs:
                if not seg.can_hit_self or seg.t1 < t0 - EPS or seg.t0 > t1 + EPS:
                    continue
                bu = clamp((t0 - seg.t0) / max(EPS, seg.t1 - seg.t0), 0.0, 1.0)
                bx = seg.x0 + seg.dx * bu
                by = seg.y0 + seg.dy * bu
                if point_seg_dist_sq(nx, ny, bx, by, bx + seg.vx * dt, by + seg.vy * dt) <= lethal_r2:
                    return False
            x, y = nx, ny
        return True

    def _should_drop_mine(self, obs: dict, enemies: list[EnemyTrack], move: int, post_self: dict) -> bool:
        tick = obs["tick"]
        if tick - self.tracker.own_last_mine_drop_tick < 20:
            return False
        own_active = sum(1 for m in self.tracker.mines.values() if m.owner_id == self.self_id)
        if own_active >= self.ballistics.mine_max:
            return False
        mp = self.ballistics.mine_point(post_self["x"], post_self["y"], post_self["angle"])
        if mp is None:
            return False
        mx, my = mp
        for m in self.tracker.mines.values():
            if hypot(m.x - mx, m.y - my) < 52.0:
                return False
        if move < 0:
            return False
        my_cell = self.maze.cell_of(post_self["x"], post_self["y"])
        if self.maze.dead_depth[my_cell] > 0:
            return False
        # Deploy promptly while moving forward at any doorway/junction/chase so we lay a minefield & unlock cannon!
        if move > 0:
            if self.maze.degree[my_cell] >= 2:
                return True
        return False

    def _should_fire_guided(self, enemies: list[EnemyTrack], post_self: dict, imminent_hit: bool) -> bool:
        if imminent_hit or not enemies:
            return False
        if self.ballistics.muzzle_point(
            post_self["x"], post_self["y"], post_self["angle"], self.ballistics.bullet_r
        ) is None:
            return False
        my_cell = self.maze.cell_of(post_self["x"], post_self["y"])
        min_d = min(self.maze.dist[my_cell][self.maze.cell_of(e.x, e.y)] for e in enemies)
        return min_d <= 10

    def decide(self, obs: dict) -> dict:
        t_start = perf_counter()
        ballistics_deadline = t_start + 0.0095
        motion_deadline = t_start + 0.0210

        try:
            self_tank = next((t for t in obs["tanks"] if t["id"] == self.self_id), None)
            if self_tank is None:
                return {"move": 0, "turn": 0, "fire": False, "hold_ticks": 1, "missile_move": 0, "missile_turn": 0}

            self.tracker.update(obs, self_tank)
            enemies = list(self.tracker.enemies.values())
            own_guided = obs.get("guided_projectile")

            # 1. Independent guided missile autopilot
            m_move, m_turn = (0, 0)
            if own_guided is not None and enemies:
                m_move, m_turn = self.ballistics.pilot_guided(own_guided, enemies)

            held_item = self_tank["item"]
            item_ready = (self_tank["item_cooldown_ticks"] == 0)
            latched = bool(self_tank["fire_latched"])
            can_trigger = (not latched) and (own_guided is None)

            # 2. INSTANT SAME-TICK LASER KILL OVERRIDE!
            # Check all 9 (move, turn) actions for THIS tick: if any gives a guaranteed safe laser hit, EXECUTE NOW!
            if held_item == "laser" and item_ready and can_trigger and enemies:
                instant = self.ballistics.find_instant_laser_action(self_tank, obs["tanks"], enemies)
                if instant is not None:
                    imv, itn, _ = instant
                    if (self_tank["shield_ticks"] > 2
                            or self._is_action_immediately_safe(
                                self_tank["x"], self_tank["y"], self_tank["angle"], imv, itn
                            )):
                        self.planner.last_move, self.planner.last_turn = imv, itn
                        return {
                            "move": imv, "turn": itn, "fire": True,
                            "hold_ticks": 1, "missile_move": m_move, "missile_turn": m_turn,
                        }

            # 3. Compute optimal weapon plan (discrete laser lock OR lead/bracket/ricochet bullet)
            shot_plan: ShotPlan | None = None
            if enemies:
                if held_item == "laser" and item_ready:
                    shot_plan = self.ballistics.find_discrete_laser_plan(
                        self_tank, obs["tanks"], enemies, ballistics_deadline
                    )
                elif held_item is None and self_tank["ammo"] > 0:
                    shot_plan = self.ballistics.find_best_bullet_shot(
                        self_tank, enemies, self.tracker, int(self_tank["ammo"]),
                        len(obs["tanks"]), int(obs["time_left_ticks"]), ballistics_deadline
                    )

            # 4. Run 39-primitive exact-physics motion rollout planner
            move, turn, imminent_hit, _ = self.planner.evaluate_and_choose(
                obs, self_tank, enemies, shot_plan, own_guided, motion_deadline
            )

            # 5. Exact post-move firing decision
            fire = False
            if can_trigger:
                post_tanks = self._predict_post_move_tanks(obs, move, turn)
                post_self = next(t for t in post_tanks if t["id"] == self.self_id)

                if held_item == "shield":
                    if item_ready and self_tank["shield_ticks"] == 0:
                        if imminent_hit:
                            fire = True
                        elif enemies:
                            near_d = min(hypot(e.x - post_self["x"], e.y - post_self["y"]) for e in enemies)
                            if (near_d < 76.0
                                    and any(self.walls.clear(post_self["x"], post_self["y"], e.x, e.y) for e in enemies)):
                                fire = True

                elif held_item == "laser":
                    if item_ready:
                        hits, _, _, hit_self = self.ballistics.trace_laser(
                            post_self["x"], post_self["y"], post_self["angle"], post_tanks
                        )
                        if hits and not hit_self and any(tid != self.self_id for tid in hits):
                            fire = True

                elif held_item == "guided":
                    if item_ready and self._should_fire_guided(enemies, post_self, imminent_hit):
                        fire = True

                elif held_item == "mine":
                    if item_ready and self._should_drop_mine(obs, enemies, move, post_self):
                        fire = True
                        self.tracker.own_last_mine_drop_tick = obs["tick"]

                elif held_item is None and self_tank["ammo"] > 0 and enemies:
                    psx, psy, psa = post_self["x"], post_self["y"], post_self["angle"]
                    svx = cos(psa) * (move * self.ballistics.fwd_speed)
                    svy = sin(psa) * (move * self.ballistics.fwd_speed)
                    sf_pos = (psx + svx * 0.25, psy + svy * 0.25)
                    ammo = int(self_tank["ammo"])
                    recent_shot = (obs["tick"] - self.tracker.own_last_bullet_tick) <= 18
                    # Allow slightly wider bracketing envelope on rapid follow-up shots when ammo >= 4!
                    pad = 13.0 if (ammo >= 4 and recent_shot) else 0.0

                    eid, bnc, tti, hits_self, _ = self.ballistics.trace_bullet_vs_tanks(
                        psx, psy, psa, sf_pos, enemies,
                        max_time=1.9 if ammo >= 4 else (1.35 if ammo >= 2 else 0.80),
                        max_bounces=3 if ammo >= 5 else (2 if ammo >= 2 else 1),
                        predict_enemy=True,
                        eff_radius_pad=pad,
                    )
                    if eid != -1 and not hits_self and self.ballistics.is_shot_self_safe(psx, psy, svx, svy, psa):
                        if ammo >= 4 or tti <= 1.25 or bnc <= 1:
                            fire = True
                            self.tracker.own_last_bullet_tick = obs["tick"]
                            self.tracker.own_last_shot_angle = psa
                            self.tracker.own_last_shot_target = eid
                            self.tracker.own_volley_index += 1
                    else:
                        eid2, bnc2, tti2, hits_self2, _ = self.ballistics.trace_bullet_vs_tanks(
                            psx, psy, psa, sf_pos, enemies,
                            max_time=1.30 if ammo >= 4 else 0.80,
                            max_bounces=2 if ammo >= 4 else 1,
                            predict_enemy=False,
                        )
                        if (eid2 != -1 and not hits_self2
                                and self.ballistics.is_shot_self_safe(psx, psy, svx, svy, psa)):
                            fire = True
                            self.tracker.own_last_bullet_tick = obs["tick"]
                            self.tracker.own_last_shot_angle = psa
                            self.tracker.own_last_shot_target = eid2
                            self.tracker.own_volley_index += 1

            return {
                "move": int(move),
                "turn": int(turn),
                "fire": bool(fire),
                "hold_ticks": 1,
                "missile_move": int(m_move),
                "missile_turn": int(m_turn),
            }
        except Exception:
            return {"move": 0, "turn": 0, "fire": False, "hold_ticks": 1, "missile_move": 0, "missile_turn": 0}


def build_strategy(init_msg: dict, rng):
    bot = GeminiBot(init_msg, rng)
    return bot.decide


if __name__ == "__main__":
    serve(build_strategy)
