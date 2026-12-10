"""TankArena autonomous tank strategy: Gemini v6 (Python 3.12, Protocol v4, Ruleset v0.15).

Championship predator architecture tuned for Ruleset v0.15
(scaled 14u tank, 140 u/s symmetric tank, 4.5 rad/s turn, 2.0u 240 u/s bullets,
12-bounce hitscan laser, reactive/push 8s shield, 160 u/s 6.6 rad/s cruise missile,
and manual/auto-detonating 16-fragment friendly-fire Burst Bomb):
- Aggressive predator hunting & tight multi-hypothesis ballistics (direct, full-lead,
  half-lead, wall-aware pincer bracketing, 1-2 bounce moving mirror banks).
- True "以退为进" (Reverse-Kite & Fire-While-Dodging): prefers reverse retreats keeping
  muzzle trained on pursuers, uncapped safe snap-shot selection, and corridor counter-fire.
- Predator Burst Bomb mastery: bank-shot room delivery + multi-tick 16-frag peak detonation
  optimizer with strict 0-self-kill friendly-fire guard + corner-LOS burst evasion.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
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
# 2. Maze Graph v3: APSP, Corner-Turn Matrix, Topology & Tactical Routing
# =============================================================================

class MazeGraph:
    """14x8 grid graph with APSP, 90-degree turn count matrix, dead-end peeling & smooth waypoints."""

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

        # All-Pairs Shortest Paths + minimum 90-degree turns along shortest paths
        self.dist: list[list[int]] = []
        self.next_hop: list[list[int]] = []
        self.turns_between: list[list[int]] = []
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

        # Compute turn count along canonical shortest path (O(n^2), < 1ms)
        for src in range(self.n):
            trow = [0] * self.n
            for dst in range(self.n):
                if src == dst or self.dist[src][dst] <= 1:
                    trow[dst] = 0
                    continue
                turns = 0
                cur = src
                prev_delta = 0
                for _ in range(self.dist[src][dst]):
                    nxt = self.next_hop[cur][dst]
                    if nxt < 0 or nxt == cur:
                        break
                    delta = nxt - cur
                    if prev_delta != 0 and delta != prev_delta:
                        turns += 1
                    prev_delta = delta
                    cur = nxt
                trow[dst] = turns
            self.turns_between.append(trow)

        # Precompute center-to-center LOS visibility matrix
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

        # Precompute nearest non-dead-end cycle exit for every dead-end cell
        cycle_cells = [c for c in range(self.n) if dead_depth[c] == 0]
        dead_exit = list(range(self.n))
        for c in range(self.n):
            if dead_depth[c] > 0 and cycle_cells:
                dead_exit[c] = min(cycle_cells, key=lambda ec: (self.dist[c][ec], -self.degree[ec]))
        self.dead_exit = tuple(dead_exit)

        # Precompute shortest-path betweenness centrality (choke_score) for tactical minefield placement!
        traffic = [0.0] * self.n
        for src in cycle_cells:
            nh_row = self.next_hop[src]
            for dst in cycle_cells:
                if dst <= src:
                    continue
                cur = nh_row[dst]
                steps = 0
                while cur != dst and cur >= 0 and steps < self.n:
                    # Bottleneck corridors (degree == 2) & central hubs (degree >= 3) are prime mine traps
                    traffic[cur] += 1.25 if self.degree[cur] == 2 else 1.0
                    cur = self.next_hop[cur][dst]
                    steps += 1
        max_tr = max(traffic) if traffic else 1.0
        inv_tr = 1.0 / max(1.0, max_tr)
        self.choke_score = tuple(t * inv_tr for t in traffic)

        # Centrality for box-spawn staging
        self.box_sites = tuple(c for c in range(self.n) if self.degree[c] >= 2)
        centrality = [
            sum(self.dist[c][b] for b in self.box_sites) / max(1, len(self.box_sites))
            for c in range(self.n)
        ]
        self.avg_box_dist = tuple(centrality)
        self.best_center_cell = min(
            (c for c in self.box_sites if dead_depth[c] == 0) or self.box_sites,
            key=lambda c: (self.avg_box_dist[c], -self.degree[c]),
        )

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
        """Wall-aware monotonic continuous maze distance from (x, y) to (tx, ty)."""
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
        cx, cy = self.centers[c]
        return self.dist[c][goal_cell] * self.cs + hypot(cx - x, cy - y)

    def next_waypoint(self, x: float, y: float, tx: float, ty: float,
                      clearance: float, blocked_costs: dict[int, float] | None = None) -> tuple[float, float]:
        pull_clear = clearance + 4.5
        base_clear = max(0.0, clearance - 3.0)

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
        limit = min(len(path), 8)
        for i in range(limit - 1, 1, -1):
            cx, cy = self.centers[path[i]]
            if self.walls.clear(x, y, cx, cy, pull_clear):
                if i == len(path) - 1 and self.walls.clear(x, y, tx, ty, pull_clear):
                    return tx, ty
                return cx, cy
        if len(path) > 1:
            nx, ny = self.centers[path[1]]
            if self.walls.sweep(x, y, nx - x, ny - y, base_clear) is None:
                return nx, ny
            sx0, sy0 = self.centers[start]
            if hypot(x - sx0, y - sy0) <= 14.0:
                return nx, ny
            return sx0, sy0
        return self.centers[start]


# =============================================================================
# 3. World Tracker v3: Kinematics, Mines, Post-Mortem Bullets & 1-Bounce Threats
# =============================================================================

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
    has_burst_active: bool = False
    last_shot_tick: int = -999
    last_seen: int = 0
    shot_ticks: deque[int] = field(default_factory=deque)
    recent_shots: int = 0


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
    radius: float


@dataclass(slots=True)
class BarrelDangerSeg:
    x0: float
    y0: float
    dx: float
    dy: float
    length: float
    enemy_id: int
    bounces: int
    is_laser: bool


class WorldTracker:
    """Tracks enemy kinematics, inferred items, burst shells, friendly-fire frags & 1-bounce rays."""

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
        power = rules["powerups"]
        self.box_interval = int(power["box_interval_ticks"])
        self.box_interval_max = int(power.get("box_interval_max_ticks", self.box_interval))
        self.box_life_ticks = int(power["box_life_ticks"])
        self.burst_r = float(power.get("burst_radius", 4.0))
        self.burst_max_bounces = int(power.get("burst_max_bounces", 8))
        self.frag_r = float(power.get("burst_frag_radius", 1.5))
        self.frag_max_bounces = int(power.get("burst_frag_max_bounces", 3))
        self.guided_speed = float(power.get("guided_speed", self.fwd_speed))
        self.guided_turn_speed = float(power.get("guided_turn_speed", self.turn_speed))
        self.last_box_spawn_tick = 0

        self.enemies: dict[int, EnemyTrack] = {}
        self.prev_boxes: dict[int, dict] = {}
        self.prev_proj_ids: set[int] = set()
        self.prev_tanks: dict[int, dict] = {}
        self.last_tick = -1
        self.own_last_bullet_tick = -999
        self.own_last_shot_angle = 0.0
        self.own_last_shot_target = -1
        self.own_volley_index = 0
        self.own_item_held_since = 0
        self.own_last_item: str | None = None
        self.last_kill_tick = 0

        self.bullet_segs: list[BulletSeg] = []
        self.own_bullet_segs: list[BulletSeg] = []
        self.own_close_bullets: int = 0
        self.enemy_guided: list[dict] = []
        self.active_bursts: list[dict] = []
        self.enemy_bursts: list[dict] = []
        self.enemy_barrel_segs: list[BarrelDangerSeg] = []

    def is_shot_spaced(self, tick: int, angle: float, target_dist: float, target_in_trap: bool) -> bool:
        """Fast aggressive cadence: prevents identical-line stacking while enabling rapid pincer volleys."""
        dt = tick - self.own_last_bullet_tick
        if dt >= 7 or target_dist < 130.0 or target_in_trap:
            return True
        ang_delta = abs(angle_diff(angle, self.own_last_shot_angle))
        if ang_delta < 0.06:
            return False
        return dt >= 4 and ang_delta >= 0.075

    def update(self, obs: dict, self_tank: dict):
        tick = obs["tick"]
        alive_tanks = {t["id"]: t for t in obs["tanks"]}
        alive_ids = set(alive_tanks.keys())

        cur_item = self_tank.get("item")
        if cur_item != self.own_last_item:
            self.own_last_item = cur_item
            self.own_item_held_since = tick

        if self.prev_tanks and len(alive_ids) < len(self.prev_tanks):
            self.last_kill_tick = tick

        # 1. Track box spawns & infer enemy box pickups
        cur_boxes = {b["id"]: b for b in obs["boxes"]}
        for bid, b in cur_boxes.items():
            if bid not in self.prev_boxes:
                spawned_at = tick - max(0, self.box_life_ticks - int(b["life_ticks"]))
                if spawned_at > self.last_box_spawn_tick:
                    self.last_box_spawn_tick = spawned_at
        for bid, old_b in self.prev_boxes.items():
            if bid not in cur_boxes and old_b["life_ticks"] > 2:
                best_tid = None
                best_d = self.tank_r * 3.4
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
                    tr.inferred_charges = 1
        self.prev_boxes = cur_boxes

        # 2. Update enemy tracks (supports 2-5+ tanks)
        cur_proj_ids = {p["id"] for p in obs["projectiles"]}
        new_projs = [p for p in obs["projectiles"] if p["id"] not in self.prev_proj_ids]
        self.prev_proj_ids = cur_proj_ids
        guided_owners = {p["owner_id"] for p in obs["projectiles"] if p["kind"] == "guided"}
        burst_owners = {p["owner_id"] for p in obs["projectiles"] if p["kind"] == "burst"}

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
                    has_guided_active=(tid in guided_owners),
                    has_burst_active=(tid in burst_owners),
                    last_seen=tick,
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
                prev.has_burst_active = (tid in burst_owners)
                prev.last_seen = tick

        for p in new_projs:
            oid = p["owner_id"]
            if oid in self.enemies:
                tr = self.enemies[oid]
                if p["kind"] == "guided" and tr.inferred_item == "guided":
                    tr.inferred_item = None
                    tr.inferred_charges = 0
                elif p["kind"] == "burst" and tr.inferred_item == "burst":
                    tr.inferred_item = None
                    tr.inferred_charges = 0
                elif p["kind"] == "bullet":
                    tr.last_shot_tick = tick
                    tr.shot_ticks.append(tick)
                    if tr.inferred_item is not None:
                        tr.inferred_item = None
                        tr.inferred_charges = 0
        for tr in self.enemies.values():
            while tr.shot_ticks and tick - tr.shot_ticks[0] > 180:
                tr.shot_ticks.popleft()
            tr.recent_shots = len(tr.shot_ticks)

        self.prev_tanks = {tid: dict(t) for tid, t in alive_tanks.items()}
        self.last_tick = tick

        # 3. Predict all active projectiles (bullets, burst shells, friendly-fire frags)
        self._predict_projectiles(obs, self_tank)

        # 4. Predict 0-bounce & 1-bounce enemy barrel danger rays
        self._predict_enemy_barrels(self_tank)

    def _predict_projectiles(self, obs: dict, self_tank: dict):
        segs: list[BulletSeg] = []
        own_segs: list[BulletSeg] = []
        own_close_bullets = 0
        enemy_guided: list[dict] = []
        active_bursts: list[dict] = []
        enemy_bursts: list[dict] = []
        sx, sy = self_tank["x"], self_tank["y"]
        dt = self.dt
        walls = self.walls
        in_buffer = (len(self.enemies) == 0)

        for p in obs["projectiles"]:
            kind = p["kind"]
            if kind == "guided":
                if p["owner_id"] != self.self_id:
                    enemy_guided.append(p)
                continue
            is_burst = (kind == "burst")
            is_frag = (kind == "frag")
            if is_burst:
                active_bursts.append(p)
                if p["owner_id"] != self.self_id:
                    enemy_bursts.append(p)
            px, py = float(p["x"]), float(p["y"])
            vx, vy = float(p["vx"]), float(p["vy"])
            cur_b = int(p["bounces"])
            life = int(p["life_ticks"])
            owner = int(p["owner_id"])
            pid = int(p["id"])
            dist_self = hypot(px - sx, py - sy)
            if kind == "bullet" and owner == self.self_id and dist_self <= 145.0:
                own_close_bullets += 1

            # Spatial culling for distant short-lived frags to stay well within <15ms budget
            if is_frag and dist_self > 390.0:
                continue

            if is_burst:
                p_rad = self.burst_r
                max_b = self.burst_max_bounces
                horizon_ticks = min(life, 54)
            elif is_frag:
                p_rad = self.frag_r
                max_b = self.frag_max_bounces
                horizon_ticks = min(life, 42 if not in_buffer else 54)
            else:
                p_rad = self.bullet_r
                max_b = self.bullet_max_bounces
                if in_buffer:
                    horizon_ticks = min(life, 72)
                elif dist_self < 480.0:
                    horizon_ticks = min(life, 88)
                elif dist_self < 740.0:
                    horizon_ticks = min(life, 64)
                else:
                    horizon_ticks = min(life, 40)

            rem_time = horizon_ticks * dt
            t_cur = 0.0
            while rem_time > EPS:
                dx = vx * rem_time
                dy = vy * rem_time
                hit = walls.sweep(px, py, dx, dy, p_rad)
                # Friendly fire: frags hit owner even at bounces == 0!
                can_hit = is_frag or (owner != self.self_id) or (cur_b >= 1)
                if hit is None:
                    seg = BulletSeg(t_cur, t_cur + rem_time, px, py, dx, dy, vx, vy,
                                    owner, cur_b, can_hit, pid, p_rad)
                    segs.append(seg)
                    if owner == self.self_id:
                        own_segs.append(seg)
                    break
                frac, normals = hit
                seg_dt = rem_time * frac
                nx = px + dx * frac
                ny = py + dy * frac
                if seg_dt > EPS:
                    seg = BulletSeg(t_cur, t_cur + seg_dt, px, py, nx - px, ny - py, vx, vy,
                                    owner, cur_b, can_hit, pid, p_rad)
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
        self.own_close_bullets = own_close_bullets
        self.enemy_guided = enemy_guided
        self.active_bursts = active_bursts
        self.enemy_bursts = enemy_bursts

    def _predict_enemy_barrels(self, self_tank: dict):
        """Trace 0..1 bounce virtual barrel rays AND 0..6 bounce predictive laser cones."""
        out: list[BarrelDangerSeg] = []
        sx, sy = self_tank["x"], self_tank["y"]
        walls = self.walls
        b_rad = self.bullet_r
        muzzle = self.muzzle_offset
        is_duel = (len(self.enemies) == 1)
        for e in self.enemies.values():
            if e.has_guided_active or e.has_burst_active:
                continue
            d_self = hypot(e.x - sx, e.y - sy)
            is_laser = (e.inferred_item == "laser")
            max_check_d = 385.0 if is_duel else 340.0
            if not is_laser and d_self > max_check_d:
                continue
            rad = 0.0 if is_laser else b_rad
            # For enemy lasers, trace current heading (6 bounces) + turning lead (4 bounces) + ±1 discrete tick threat!
            if is_laser:
                lead_da = clamp(e.d_angle, -0.075, 0.075) * 3.0
                step_a = self.turn_speed * self.dt
                headings = [(e.angle, 6, 980.0)]
                if abs(lead_da) > 0.015:
                    headings.append(((e.angle + lead_da) % tau, 4, 720.0))
                if d_self < 540.0:
                    headings.append(((e.angle + step_a) % tau, 4, 620.0))
                    headings.append(((e.angle - step_a) % tau, 4, 620.0))
                    headings.append(((e.angle + 2.0 * step_a) % tau, 3, 480.0))
                    headings.append(((e.angle - 2.0 * step_a) % tau, 3, 480.0))
            else:
                headings = [(e.angle, 1, 320.0 if is_duel else 260.0)]
            for h_ang, max_b, total_budget in headings:
                mx = e.x + cos(h_ang) * muzzle
                my = e.y + sin(h_ang) * muzzle
                if not walls.clear(e.x, e.y, mx, my, rad):
                    continue
                rem = total_budget
                px, py = mx, my
                vx, vy = cos(h_ang), sin(h_ang)
                for bnc in range(max_b + 1):
                    if rem <= 12.0:
                        break
                    dx, dy = vx * rem, vy * rem
                    hit = walls.sweep(px, py, dx, dy, rad)
                    if hit is None:
                        out.append(BarrelDangerSeg(px, py, dx, dy, rem, e.id, bnc, is_laser))
                        break
                    frac, normals = hit
                    seg_len = rem * frac
                    if seg_len > 6.0:
                        out.append(BarrelDangerSeg(px, py, dx * frac, dy * frac, seg_len, e.id, bnc, is_laser))
                    px += dx * frac
                    py += dy * frac
                    vx, vy = reflect_velocity(vx, vy, normals)
                    rem *= (1.0 - frac)
        self.enemy_barrel_segs = out


# =============================================================================
# 4. Gemini v3 Apex Cruise Guided-Missile Autopilot (25 primitives x 26 ticks)
# =============================================================================

class _GeminiGuidedAutopilot:
    """High-precision v0.14 constant-forward cruise guided-missile autopilot."""

    _PRIMS = (
        (0, 26, 0),
        (-1, 26, -1), (1, 26, 1),
        (-1, 1, 0), (1, 1, 0),
        (-1, 3, 0), (1, 3, 0),
        (-1, 5, 0), (1, 5, 0),
        (-1, 7, 0), (1, 7, 0),
        (-1, 10, 0), (1, 10, 0),
        (-1, 14, 0), (1, 14, 0),
        (-1, 18, 0), (1, 18, 0),
        (-1, 4, 1), (1, 4, -1),
        (-1, 7, 1), (1, 7, -1),
        (-1, 11, 1), (1, 11, -1),
        (0, 5, -1), (0, 5, 1),
    )

    def __init__(self, rules: dict, walls: FastWalls, maze: MazeGraph):
        self.walls = walls
        self.maze = maze
        self.tps = float(rules["ticks_per_second"])
        self.dt = 1.0 / self.tps
        tank = rules["tank"]
        bullet = rules["bullet"]
        power = rules.get("powerups", {})
        self.tank_r = float(tank["radius"])
        self.muzzle_offset = float(tank["muzzle_offset"])
        self.mr = float(bullet["radius"])
        self.hit_r = self.tank_r + self.mr
        self.speed = float(power.get("guided_speed", tank["forward_speed"]))
        self.turn_speed = float(power.get("guided_turn_speed", tank["turn_speed"]))
        self.step_speed = self.speed * self.dt
        self.turn_step = self.turn_speed * self.dt
        self.life_ticks = int(power.get("guided_life_ticks", 360))

    def _pick_target(self, x: float, y: float, enemies: list[EnemyTrack]) -> EnemyTrack | None:
        sc = self.maze.cell_of(x, y)
        best = None
        best_cost = 1e18
        for e in enemies:
            ec = self.maze.cell_of(e.x, e.y)
            d_cells = self.maze.dist[sc][ec]
            cost = d_cells * self.maze.cs + hypot(e.x - x, e.y - y) * 0.22
            if e.shield_ticks > 25:
                cost += 180.0
            if e.has_guided_active:
                cost -= 70.0  # Free kill + deletes their missile!
            if cost < best_cost:
                best_cost = cost
                best = e
        return best

    def _waypoint(self, x: float, y: float, target: EnemyTrack) -> tuple[float, float]:
        tx, ty = target.x, target.y
        if self.walls.clear(x, y, tx, ty, self.mr + 2.0):
            dist = hypot(tx - x, ty - y)
            lead_t = min(0.40, dist / max(1.0, self.speed))
            lx, ly = tx + target.vx * lead_t, ty + target.vy * lead_t
            if (self.walls.clear(tx, ty, lx, ly, self.tank_r - 2.0)
                    and self.walls.clear(x, y, lx, ly, self.mr + 2.0)):
                return lx, ly
            return tx, ty
        c = self.maze.cell_of(x, y)
        # Predict where enemy is moving along corridors (0.28s ahead)
        pred_x = tx + target.vx * 0.28
        pred_y = ty + target.vy * 0.28
        if self.walls.clear(tx, ty, pred_x, pred_y, self.tank_r - 2.0):
            goal = self.maze.cell_of(pred_x, pred_y)
        else:
            goal = self.maze.cell_of(tx, ty)
        if c == goal:
            return tx, ty
        path = self.maze.cell_path(c, goal)
        if len(path) <= 1:
            return tx, ty
        chosen = self.maze.centers[path[1]]
        for cell in path[1:min(len(path), 10)]:
            px, py = self.maze.centers[cell]
            if self.walls.clear(x, y, px, py, self.mr + 8.5):
                chosen = (px, py)
            else:
                break
        return chosen

    def can_launch(self, x: float, y: float, angle: float, enemies: list[EnemyTrack]) -> bool:
        if not enemies:
            return False
        mx = x + cos(angle) * self.muzzle_offset
        my = y + sin(angle) * self.muzzle_offset
        if not self.walls.clear(x, y, mx, my, self.mr):
            return False
        if self.walls.sweep(mx, my, cos(angle) * 20.0, sin(angle) * 20.0, self.mr) is not None:
            return False
        target = self._pick_target(mx, my, enemies)
        if target is None:
            return False
        goal_cell = self.maze.cell_of(target.x, target.y)
        max_reach = self.speed * (self.life_ticks * self.dt) * 0.88
        if self.maze.path_dist_to_goal(mx, my, target.x, target.y, goal_cell, radius=self.mr) > max_reach:
            return False
        walls = self.walls
        step_speed, turn_step, mr, hit_r, dt = self.step_speed, self.turn_step, self.mr, self.hit_r, self.dt
        for t1, k1, t2 in self._PRIMS[:17]:
            px, py, pa = mx, my, angle
            crashed = False
            for step in range(20):
                tn = t1 if step < k1 else t2
                pa = (pa + tn * turn_step) % tau
                dx = cos(pa) * step_speed
                dy = sin(pa) * step_speed
                wall = walls.sweep(px, py, dx, dy, mr)
                wf = wall[0] if wall is not None else 2.0
                for e in enemies:
                    hf = sweep_circle(px, py, dx, dy, e.x + e.vx * (step * dt), e.y + e.vy * (step * dt), hit_r)
                    if hf is not None and hf < wf - EPS:
                        return True
                if wall is not None:
                    crashed = True
                    break
                px += dx
                py += dy
            if not crashed:
                return True
        return False

    def best_launch_angle(self, x: float, y: float, current_angle: float,
                          enemies: list[EnemyTrack]) -> float | None:
        """Find nearest open heading from (x, y) where guided launch is safe & aimed toward enemy."""
        target = self._pick_target(x, y, enemies)
        if target is None:
            return None
        wx, wy = self._waypoint(x, y, target)
        desired = atan2(wy - y, wx - x)
        best_ang = None
        best_score = -1e18
        for k in range(16):
            ang = (desired + k * (tau / 16.0)) % tau
            if not self.can_launch(x, y, ang, enemies):
                continue
            sc = -abs(angle_diff(ang, current_angle)) * 1.4 - abs(angle_diff(ang, desired)) * 0.8
            if sc > best_score:
                best_score = sc
                best_ang = ang
        return best_ang

    def choose_turn(self, shot: dict, enemies: list[EnemyTrack]) -> int:
        if not enemies:
            return 0
        gx = float(shot["x"])
        gy = float(shot["y"])
        ga = float(shot["angle"])
        horizon = min(26, max(1, int(shot.get("life_ticks", 26))))
        target = self._pick_target(gx, gy, enemies)
        if target is None:
            return 0
        tx, ty = target.x, target.y
        goal_cell = self.maze.cell_of(tx, ty)
        wx, wy = self._waypoint(gx, gy, target)
        start_d = self.maze.path_dist_to_goal(gx, gy, tx, ty, goal_cell, radius=self.mr)

        walls = self.walls
        step_speed, turn_step, mr, hit_r, dt = self.step_speed, self.turn_step, self.mr, self.hit_r, self.dt
        best_turn = 0
        best_val = -1e18
        for t1, k1, t2 in self._PRIMS:
            x, y, a = gx, gy, ga
            crashed = False
            crash_step = horizon
            hit_step = -1
            hit_unshielded = False
            min_wd = 99.0
            for step in range(horizon):
                tn = t1 if step < k1 else t2
                a = (a + tn * turn_step) % tau
                dx = cos(a) * step_speed
                dy = sin(a) * step_speed
                wall = walls.sweep(x, y, dx, dy, mr)
                wf = wall[0] if wall is not None else 2.0
                best_hf = wf
                for e in enemies:
                    hf = sweep_circle(x, y, dx, dy, e.x + e.vx * (step * dt), e.y + e.vy * (step * dt), hit_r)
                    if hf is not None and hf < best_hf - EPS:
                        best_hf = hf
                        hit_step = step
                        hit_unshielded = (e.shield_ticks <= step)
                if hit_step >= 0:
                    x += dx * best_hf
                    y += dy * best_hf
                    break
                if wall is not None:
                    crashed = True
                    crash_step = step
                    x += dx * wf
                    y += dy * wf
                    break
                x += dx
                y += dy
                if step in (6, 14, 22):
                    wd = walls.min_wall_dist(x, y)
                    if wd < min_wd:
                        min_wd = wd
            end_d = self.maze.path_dist_to_goal(x, y, tx, ty, goal_cell, radius=self.mr)
            if hit_step >= 0:
                val = 7000.0 - hit_step * 45.0 + (320.0 if hit_unshielded else 0.0)
            elif crashed:
                val = -12000.0 + crash_step * 95.0 + (start_d - end_d) * 0.5
            else:
                desired = atan2(wy - y, wx - x)
                err = abs(angle_diff(desired, a))
                val = (start_d - end_d) * 6.5 - err * 30.0
                if walls.sweep(x, y, cos(a) * 20.0, sin(a) * 20.0, mr) is not None:
                    val -= 75.0
                wd_end = walls.min_wall_dist(x, y)
                if wd_end < min_wd:
                    min_wd = wd_end
                if min_wd < 14.0:
                    val -= (14.0 - min_wd) * 11.0
                if t1 == 0 and err < 0.12:
                    val += 0.6
            if val > best_val:
                best_val = val
                best_turn = t1
        return best_turn

    def launch_turn(self, x: float, y: float, angle: float, enemies: list[EnemyTrack]) -> int:
        mx = x + cos(angle) * self.muzzle_offset
        my = y + sin(angle) * self.muzzle_offset
        return self.choose_turn({"x": mx, "y": my, "angle": angle, "life_ticks": self.life_ticks}, enemies)


# =============================================================================
# 5. Ballistics Engine v3: Moving-Mirror Ricochet, Wall-Aware Pincer & Laser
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
    recommended_turn: int = 0


class BallisticsEngine:
    """Exact trajectory tracing for lasers, 270 u/s bullets, moving ricochets & smart pincers."""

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
        self.d_ang = self.turn_speed * self.dt
        self.bullet_r = float(rules["bullet"]["radius"])
        self.bullet_speed = float(rules["bullet"]["speed"])
        self.bullet_max_bounces = int(rules["bullet"]["max_bounces"])
        self.laser_max_bounces = int(rules["powerups"]["laser_max_bounces"])
        self.laser_budget = (self.laser_max_bounces + 1) * hypot(walls.width, walls.height)
        power = rules["powerups"]
        self.burst_r = float(power.get("burst_radius", 4.0))
        self.burst_speed = float(power.get("burst_speed", 195.0))
        self.burst_life = int(power.get("burst_life_ticks", 150))
        self.burst_max_bounces = int(power.get("burst_max_bounces", 8))
        self.frag_count = int(power.get("burst_frag_count", 16))
        self.frag_r = float(power.get("burst_frag_radius", 1.5))
        self.frag_speed = float(power.get("burst_frag_speed", 320.0))
        self.frag_life = int(power.get("burst_frag_life_ticks", 60))
        self.frag_max_bounces = int(power.get("burst_frag_max_bounces", 3))
        self.guided_autopilot = _GeminiGuidedAutopilot(rules, walls, maze)

    def muzzle_point(self, x: float, y: float, angle: float, radius: float) -> tuple[float, float] | None:
        mx = x + cos(angle) * self.muzzle_offset
        my = y + sin(angle) * self.muzzle_offset
        if self.walls.clear(x, y, mx, my, radius):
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
        self, self_tank: dict, obs_tanks: list[dict], enemies: list[EnemyTrack], urgent: bool = False
    ) -> tuple[int, int, float] | None:
        """Check all 9 (move, turn) actions for THIS tick for a guaranteed safe laser kill."""
        dt = self.dt
        sx, sy, sa = float(self_tank["x"]), float(self_tank["y"]), float(self_tank["angle"])
        other_post = []
        enemy_map = {e.id: e for e in enemies}
        has_unshielded_enemy = any(e.shield_ticks == 0 for e in enemies)
        for t in obs_tanks:
            if t["id"] == self.self_id:
                continue
            dx, dy = t["vx"] * dt, t["vy"] * dt
            w = self.walls.sweep(t["x"], t["y"], dx, dy, self.tank_r)
            span = w[0] if w is not None else 1.0
            other_post.append({
                "id": t["id"], "x": t["x"] + dx * span, "y": t["y"] + dy * span, "angle": t["angle"]
            })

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
                unshielded = [tid for tid in enemy_hits if enemy_map.get(tid) and enemy_map[tid].shield_ticks == 0]
                # Shield patience: don't waste a 1-charge laser on a shielded enemy if unshielded enemies exist
                # or if their shield is about to expire (< 140 ticks) unless we're in an urgent clutch!
                if not unshielded and not urgent:
                    if has_unshielded_enemy:
                        continue
                    min_sh = min((enemy_map[tid].shield_ticks for tid in enemy_hits if tid in enemy_map), default=0)
                    if min_sh <= 140:
                        continue
                guided_bonus = sum(90.0 for tid in enemy_hits if tid in enemy_map and enemy_map[tid].has_guided_active)
                sc = len(unshielded) * 240.0 + len(enemy_hits) * 85.0 + guided_bonus - bounces * 8.0 - dist * 0.03
                if sc > best_score:
                    best_score = sc
                    best = (mv, tn, sc)
        return best

    def find_discrete_laser_plan(
        self, self_tank: dict, obs_tanks: list[dict], enemies: list[EnemyTrack], deadline: float
    ) -> ShotPlan | None:
        """Search exact reachable discrete angles sa + n*(4/60) for multi-bounce laser snipe."""
        sx, sy, sa = float(self_tank["x"]), float(self_tank["y"]), float(self_tank["angle"])
        best: ShotPlan | None = None
        enemy_shield = {e.id: e.shield_ticks for e in enemies}

        for n_abs in range(1, 29):
            if perf_counter() > deadline:
                break
            t_future = n_abs * self.dt
            tanks_fut = [{"id": self.self_id, "x": sx, "y": sy, "angle": sa}]
            for e in enemies:
                edx, edy = e.vx * t_future, e.vy * t_future
                w = self.walls.sweep(e.x, e.y, edx, edy, self.tank_r)
                span = w[0] if w is not None else 1.0
                tanks_fut.append({"id": e.id, "x": e.x + edx * span, "y": e.y + edy * span, "angle": e.angle})

            for sign in (-1, 1):
                ang = (sa + sign * n_abs * self.d_ang) % tau
                hits, bounces, dist, hit_self = self.trace_laser(sx, sy, ang, tanks_fut, max_bounces=11)
                if hit_self or not hits:
                    continue
                enemy_hits = [tid for tid in hits if tid != self.self_id]
                if not enemy_hits:
                    continue
                tid = enemy_hits[0]
                shield_pen = 110.0 if enemy_shield.get(tid, 0) > n_abs else 0.0
                sc = 480.0 - n_abs * 11.0 - bounces * 9.0 - dist * 0.035 - shield_pen
                if best is None or sc > best.score:
                    err = sign * n_abs * self.d_ang
                    best = ShotPlan(
                        kind="laser", angle=ang, angle_err=err, score=sc,
                        fire_now=False, target_id=tid, bounces=bounces,
                        tti=t_future, recommended_turn=sign,
                    )
            if best is not None and n_abs >= 5 and best.score > 380.0:
                break
        return best

    def trace_bullet_vs_tanks(
        self, x: float, y: float, angle: float,
        self_future_pos: tuple[float, float],
        enemies: list[EnemyTrack],
        max_time: float = 1.85,
        max_bounces: int = 4,
        predict_enemy: bool = True,
        eff_radius_pad: float = 0.0,
        allow_self_risk: bool = False,
        vel_scale: float = 1.0,
    ) -> tuple[int, int, float, bool, float]:
        """Simulate a bullet from (x, y, angle) against moving enemies (scaled vel hypothesis) and self."""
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
        safe_rad = self.tank_r + b_rad + 8.0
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

            if bounces >= 1 and seg_dt > EPS and not allow_self_risk:
                if t_cur < 0.78:
                    d0 = sqrt(point_seg_dist_sq(x, y, px, py, px + seg_dx, py + seg_dy))
                    if d0 < min_self_d:
                        min_self_d = d0
                    if d0 <= safe_rad:
                        return -1, bounces, t_cur, True, min_self_d
                if t_cur < 1.25:
                    d1 = sqrt(point_seg_dist_sq(sf_x, sf_y, px, py, px + seg_dx, py + seg_dy))
                    if d1 < min_self_d:
                        min_self_d = d1
                    if d1 <= safe_rad:
                        return -1, bounces, t_cur, True, min_self_d

            if seg_dt > EPS:
                best_t = 2.0
                best_eid = -1
                for e in enemies:
                    if predict_enemy:
                        evx = e.vx * vel_scale
                        evy = e.vy * vel_scale
                        ex0 = e.x + evx * t_cur
                        ey0 = e.y + evy * t_cur
                        rdx = seg_dx - evx * seg_dt
                        rdy = seg_dy - evy * seg_dt
                        eff_r = max(self.tank_r * 0.85, hit_rad - min(1.8, t_cur * 1.25))
                        ht = sweep_circle(px, py, rdx, rdy, ex0, ey0, eff_r)
                        if ht is not None and ht < best_t:
                            ix = e.x + evx * (t_cur + ht * seg_dt)
                            iy = e.y + evy * (t_cur + ht * seg_dt)
                            if walls.clear(e.x, e.y, ix, iy, self.tank_r - 1.5):
                                best_t = ht
                                best_eid = e.id
                    else:
                        ht = sweep_circle(px, py, seg_dx, seg_dy, e.x, e.y, max(self.tank_r * 0.90, hit_rad - 0.6))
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
                          angle: float, horizon: float = 1.45) -> bool:
        """Surgical v0.15 anti-suicide check calibrated for smaller tank without choking offense."""
        start = self.muzzle_point(x, y, angle, self.bullet_r)
        if start is None:
            return False
        px, py = start
        init_ux, init_uy = cos(angle), sin(angle)
        vx = init_ux * self.bullet_speed
        vy = init_uy * self.bullet_speed
        rem = horizon
        t_cur = 0.0
        bounces = 0
        walls = self.walls
        b_rad = self.bullet_r
        danger_r = self.tank_r + b_rad + 7.2
        danger_r2 = danger_r * danger_r
        fx1_dx, fx1_dy = vx_self * 0.24, vy_self * 0.24
        fw1 = walls.sweep(x, y, fx1_dx, fx1_dy, self.tank_r)
        fsp1 = fw1[0] if fw1 is not None else 1.0
        fx1, fy1 = x + fx1_dx * fsp1, y + fx1_dy * fsp1

        while rem > EPS and bounces <= 5:
            dx = vx * rem
            dy = vy * rem
            wall = walls.sweep(px, py, dx, dy, b_rad)
            wall_t = wall[0] if wall is not None else 1.0
            seg_dt = rem * wall_t
            seg_dx = dx * wall_t
            seg_dy = dy * wall_t
            if bounces >= 1 and seg_dt > EPS:
                if t_cur < 0.72:
                    if point_seg_dist_sq(x, y, px, py, px + seg_dx, py + seg_dy) <= danger_r2:
                        return False
                if t_cur < 1.08:
                    if point_seg_dist_sq(fx1, fy1, px, py, px + seg_dx, py + seg_dy) <= (danger_r - 0.4) ** 2:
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
            seg_len = hypot(seg_dx, seg_dy)
            px += dx * frac
            py += dy * frac
            t_cur += seg_dt
            bounces += 1
            nvx, nvy = reflect_velocity(vx, vy, normals)
            if bounces == 1 and seg_len < 42.0:
                back_dot = (nvx * (-init_ux) + nvy * (-init_uy)) / max(1.0, self.bullet_speed)
                if back_dot > 0.52:
                    return False
            vx, vy = nvx, nvy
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
        if t is None or t > 2.0:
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

    def _mirror_angles(self, sx: float, sy: float, ex: float, ey: float,
                       evx: float = 0.0, evy: float = 0.0) -> list[float]:
        """1-bounce & 2-bounce mirror-image angles for both static and moving enemy poses."""
        angles: list[float] = []
        r_limit = 460.0
        h_planes: list[float] = []
        v_planes: list[float] = []
        seen_h: set[int] = set()
        seen_v: set[int] = set()

        # Predict enemy position after estimated bank flight time (wall-clamped)
        dist = hypot(ex - sx, ey - sy)
        t_bank = clamp((dist * 1.22) / max(1.0, self.bullet_speed), 0.12, 1.35)
        px_e, py_e = ex + evx * t_bank, ey + evy * t_bank
        if hypot(evx, evy) > 15.0:
            w = self.walls.sweep(ex, ey, px_e - ex, py_e - ey, self.tank_r)
            if w is not None:
                px_e = ex + (px_e - ex) * w[0]
                py_e = ey + (py_e - ey) * w[0]
            targets = ((px_e, py_e), (ex, ey))
        else:
            targets = ((ex, ey),)

        for wy, x1, x2 in self.walls.h_walls:
            if abs(wy - sy) > r_limit and abs(wy - ey) > r_limit:
                continue
            key = int(round(wy))
            if key in seen_h:
                continue
            seen_h.add(key)
            h_planes.append(wy)
            for tx, ty in targets:
                angles.append(atan2(2.0 * wy - ty - sy, tx - sx))
        for wx, y1, y2 in self.walls.v_walls:
            if abs(wx - sx) > r_limit and abs(wx - ex) > r_limit:
                continue
            key = int(round(wx))
            if key in seen_v:
                continue
            seen_v.add(key)
            v_planes.append(wx)
            for tx, ty in targets:
                angles.append(atan2(ty - sy, 2.0 * wx - tx - sx))

        if dist < 440.0:
            tx, ty = targets[0]
            for wy in h_planes[:6]:
                my = 2.0 * wy - ty
                for wx in v_planes[:6]:
                    angles.append(atan2(my - sy, 2.0 * wx - tx - sx))
        return angles

    def _open_escape_bias(self, sx: float, sy: float, ex: float, ey: float) -> float:
        """Probe left/right wall clearance perpendicular to line-of-fire to predict enemy dodge side."""
        dx = ex - sx
        dy = ey - sy
        d = hypot(dx, dy)
        if d < EPS:
            return 0.0
        # Left & right perpendicular unit vectors from shooter's viewpoint
        lx, ly = -dy / d, dx / d
        probe = 56.0
        wl = self.walls.sweep(ex, ey, lx * probe, ly * probe, self.tank_r)
        wr = self.walls.sweep(ex, ey, -lx * probe, -ly * probe, self.tank_r)
        cl = wl[0] if wl is not None else 1.0
        cr = wr[0] if wr is not None else 1.0
        if cl > cr + 0.25:
            return 1.0   # Enemy can only escape toward +angle side
        if cr > cl + 0.25:
            return -1.0  # Enemy can only escape toward -angle side
        return 0.0

    def find_best_bullet_shot(
        self, self_tank: dict, enemies: list[EnemyTrack],
        tracker: WorldTracker, ammo: int, num_alive: int,
        time_left_ticks: int, boxes: list[dict], deadline: float,
    ) -> ShotPlan | None:
        """Find highest-kill-probability direct, lead, wall-aware pincer, crate-ambush, or moving bank shot."""
        if ammo <= 0 or not enemies:
            return None
        sx, sy, sa = float(self_tank["x"]), float(self_tank["y"]), float(self_tank["angle"])
        svx, svy = float(self_tank["vx"]), float(self_tank["vy"])
        sf_pos = (sx + svx * 0.25, sy + svy * 0.25)
        best: ShotPlan | None = None
        duel = num_alive <= 2
        low_time = time_left_ticks < 2400
        tick = tracker.last_tick
        recent_shot = (tick - tracker.own_last_bullet_tick) <= 16
        own_close = tracker.own_close_bullets
        enemy_map = {e.id: e for e in enemies}

        # 1. Check exact current heading FIRST (respecting ammo<=2 discipline, clutter guard & shot spacing)
        cur_max_t = 0.58 if ammo <= 2 else (1.70 if ammo >= 4 else 1.25)
        cur_max_b = 1 if (ammo <= 2 or own_close >= 2) else (3 if ammo >= 4 else 2)
        eid, bnc, tti, hits_self, _ = self.trace_bullet_vs_tanks(
            sx, sy, sa, sf_pos, enemies,
            max_time=cur_max_t,
            max_bounces=cur_max_b,
            predict_enemy=True,
        )
        if eid != -1 and not hits_self and self.is_shot_self_safe(sx, sy, svx, svy, sa):
            e_hit = enemy_map.get(eid)
            t_dist = hypot(e_hit.x - sx, e_hit.y - sy) if e_hit is not None else 999.0
            t_trap = (self.maze.dead_depth[self.maze.cell_of(e_hit.x, e_hit.y)] > 0) if e_hit is not None else False
            shield_blocked = (e_hit is not None and e_hit.shield_ticks > 25 and ammo <= 2)
            if not shield_blocked and tracker.is_shot_spaced(tick, sa, t_dist, t_trap):
                sc = 250.0 - tti * 78.0 - bnc * 24.0
                if e_hit is not None:
                    if e_hit.shield_ticks > 20:
                        sc -= 45.0
                    if e_hit.has_guided_active:
                        sc += 55.0
                if duel or low_time:
                    sc += 24.0
                best = ShotPlan("bullet", sa, 0.0, sc, True, eid, bnc, tti, 0)

        # 2. Candidate angles: direct, lead, wall-aware pincer bracketing, crate ambush & moving mirror banks
        cand_angles: list[tuple[float, float, bool]] = []
        for e in enemies:
            dist = hypot(e.x - sx, e.y - sy)
            ec = self.maze.cell_of(e.x, e.y)
            in_trap = (self.maze.dead_depth[ec] > 0) or (self.maze.degree[ec] <= 2)
            # Target value bonuses: unshielded, guided-locked, burst-locked, distracted, trapped
            val_bonus = 32.0 if in_trap else 0.0
            if e.has_guided_active:
                val_bonus += 68.0
            elif e.has_burst_active:
                val_bonus += 48.0  # Trigger locked on burst detonation!
            if e.shield_ticks > 25:
                if dist >= 145.0 and ammo >= 5:
                    val_bonus -= 4.0
                else:
                    val_bonus -= 42.0
            ang_from_e = atan2(sy - e.y, sx - e.x)
            if abs(angle_diff(ang_from_e, e.angle)) > 1.25:
                val_bonus += 28.0  # Distracted / side-shot!

            direct_ang = atan2(e.y - sy, e.x - sx)
            cand_angles.append((direct_ang, 18.0 + val_bonus, False))
            lead = self.solve_lead_angle(sx, sy, e.x, e.y, e.vx, e.vy)
            if lead is not None:
                l_ang, l_tti = lead
                cand_angles.append((l_ang, 38.0 + val_bonus, False))
                # Half-lead hypothesis catches weaving/braking small tanks!
                half_lead = self.solve_lead_angle(sx, sy, e.x, e.y, e.vx * 0.48, e.vy * 0.48)
                if half_lead is not None:
                    cand_angles.append((half_lead[0], 26.0 + val_bonus, False))
                # WALL-AWARE ANTI-DODGE PINCER BRACKETING
                if ammo >= 3 and dist < 440.0:
                    spread = clamp(28.0 / max(75.0, dist), 0.085, 0.23)
                    wall_bias = self._open_escape_bias(sx, sy, e.x, e.y)
                    if recent_shot and tracker.own_last_shot_target == e.id:
                        if wall_bias != 0.0:
                            cand_angles.append(((l_ang + wall_bias * spread) % tau, 48.0 + val_bonus, True))
                            cand_angles.append(((l_ang - wall_bias * spread) % tau, 16.0 + val_bonus, True))
                        else:
                            side = 1.0 if (tracker.own_volley_index % 2 == 0) else -1.0
                            cand_angles.append(((l_ang + side * spread) % tau, 40.0 + val_bonus, True))
                            cand_angles.append(((l_ang - side * spread) % tau, 22.0 + val_bonus, True))
                    elif in_trap and dist < 340.0:
                        cand_angles.append(((l_ang + spread * 0.78) % tau, 28.0 + val_bonus, True))
                        cand_angles.append(((l_ang - spread * 0.78) % tau, 28.0 + val_bonus, True))
                    else:
                        cand_angles.append(((l_ang + spread) % tau, 10.0 + val_bonus, True))
                        cand_angles.append(((l_ang - spread) % tau, 10.0 + val_bonus, True))

            if dist < 560.0:
                for mang in self._mirror_angles(sx, sy, e.x, e.y, e.vx, e.vy):
                    cand_angles.append((mang, 12.0 + val_bonus, False))

        # Crate denial & ambush aiming: block enemy's approach corridor OR snipe greedy box-grabbers!
        if boxes and ammo >= 3:
            for b in boxes:
                bx, by = float(b["x"]), float(b["y"])
                bc = self.maze.cell_of(bx, by)
                b_dist = hypot(bx - sx, by - sy)
                if b_dist > 520.0:
                    continue
                for e in enemies:
                    ec = self.maze.cell_of(e.x, e.y)
                    ed = self.maze.dist[ec][bc]
                    if ed > 4:
                        continue
                    # 1. Direct & 1-bounce bank shots onto the crate center itself
                    cand_angles.append((atan2(by - sy, bx - sx), 32.0, True))
                    if b_dist < 420.0:
                        for mang in self._mirror_angles(sx, sy, bx, by):
                            cand_angles.append((mang, 16.0, True))
                    # 2. Corridor path-denial shot at the enemy's next cell along their path to the box!
                    epath = self.maze.cell_path(ec, bc)
                    if len(epath) >= 2:
                        choke_x, choke_y = self.maze.centers[epath[1]]
                        cand_angles.append((atan2(choke_y - sy, choke_x - sx), 28.0, True))

        # Discrete-angle multi-bounce bank-shot sweep around current heading
        if ammo >= 3:
            for n in range(-12, 13):
                if n != 0:
                    cand_angles.append(((sa + n * self.d_ang) % tau, 8.0, False))

        cand_angles.sort(key=lambda item: (-item[1] * 0.015 + abs(angle_diff(item[0], sa))))
        filtered: list[tuple[float, float, bool]] = []
        for ang, bonus, is_br in cand_angles:
            if not any(abs(angle_diff(ang, pa)) < 0.030 for pa, _, _ in filtered):
                filtered.append((ang, bonus, is_br))
            if len(filtered) >= 38:
                break

        cand_max_t = 0.64 if ammo <= 2 else (1.85 if ammo >= 4 else 1.35)
        cand_max_b = 1 if (ammo <= 2 or own_close >= 2) else (4 if ammo >= 5 else 3)
        any_fast_enemy = any(hypot(e.vx, e.vy) > 45.0 for e in enemies)
        tested_steps: set[int] = set()
        for ang, bonus, is_br in filtered:
            if perf_counter() > deadline:
                break
            raw_err = angle_diff(ang, sa)
            f_steps = raw_err / self.d_ang
            n0 = int(floor(f_steps))
            n1 = n0 + 1
            step_cands = (n0, n1) if abs(f_steps - n0) <= abs(n1 - f_steps) else (n1, n0)
            for n_steps in step_cands:
                if n_steps in tested_steps:
                    continue
                tested_steps.add(n_steps)
                turn_ticks = abs(n_steps)
                if turn_ticks > 40:
                    continue
                disc_ang = (sa + n_steps * self.d_ang) % tau
                err = n_steps * self.d_ang
                pad = 14.0 if is_br else 0.0
                eid, bnc, tti, hits_self, _ = self.trace_bullet_vs_tanks(
                    sx, sy, disc_ang, sf_pos, enemies,
                    max_time=cand_max_t,
                    max_bounces=cand_max_b,
                    predict_enemy=True,
                    eff_radius_pad=pad,
                    vel_scale=1.0,
                )
                multi_bonus = 0.0
                if eid == -1 and not hits_self and any_fast_enemy and turn_ticks <= 14:
                    eid, bnc, tti, hits_self, _ = self.trace_bullet_vs_tanks(
                        sx, sy, disc_ang, sf_pos, enemies,
                        max_time=min(cand_max_t, 1.05),
                        max_bounces=min(cand_max_b, 2),
                        predict_enemy=True,
                        eff_radius_pad=pad,
                        vel_scale=0.45,
                    )
                    if eid != -1:
                        multi_bonus = -10.0
                elif eid != -1 and not hits_self and any_fast_enemy and turn_ticks <= 10:
                    eid_h, _, _, _, _ = self.trace_bullet_vs_tanks(
                        sx, sy, disc_ang, sf_pos, enemies,
                        max_time=min(cand_max_t, tti + 0.20),
                        max_bounces=bnc,
                        predict_enemy=True,
                        eff_radius_pad=2.0,
                        vel_scale=0.45,
                    )
                    if eid_h == eid:
                        multi_bonus = 30.0
                if eid == -1 or hits_self:
                    continue
                e_hit = enemy_map.get(eid)
                if e_hit is not None and e_hit.shield_ticks > 25 and ammo <= 2:
                    continue
                if n_steps == 0 and e_hit is not None:
                    t_dist = hypot(e_hit.x - sx, e_hit.y - sy)
                    t_trap = self.maze.dead_depth[self.maze.cell_of(e_hit.x, e_hit.y)] > 0
                    if not tracker.is_shot_spaced(tick, disc_ang, t_dist, t_trap):
                        continue
                if not self.is_shot_self_safe(sx, sy, svx, svy, disc_ang):
                    continue
                sc = 225.0 + bonus + multi_bonus - turn_ticks * 3.0 - tti * 68.0 - bnc * 22.0
                if ammo <= 2 and turn_ticks > 10:
                    sc -= 60.0
                if duel or low_time:
                    sc += 24.0
                if best is None or sc > best.score:
                    fire_now = (n_steps == 0)
                    rec_turn = 1 if n_steps > 0 else (-1 if n_steps < 0 else 0)
                    best = ShotPlan("bullet", disc_ang, err, sc, fire_now, eid, bnc, tti, rec_turn)

        return best

    def eval_burst_launch(
        self, sx: float, sy: float, ang: float, enemies: list[EnemyTrack],
    ) -> tuple[float, int, int, float]:
        """Score launching a Burst Bomb along angle (supports 0-2 bounce room/corner clearing)."""
        start = self.muzzle_point(sx, sy, ang, self.burst_r)
        if start is None:
            return -1e9, -1, 0, 99.0
        px, py = start
        vx = cos(ang) * self.burst_speed
        vy = sin(ang) * self.burst_speed
        rem = min(self.burst_life * self.dt, 2.05)
        t_cur = 0.0
        bnc = 0
        best_sc = -60.0
        best_eid = -1
        best_bnc = 0
        best_tti = 99.0
        walls = self.walls
        first_leg = True

        while rem > EPS and bnc <= 2:
            dx, dy = vx * rem, vy * rem
            wall = walls.sweep(px, py, dx, dy, self.burst_r)
            w_frac = wall[0] if wall is not None else 1.0
            seg_dx, seg_dy = dx * w_frac, dy * w_frac
            seg_dt = rem * w_frac
            seg_len = hypot(seg_dx, seg_dy)
            if first_leg:
                if seg_len < 34.0:
                    return -1e9, -1, 0, 99.0
                first_leg = False
            # Reject rebounding right back into self
            if bnc >= 1 and t_cur < 0.72:
                d_self = sqrt(point_seg_dist_sq(sx, sy, px, py, px + seg_dx, py + seg_dy))
                if d_self < 68.0:
                    return -1e9, -1, 0, 99.0

            l2 = seg_dx * seg_dx + seg_dy * seg_dy
            for e in enemies:
                # Predict enemy mid-segment position (wall-clamped)
                t_est = t_cur + seg_dt * 0.45
                ex_p = e.x + e.vx * t_est
                ey_p = e.y + e.vy * t_est
                we = walls.sweep(e.x, e.y, ex_p - e.x, ey_p - e.y, self.tank_r)
                if we is not None:
                    ex_p = e.x + (ex_p - e.x) * we[0]
                    ey_p = e.y + (ey_p - e.y) * we[0]
                pu = 0.0 if l2 <= EPS else clamp(((ex_p - px) * seg_dx + (ey_p - py) * seg_dy) / l2, 0.0, 1.0)
                cx, cy = px + pu * seg_dx, py + pu * seg_dy
                d_e = hypot(cx - ex_p, cy - ey_p)
                d_s = hypot(cx - sx, cy - sy)
                if d_e < 110.0 and d_s > 62.0 and walls.clear(cx, cy, ex_p, ey_p):
                    tti = t_cur + pu * seg_dt
                    # Check multi-enemy splash bonus!
                    splash = sum(
                        1 for oe in enemies
                        if oe.id != e.id and hypot(cx - oe.x, cy - oe.y) < 125.0 and walls.clear(cx, cy, oe.x, oe.y)
                    )
                    ec = self.maze.cell_of(e.x, e.y)
                    trap_bonus = 35.0 if self.maze.dead_depth[ec] > 0 else 0.0
                    sc = 230.0 - d_e * 1.15 - tti * 52.0 - bnc * 16.0 + splash * 85.0 + trap_bonus
                    if e.shield_ticks > 25:
                        sc -= 25.0
                    if sc > best_sc:
                        best_sc = sc
                        best_eid = e.id
                        best_bnc = bnc
                        best_tti = tti
            if wall is None:
                break
            px += seg_dx
            py += seg_dy
            t_cur += seg_dt
            bnc += 1
            vx, vy = reflect_velocity(vx, vy, wall[1])
            rem *= (1.0 - w_frac)
        return best_sc, best_eid, best_bnc, best_tti

    def find_best_burst_shot(
        self, self_tank: dict, enemies: list[EnemyTrack], deadline: float,
    ) -> ShotPlan | None:
        """Find best direct or 1-2 bounce bank-shot Burst Bomb launch angle."""
        if not enemies:
            return None
        sx, sy, sa = float(self_tank["x"]), float(self_tank["y"]), float(self_tank["angle"])
        cands: list[float] = [sa]
        for e in enemies:
            if hypot(e.x - sx, e.y - sy) > 620.0:
                continue
            cands.append(atan2(e.y - sy, e.x - sx))
            # Lead + 1-2 bounce mirror banks to lob burst around corners!
            for mang in self._mirror_angles(sx, sy, e.x, e.y, e.vx * 0.7, e.vy * 0.7):
                cands.append(mang)
        for n in range(-10, 11):
            if n != 0:
                cands.append((sa + n * self.d_ang) % tau)
        filtered: list[float] = []
        for ang in cands:
            if not any(abs(angle_diff(ang, pa)) < 0.045 for pa in filtered):
                filtered.append(ang)
            if len(filtered) >= 28:
                break
        best: ShotPlan | None = None
        for ang in filtered:
            if perf_counter() > deadline:
                break
            raw_err = angle_diff(ang, sa)
            n_steps = round(raw_err / self.d_ang)
            turn_ticks = abs(n_steps)
            if turn_ticks > 36:
                continue
            disc_ang = (sa + n_steps * self.d_ang) % tau
            sc, eid, bnc, tti = self.eval_burst_launch(sx, sy, disc_ang, enemies)
            if eid == -1 or sc < 40.0:
                continue
            total_sc = sc - turn_ticks * 3.2
            if best is None or total_sc > best.score:
                rec_turn = 1 if n_steps > 0 else (-1 if n_steps < 0 else 0)
                best = ShotPlan("burst", disc_ang, n_steps * self.d_ang, total_sc, n_steps == 0, eid, bnc, tti, rec_turn)
        return best

    def eval_burst_detonation(
        self, bx: float, by: float, bvx: float, bvy: float,
        self_tank: dict, enemies: list[EnemyTrack],
    ) -> tuple[bool, int, int, float, float]:
        """Exact 16-fragment detonation simulator with 0-bounce friendly-fire self check."""
        walls = self.walls
        base = atan2(bvy, bvx) if (bvx or bvy) else 0.0
        n = self.frag_count
        f_spd = self.frag_speed
        f_r = self.frag_r
        f_life = min(self.frag_life, 50) * self.dt
        f_max_b = self.frag_max_bounces
        sx, sy = float(self_tank["x"]), float(self_tank["y"])
        svx, svy = float(self_tank["vx"]), float(self_tank["vy"])
        sfx, sfy = sx + svx * 0.16, sy + svy * 0.16
        self_r = self.tank_r + f_r + 5.2
        enemy_r = self.tank_r + f_r + 1.2
        hit_ids: set[int] = set()
        frag_hits = 0
        best_tti = 99.0
        kill_score = 0.0
        has_shield = int(self_tank.get("shield_ticks", 0)) > 12

        for idx in range(n):
            ang = (base + idx * tau / n) % tau
            px, py = bx, by
            vx, vy = cos(ang) * f_spd, sin(ang) * f_spd
            rem = f_life
            t_cur = 0.0
            bnc = 0
            while rem > EPS:
                dx, dy = vx * rem, vy * rem
                wall = walls.sweep(px, py, dx, dy, f_r)
                w_frac = wall[0] if wall is not None else 1.0
                seg_dx, seg_dy = dx * w_frac, dy * w_frac
                seg_dt = rem * w_frac
                # Strict friendly-fire self-hit check (0-bounce included!)
                if not has_shield:
                    if (sweep_circle(px, py, seg_dx, seg_dy, sx, sy, self_r) is not None
                            or sweep_circle(px, py, seg_dx, seg_dy, sfx, sfy, self_r) is not None):
                        return True, 0, 0, 99.0, -1e9
                best_t = 2.0
                best_e: EnemyTrack | None = None
                for e in enemies:
                    ex0 = e.x + e.vx * t_cur
                    ey0 = e.y + e.vy * t_cur
                    rdx = seg_dx - e.vx * seg_dt
                    rdy = seg_dy - e.vy * seg_dt
                    ht = sweep_circle(px, py, rdx, rdy, ex0, ey0, enemy_r)
                    if ht is not None and ht < best_t:
                        best_t = ht
                        best_e = e
                if best_e is not None:
                    tti = t_cur + best_t * seg_dt
                    first_for_e = best_e.id not in hit_ids
                    hit_ids.add(best_e.id)
                    frag_hits += 1
                    if tti < best_tti:
                        best_tti = tti
                    # Reward fast guaranteed kills, multi-frag bracketing, and multi-kills!
                    w = (120.0 if first_for_e else 38.0) - tti * 95.0 - bnc * 12.0
                    if best_e.shield_ticks > 20 and first_for_e:
                        w *= 0.45
                    kill_score += max(8.0, w)
                    break
                if wall is None or bnc >= f_max_b:
                    break
                px += seg_dx
                py += seg_dy
                t_cur += seg_dt
                bnc += 1
                vx, vy = reflect_velocity(vx, vy, wall[1])
                rem *= (1.0 - w_frac)
        return False, len(hit_ids), frag_hits, best_tti, kill_score

    def should_detonate_burst(
        self, own_burst: dict, self_tank: dict, enemies: list[EnemyTrack],
    ) -> bool:
        """Multi-tick peak-kill detonation optimizer calibrated to the 78u inescapable 16-frag ring."""
        if not enemies:
            return False
        bx, by = float(own_burst["x"]), float(own_burst["y"])
        bvx, bvy = float(own_burst["vx"]), float(own_burst["vy"])
        life = int(own_burst["life_ticks"])
        self_hit0, e0, f0, tti0, sc0 = self.eval_burst_detonation(bx, by, bvx, bvy, self_tank, enemies)
        if self_hit0:
            return False

        # Compute closest enemy distance now vs next tick to avoid premature detonation before entering 78u kill ring!
        nbx, nby = bx + bvx * self.dt, by + bvy * self.dt
        min_los_d0 = 9999.0
        approaching_los = False
        passing_close_los = False
        for e in enemies:
            if self.walls.clear(bx, by, e.x, e.y):
                d0 = hypot(bx - e.x, by - e.y)
                d1 = hypot(nbx - (e.x + e.vx * self.dt), nby - (e.y + e.vy * self.dt))
                if d0 < min_los_d0:
                    min_los_d0 = d0
                if d0 > 74.0 and d1 < d0 - 0.5 and life > 8:
                    approaching_los = True
                if d0 < 88.0 and d1 > d0 + 0.3:
                    passing_close_los = True

        # Wait while actively closing into the inescapable <=74u shrapnel wall (unless multi-kill now!)
        if approaching_los and e0 < 2 and min_los_d0 > 76.0 and f0 < 2:
            return False

        if passing_close_los:
            return True
        if e0 == 0:
            return False
        # Multi-kill, inside 78u inescapable ring, or about to expire -> detonate now!
        if e0 >= 2 or min_los_d0 <= 74.0 or (f0 >= 2 and tti0 <= 0.28) or life <= 5:
            return True
        # Compare against future positions (+1, +2, +3 ticks) to trigger at exact local peak!
        fx, fy, fvx, fvy = bx, by, bvx, bvy
        better_soon = False
        for step in range(1, 4):
            if step >= life:
                break
            dx, dy = fvx * self.dt, fvy * self.dt
            w = self.walls.sweep(fx, fy, dx, dy, self.burst_r)
            if w is not None:
                fx += dx * w[0]
                fy += dy * w[0]
                fvx, fvy = reflect_velocity(fvx, fvy, w[1])
                rem = 1.0 - w[0]
                fx += fvx * self.dt * rem
                fy += fvy * self.dt * rem
            else:
                fx += dx
                fy += dy
            sh_k, ek, fk, _, sck = self.eval_burst_detonation(fx, fy, fvx, fvy, self_tank, enemies)
            if not sh_k and (ek > e0 or sck > sc0 + 15.0):
                better_soon = True
                break
        if not better_soon and (tti0 <= 0.55 or f0 >= 2 or sc0 >= 78.0):
            return True
        return False

    def pilot_guided(self, guided: dict, enemies: list[EnemyTrack]) -> tuple[int, int]:
        if not enemies:
            return 1, 0
        return 1, self.guided_autopilot.choose_turn(guided, enemies)


# =============================================================================
# 6. Motion Planner v3: 56-Primitive x 40-Tick Rollout, 1s Buffer & Snap-Shot
# =============================================================================

def _build_rollout_primitives() -> tuple[tuple[int, int, int, int, int], ...]:
    """56 diverse maneuvers ordered by evasion diversity first so every family always runs."""
    prims: list[tuple[int, int, int, int, int]] = []
    # 1. All 9 pure constant actions
    for m in (1, -1, 0):
        for t in (-1, 0, 1):
            prims.append((m, t, 42, m, t))
    # 2. Primary medium curves (5 & 12 ticks)
    for m in (1, -1):
        for t in (-1, 1):
            for k1 in (5, 12):
                prims.append((m, t, k1, m, 0))
    # 3. Sharp brake-and-reverse jukes & timing stops (crucial for dodging 270 u/s bursts!)
    for k1 in (4, 8):
        prims.append((-1, 0, k1, 1, 0))
        prims.append((1, 0, k1, -1, 0))
    prims.append((1, 0, 6, 0, 0))
    prims.append((-1, 0, 6, 0, 0))
    # 4. S-curves (tight doorway & bullet-storm weaves)
    for k1 in (5, 9):
        prims.append((1, -1, k1, 1, 1))
        prims.append((1, 1, k1, 1, -1))
        prims.append((-1, -1, k1, -1, 1))
        prims.append((-1, 1, k1, -1, -1))
    # 5. Pivot-then-dash (sharp corner exit & sidestep)
    for t in (-1, 1):
        for m2 in (1, -1):
            for k1 in (4, 10):
                prims.append((0, t, k1, m2, 0))
    # 6. Curved reversals
    prims.append((1, -1, 6, -1, 1))
    prims.append((1, 1, 6, -1, -1))
    prims.append((-1, -1, 6, 1, 1))
    prims.append((-1, 1, 6, 1, -1))
    # 7. Fine-grained curve durations (2, 9, 18 ticks)
    for m in (1, -1):
        for t in (-1, 1):
            for k1 in (2, 9, 18):
                prims.append((m, t, k1, m, 0))
    return tuple(dict.fromkeys(prims))


ROLLOUT_PRIMITIVES = _build_rollout_primitives()


class MotionPlanner:
    """56-primitive x 40-tick exact-physics rollout planner for v0.14."""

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
        self.guided_speed = float(rules["powerups"].get("guided_speed", self.fwd_speed))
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
        ec = self.maze.cell_of(target.x, target.y)
        best_c = self.maze.dead_exit[my_cell] if self.maze.dead_depth[my_cell] > 0 else my_cell
        best_s = -1e9
        los_row = self.maze.cell_los[ec]
        enemy_in_trap = self.maze.dead_depth[ec] > 0

        for c in range(self.maze.n):
            if c == exclude_cell:
                continue
            # STRICTLY AVOID dead-ends for tactical attack cells!
            if self.maze.dead_depth[c] > 0:
                continue
            d_ec = self.maze.dist[ec][c]
            if d_ec == 0 and not target.has_guided_active:
                continue
            if d_ec > 6:
                continue
            d_me = self.maze.dist[my_cell][c]
            min_other = 99
            other_los_cnt = 0
            laser_danger = 0.0
            for e in enemies:
                if e.id != target.id:
                    oe_cell = self.maze.cell_of(e.x, e.y)
                    od = self.maze.dist[oe_cell][c]
                    if od < min_other:
                        min_other = od
                    if self.maze.cell_los[oe_cell][c] and od <= 4:
                        other_los_cnt += 1
                    if e.inferred_item == "laser" and (od <= 3 or self.maze.cell_los[oe_cell][c]):
                        laser_danger += 110.0
            has_los = los_row[c]
            sc = -abs(d_ec - desired_dist_cells) * 24.0 - d_me * 13.0 - laser_danger
            if want_los:
                if has_los and d_ec >= 2:
                    sc += 72.0
                elif d_ec == 1 and has_los:
                    sc += 46.0 if (enemy_in_trap or target.has_guided_active or target.has_burst_active) else 32.0
                elif not has_los and d_ec == 2:
                    sc += 18.0
            else:
                if not has_los:
                    sc += 38.0
            sc += self.maze.degree[c] * 14.0
            if len(enemies) == 1 and self.maze.degree[c] >= 3:
                sc += 26.0
                if has_los and 2 <= d_ec <= 3:
                    sc += 12.0
            if min_other <= 1:
                sc -= 68.0
            elif min_other == 2:
                sc -= 24.0
            sc -= other_los_cnt * 28.0
            if sc > best_s:
                best_s = sc
                best_c = c
        return best_c

    def _pick_prey(self, my_cell: int, sx: float, sy: float, enemies: list[EnemyTrack],
                   has_shield: bool = False, has_laser: bool = False) -> EnemyTrack:
        """Pick highest-EV target in 2-5 tank FFA (avoid charging into laser/shield/guided threats!)."""
        def key_fn(e: EnemyTrack) -> float:
            ec = self.maze.cell_of(e.x, e.y)
            d = self.maze.dist[my_cell][ec] * 80.0 + hypot(e.x - sx, e.y - sy) * 0.25
            if e.has_guided_active:
                d -= 195.0  # Unarmed trigger-locked prey!
            elif e.has_burst_active:
                d -= 130.0  # Trigger locked on burst detonation!
            if self.maze.dead_depth[ec] > 0:
                d -= 90.0   # Trapped in dead-end!
            if not has_shield and not has_laser:
                if e.inferred_item == "laser":
                    d += 260.0
                elif e.inferred_item == "guided":
                    d += 140.0
                elif e.shield_ticks > 25:
                    d += 195.0
            elif e.shield_ticks > 25:
                d += 110.0
            ang_from_e = atan2(sy - e.y, sx - e.x)
            if abs(angle_diff(ang_from_e, e.angle)) > 1.4:
                d -= 60.0   # Distracted / back turned!
            return d

        return min(enemies, key=key_fn)

    def _find_box_ambush_cell(self, my_cell: int, box_cell: int, enemies: list[EnemyTrack]) -> int:
        """Pick a non-dead-end loop vantage cell 2-3 cells from a contested box to snipe box-grabbers."""
        best_c = self.maze.dead_exit[my_cell] if self.maze.dead_depth[my_cell] > 0 else my_cell
        best_s = -1e9
        los_row = self.maze.cell_los[box_cell]
        for c in range(self.maze.n):
            if self.maze.dead_depth[c] > 0:
                continue
            d_box = self.maze.dist[box_cell][c]
            if d_box < 1 or d_box > 4:
                continue
            d_me = self.maze.dist[my_cell][c]
            min_ed = min(self.maze.dist[self.maze.cell_of(e.x, e.y)][c] for e in enemies)
            sc = -abs(d_box - 2.2) * 26.0 - d_me * 14.0 + self.maze.degree[c] * 14.0
            if los_row[c]:
                sc += 75.0
            if min_ed <= 1:
                sc -= 70.0
            if sc > best_s:
                best_s = sc
                best_c = c
        return best_c

    def _find_evade_threat_cell(self, my_cell: int, threat_enemy: EnemyTrack,
                                enemies: list[EnemyTrack], min_turns: int = 1) -> int:
        """Pick a safe non-dead-end loop cover cell away from a laser/shield/guided-holding enemy."""
        tc = self.maze.cell_of(threat_enemy.x, threat_enemy.y)
        best_c = self.maze.dead_exit[my_cell] if self.maze.dead_depth[my_cell] > 0 else my_cell
        best_s = -1e9
        for c in range(self.maze.n):
            if self.maze.dead_depth[c] > 0:
                continue
            d_me = self.maze.dist[my_cell][c]
            if d_me > 6:
                continue
            d_th = self.maze.dist[tc][c]
            turns_th = self.maze.turns_between[tc][c]
            los_th = self.maze.cell_los[tc][c]
            min_other = min((self.maze.dist[self.maze.cell_of(e.x, e.y)][c]
                             for e in enemies if e.id != threat_enemy.id), default=6)
            sc = (min(d_th, 6) * 28.0
                  + min(turns_th, 3) * (34.0 if min_turns >= 2 else 22.0)
                  - (130.0 if los_th else 0.0)
                  - d_me * 11.0
                  + self.maze.degree[c] * 16.0
                  + min(4, min_other) * 8.0)
            if sc > best_s:
                best_s = sc
                best_c = c
        return best_c

    def choose_objective(
        self, obs: dict, self_tank: dict, enemies: list[EnemyTrack],
        shot_plan: ShotPlan | None, own_guided: dict | None,
    ) -> tuple[float, float, str, float]:
        sx, sy = float(self_tank["x"]), float(self_tank["y"])
        my_cell = self.maze.cell_of(sx, sy)
        tick = obs["tick"]
        time_left = obs["time_left_ticks"]
        held_item = self_tank["item"]
        has_shield = self_tank["shield_ticks"] > 15
        has_laser = (held_item == "laser")
        num_enemies = len(enemies)

        # -1. 1-SECOND SURVIVAL BUFFER (0 enemies alive): PURE SURVIVAL, ZERO DISTRACTION!
        if num_enemies == 0:
            return sx, sy, "survive_buffer", 0.0

        nearest_enemy = min(
            enemies,
            key=lambda e: self.maze.dist[my_cell][self.maze.cell_of(e.x, e.y)] * 80.0 + hypot(e.x - sx, e.y - sy) * 0.25,
        )
        near_cell_dist = self.maze.dist[my_cell][self.maze.cell_of(nearest_enemy.x, nearest_enemy.y)]

        # 0. Enemy 180 u/s cruise guided missile counter!
        if self.tracker.enemy_guided and not has_shield:
            near_g = min(self.tracker.enemy_guided, key=lambda g: hypot(g["x"] - sx, g["y"] - sy))
            g_cell = self.maze.cell_of(near_g["x"], near_g["y"])
            g_dist = self.maze.dist[my_cell][g_cell]
            owner = next((e for e in enemies if e.id == near_g["owner_id"]), None)
            owner_d = self.maze.dist[my_cell][self.maze.cell_of(owner.x, owner.y)] if owner else 99
            if (owner is not None and owner_d <= 4 and owner_d <= g_dist + 1
                    and (has_laser or (held_item is None and self_tank["ammo"] >= 2))):
                atk_c = self._find_tactical_attack_cell(my_cell, owner, enemies, desired_dist_cells=2, want_los=True)
                cx, cy = self.maze.centers[atk_c]
                return cx, cy, "aggressive", 90.0
            if g_dist <= 7:
                esc_cell = self._find_guided_escape_cell(my_cell, g_cell, enemies)
                cx, cy = self.maze.centers[esc_cell]
                return cx, cy, "flee_guided", 0.0

        # 0.2. Enemy Burst Bomb shell nearby in LOS -> duck behind nearest corner to block 16-frag blast!
        if self.tracker.enemy_bursts and not has_shield:
            near_b = min(self.tracker.enemy_bursts, key=lambda b: hypot(b["x"] - sx, b["y"] - sy))
            bd = hypot(near_b["x"] - sx, near_b["y"] - sy)
            if bd < 215.0 and (self.walls.clear(sx, sy, near_b["x"], near_b["y"]) or int(near_b["life_ticks"]) <= 40):
                b_cell = self.maze.cell_of(near_b["x"], near_b["y"])
                esc_c = self._find_guided_escape_cell(my_cell, b_cell, enemies)
                cx, cy = self.maze.centers[esc_c]
                return cx, cy, "evade_burst", 0.0

        # 0.5. DEAD-END ESCAPE OVERRIDE: Never get trapped in a dead-end while an enemy is nearby!
        if self.maze.dead_depth[my_cell] > 0 and near_cell_dist <= 4 and not has_shield:
            exit_c = self.maze.dead_exit[my_cell]
            cx, cy = self.maze.centers[exit_c]
            return cx, cy, "escape_dead_end", 0.0

        # 1. Piloting own guided missile -> hide behind loop cover safely while missile hunts!
        if own_guided is not None:
            safe_cell = self._find_cover_cell(my_cell, enemies)
            cx, cy = self.maze.centers[safe_cell]
            return cx, cy, "cover", 0.0

        prey = self._pick_prey(my_cell, sx, sy, enemies, has_shield=has_shield, has_laser=has_laser)

        # 2. Contextual Powerup Box Decision: Grab vs Crate Ambush vs Skip!
        if obs["boxes"]:
            ambush_target_box = None
            best_box = None
            best_box_score = -1e9
            item_priority = {"laser": 2.15, "burst": 1.92, "guided": 1.65, "shield": 1.58}
            for b in obs["boxes"]:
                bx, by = float(b["x"]), float(b["y"])
                bc = self.maze.cell_of(bx, by)
                my_d = self.maze.dist[my_cell][bc]
                if my_d * 38 > b["life_ticks"] - 10:
                    continue
                min_enemy_d = min((self.maze.dist[self.maze.cell_of(e.x, e.y)][bc] for e in enemies), default=99)
                kind = b["kind"]

                if min_enemy_d + 2 <= my_d:
                    if held_item is None and self_tank["ammo"] >= 3 and my_d <= 6 and min_enemy_d <= 4:
                        ambush_target_box = (bc, bx, by)
                    continue

                if held_item is not None:
                    continue
                if self.maze.dead_depth[bc] > 0 and min_enemy_d <= my_d + 1:
                    continue
                prio = item_priority.get(kind, 1.0)
                score = prio * 245.0 - my_d * 19.0 + (min_enemy_d - my_d) * 26.0
                if score > best_box_score:
                    best_box_score = score
                    best_box = b

            if best_box is not None and best_box_score > 0.0:
                return float(best_box["x"]), float(best_box["y"]), "box", 0.0
            if ambush_target_box is not None and not has_shield:
                bc, bx, by = ambush_target_box
                amb_c = self._find_box_ambush_cell(my_cell, bc, enemies)
                cx, cy = self.maze.centers[amb_c]
                return cx, cy, "box_ambush", 120.0

        # 3. Pre-box central staging (~2.5s before next 16-20s box window if not mid-duel)
        if self.rules["powerups_enabled"] and held_item is None and not obs["boxes"]:
            base = self.tracker.last_box_spawn_tick
            win_lo = base + self.tracker.box_interval
            win_hi = win_lo if base == 0 else (base + self.tracker.box_interval_max)
            if (win_lo - 150 <= tick <= win_hi + 10) and time_left > 1500 and near_cell_dist >= 3:
                cx, cy = self.maze.centers[self.maze.best_center_cell]
                return cx, cy, "stage_box", 0.0

        # 4. Punish guided-locked enemies (trigger locked -> free kill!)
        for e in enemies:
            if e.has_guided_active:
                ed = self.maze.dist[my_cell][self.maze.cell_of(e.x, e.y)]
                if ed <= 5 and (has_laser or (held_item is None and self_tank["ammo"] >= 2)):
                    atk_c = self._find_tactical_attack_cell(my_cell, e, enemies, desired_dist_cells=2, want_los=True)
                    cx, cy = self.maze.centers[atk_c]
                    return cx, cy, "aggressive", 90.0

        # 5. Active Shield: aggressive close-range push to harvest kills during 8s immunity!
        if self_tank["shield_ticks"] > 45:
            atk_c = self._find_tactical_attack_cell(my_cell, prey, enemies, desired_dist_cells=1, want_los=True)
            cx, cy = self.maze.centers[atk_c]
            return cx, cy, "aggressive", 70.0

        # 6. Holding Laser: move to safe loop vantage cell 2-4 cells away for clean multi-bounce snipe!
        if has_laser:
            atk_c = self._find_tactical_attack_cell(my_cell, prey, enemies, desired_dist_cells=3, want_los=True)
            cx, cy = self.maze.centers[atk_c]
            return cx, cy, "laser_hunt", 160.0

        # 7. Holding Guided (not yet launched): get within cruise range and clear lane to launch!
        if held_item == "guided":
            if near_cell_dist > 10:
                atk_c = self._find_tactical_attack_cell(
                    my_cell, prey, enemies, desired_dist_cells=6, want_los=False
                )
                cx, cy = self.maze.centers[atk_c]
                return cx, cy, "hunt", 210.0
            safe_cell = self._find_cover_cell(my_cell, enemies)
            cx, cy = self.maze.centers[safe_cell]
            return cx, cy, "cover", 0.0

        # 8. Holding Burst Bomb: position 2-3 cells from prey for clean direct or 1-bounce delivery!
        if held_item == "burst":
            atk_c = self._find_tactical_attack_cell(my_cell, prey, enemies, desired_dist_cells=2, want_los=True)
            cx, cy = self.maze.centers[atk_c]
            return cx, cy, "burst_hunt", 115.0

        # 9. ENEMY POWERUP COUNTERPLAY (when we have no shield & no laser & clock is not desperate!)
        if not has_shield and not has_laser and time_left > 1500:
            # 9a. Enemy holding HITSCAN LASER -> NEVER rush straight at them or stand in long corridors!
            laser_foes = [e for e in enemies if e.inferred_item == "laser"]
            if laser_foes:
                near_lf = min(laser_foes, key=lambda e: self.maze.dist[my_cell][self.maze.cell_of(e.x, e.y)])
                lf_cell = self.maze.cell_of(near_lf.x, near_lf.y)
                lf_d = self.maze.dist[my_cell][lf_cell]
                lf_los = self.maze.cell_los[my_cell][lf_cell]
                if lf_los or (lf_d <= 5 and (num_enemies == 1 or lf_d <= near_cell_dist + 1)):
                    ev_c = self._find_evade_threat_cell(my_cell, near_lf, enemies, min_turns=2)
                    cx, cy = self.maze.centers[ev_c]
                    return cx, cy, "evade_laser", 260.0

            # 9b. Closest enemy has ACTIVE SHIELD -> drag out their 8s invincibility timer instead of trading!
            if nearest_enemy.shield_ticks > 25 and near_cell_dist <= 3 and (num_enemies == 1 or prey.id == nearest_enemy.id):
                ev_c = self._find_evade_threat_cell(my_cell, nearest_enemy, enemies, min_turns=1)
                cx, cy = self.maze.centers[ev_c]
                return cx, cy, "kite_shield", 230.0

            # 9c. Closest enemy holding UNLAUNCHED GUIDED -> stay behind >=2 corners so they can't point-blank launch!
            if nearest_enemy.inferred_item == "guided" and near_cell_dist <= 3:
                ev_c = self._find_evade_threat_cell(my_cell, nearest_enemy, enemies, min_turns=2)
                cx, cy = self.maze.centers[ev_c]
                return cx, cy, "cover", 220.0

        # 10. Low ammo kiting (trigger 3s full reload when safe)
        if self_tank["ammo"] <= 1 and near_cell_dist <= 4 and time_left > 1200:
            safe_cell = self._find_cover_cell(my_cell, enemies)
            cx, cy = self.maze.centers[safe_cell]
            return cx, cy, "reload_kite", 230.0

        # 11. Multi-player FFA (3-5 tanks): avoid crossfire sandwiches, but DO third-party harvest!
        if num_enemies >= 2 and time_left > 2400 and not has_shield:
            close_enemies = sum(1 for e in enemies if self.maze.dist[my_cell][self.maze.cell_of(e.x, e.y)] <= 2)
            if close_enemies >= 2:
                flank = self._find_flank_cell(my_cell, enemies)
                cx, cy = self.maze.centers[flank]
                return cx, cy, "flank", 195.0

        # 12. Aggressive predator tempo, 1v1 reload-window press & relentless hunt!
        stale_ticks = tick - self.tracker.last_kill_tick
        endgame_push = time_left < 3600
        desperate_clock = time_left < 1800
        duel_stale = (num_enemies == 1 and stale_ticks > 300)
        enemy_low_ammo_push = (
            num_enemies == 1
            and prey.recent_shots >= 4
            and self_tank["ammo"] >= 4
            and prey.shield_ticks <= 20
            and prey.inferred_item not in ("laser", "guided")
        )
        high_tempo = desperate_clock or endgame_push or duel_stale or enemy_low_ammo_push
        if desperate_clock or (num_enemies == 1 and stale_ticks > 540) or (enemy_low_ammo_push and prey.recent_shots >= 5):
            desired_cells = 1
        else:
            desired_cells = 2 if num_enemies >= 2 else 1
        if desperate_clock:
            standoff = 52.0
        elif enemy_low_ammo_push or high_tempo:
            standoff = 68.0
        else:
            standoff = 88.0 if num_enemies == 1 else 112.0

        # Anti-stall watchdog
        if hypot(sx - self.anchor_x, sy - self.anchor_y) > 22.0 or tick - self.tracker.own_last_bullet_tick <= 12:
            self.anchor_x, self.anchor_y = sx, sy
            self.stall_ticks = 0
        else:
            self.stall_ticks += 1
        if self.stall_ticks >= 32 and tick > self.escape_until:
            ec = self.maze.cell_of(prey.x, prey.y)
            nxt = self.maze.next_hop[my_cell][ec]
            if nxt == my_cell or nxt == ec or self.maze.dead_depth[nxt] > 0:
                cands = [nb for nb in self.maze.neighbors[my_cell] if nb != ec and self.maze.dead_depth[nb] == 0]
                if not cands:
                    cands = [nb for nb in self.maze.neighbors[my_cell] if nb != ec]
                nxt = cands[0] if cands else my_cell
            self.escape_cell = nxt
            self.escape_until = tick + 42
            self.stall_ticks = 0
            self.anchor_x, self.anchor_y = sx, sy
        if tick <= self.escape_until and self.escape_cell >= 0:
            cx, cy = self.maze.centers[self.escape_cell]
            return cx, cy, "hunt", 80.0

        atk_c = self._find_tactical_attack_cell(
            my_cell, prey, enemies, desired_dist_cells=desired_cells, want_los=True
        )
        cx, cy = self.maze.centers[atk_c]
        return cx, cy, "hunt", standoff

    def _find_guided_escape_cell(self, my_cell: int, g_cell: int, enemies: list[EnemyTrack]) -> int:
        """Pick a non-dead-end loop cell separated by multiple 90° wall corners to bait 180 u/s missile!"""
        best_c = self.maze.dead_exit[my_cell] if self.maze.dead_depth[my_cell] > 0 else my_cell
        best_s = -1e9
        for c in range(self.maze.n):
            if self.maze.dead_depth[c] > 0:
                continue
            d_me = self.maze.dist[my_cell][c]
            if d_me == 0 or d_me > 6:
                continue
            d_g = self.maze.dist[g_cell][c]
            turns_from_g = self.maze.turns_between[g_cell][c]
            los_to_g = self.maze.cell_los[g_cell][c]
            min_ed = min((self.maze.dist[self.maze.cell_of(e.x, e.y)][c] for e in enemies), default=6)
            sc = (d_g * 28.0
                  + turns_from_g * 42.0
                  - (90.0 if los_to_g else 0.0)
                  - d_me * 11.0
                  + self.maze.degree[c] * 16.0
                  + min(4, min_ed) * 6.0)
            if sc > best_s:
                best_s = sc
                best_c = c
        return best_c

    def _find_cover_cell(self, my_cell: int, enemies: list[EnemyTrack]) -> int:
        best_c = self.maze.dead_exit[my_cell] if self.maze.dead_depth[my_cell] > 0 else my_cell
        best_s = -1e9
        for c in range(self.maze.n):
            if self.maze.dead_depth[c] > 0:
                continue
            d_me = self.maze.dist[my_cell][c]
            if d_me > 5:
                continue
            cx, cy = self.maze.centers[c]
            min_e_dist = min(self.maze.dist[self.maze.cell_of(e.x, e.y)][c] for e in enemies)
            exposed = any(self.walls.clear(cx, cy, e.x, e.y) for e in enemies)
            sc = (min(min_e_dist, 6) * 24.0 - d_me * 13.0
                  - (105.0 if exposed else 0.0)
                  + self.maze.degree[c] * 14.0)
            if sc > best_s:
                best_s = sc
                best_c = c
        return best_c

    def _find_flank_cell(self, my_cell: int, enemies: list[EnemyTrack]) -> int:
        """Pick a safe non-dead-end 2-4 cell third-party vantage point exposed to at most ONE enemy."""
        best_c = self.maze.dead_exit[my_cell] if self.maze.dead_depth[my_cell] > 0 else my_cell
        best_s = -1e9
        for c in range(self.maze.n):
            if self.maze.dead_depth[c] > 0:
                continue
            d_me = self.maze.dist[my_cell][c]
            if d_me > 5:
                continue
            cx, cy = self.maze.centers[c]
            min_ed = min(self.maze.dist[self.maze.cell_of(e.x, e.y)][c] for e in enemies)
            exposed_cnt = sum(1 for e in enemies if self.walls.clear(cx, cy, e.x, e.y))
            exp_pen = 0.0 if exposed_cnt <= 1 else (exposed_cnt - 1) * 80.0
            sc = (-abs(min_ed - 3.0) * 22.0 - d_me * 11.0
                  - exp_pen
                  + self.maze.degree[c] * 14.0)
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
    ) -> tuple[int, int, bool, int, float]:
        """Run 56-primitive exact-physics rollouts over 40 ticks.
        Returns (move, turn, imminent_hit, best_hit_tick, best_min_clearance)."""
        sx, sy, sa = float(self_tank["x"]), float(self_tank["y"]), float(self_tank["angle"])
        tick = obs["tick"]
        shielded = self_tank["shield_ticks"] > 6
        held_item = self_tank["item"]

        tx, ty, mode, standoff = self.choose_objective(obs, self_tank, enemies, shot_plan, own_guided)
        in_buffer = (mode == "survive_buffer")
        goal_cell = self.maze.cell_of(tx, ty)
        start_path_dist = 0.0 if in_buffer else self.maze.path_dist_to_goal(sx, sy, tx, ty, goal_cell)
        if in_buffer:
            wx, wy, start_wp_dist, wp_angle = sx, sy, 0.0, sa
        else:
            wx, wy = self.maze.next_waypoint(
                sx, sy, tx, ty,
                clearance=self.tank_r + 3.0,
                blocked_costs=None,
            )
            start_wp_dist = hypot(wx - sx, wy - sy)
            wp_angle = atan2(wy - sy, wx - sx) if start_wp_dist > 1.0 else sa

        horizon = 38
        horizon_s = horizon * self.dt
        local_segs: list[tuple[float, float, float, float, float, float, float, float, float, float]] = []
        for seg in self.tracker.bullet_segs:
            if not seg.can_hit_self or seg.t0 > horizon_s + 0.06:
                continue
            mx = seg.x0 + seg.dx * 0.5
            my = seg.y0 + seg.dy * 0.5
            half_len = hypot(seg.dx, seg.dy) * 0.5
            if hypot(mx - sx, my - sy) <= half_len + 235.0:
                inv_dur = 1.0 / max(EPS, seg.t1 - seg.t0)
                local_segs.append((seg.t0, seg.t1, seg.x0, seg.y0, seg.dx, seg.dy, seg.vx, seg.vy, inv_dur, seg.radius))

        near_bursts = [b for b in self.tracker.active_bursts if hypot(b["x"] - sx, b["y"] - sy) <= 245.0]
        enemy_guided = [g for g in self.tracker.enemy_guided if hypot(g["x"] - sx, g["y"] - sy) <= 300.0]

        near_enemies: list[tuple[EnemyTrack, bool, float, float]] = []
        for e in enemies:
            d = hypot(e.x - sx, e.y - sy)
            if d < 460.0:
                has_los = self.walls.clear(sx, sy, e.x, e.y)
                near_enemies.append((e, has_los, cos(e.angle), sin(e.angle)))

        # Primary threat for "以退为进" (reverse-kite) barrel orientation!
        kite_target: EnemyTrack | None = None
        kite_target_ang: float | None = None
        if near_enemies:
            los_enemies = [e for e, hl, _, _ in near_enemies if hl]
            pool = los_enemies if los_enemies else [e for e, _, _, _ in near_enemies]
            kite_target = min(pool, key=lambda e: hypot(e.x - sx, e.y - sy))
            if hypot(kite_target.x - sx, kite_target.y - sy) < 340.0:
                kite_target_ang = atan2(kite_target.y - sy, kite_target.x - sx)

        local_barrels = [b for b in self.tracker.enemy_barrel_segs if b.bounces >= 1 or b.is_laser]
        is_duel = (len(enemies) == 1)
        under_fire = bool(local_segs) or bool(enemy_guided) or bool(near_bursts)

        walls = self.walls
        dt = self.dt
        tank_r = self.tank_r
        warn_r = self.hit_r + 14.5

        warn_detect_r2 = (warn_r + 22.0) ** 2
        threat_under_fire = bool(enemy_guided) or bool(near_bursts) or any(
            point_seg_dist_sq(sx, sy, s_x0, s_y0, s_x0 + s_dx, s_y0 + s_dy) <= warn_detect_r2
            for _, _, s_x0, s_y0, s_dx, s_dy, _, _, _, _ in local_segs
        )

        best_score = -1e18
        best_action = (0, 0)
        best_hit_tick = -1
        best_clearance = 99.0
        all_hit_soon = True

        want_aim = (
            not in_buffer
            and shot_plan is not None
            and not shot_plan.fire_now
            and abs(shot_plan.angle_err) >= self.ballistics.d_ang * 0.65
            and shot_plan.score > (42.0 if shot_plan.kind == "bullet" else 85.0)
        )
        commit_kill_aim = (
            want_aim
            and shot_plan is not None
            and not threat_under_fire
            and mode not in ("box", "flee_guided", "escape_dead_end", "evade_laser", "evade_burst")
            and (
                shot_plan.kind in ("laser", "burst")
                or (
                    shot_plan.tti <= 0.72
                    and abs(shot_plan.angle_err) <= self.ballistics.d_ang * 7.5
                    and shot_plan.bounces <= 1
                )
            )
        )
        guided_launch_target_ang: float | None = None
        if (not in_buffer and held_item == "guided" and own_guided is None and enemies
                and not self.ballistics.guided_autopilot.can_launch(sx, sy, sa, enemies)):
            guided_launch_target_ang = self.ballistics.guided_autopilot.best_launch_angle(sx, sy, sa, enemies)

        goal_deadband = 4.0 if mode == "box" else 18.0
        eff_start_dist = start_path_dist if start_path_dist > goal_deadband else goal_deadband

        min_enemy_euclid = min((hypot(e.x - sx, e.y - sy) for e in enemies), default=9999.0)
        ammo_cur = int(self_tank["ammo"])
        own_close = self.tracker.own_close_bullets
        enemy_map = {e.id: e for e in enemies}
        can_snap_bullet = (
            not in_buffer and held_item is None and own_guided is None
            and not self_tank["fire_latched"] and ammo_cur > 0
            and min_enemy_euclid <= 460.0
        )
        snap_cache: dict[tuple[int, int], float] = {}

        for idx, (m1, t1, k1, m2, t2) in enumerate(ROLLOUT_PRIMITIVES):
            if idx >= 15 and perf_counter() > deadline:
                break
            if not under_fire and not in_buffer and m1 != 0 and m2 == -m1:
                continue
            x, y, a = sx, sy, sa
            first_hit_tick = 999
            min_bullet_clearance = 99.0
            early_bullet_clearance = 99.0
            burst_zone_pen = 0.0
            wall_snags = 0
            min_wall_d = 99.0
            muzzle_zone_pen = 0.0
            min_path_dist = eff_start_dist
            dist_at_early = eff_start_dist
            reached_goal = in_buffer or (start_path_dist <= goal_deadband + 2.0)
            step_t = 0.0

            t_idx = 0
            while t_idx < horizon:
                step_ticks = 1 if t_idx < 18 else 2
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
                    if frac < 0.85 and mv != 0 and (t_idx < 6 or not reached_goal):
                        wall_snags += step_ticks
                    dx *= frac
                    dy *= frac
                nx = x + dx
                ny = y + dy
                t_end = step_t + sub_dt

                # 1. Exact bullet / burst / friendly-fire frag sweep over [step_t, t_end]
                if local_segs:
                    inv_sub = 1.0 / sub_dt
                    tvx = dx * inv_sub
                    tvy = dy * inv_sub
                    for s_t0, s_t1, s_x0, s_y0, s_dx, s_dy, s_vx, s_vy, s_inv, s_pr in local_segs:
                        if s_t1 < step_t - EPS or s_t0 > t_end + EPS:
                            continue
                        ov0 = step_t if step_t > s_t0 else s_t0
                        ov1 = t_end if t_end < s_t1 else s_t1
                        ov_dt = ov1 - ov0
                        if ov_dt <= EPS:
                            continue
                        u0 = (ov0 - step_t) * inv_sub
                        tx0 = x + dx * u0
                        ty0 = y + dy * u0
                        bu = (ov0 - s_t0) * s_inv
                        bx0 = s_x0 + s_dx * bu
                        by0 = s_y0 + s_dy * bu
                        rdx = (s_vx - tvx) * ov_dt
                        rdy = (s_vy - tvy) * ov_dt
                        len2 = rdx * rdx + rdy * rdy
                        if len2 <= EPS:
                            ex_d = tx0 - bx0
                            ey_d = ty0 - by0
                        else:
                            proj_u = ((tx0 - bx0) * rdx + (ty0 - by0) * rdy) / len2
                            if proj_u < 0.0:
                                proj_u = 0.0
                            elif proj_u > 1.0:
                                proj_u = 1.0
                            ex_d = bx0 + proj_u * rdx - tx0
                            ey_d = by0 + proj_u * rdy - ty0
                        d2 = ex_d * ex_d + ey_d * ey_d
                        lr = tank_r + s_pr + 1.8
                        if d2 <= lr * lr:
                            ht = t_idx + int((ov0 - step_t) * self.tps)
                            if ht < first_hit_tick:
                                first_hit_tick = ht
                            min_bullet_clearance = 0.0
                            if t_idx < 16:
                                early_bullet_clearance = 0.0
                        else:
                            if d2 < min_bullet_clearance * min_bullet_clearance:
                                min_bullet_clearance = sqrt(d2)
                            if t_idx < 16 and d2 < early_bullet_clearance * early_bullet_clearance:
                                early_bullet_clearance = sqrt(d2)

                # 2. Active Burst Bomb blast-zone avoidance (duck behind walls to block 16 frags!)
                if near_bursts and t_idx in (3, 9, 17, 27) and not shielded:
                    for b in near_bursts:
                        bx_p = float(b["x"]) + float(b["vx"]) * t_end
                        by_p = float(b["y"]) + float(b["vy"]) * t_end
                        bd = hypot(nx - bx_p, ny - by_p)
                        if bd < 185.0 and walls.clear(nx, ny, float(b["x"]), float(b["y"])):
                            is_enemy_b = (int(b["owner_id"]) != self.self_id)
                            urg = 2.2 if int(b["life_ticks"]) <= 42 else (1.5 if is_enemy_b else 0.9)
                            burst_zone_pen += (185.0 - bd) * 2.5 * urg

                # 3. Enemy cruise guided missile threat
                if enemy_guided:
                    for g in enemy_guided:
                        ga = float(g.get("angle", 0.0))
                        gvx = cos(ga) * self.guided_speed
                        gvy = sin(ga) * self.guided_speed
                        gx_p = g["x"] + gvx * t_end
                        gy_p = g["y"] + gvy * t_end
                        gd = hypot(nx - gx_p, ny - gy_p)
                        chase_r = self.hit_r + 8.0 + min(46.0, t_end * 105.0)
                        if gd < chase_r and walls.clear(nx, ny, g["x"], g["y"]):
                            if gd < self.hit_r + 7.0 and t_idx < first_hit_tick:
                                first_hit_tick = t_idx
                            elif gd < min_bullet_clearance:
                                min_bullet_clearance = gd * 0.72

                # 4. Angle-aware muzzle zone & barrel rays (fearless when enemy barrel is turned away!)
                if near_enemies and t_idx in (2, 7, 14, 24) and not shielded:
                    for e, has_los, bdx, bdy in near_enemies:
                        if e.has_guided_active or e.has_burst_active:
                            continue
                        ex_p = e.x + e.vx * t_end
                        ey_p = e.y + e.vy * t_end
                        de = hypot(nx - ex_p, ny - ey_p)
                        rx = nx - ex_p
                        ry = ny - ey_p
                        proj = rx * bdx + ry * bdy
                        facing_me = (proj > 0.0 and abs(rx * bdy - ry * bdx) < max(24.0, de * 0.42))
                        if de < 78.0 and walls.clear(nx, ny, e.x, e.y):
                            danger_scale = 1.0 if facing_me else 0.25
                            if de < 50.0:
                                muzzle_zone_pen += (50.0 - de) * 24.0 * danger_scale
                            else:
                                muzzle_zone_pen += (78.0 - de) * 4.0 * danger_scale
                        if has_los:
                            enemy_laser = (e.inferred_item == "laser")
                            ray_range = 420.0 if enemy_laser else (245.0 if is_duel else 220.0)
                            if de < ray_range and proj > 0.0:
                                perp = abs(rx * bdy - ry * bdx)
                                ray_w = tank_r + 12.0
                                if perp < ray_w and (t_idx < 7 or walls.clear(nx, ny, e.x, e.y)):
                                    weight = 0.45 + 0.55 * (ray_range - de) / ray_range
                                    if enemy_laser:
                                        muzzle_zone_pen += (ray_w - perp) * 18.0 * weight
                                    else:
                                        box_scale = 0.55 if (mode == "box" and de > 120.0) else 1.0
                                        muzzle_zone_pen += (ray_w - perp) * (7.2 if is_duel else 5.5) * weight * box_scale
                    if local_barrels and t_idx in (1, 3, 7, 14):
                        for br in local_barrels:
                            if not br.is_laser and t_idx in (1, 3):
                                continue
                            bd2 = point_seg_dist_sq(nx, ny, br.x0, br.y0, br.x0 + br.dx, br.y0 + br.dy)
                            rad_br = (tank_r + 12.0) if br.is_laser else (tank_r + 9.0)
                            if bd2 < rad_br * rad_br:
                                bd = sqrt(bd2)
                                if br.is_laser:
                                    mult = 42.0 if t_idx <= 3 else 22.0
                                    muzzle_zone_pen += (rad_br - bd) * mult
                                else:
                                    muzzle_zone_pen += (rad_br - bd) * (2.2 if is_duel else 1.6)

                if t_idx in (3, 10, 20, 32) and (t_idx <= 4 or not reached_goal):
                    wd = walls.min_wall_dist(nx, ny)
                    if wd < min_wall_d:
                        min_wall_d = wd

                if not in_buffer and (t_idx in (6, 12, 18, 26, 34) or t_idx + step_ticks >= horizon):
                    pd = self.maze.path_dist_to_goal(nx, ny, tx, ty, goal_cell)
                    if pd <= goal_deadband + 2.0:
                        reached_goal = True
                    eff_pd = pd if pd > goal_deadband else goal_deadband
                    if eff_pd < min_path_dist:
                        min_path_dist = eff_pd
                    if t_idx == 12:
                        dist_at_early = eff_pd

                x, y = nx, ny
                step_t = t_end
                t_idx += step_ticks

            if first_hit_tick > 6:
                all_hit_soon = False
            if first_hit_tick > best_hit_tick:
                best_hit_tick = first_hit_tick

            # --- Score rollout ---
            score = -burst_zone_pen

            # A. Survival (absolute top priority!)
            if first_hit_tick < 999:
                hit_pen = 5200.0 if not shielded else 460.0
                score -= hit_pen - first_hit_tick * (88.0 if not shielded else 10.0)
            if min_bullet_clearance < warn_r:
                score -= (warn_r - min_bullet_clearance) * ((28.0 if in_buffer else 17.0) if not shielded else 3.0)
            elif in_buffer:
                score += min(min_bullet_clearance, 90.0) * 3.5
            if early_bullet_clearance < warn_r and not shielded:
                score -= (warn_r - early_bullet_clearance) * (16.0 if in_buffer else 10.5)
            score -= muzzle_zone_pen

            if in_buffer:
                score -= wall_snags * 18.0
                if min_wall_d < tank_r + 4.0:
                    score -= (tank_r + 4.0 - min_wall_d) * 9.0
                if m1 == self.last_move and t1 == self.last_turn:
                    score += 2.0
                if score > best_score:
                    best_score = score
                    best_action = (m1, t1)
                    best_clearance = min_bullet_clearance
                continue

            # B. Enemy burst shell & guided missile cover breaking!
            for b in near_bursts:
                if not walls.clear(x, y, float(b["x"]), float(b["y"])):
                    score += 125.0
                else:
                    score += (hypot(x - b["x"], y - b["y"]) - hypot(sx - b["x"], sy - b["y"])) * 2.4
            for g in enemy_guided:
                d_after = hypot(x - g["x"], y - g["y"])
                d_before = hypot(sx - g["x"], sy - g["y"])
                score += (d_after - d_before) * 4.5
                if not walls.clear(x, y, g["x"], g["y"]):
                    score += 95.0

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
                        score += 135.0
                    elif mode in ("cover", "reload_kite", "flee_guided", "evade_burst") or under_fire:
                        score += 48.0
                else:
                    d_e = hypot(x - e.x, y - e.y)
                    if e_aim_err < 0.24 and not e.has_guided_active and not e.has_burst_active:
                        if enemy_has_laser:
                            score -= 75.0
                        elif d_e < 160.0:
                            score -= 22.0
                    if mode in ("hunt", "laser_hunt", "burst_hunt", "flank") and d_e < standoff and not shielded:
                        score -= (standoff - d_e) * 0.90

            # D. Time-discounted MPC navigation progress + Reverse-Kite ("以退为进") orientation!
            early_prog = eff_start_dist - dist_at_early
            best_prog = eff_start_dist - min_path_dist
            progress = 0.55 * early_prog + 0.75 * best_prog
            nav_w = (3.9 if mode in ("box", "flee_guided", "escape_dead_end", "evade_burst")
                     else (2.9 if mode in ("evade_laser", "kite_shield", "cover", "reload_kite", "aggressive", "stage_box")
                           else (2.3 if mode in ("box_ambush", "burst_hunt") else 2.2)))
            if commit_kill_aim:
                nav_w *= 0.42
            score += progress * nav_w
            if any(e.inferred_item == "laser" for e in enemies) and m1 == 0:
                score -= 220.0

            if start_wp_dist > 20.0 and not reached_goal and not commit_kill_aim:
                a_nav = (sa + t1 * self.turn_speed * dt * min(5, k1)) % tau
                err_fwd = abs(angle_diff(wp_angle, a_nav))
                err_rev = abs(angle_diff((wp_angle + pi) % tau, a_nav))
                # If retreating/kiting with a close threat, prefer reversing with barrel facing enemy!
                if kite_target_ang is not None and held_item is None and ammo_cur >= 2:
                    kite_err_fwd = abs(angle_diff(kite_target_ang, wp_angle))
                    kite_err_rev = abs(angle_diff(kite_target_ang, (wp_angle + pi) % tau))
                    if kite_err_rev + 0.35 < kite_err_fwd:
                        err_rev -= 0.25
                score -= (err_fwd if err_fwd < err_rev else err_rev) * (17.0 if mode == "box" else 12.0)

            # D2. Explicit "以退为进" Reverse-Kite Bonus: reversing away while keeping muzzle aimed at threat!
            if (kite_target is not None and kite_target_ang is not None
                    and first_hit_tick == 999 and held_item is None and ammo_cur >= 2
                    and (under_fire or mode in ("cover", "flank", "reload_kite", "kite_shield", "evade_burst"))):
                if m1 == -1:
                    d_now = hypot(sx - kite_target.x, sy - kite_target.y)
                    d_end = hypot(x - kite_target.x, y - kite_target.y)
                    if d_end > d_now + 8.0:
                        a_early = (sa + t1 * self.turn_speed * dt * min(5, k1)) % tau
                        k_err = abs(angle_diff(kite_target_ang, a_early))
                        if k_err < 0.75:
                            score += (0.75 - k_err) * 58.0

            # E. Aggressive Parallel Aim-While-Dodging (never freeze against enemy fire!)
            in_enemy_crosshair = (muzzle_zone_pen >= 120.0)
            grazing_bullet = (not shielded and min_bullet_clearance < self.hit_r + 6.0)
            if want_aim and shot_plan is not None and first_hit_tick == 999:
                a_early = (sa + t1 * self.turn_speed * dt * min(6, k1)) % tau
                aim_gain = abs(shot_plan.angle_err) - abs(angle_diff(shot_plan.angle, a_early))
                if grazing_bullet:
                    score += aim_gain * 45.0
                elif threat_under_fire or in_enemy_crosshair:
                    score += aim_gain * 95.0
                elif commit_kill_aim:
                    if shot_plan.kind in ("laser", "burst"):
                        score += aim_gain * 265.0
                        if shot_plan.recommended_turn != 0 and t1 == shot_plan.recommended_turn:
                            score += 65.0
                    else:
                        score += aim_gain * 255.0
                        if shot_plan.recommended_turn != 0 and t1 == shot_plan.recommended_turn:
                            score += 46.0
                elif shot_plan.kind in ("laser", "burst"):
                    score += aim_gain * 225.0
                    if shot_plan.recommended_turn != 0 and t1 == shot_plan.recommended_turn:
                        score += 48.0
                elif start_path_dist <= 60.0 and shot_plan.score >= 125.0:
                    score += aim_gain * 150.0
                elif mode != "box" and shot_plan.score >= 145.0:
                    score += aim_gain * 85.0
                if m1 == 0 and (threat_under_fire or in_enemy_crosshair):
                    score -= 38.0

            # E2. Fast Clearance-Gated Post-Move Snap-Shot Coupling (Fire-While-Dodging & Retreating!)
            if can_snap_bullet and first_hit_tick == 999:
                key_act = (m1, t1)
                snap_b = snap_cache.get(key_act)
                if snap_b is None:
                    a1, vx1, vy1 = self.ballistics.steer(sa, m1, t1)
                    dx1, dy1 = vx1 * dt, vy1 * dt
                    w1 = walls.sweep(sx, sy, dx1, dy1, tank_r)
                    sp1 = w1[0] if w1 is not None else 1.0
                    px1, py1 = sx + dx1 * sp1, sy + dy1 * sp1
                    snap_max_t = 0.72 if ammo_cur <= 2 else 1.15
                    snap_max_b = 1 if (ammo_cur <= 2 or own_close >= 2) else 2
                    eid_s, bnc_s, tti_s, hself_s, _ = self.ballistics.trace_bullet_vs_tanks(
                        px1, py1, a1, (px1 + vx1 * 0.22, py1 + vy1 * 0.22), enemies,
                        max_time=snap_max_t, max_bounces=snap_max_b, predict_enemy=True, vel_scale=1.0,
                    )
                    snap_ok = False
                    if eid_s != -1 and not hself_s and self.ballistics.is_shot_self_safe(px1, py1, vx1, vy1, a1):
                        e_hit = enemy_map.get(eid_s)
                        if e_hit is not None:
                            t_dist = hypot(e_hit.x - px1, e_hit.y - py1)
                            t_trap = self.maze.dead_depth[self.maze.cell_of(e_hit.x, e_hit.y)] > 0
                            if not (e_hit.shield_ticks > 25 and ammo_cur <= 2):
                                if self.tracker.is_shot_spaced(tick, a1, t_dist, t_trap):
                                    snap_ok = True
                    if snap_ok:
                        snap_b = max(0.0, 155.0 - tti_s * 76.0 - bnc_s * 20.0)
                    else:
                        snap_b = 0.0
                    snap_cache[key_act] = snap_b
                score += (snap_b * 0.55) if grazing_bullet else snap_b

            # F. Proactive guided missile launch-lane turning!
            if guided_launch_target_ang is not None and first_hit_tick == 999:
                a_early = (sa + t1 * self.turn_speed * dt * min(6, k1)) % tau
                l_gain = abs(angle_diff(guided_launch_target_ang, sa)) - abs(angle_diff(guided_launch_target_ang, a_early))
                score += l_gain * 210.0

            # G. Wall-snag, STRICT anti-dead-end trap & micro-corner pin protection!
            score -= wall_snags * 19.0
            if min_wall_d < tank_r + 3.5:
                score -= (tank_r + 3.5 - min_wall_d) * 7.5

            end_cell = self.maze.cell_of(x, y)
            end_dd = self.maze.dead_depth[end_cell]
            if end_dd > 0 and mode != "box":
                near_danger = under_fire or (min_enemy_euclid < 260.0)
                score -= end_dd * (320.0 if near_danger else 155.0)
                exit_c = self.maze.dead_exit[end_cell]
                if any(self.maze.dist[self.maze.cell_of(e.x, e.y)][exit_c] <= 2 for e in enemies):
                    score -= 400.0
            else:
                if self.maze.degree[end_cell] >= 3:
                    score += 14.0
                if (under_fire or min_enemy_euclid < 220.0) and min_wall_d < tank_r + 10.0:
                    open_axes = 0
                    for odx, ody in ((36.0, 0.0), (-36.0, 0.0), (0.0, 36.0), (0.0, -36.0)):
                        if walls.sweep(x, y, odx, ody, tank_r) is None:
                            open_axes += 1
                    if open_axes <= 1:
                        score -= 80.0

            # H. Anti-jitter hysteresis
            if m1 == self.last_move and t1 == self.last_turn:
                score += 2.2

            if score > best_score:
                best_score = score
                best_action = (m1, t1)
                best_clearance = min_bullet_clearance

        self.last_move, self.last_turn = best_action
        return best_action[0], best_action[1], all_hit_soon, best_hit_tick, best_clearance


# =============================================================================
# 7. Master Gemini v3 Controller
# =============================================================================

class GeminiBot:
    """Top-level autonomous championship controller for Ruleset v0.14."""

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

    def _is_action_immediately_safe(self, sx: float, sy: float, sa: float, mv: int, tn: int, tick: int) -> bool:
        """10-tick bullet/burst/frag safety guard before overriding motion for instant laser kill."""
        x, y, a = sx, sy, sa
        dt = self.dt
        for k in range(10):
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
                lr = self.tank_r + seg.radius + 2.4
                if point_seg_dist_sq(nx, ny, bx, by, bx + seg.vx * dt, by + seg.vy * dt) <= lr * lr:
                    return False
            x, y = nx, ny
        return True

    def _should_fire_guided(self, enemies: list[EnemyTrack], post_self: dict, imminent_hit: bool) -> bool:
        if imminent_hit or not enemies:
            return False
        return self.ballistics.guided_autopilot.can_launch(
            post_self["x"], post_self["y"], post_self["angle"], enemies
        )

    def _should_activate_shield(
        self, obs: dict, self_tank: dict, enemies: list[EnemyTrack],
        post_self: dict, imminent_hit: bool, best_hit_tick: int, best_clearance: float,
    ) -> bool:
        if self_tank["shield_ticks"] > 0:
            return False
        if not enemies:
            return (best_hit_tick < 65) or (best_clearance < 40.0) or bool(self.tracker.bullet_segs) or bool(self.tracker.active_bursts)
        if imminent_hit or best_hit_tick <= 14:
            return True
        psx, psy = post_self["x"], post_self["y"]
        my_cell = self.maze.cell_of(psx, psy)
        if any(hypot(g["x"] - psx, g["y"] - psy) < 195.0 for g in self.tracker.enemy_guided):
            return True
        if any(hypot(b["x"] - psx, b["y"] - psy) < 130.0 and self.walls.clear(psx, psy, b["x"], b["y"])
               for b in self.tracker.enemy_bursts):
            return True
        if any(e.inferred_item == "laser" and self.walls.clear(psx, psy, e.x, e.y) for e in enemies):
            return True
        min_cell_d = min(self.maze.dist[my_cell][self.maze.cell_of(e.x, e.y)] for e in enemies)
        min_euclid = min(hypot(e.x - psx, e.y - psy) for e in enemies)
        has_los_any = any(self.walls.clear(psx, psy, e.x, e.y) for e in enemies)
        if min_euclid < 185.0 and has_los_any:
            return True
        if min_cell_d <= 2 and min_euclid < 225.0:
            return True
        held_for = obs["tick"] - self.tracker.own_item_held_since
        if held_for > 110 and min_cell_d <= 3:
            return True
        return False

    def decide(self, obs: dict) -> dict:
        t_start = perf_counter()
        ballistics_deadline = t_start + 0.0085
        motion_deadline = t_start + 0.0320

        try:
            self_tank = next((t for t in obs["tanks"] if t["id"] == self.self_id), None)
            if self_tank is None:
                return {"move": 0, "turn": 0, "fire": False, "hold_ticks": 1, "missile_move": 0, "missile_turn": 0}

            self.tracker.update(obs, self_tank)
            enemies = list(self.tracker.enemies.values())
            own_guided = obs.get("guided_projectile")
            own_burst = obs.get("burst_projectile")
            if own_burst is None:
                own_burst = next((p for p in self.tracker.active_bursts if p["owner_id"] == self.self_id), None)
            tick = obs["tick"]

            # 1. Independent cruise guided missile autopilot
            m_move, m_turn = (0, 0)
            if own_guided is not None and enemies:
                m_move, m_turn = self.ballistics.pilot_guided(own_guided, enemies)

            held_item = self_tank["item"]
            item_ready = (self_tank["item_cooldown_ticks"] == 0)
            latched = bool(self_tank["fire_latched"])
            can_trigger = (not latched) and (own_guided is None)

            # 2. INSTANT SAME-TICK LASER KILL OVERRIDE (only when own_burst is not occupying trigger!)
            if own_burst is None and held_item == "laser" and item_ready and can_trigger and enemies:
                urgent = (obs["time_left_ticks"] < 1500)
                instant = self.ballistics.find_instant_laser_action(self_tank, obs["tanks"], enemies, urgent=urgent)
                if instant is not None:
                    imv, itn, _ = instant
                    if (self_tank["shield_ticks"] > 2
                            or self._is_action_immediately_safe(
                                self_tank["x"], self_tank["y"], self_tank["angle"], imv, itn, tick
                            )):
                        self.planner.last_move, self.planner.last_turn = imv, itn
                        return {
                            "move": imv, "turn": itn, "fire": True,
                            "hold_ticks": 1, "missile_move": m_move, "missile_turn": m_turn,
                        }

            # 3. Compute optimal weapon plan (only when enemies exist!)
            shot_plan: ShotPlan | None = None
            if enemies and own_burst is None:
                if held_item == "laser" and item_ready:
                    shot_plan = self.ballistics.find_discrete_laser_plan(
                        self_tank, obs["tanks"], enemies, ballistics_deadline
                    )
                elif held_item == "burst" and item_ready:
                    shot_plan = self.ballistics.find_best_burst_shot(
                        self_tank, enemies, ballistics_deadline
                    )
                elif held_item is None and self_tank["ammo"] > 0:
                    shot_plan = self.ballistics.find_best_bullet_shot(
                        self_tank, enemies, self.tracker, int(self_tank["ammo"]),
                        len(obs["tanks"]), int(obs["time_left_ticks"]), obs["boxes"], ballistics_deadline
                    )

            # 4. Run 56-primitive x 38-tick exact-physics motion rollout planner (with Reverse-Kite & Snap-Shot!)
            move, turn, imminent_hit, best_hit_tick, best_clearance = self.planner.evaluate_and_choose(
                obs, self_tank, enemies, shot_plan, own_guided, motion_deadline
            )

            # 5. Exact post-move firing / manual burst detonation / item decision
            fire = False
            if can_trigger:
                post_tanks = self._predict_post_move_tanks(obs, move, turn)
                post_self = next(t for t in post_tanks if t["id"] == self.self_id)

                if own_burst is not None:
                    # Trigger is dedicated to manual Burst Bomb detonation while own_burst is in flight!
                    if enemies:
                        post_self_full = {
                            **self_tank, "x": post_self["x"], "y": post_self["y"], "angle": post_self["angle"],
                            "vx": cos(post_self["angle"]) * (move * self.ballistics.fwd_speed),
                            "vy": sin(post_self["angle"]) * (move * self.ballistics.fwd_speed),
                        }
                        if self.ballistics.should_detonate_burst(own_burst, post_self_full, enemies):
                            fire = True

                elif held_item == "shield":
                    if item_ready and self._should_activate_shield(
                        obs, self_tank, enemies, post_self, imminent_hit, best_hit_tick, best_clearance
                    ):
                        fire = True

                elif held_item == "laser" and enemies:
                    if item_ready:
                        hits, _, _, hit_self = self.ballistics.trace_laser(
                            post_self["x"], post_self["y"], post_self["angle"], post_tanks
                        )
                        if hits and not hit_self and any(tid != self.self_id for tid in hits):
                            enemy_map = {e.id: e for e in enemies}
                            enemy_hits = [tid for tid in hits if tid != self.self_id]
                            unshielded = any(tid in enemy_map and enemy_map[tid].shield_ticks == 0 for tid in enemy_hits)
                            if unshielded or imminent_hit or not any(e.shield_ticks == 0 for e in enemies):
                                fire = True

                elif held_item == "burst" and enemies:
                    if item_ready:
                        sc_b, eid_b, _, _ = self.ballistics.eval_burst_launch(
                            post_self["x"], post_self["y"], post_self["angle"], enemies
                        )
                        held_for = tick - self.tracker.own_item_held_since
                        if sc_b >= 42.0 or (held_for > 125 and sc_b > -55.0):
                            fire = True

                elif held_item == "guided" and enemies:
                    if item_ready and self._should_fire_guided(enemies, post_self, imminent_hit):
                        fire = True
                        m_move, m_turn = 1, self.ballistics.guided_autopilot.launch_turn(
                            post_self["x"], post_self["y"], post_self["angle"], enemies
                        )

                elif held_item is None and self_tank["ammo"] > 0 and enemies:
                    psx, psy, psa = post_self["x"], post_self["y"], post_self["angle"]
                    svx = cos(psa) * (move * self.ballistics.fwd_speed)
                    svy = sin(psa) * (move * self.ballistics.fwd_speed)
                    sf_pos = (psx + svx * 0.22, psy + svy * 0.22)
                    ammo = int(self_tank["ammo"])
                    recent_shot = (tick - self.tracker.own_last_bullet_tick) <= 14
                    desperation = imminent_hit and (self_tank["shield_ticks"] == 0)
                    pad = 12.0 if (ammo >= 4 and recent_shot) else (10.0 if desperation else 0.0)

                    if desperation:
                        eid_d, _, _, _, _ = self.ballistics.trace_bullet_vs_tanks(
                            psx, psy, psa, sf_pos, enemies,
                            max_time=1.4, max_bounces=3, predict_enemy=True,
                            eff_radius_pad=pad, allow_self_risk=True,
                        )
                        if eid_d != -1 and self.ballistics.is_shot_self_safe(psx, psy, svx, svy, psa, horizon=0.28):
                            fire = True
                            self.tracker.own_last_bullet_tick = tick
                            self.tracker.own_last_shot_angle = psa
                            self.tracker.own_last_shot_target = eid_d
                            self.tracker.own_volley_index += 1
                    else:
                        enemy_map = {e.id: e for e in enemies}
                        own_close = self.tracker.own_close_bullets
                        max_t = 0.72 if ammo <= 2 else (1.85 if ammo >= 4 else 1.35)
                        max_b = 1 if (ammo <= 2 or own_close >= 2) else (3 if ammo >= 5 else 2)
                        eid, bnc, tti, hits_self, _ = self.ballistics.trace_bullet_vs_tanks(
                            psx, psy, psa, sf_pos, enemies,
                            max_time=max_t,
                            max_bounces=max_b,
                            predict_enemy=True,
                            eff_radius_pad=pad,
                            vel_scale=1.0,
                        )
                        if eid == -1 and not hits_self:
                            eid, bnc, tti, hits_self, _ = self.ballistics.trace_bullet_vs_tanks(
                                psx, psy, psa, sf_pos, enemies,
                                max_time=min(max_t, 1.15),
                                max_bounces=min(max_b, 2),
                                predict_enemy=True,
                                eff_radius_pad=pad,
                                vel_scale=0.45,
                            )
                        if eid != -1 and not hits_self and self.ballistics.is_shot_self_safe(psx, psy, svx, svy, psa):
                            e_hit = enemy_map.get(eid)
                            t_dist = hypot(e_hit.x - psx, e_hit.y - psy) if e_hit is not None else 999.0
                            t_trap = (self.maze.dead_depth[self.maze.cell_of(e_hit.x, e_hit.y)] > 0) if e_hit is not None else False
                            shield_ok = (
                                e_hit is None or e_hit.shield_ticks <= 25
                                or ammo >= 5 or (ammo >= 3 and t_dist >= 140.0)
                            )
                            ammo_ok = (tti <= 0.68 and bnc <= 1) if ammo <= 2 else (ammo >= 4 or tti <= 1.25 or bnc <= 1)
                            if shield_ok and ammo_ok and self.tracker.is_shot_spaced(tick, psa, t_dist, t_trap):
                                fire = True
                                self.tracker.own_last_bullet_tick = tick
                                self.tracker.own_last_shot_angle = psa
                                self.tracker.own_last_shot_target = eid
                                self.tracker.own_volley_index += 1

                        # Parallel Counter-Fire & Retreat Suppression ("以退为进" 反打压制!)
                        if not fire and ammo >= 3:
                            # Check current-pose hit OR wider pressure corridor when retreating/under pressure!
                            retreating = (move == -1)
                            fb_pad = 11.0 if (retreating and ammo >= 4) else (7.0 if ammo >= 5 else 2.0)
                            fb_max_b = 1 if own_close >= 2 else (2 if ammo >= 4 else 1)
                            fb_max_t = 1.20 if ammo >= 4 else 0.82
                            eid2, bnc2, tti2, hits_self2, _ = self.ballistics.trace_bullet_vs_tanks(
                                psx, psy, psa, sf_pos, enemies,
                                max_time=fb_max_t,
                                max_bounces=fb_max_b,
                                predict_enemy=False,
                                eff_radius_pad=fb_pad,
                            )
                            if (eid2 != -1 and not hits_self2
                                    and self.ballistics.is_shot_self_safe(psx, psy, svx, svy, psa)):
                                e_hit2 = enemy_map.get(eid2)
                                if e_hit2 is not None:
                                    t_dist2 = hypot(e_hit2.x - psx, e_hit2.y - psy)
                                    t_trap2 = self.maze.dead_depth[self.maze.cell_of(e_hit2.x, e_hit2.y)] > 0
                                    shield_ok2 = (e_hit2.shield_ticks <= 25 or ammo >= 5 or t_dist2 >= 140.0)
                                    if ((retreating or t_dist2 < 270.0 or t_trap2 or ammo >= 5) and shield_ok2
                                            and self.tracker.is_shot_spaced(tick, psa, t_dist2, t_trap2)):
                                        fire = True
                                        self.tracker.own_last_bullet_tick = tick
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
