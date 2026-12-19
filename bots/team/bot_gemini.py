"""TankArena autonomous tank strategy: Gemini v11 (Apex Sovereign, Ruleset v0.17).

Engineered from ground-truth physics and replay forensics for Ruleset v0.17:
- Referee-exact spatial-grid geometry (FastWalls) & 14x8 maze topology (MazeGraph) with dead-end peeling,
  centrality hub scoring, turn counts, and corner-safe waypoint pulling.
- Full-state opponent simulation (WorldModel): engine-exact enemy magazine & 3s full-reload tracking,
  persistent item memory, 11-ray multi-bounce enemy laser fan, homing enemy guided path prediction,
  unfired enemy turn-and-shoot threat cones, escape-set trap modeling, and FFA crossfire isolation.
- Precision arsenal (WeaponBrain):
  * Normal bullets: immediate LOS threat priority, linear/braking/curved leads, 2-shot tight pincer
    bracketing, escape-set checkmates, and disciplined 3s full-reload harvesting (<2% zero-ammo time).
  * Hitscan Laser: 1-tick 9-action muzzle micro-shift instant kill + 12-bounce rotational planner.
  * Burst Bomb: exact 16-ray deterministic fragment launch & same-tick manual detonation (including
    2-frag same-tick shield pierce and anti-disarm close-combat release).
  * Guided Missile: safe standoff / face-check launch gate + corner-margin homing autopilot + full-speed
    max-separation body kiting while unarmed.
  * Invincible Shield: reactive projectile/laser/duel activation + slot-freeing crate upgrade + aggressive
    shielded push that cleanly reverts to safe standoff on expiry.
- Non-stalling exact-physics rollout (UnifiedMotionPlanner): 1-tick exact close window, strict wall-stall
  and stationary-target bans, tangential duel strafing, peek-and-reverse corner kiting, and smooth momentum.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from math import atan2, cos, floor, hypot, pi, sin, sqrt, tau
from time import perf_counter

from tankarena_sdk import reflect_velocity, serve, sweep_circle

EPS = 1e-8


# =============================================================================
# Math & Geometry Helpers
# =============================================================================

def angle_diff(target: float, current: float) -> float:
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
        ex, ey = px - x1, py - y1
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


def _slab(origin: float, delta: float, lower: float, upper: float) -> tuple[float, float]:
    if abs(delta) <= EPS:
        return -1e30, 1e30
    inv = 1.0 / delta
    if delta < 0.0:
        return (upper - origin) * inv, (lower - origin) * inv
    return (lower - origin) * inv, (upper - origin) * inv


def _point_contacts(x: float, y: float, dx: float, dy: float,
                    left: float, top: float, right: float, bottom: float):
    if -EPS <= dx <= EPS:
        if not (left + EPS < x < right - EPS):
            return ()
        near_x, far_x = -1e30, 1e30
    else:
        inv_x = 1.0 / dx
        if dx < 0.0:
            near_x, far_x = (right - x) * inv_x, (left - x) * inv_x
        else:
            near_x, far_x = (left - x) * inv_x, (right - x) * inv_x
    if -EPS <= dy <= EPS:
        if not (top + EPS < y < bottom - EPS):
            return ()
        near_y, far_y = -1e30, 1e30
    else:
        inv_y = 1.0 / dy
        if dy < 0.0:
            near_y, far_y = (bottom - y) * inv_y, (top - y) * inv_y
        else:
            near_y, far_y = (top - y) * inv_y, (bottom - y) * inv_y
    enter = near_x if near_x > near_y else near_y
    if enter < -EPS or enter > 1.0 + EPS:
        return ()
    leave = far_x if far_x < far_y else far_y
    if leave <= enter + EPS:
        return ()
    hit_x = (abs(enter - near_x) <= EPS)
    hit_y = (abs(enter - near_y) <= EPS)
    if hit_x and hit_y:
        return ((enter, (-1.0 if dx > 0.0 else 1.0, 0.0)),
                (enter, (0.0, -1.0 if dy > 0.0 else 1.0)))
    if hit_x:
        return ((enter, (-1.0 if dx > 0.0 else 1.0, 0.0)),)
    if hit_y:
        return ((enter, (0.0, -1.0 if dy > 0.0 else 1.0)),)
    return ()


def _point_blocks(x: float, y: float, dx: float, dy: float,
                  left: float, top: float, right: float, bottom: float) -> bool:
    if -EPS <= dx <= EPS:
        if not (left + EPS < x < right - EPS):
            return False
        near_x, far_x = -1e30, 1e30
    else:
        inv_x = 1.0 / dx
        if dx < 0.0:
            near_x, far_x = (right - x) * inv_x, (left - x) * inv_x
        else:
            near_x, far_x = (left - x) * inv_x, (right - x) * inv_x
    if -EPS <= dy <= EPS:
        if not (top + EPS < y < bottom - EPS):
            return False
        near_y, far_y = -1e30, 1e30
    else:
        inv_y = 1.0 / dy
        if dy < 0.0:
            near_y, far_y = (bottom - y) * inv_y, (top - y) * inv_y
        else:
            near_y, far_y = (top - y) * inv_y, (bottom - y) * inv_y
    enter = near_x if near_x > near_y else near_y
    if enter < -EPS or enter > 1.0 + EPS:
        return False
    leave = far_x if far_x < far_y else far_y
    return leave > enter + EPS


def _disk_blocks(x: float, y: float, dx: float, dy: float, radius: float,
                 left: float, top: float, right: float, bottom: float) -> bool:
    if dx > EPS:
        t = (left - radius - x) / dx
        if -EPS <= t <= 1.0 + EPS:
            yt = y + t * dy
            if top - EPS <= yt <= bottom + EPS:
                return True
    elif dx < -EPS:
        t = (right + radius - x) / dx
        if -EPS <= t <= 1.0 + EPS:
            yt = y + t * dy
            if top - EPS <= yt <= bottom + EPS:
                return True
    if dy > EPS:
        t = (top - radius - y) / dy
        if -EPS <= t <= 1.0 + EPS:
            xt = x + t * dx
            if left - EPS <= xt <= right + EPS:
                return True
    elif dy < -EPS:
        t = (bottom + radius - y) / dy
        if -EPS <= t <= 1.0 + EPS:
            xt = x + t * dx
            if left - EPS <= xt <= right + EPS:
                return True
    r2 = radius * radius
    a = dx * dx + dy * dy
    for cx, sx in ((left, -1.0), (right, 1.0)):
        ox = x - cx
        for cy, sy in ((top, -1.0), (bottom, 1.0)):
            oy = y - cy
            c = ox * ox + oy * oy - r2
            b = ox * dx + oy * dy
            if c <= EPS:
                if b >= -EPS:
                    continue
                t = 0.0
            else:
                if a <= EPS * EPS or b >= 0.0:
                    continue
                disc = b * b - a * c
                if disc < 0.0:
                    continue
                t = c / (-b + sqrt(disc))
                if t < -EPS or t > 1.0 + EPS:
                    continue
            nx, ny = ox + t * dx, oy + t * dy
            if sx * nx >= -EPS and sy * ny >= -EPS and nx * dx + ny * dy < -EPS:
                return True
    return False


def _disk_contacts(x: float, y: float, dx: float, dy: float, radius: float,
                   left: float, top: float, right: float, bottom: float):
    out = None
    if dx > EPS:
        t = (left - radius - x) / dx
        if -EPS <= t <= 1.0 + EPS:
            yt = y + t * dy
            if top - EPS <= yt <= bottom + EPS:
                out = [(t, (-1.0, 0.0))]
    elif dx < -EPS:
        t = (right + radius - x) / dx
        if -EPS <= t <= 1.0 + EPS:
            yt = y + t * dy
            if top - EPS <= yt <= bottom + EPS:
                out = [(t, (1.0, 0.0))]
    if dy > EPS:
        t = (top - radius - y) / dy
        if -EPS <= t <= 1.0 + EPS:
            xt = x + t * dx
            if left - EPS <= xt <= right + EPS:
                item = (t, (0.0, -1.0))
                if out is None:
                    out = [item]
                else:
                    out.append(item)
    elif dy < -EPS:
        t = (bottom + radius - y) / dy
        if -EPS <= t <= 1.0 + EPS:
            xt = x + t * dx
            if left - EPS <= xt <= right + EPS:
                item = (t, (0.0, 1.0))
                if out is None:
                    out = [item]
                else:
                    out.append(item)
    r2 = radius * radius
    a = dx * dx + dy * dy
    corners = (
        (left, top, -1.0, -1.0),
        (left, bottom, -1.0, 1.0),
        (right, top, 1.0, -1.0),
        (right, bottom, 1.0, 1.0),
    )
    for cx, cy, sx, sy in corners:
        ox = x - cx
        oy = y - cy
        c = ox * ox + oy * oy - r2
        b = ox * dx + oy * dy
        if c <= EPS:
            if b >= -EPS:
                continue
            t = 0.0
        else:
            if a <= EPS * EPS or b >= 0.0:
                continue
            disc = b * b - a * c
            if disc < 0.0:
                continue
            t = c / (-b + sqrt(disc))
            if t < -EPS or t > 1.0 + EPS:
                continue
        nx, ny = ox + t * dx, oy + t * dy
        if sx * nx < -EPS or sy * ny < -EPS or nx * dx + ny * dy >= -EPS:
            continue
        len2 = nx * nx + ny * ny
        if len2 > EPS * EPS:
            inv_l = 1.0 / sqrt(len2)
            item = (t, (nx * inv_l, ny * inv_l))
            if out is None:
                out = [item]
            else:
                out.append(item)
    return () if out is None else out


# =============================================================================
# 1. FastWalls & MazeGraph
# =============================================================================

class FastWalls:
    """Referee-exact continuous wall collision queries accelerated with a 14x8 cell index."""

    def __init__(self, segments, wall_width: float, width: float, height: float, cell_size: float):
        self.width = width
        self.height = height
        self.cell_size = cell_size
        self.inv_cell = 1.0 / cell_size
        self.cols = int(round(width / cell_size))
        self.rows = int(round(height / cell_size))
        self.wall_width = wall_width
        half = wall_width * 0.5
        self.rects = tuple(
            (min(x1, x2) - half, min(y1, y2) - half,
             max(x1, x2) + half, max(y1, y2) + half)
            for x1, y1, x2, y2 in segments
        )
        self.h_walls: list[tuple[float, float, float]] = []
        self.v_walls: list[tuple[float, float, float]] = []
        for x1, y1, x2, y2 in segments:
            if abs(y1 - y2) <= EPS:
                self.h_walls.append((float(y1), float(min(x1, x2)), float(max(x1, x2))))
            elif abs(x1 - x2) <= EPS:
                self.v_walls.append((float(x1), float(min(y1, y2)), float(max(y1, y2))))

        pad = 26.0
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
        inv = self.inv_cell
        c = int(x * inv)
        if c < 0:
            c = 0
        elif c >= self.cols:
            c = self.cols - 1
        r = int(y * inv)
        if r < 0:
            r = 0
        elif r >= self.rows:
            r = self.rows - 1
        best = 1e9
        for left, top, right, bottom in self.cell_rects[r * self.cols + c]:
            dx = left - x if x < left else (x - right if x > right else 0.0)
            dy = top - y if y < top else (y - bottom if y > bottom else 0.0)
            d2 = dx * dx + dy * dy
            if d2 < best:
                best = d2
        return sqrt(best) if best < 1e8 else 1e9

    def contains(self, x: float, y: float, radius: float = 0.0) -> bool:
        inv = self.inv_cell
        c = int(x * inv)
        if c < 0:
            c = 0
        elif c >= self.cols:
            c = self.cols - 1
        r = int(y * inv)
        if r < 0:
            r = 0
        elif r >= self.rows:
            r = self.rows - 1
        r_eff = radius - EPS
        r2 = r_eff * r_eff if r_eff > 0.0 else 0.0
        check_r = radius > EPS
        for left, top, right, bottom in self.cell_rects[r * self.cols + c]:
            if left + EPS < x < right - EPS and top + EPS < y < bottom - EPS:
                return True
            if check_r:
                dx = left - x if x < left else (x - right if x > right else 0.0)
                dy = top - y if y < top else (y - bottom if y > bottom else 0.0)
                if dx * dx + dy * dy < r2:
                    return True
        return False

    def sweep(self, x: float, y: float, dx: float, dy: float, radius: float = 0.0):
        if dx * dx + dy * dy <= EPS * EPS:
            return None
        x2, y2 = x + dx, y + dy
        inv = self.inv_cell
        c0 = int(x * inv)
        r0 = int(y * inv)
        c1 = int(x2 * inv)
        r1 = int(y2 * inv)
        cols, rows = self.cols, self.rows

        if c0 == c1 and r0 == r1 and 0 <= c0 < cols and 0 <= r0 < rows and radius <= 22.0:
            return self._sweep_subset(x, y, dx, dy, radius, self.cell_rects[r0 * cols + c0])

        min_x = x if x < x2 else x2
        max_x = x2 if x < x2 else x
        min_y = y if y < y2 else y2
        max_y = y2 if y < y2 else y
        pad = radius + EPS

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

        self._stamp += 1
        stamp = self._stamp
        seen = self._seen
        rects = self.rects
        cell_indices = self.cell_indices

        best = 2.0
        normals = None
        cs = self.cell_size
        step_x = 1 if dx > 0.0 else (-1 if dx < 0.0 else 0)
        step_y = 1 if dy > 0.0 else (-1 if dy < 0.0 else 0)
        if step_x > 0:
            t_max_x = ((c0 + 1) * cs - x) / dx
            t_delta_x = cs / dx
        elif step_x < 0:
            t_max_x = (c0 * cs - x) / dx
            t_delta_x = -cs / dx
        else:
            t_max_x, t_delta_x = 1e30, 1e30

        if step_y > 0:
            t_max_y = ((r0 + 1) * cs - y) / dy
            t_delta_y = cs / dy
        elif step_y < 0:
            t_max_y = (r0 * cs - y) / dy
            t_delta_y = -cs / dy
        else:
            t_max_y, t_delta_y = 1e30, 1e30

        c, r = c0, r0
        t_enter = 0.0
        max_steps = cols + rows + 4
        use_disk = (radius > 0.0)
        for _ in range(max_steps):
            if best < 1.5 and t_enter > best + 0.02:
                break
            for ridx in cell_indices[r * cols + c]:
                if seen[ridx] == stamp:
                    continue
                seen[ridx] = stamp
                left, top, right, bottom = rects[ridx]
                if min_x > right + pad or max_x < left - pad or min_y > bottom + pad or max_y < top - pad:
                    continue
                cands = (_disk_contacts(x, y, dx, dy, radius, left, top, right, bottom)
                         if use_disk
                         else _point_contacts(x, y, dx, dy, left, top, right, bottom))
                if not cands:
                    continue
                for frac, normal in cands:
                    if frac < best - EPS:
                        best = frac
                        normals = [normal]
                    elif abs(frac - best) <= EPS:
                        if frac < best:
                            best = frac
                        if normals is None:
                            normals = [normal]
                        elif normal not in normals:
                            normals.append(normal)
            if c == c1 and r == r1:
                break
            if t_max_x < t_max_y:
                t_enter = t_max_x
                t_max_x += t_delta_x
                c += step_x
                if c < 0 or c >= cols:
                    break
            else:
                t_enter = t_max_y
                t_max_y += t_delta_y
                r += step_y
                if r < 0 or r >= rows:
                    break

        if normals is None:
            return None
        return (0.0 if best < 0.0 else (1.0 if best > 1.0 else best)), tuple(normals)

    def _sweep_subset(self, x: float, y: float, dx: float, dy: float, radius: float, rect_list):
        min_x = x if dx >= 0.0 else x + dx
        max_x = x + dx if dx >= 0.0 else x
        min_y = y if dy >= 0.0 else y + dy
        max_y = y + dy if dy >= 0.0 else y
        pad = radius + EPS
        best = 2.0
        normals = None
        if radius > 0.0:
            for left, top, right, bottom in rect_list:
                if min_x > right + pad or max_x < left - pad or min_y > bottom + pad or max_y < top - pad:
                    continue
                cands = _disk_contacts(x, y, dx, dy, radius, left, top, right, bottom)
                if not cands:
                    continue
                for frac, normal in cands:
                    if frac < best - EPS:
                        best = frac
                        normals = [normal]
                    elif abs(frac - best) <= EPS:
                        if frac < best:
                            best = frac
                        if normals is None:
                            normals = [normal]
                        elif normal not in normals:
                            normals.append(normal)
        else:
            for left, top, right, bottom in rect_list:
                if min_x > right + pad or max_x < left - pad or min_y > bottom + pad or max_y < top - pad:
                    continue
                cands = _point_contacts(x, y, dx, dy, left, top, right, bottom)
                if not cands:
                    continue
                for frac, normal in cands:
                    if frac < best - EPS:
                        best = frac
                        normals = [normal]
                    elif abs(frac - best) <= EPS:
                        if frac < best:
                            best = frac
                        if normals is None:
                            normals = [normal]
                        elif normal not in normals:
                            normals.append(normal)
        if normals is None:
            return None
        return (0.0 if best < 0.0 else (1.0 if best > 1.0 else best)), tuple(normals)

    def blocks(self, x: float, y: float, dx: float, dy: float, radius: float = 0.0) -> bool:
        """Early-exit boolean wall intersection query (no normal list allocation)."""
        if dx * dx + dy * dy <= EPS * EPS:
            return False
        x2, y2 = x + dx, y + dy
        inv = self.inv_cell
        c0 = int(x * inv)
        r0 = int(y * inv)
        c1 = int(x2 * inv)
        r1 = int(y2 * inv)
        cols, rows = self.cols, self.rows
        min_x = x if dx >= 0.0 else x2
        max_x = x2 if dx >= 0.0 else x
        min_y = y if dy >= 0.0 else y2
        max_y = y2 if dy >= 0.0 else y
        pad = radius + EPS

        if c0 == c1 and r0 == r1 and 0 <= c0 < cols and 0 <= r0 < rows and radius <= 22.0:
            rect_list = self.cell_rects[r0 * cols + c0]
            if radius > 0.0:
                for left, top, right, bottom in rect_list:
                    if min_x > right + pad or max_x < left - pad or min_y > bottom + pad or max_y < top - pad:
                        continue
                    if _disk_blocks(x, y, dx, dy, radius, left, top, right, bottom):
                        return True
            else:
                for left, top, right, bottom in rect_list:
                    if min_x > right + pad or max_x < left - pad or min_y > bottom + pad or max_y < top - pad:
                        continue
                    if _point_blocks(x, y, dx, dy, left, top, right, bottom):
                        return True
            return False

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

        self._stamp += 1
        stamp = self._stamp
        seen = self._seen
        rects = self.rects
        cell_indices = self.cell_indices
        cs = self.cell_size
        step_x = 1 if dx > 0.0 else (-1 if dx < 0.0 else 0)
        step_y = 1 if dy > 0.0 else (-1 if dy < 0.0 else 0)
        if step_x > 0:
            t_max_x = ((c0 + 1) * cs - x) / dx
            t_delta_x = cs / dx
        elif step_x < 0:
            t_max_x = (c0 * cs - x) / dx
            t_delta_x = -cs / dx
        else:
            t_max_x, t_delta_x = 1e30, 1e30
        if step_y > 0:
            t_max_y = ((r0 + 1) * cs - y) / dy
            t_delta_y = cs / dy
        elif step_y < 0:
            t_max_y = (r0 * cs - y) / dy
            t_delta_y = -cs / dy
        else:
            t_max_y, t_delta_y = 1e30, 1e30

        c, r = c0, r0
        max_steps = cols + rows + 4
        if radius > 0.0:
            for _ in range(max_steps):
                for ridx in cell_indices[r * cols + c]:
                    if seen[ridx] == stamp:
                        continue
                    seen[ridx] = stamp
                    left, top, right, bottom = rects[ridx]
                    if min_x > right + pad or max_x < left - pad or min_y > bottom + pad or max_y < top - pad:
                        continue
                    if _disk_blocks(x, y, dx, dy, radius, left, top, right, bottom):
                        return True
                if c == c1 and r == r1:
                    break
                if t_max_x < t_max_y:
                    t_max_x += t_delta_x
                    c += step_x
                    if c < 0 or c >= cols:
                        break
                else:
                    t_max_y += t_delta_y
                    r += step_y
                    if r < 0 or r >= rows:
                        break
        else:
            for _ in range(max_steps):
                for ridx in cell_indices[r * cols + c]:
                    if seen[ridx] == stamp:
                        continue
                    seen[ridx] = stamp
                    left, top, right, bottom = rects[ridx]
                    if min_x > right + pad or max_x < left - pad or min_y > bottom + pad or max_y < top - pad:
                        continue
                    if _point_blocks(x, y, dx, dy, left, top, right, bottom):
                        return True
                if c == c1 and r == r1:
                    break
                if t_max_x < t_max_y:
                    t_max_x += t_delta_x
                    c += step_x
                    if c < 0 or c >= cols:
                        break
                else:
                    t_max_y += t_delta_y
                    r += step_y
                    if r < 0 or r >= rows:
                        break
        return False

    def clear(self, x: float, y: float, tx: float, ty: float, radius: float = 0.0) -> bool:
        if self.contains(x, y, radius) or self.contains(tx, ty, radius):
            return False
        return not self.blocks(x, y, tx - x, ty - y, radius)


class MazeGraph:
    """14x8 grid graph: APSP, corner turn counts, cell LOS, dead-end peeling & corner-safe waypoints."""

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
            if c + 1 < self.cols and walls.clear(cx, cy, *self.centers[cell + 1]):
                neighbors[cell].append(cell + 1)
                neighbors[cell + 1].append(cell)
            if r + 1 < self.rows and walls.clear(cx, cy, *self.centers[cell + self.cols]):
                neighbors[cell].append(cell + self.cols)
                neighbors[cell + self.cols].append(cell)
        self.neighbors = tuple(tuple(nb) for nb in neighbors)
        self.degree = tuple(len(nb) for nb in self.neighbors)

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

        self.turns_between: list[list[int]] = []
        for src in range(self.n):
            trow = [0] * self.n
            for dst in range(self.n):
                if src == dst or self.dist[src][dst] <= 1:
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

        los = [[False] * self.n for _ in range(self.n)]
        for i in range(self.n):
            los[i][i] = True
            ix, iy = self.centers[i]
            for j in range(i + 1, self.n):
                jx, jy = self.centers[j]
                if walls.clear(ix, iy, jx, jy):
                    los[i][j] = True
                    los[j][i] = True
        self.cell_los = tuple(tuple(row) for row in los)

        # Peel degree-1 trees to find all 1-exit dead-end pockets and their depth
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

        cycle_cells = [c for c in range(self.n) if dead_depth[c] == 0]
        dead_exit = list(range(self.n))
        for c in range(self.n):
            if dead_depth[c] > 0 and cycle_cells:
                dead_exit[c] = min(cycle_cells, key=lambda ec: (self.dist[c][ec], -self.degree[ec]))
        self.dead_exit = tuple(dead_exit)

        box_sites = tuple(c for c in range(self.n) if self.degree[c] >= 2)
        self.avg_box_dist = tuple(
            sum(self.dist[c][b] for b in box_sites) / max(1, len(box_sites))
            for c in range(self.n)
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

    def cell_path(self, start: int, goal: int) -> list[int]:
        if start == goal:
            return [start]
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

    def path_dist_to_goal(self, x: float, y: float, tx: float, ty: float, goal_cell: int,
                          radius: float = 16.0) -> float:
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
                      clearance: float = 16.5) -> tuple[float, float]:
        pull_clear = clearance + 4.0
        base_clear = max(0.0, clearance - 1.5)
        if self.walls.clear(x, y, tx, ty, pull_clear):
            return tx, ty
        start = self.cell_of(x, y)
        goal = self.cell_of(tx, ty)
        if start == goal:
            return (tx, ty) if self.walls.clear(x, y, tx, ty, base_clear) else self.centers[goal]
        path = self.cell_path(start, goal)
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
            return (nx, ny) if hypot(x - sx0, y - sy0) <= 12.0 else (sx0, sy0)
        return self.centers[start]


# =============================================================================
# 2. WorldModel: Opponent Magazine/Item Tracking, Hazards & Escape-Sets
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
    inferred_item_since: int = 0
    has_guided_active: bool = False
    has_burst_active: bool = False
    last_seen: int = 0
    est_ammo: int = 8
    est_regen_at: int | None = None
    est_reload_at: int | None = None
    shot_ticks: deque[int] = field(default_factory=deque)
    recent_shots: int = 0


@dataclass(slots=True)
class ProjSeg:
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
    is_frag: bool
    can_hit_self: bool
    radius: float


@dataclass(slots=True)
class LaserRaySeg:
    x0: float
    y0: float
    dx: float
    dy: float
    enemy_id: int
    weight: float


@dataclass(slots=True)
class EscapeHyp:
    x: float
    y: float
    vx: float
    vy: float
    alive: bool


@dataclass(slots=True)
class EnemyEscapeSet:
    enemy_id: int
    t_horizon: float
    hyps: list[EscapeHyp]
    live_hyps: list[EscapeHyp]
    trapped_ratio: float


class WorldModel:
    """Unified tactical perception with engine-accurate opponent magazine & item tracking."""

    _ESC_MANEUVERS = (
        (0, 0), (1, 0), (-1, 0),
        (1, -1), (1, 1), (-1, -1), (-1, 1),
    )
    _LASER_FAN = (
        (0, 11, 1800.0, 1.00),
        (-1, 10, 1550.0, 0.85), (1, 10, 1550.0, 0.85),
        (-2, 6, 950.0, 0.70), (2, 6, 950.0, 0.70),
        (-4, 5, 760.0, 0.45), (4, 5, 760.0, 0.45),
        (-7, 4, 620.0, 0.28), (7, 4, 620.0, 0.28),
    )

    def __init__(self, self_id: int, rules: dict, walls: FastWalls, maze: MazeGraph,
                 self_team: str | None = None):
        self.self_id = self_id
        self.self_team = self_team
        self.rules = rules
        self.walls = walls
        self.maze = maze
        self.tps = float(rules["ticks_per_second"])
        self.dt = 1.0 / self.tps
        tank = rules["tank"]
        bullet = rules["bullet"]
        power = rules["powerups"]
        self.tank_r = float(tank["radius"])
        self.muzzle_offset = float(tank["muzzle_offset"])
        self.fwd_speed = float(tank["forward_speed"])
        self.turn_speed = float(tank["turn_speed"])
        self.bullet_r = float(bullet["radius"])
        self.bullet_speed = float(bullet["speed"])
        self.bullet_max_bounces = int(bullet["max_bounces"])
        self.mag_size = int(bullet["magazine_size"])
        self.bullet_regen_ticks = int(bullet["regen_ticks"])
        self.bullet_reload_ticks = int(bullet["reload_ticks"])
        self.box_r = float(power.get("box_radius", 6.0))
        self.box_interval_ticks = int(power.get("box_interval_ticks", 600))
        self.last_box_end_tick = 0
        self.first_box_seen = False
        self.burst_r = float(power.get("burst_radius", 4.0))
        self.burst_speed = float(power.get("burst_speed", 290.0))
        self.burst_max_bounces = int(power.get("burst_max_bounces", 8))
        self.frag_r = float(power.get("burst_frag_radius", 1.5))
        self.frag_speed = float(power.get("burst_frag_speed", 460.0))
        self.frag_life = int(power.get("burst_frag_life_ticks", 45))
        self.frag_max_bounces = int(power.get("burst_frag_max_bounces", 3))
        self.guided_speed = float(power.get("guided_speed", 240.0))
        self.guided_turn_speed = float(power.get("guided_turn_speed", 9.9))

        self.enemies: dict[int, EnemyTrack] = {}
        self.allies: list[dict] = []
        self.ally_ids: set[int] = set()
        self.prev_boxes: dict[int, dict] = {}
        self.prev_proj_ids: set[int] = set()
        self.prev_tanks: dict[int, dict] = {}
        self.tick = 0
        self.last_kill_tick = 0

        # Own firing cadence state
        self.own_last_bullet_tick = -999
        self.own_last_shot_angle = 0.0
        self.own_last_shot_target = -1
        self.own_volley_idx = 0
        self.own_item_held_since = 0
        self.own_last_item: str | None = None

        # Per-tick tactical fields
        self.proj_segs: list[ProjSeg] = []
        self.own_close_bullets: int = 0
        self.enemy_guided: list[dict] = []
        self.enemy_guided_paths: list[tuple[dict, list[tuple[float, float]]]] = []
        self.active_bursts: list[dict] = []
        self.enemy_bursts: list[dict] = []
        self.own_guided: dict | None = None
        self.own_burst: dict | None = None
        self.laser_rays: list[LaserRaySeg] = []
        self.laser_danger_cells: dict[int, float] = {}
        self.escape_sets: dict[int, EnemyEscapeSet] = {}
        self.crossfire_cost: list[float] = [0.0] * maze.n
        self.enemy_isolation: dict[int, float] = {}

    def record_bullet_shot(self, tick: int, angle: float, target_id: int):
        if target_id == self.own_last_shot_target and tick - self.own_last_bullet_tick <= 14:
            self.own_volley_idx += 1
        else:
            self.own_volley_idx = 1
        self.own_last_bullet_tick = tick
        self.own_last_shot_angle = angle
        self.own_last_shot_target = target_id

    def box_window_soon(self, tick: int) -> bool:
        if self.prev_boxes:
            return False
        if not self.first_box_seen:
            return tick >= max(0, self.box_interval_ticks - 180)
        return tick >= self.last_box_end_tick + self.box_interval_ticks - 180

    def is_shot_spaced(self, tick: int, angle: float, target_dist: float,
                       is_checkmate: bool, ammo: int, target_id: int = -1,
                       target_vulnerable: bool = False) -> bool:
        """Crisp 2-shot tight pincer at lethal range + disciplined reload-friendly sniper cadence."""
        dt = tick - self.own_last_bullet_tick
        if dt < 2:
            return False
        if target_id != -1 and target_id != self.own_last_shot_target and dt >= 3:
            return True
        if is_checkmate and dt >= 4:
            return True
        ang_delta = abs(angle_diff(angle, self.own_last_shot_angle))
        # Tight 2-shot pincer (Shot #2 brackets target escape 4-6 ticks after Shot #1)
        pincer_range = 235.0 if target_vulnerable else 205.0
        if target_dist <= pincer_range and ammo >= 4 and self.own_volley_idx == 1:
            if dt >= 4 and 0.085 <= ang_delta <= 0.40:
                return True
            if target_dist <= 115.0 and dt >= 5:
                return True
        if target_dist >= 235.0:
            return dt >= (15 if ammo >= 6 else 22)
        if target_dist >= 165.0:
            return dt >= (12 if ammo >= 5 else 18) and (dt >= 18 or ang_delta >= 0.07)
        return dt >= (10 if ammo >= 4 else 16)

    def update(self, obs: dict, self_tank: dict):
        tick = int(obs["tick"])
        self.tick = tick
        all_tanks = {int(t["id"]): t for t in obs["tanks"]}
        self.allies = []
        self.ally_ids = set()
        enemy_tanks: dict[int, dict] = {}
        for tid, t in all_tanks.items():
            if tid == self.self_id:
                continue
            if self.self_team is not None and t.get("team") == self.self_team:
                self.allies.append(t)
                self.ally_ids.add(tid)
            else:
                enemy_tanks[tid] = t
        alive_enemy_ids = set(enemy_tanks.keys())

        cur_item = self_tank.get("item")
        prev_own_item = self.own_last_item
        if cur_item != self.own_last_item:
            self.own_last_item = cur_item
            self.own_item_held_since = tick

        if self.prev_tanks and len(all_tanks) < len(self.prev_tanks):
            self.last_kill_tick = tick

        # 1. Infer enemy box pickups & track spawn-window clock
        cur_boxes = {int(b["id"]): b for b in obs["boxes"]}
        if cur_boxes:
            self.first_box_seen = True
        pickup_reach = (self.tank_r + self.box_r) + 22.0
        for bid, old_b in self.prev_boxes.items():
            if bid not in cur_boxes:
                self.last_box_end_tick = tick
            if bid not in cur_boxes and int(old_b["life_ticks"]) > 2:
                best_tid = None
                best_d = pickup_reach
                for tid, t in all_tanks.items():
                    if tid == self.self_id:
                        if cur_item == old_b["kind"] and self.own_item_held_since == tick:
                            best_tid = self.self_id
                            best_d = 0.0
                            break
                        if prev_own_item is not None:
                            continue
                        d_pen = 0.0
                    else:
                        tr_prev = self.enemies.get(tid)
                        d_pen = 8.0 if (tr_prev is not None and tr_prev.inferred_item is not None) else 0.0
                    d = hypot(float(t["x"]) - float(old_b["x"]), float(t["y"]) - float(old_b["y"])) + d_pen
                    if d < best_d:
                        best_d = d
                        best_tid = tid
                if best_tid is not None and best_tid in self.enemies:
                    self.enemies[best_tid].inferred_item = old_b["kind"]
                    self.enemies[best_tid].inferred_item_since = tick
        self.prev_boxes = cur_boxes

        # Clear inferred laser if a tank just died with no projectile near it
        dead_ids = set(self.prev_tanks.keys()) - set(all_tanks.keys())
        if dead_ids:
            for tr in self.enemies.values():
                if tr.inferred_item == "laser":
                    for did in dead_ids:
                        dtk = self.prev_tanks.get(did)
                        if dtk is not None:
                            near_p = any(
                                hypot(float(p["x"]) - float(dtk["x"]), float(p["y"]) - float(dtk["y"])) < 44.0
                                for p in obs["projectiles"]
                            )
                            if not near_p:
                                tr.inferred_item = None
                                break

        # 2. Update enemy kinematics & exact magazine simulation
        cur_proj_ids = {int(p["id"]) for p in obs["projectiles"]}
        new_projs = [p for p in obs["projectiles"] if int(p["id"]) not in self.prev_proj_ids]
        self.prev_proj_ids = cur_proj_ids
        guided_owners = {int(p["owner_id"]) for p in obs["projectiles"] if p["kind"] == "guided"}
        burst_owners = {int(p["owner_id"]) for p in obs["projectiles"] if p["kind"] == "burst"}

        for tid in list(self.enemies.keys()):
            if tid not in alive_enemy_ids:
                del self.enemies[tid]

        for tid, t in enemy_tanks.items():
            prev = self.enemies.get(tid)
            if prev is None:
                self.enemies[tid] = EnemyTrack(
                    id=tid, x=float(t["x"]), y=float(t["y"]), angle=float(t["angle"]),
                    vx=float(t["vx"]), vy=float(t["vy"]), shield_ticks=int(t["shield_ticks"]),
                    has_guided_active=(tid in guided_owners),
                    has_burst_active=(tid in burst_owners),
                    last_seen=tick, est_ammo=self.mag_size,
                )
            else:
                dt_ticks = max(1, tick - prev.last_seen)
                da = angle_diff(float(t["angle"]), prev.angle) / dt_ticks
                prev.d_angle = 0.6 * da + 0.4 * prev.d_angle
                prev.x = float(t["x"])
                prev.y = float(t["y"])
                prev.angle = float(t["angle"])
                prev.vx = float(t["vx"])
                prev.vy = float(t["vy"])
                if prev.shield_ticks == 0 and int(t["shield_ticks"]) > 0 and prev.inferred_item == "shield":
                    prev.inferred_item = None
                prev.shield_ticks = int(t["shield_ticks"])
                prev.has_guided_active = (tid in guided_owners)
                prev.has_burst_active = (tid in burst_owners)
                prev.last_seen = tick

        fire_tick = max(0, tick - 1)
        for p in new_projs:
            oid = int(p["owner_id"])
            if oid in self.enemies:
                tr = self.enemies[oid]
                kind = p["kind"]
                if kind == "guided":
                    if tr.inferred_item == "guided":
                        tr.inferred_item = None
                elif kind == "burst":
                    if tr.inferred_item == "burst":
                        tr.inferred_item = None
                elif kind == "bullet":
                    tr.shot_ticks.append(tick)
                    tr.inferred_item = None
                    tr.est_ammo = max(0, tr.est_ammo - 1)
                    if tr.est_regen_at is None:
                        tr.est_regen_at = fire_tick + self.bullet_regen_ticks
                    tr.est_reload_at = fire_tick + self.bullet_reload_ticks

        for tr in self.enemies.values():
            if tr.est_regen_at is not None:
                if tr.est_reload_at is not None and tick >= tr.est_reload_at:
                    tr.est_ammo = self.mag_size
                    tr.est_regen_at = None
                    tr.est_reload_at = None
                else:
                    while tr.est_regen_at is not None and tick >= tr.est_regen_at:
                        tr.est_ammo = min(self.mag_size, tr.est_ammo + 1)
                        if tr.est_ammo >= self.mag_size:
                            tr.est_regen_at = None
                            tr.est_reload_at = None
                        else:
                            tr.est_regen_at += self.bullet_regen_ticks
            while tr.shot_ticks and tick - tr.shot_ticks[0] > 180:
                tr.shot_ticks.popleft()
            tr.recent_shots = len(tr.shot_ticks)

        self.prev_tanks = {tid: dict(t) for tid, t in all_tanks.items()}
        self.own_guided = obs.get("guided_projectile")
        self.own_burst = obs.get("burst_projectile")

        self._predict_projectiles(obs, self_tank)
        if self.own_burst is None:
            self.own_burst = next((p for p in self.active_bursts if int(p["owner_id"]) == self.self_id), None)
        self._predict_enemy_guided_paths(self_tank)
        self._predict_laser_fans(self_tank)
        self._compute_escape_sets(self_tank)
        self._compute_crossfire_field()

    def _predict_projectiles(self, obs: dict, self_tank: dict):
        segs: list[ProjSeg] = []
        own_close = 0
        enemy_guided: list[dict] = []
        active_bursts: list[dict] = []
        enemy_bursts: list[dict] = []
        sx, sy = float(self_tank["x"]), float(self_tank["y"])
        dt = self.dt
        walls = self.walls
        in_buffer = (len(self.enemies) == 0)

        for p in obs["projectiles"]:
            kind = p["kind"]
            owner = int(p["owner_id"])
            if kind == "guided":
                if owner != self.self_id and owner not in self.ally_ids:
                    enemy_guided.append(p)
                elif owner in self.ally_ids:
                    # Ally guided can hit us if it crosses our tank!
                    enemy_guided.append(p)
                continue
            is_burst = (kind == "burst")
            is_frag = (kind == "frag")
            if is_burst:
                active_bursts.append(p)
                if owner != self.self_id:
                    enemy_bursts.append(p)

            px, py = float(p["x"]), float(p["y"])
            vx, vy = float(p["vx"]), float(p["vy"])
            cur_b = int(p["bounces"])
            life = int(p["life_ticks"])
            dist_self = hypot(px - sx, py - sy)
            if kind == "bullet" and owner == self.self_id and dist_self <= 155.0:
                if cur_b >= 1 or ((sx - px) * vx + (sy - py) * vy) > -1200.0:
                    own_close += 1

            if is_burst:
                p_rad = self.burst_r
                max_b = self.burst_max_bounces
                horizon_ticks = min(life, 52)
            elif is_frag:
                p_rad = self.frag_r
                max_b = self.frag_max_bounces
                horizon_ticks = min(life, 45)
            else:
                p_rad = self.bullet_r
                max_b = self.bullet_max_bounces
                if in_buffer:
                    horizon_ticks = min(life, 76)
                elif dist_self < 660.0:
                    horizon_ticks = min(life, 80)
                else:
                    horizon_ticks = min(life, 44)

            rem = horizon_ticks * dt
            t_cur = 0.0
            while rem > EPS:
                dx, dy = vx * rem, vy * rem
                hit = walls.sweep(px, py, dx, dy, p_rad)
                can_hit_self = is_frag or (owner != self.self_id) or (cur_b >= 1)
                if hit is None:
                    segs.append(ProjSeg(t_cur, t_cur + rem, px, py, dx, dy, vx, vy,
                                        owner, cur_b, is_frag, can_hit_self, p_rad))
                    break
                frac, normals = hit
                seg_dt = rem * frac
                nx, ny = px + dx * frac, py + dy * frac
                if seg_dt > EPS:
                    segs.append(ProjSeg(t_cur, t_cur + seg_dt, px, py, nx - px, ny - py, vx, vy,
                                        owner, cur_b, is_frag, can_hit_self, p_rad))
                px, py = nx, ny
                t_cur += seg_dt
                if cur_b >= max_b:
                    break
                cur_b += 1
                vx, vy = reflect_velocity(vx, vy, normals)
                rem *= (1.0 - frac)

        self.proj_segs = segs
        self.own_close_bullets = own_close
        self.enemy_guided = enemy_guided
        self.active_bursts = active_bursts
        self.enemy_bursts = enemy_bursts

    def _predict_enemy_guided_paths(self, self_tank: dict):
        """Simulate maze-aware homing pursuit of incoming enemy guided missiles over 36 ticks."""
        out: list[tuple[dict, list[tuple[float, float]]]] = []
        if not self.enemy_guided:
            self.enemy_guided_paths = out
            return
        sx, sy = float(self_tank["x"]), float(self_tank["y"])
        ss = self.guided_speed * self.dt
        ts = self.guided_turn_speed * self.dt
        mr = self.bullet_r
        for g in self.enemy_guided:
            gx, gy = float(g["x"]), float(g["y"])
            if hypot(gx - sx, gy - sy) > 520.0:
                continue
            ga = float(g.get("angle", 0.0))
            life = min(36, max(1, int(g.get("life_ticks", 36))))
            pts: list[tuple[float, float]] = []
            for step in range(life):
                if step % 4 == 0:
                    wx, wy = self.maze.next_waypoint(gx, gy, sx, sy, clearance=mr + 4.0)
                diff = angle_diff(atan2(wy - gy, wx - gx), ga)
                tn = 1 if diff > ts * 0.45 else (-1 if diff < -ts * 0.45 else 0)
                ga = (ga + tn * ts) % tau
                dx, dy = cos(ga) * ss, sin(ga) * ss
                w = self.walls.sweep(gx, gy, dx, dy, mr)
                if w is not None:
                    gx += dx * w[0]
                    gy += dy * w[0]
                    pts.append((gx, gy))
                    break
                gx += dx
                gy += dy
                pts.append((gx, gy))
            out.append((g, pts))
        self.enemy_guided_paths = out

    def _predict_laser_fans(self, self_tank: dict):
        """Trace multi-bounce sweep fans for enemies holding a rebound laser & mark danger cells."""
        rays: list[LaserRaySeg] = []
        danger_cells: dict[int, float] = {}
        walls = self.walls
        maze_cell = self.maze.cell_of
        muzzle = self.muzzle_offset
        step_a = self.turn_speed * self.dt
        for e in self.enemies.values():
            if e.inferred_item != "laser" or e.has_guided_active or e.has_burst_active:
                continue
            for k_off, max_b, budget, wgt in self._LASER_FAN:
                h_ang = (e.angle + k_off * step_a) % tau
                mx, my = e.x + cos(h_ang) * muzzle, e.y + sin(h_ang) * muzzle
                if not walls.clear(e.x, e.y, mx, my, 0.0):
                    continue
                px, py = mx, my
                vx, vy = cos(h_ang), sin(h_ang)
                rem = budget
                for bnc in range(max_b + 1):
                    if rem <= 12.0:
                        break
                    dx, dy = vx * rem, vy * rem
                    hit = walls.sweep(px, py, dx, dy, 0.0)
                    decay = wgt * (1.0 - bnc * 0.045)
                    if hit is None:
                        sdx, sdy = dx, dy
                        seg_len = rem
                    else:
                        frac, normals = hit
                        sdx, sdy = dx * frac, dy * frac
                        seg_len = rem * frac
                    if seg_len > 6.0:
                        rays.append(LaserRaySeg(px, py, sdx, sdy, e.id, decay))
                        if decay >= 0.45:
                            n_samp = max(1, int(seg_len // 55.0))
                            inv_n = 1.0 / n_samp
                            for si in range(n_samp + 1):
                                u = si * inv_n
                                cc = maze_cell(px + sdx * u, py + sdy * u)
                                prev_d = danger_cells.get(cc, 0.0)
                                if decay > prev_d:
                                    danger_cells[cc] = decay
                    if hit is None:
                        break
                    px += sdx
                    py += sdy
                    vx, vy = reflect_velocity(vx, vy, normals)
                    rem *= (1.0 - frac)
        self.laser_rays = rays
        self.laser_danger_cells = danger_cells

    def _compute_escape_sets(self, self_tank: dict):
        self.escape_sets.clear()
        if not self.enemies:
            return
        held = self_tank.get("item")
        if held in ("laser", "guided") or (held is None and int(self_tank.get("ammo", 0)) == 0):
            return
        sx, sy = float(self_tank["x"]), float(self_tank["y"])
        walls = self.walls
        tank_r = self.tank_r
        spd = self.fwd_speed
        turn_spd = self.turn_speed
        segs = self.proj_segs

        sorted_e = sorted(self.enemies.values(), key=lambda e: hypot(e.x - sx, e.y - sy))
        max_n = 1 if len(sorted_e) == 1 else 2
        for e in sorted_e[:max_n]:
            d_self = hypot(e.x - sx, e.y - sy)
            if d_self > 450.0 and len(self.enemies) > 1:
                continue
            t_hor = clamp(d_self / max(1.0, self.bullet_speed), 0.22, 0.48)
            half_t = t_hor * 0.5
            local_hazards: list[ProjSeg] = []
            cull_r = spd * t_hor + 185.0
            for seg in segs:
                if seg.t0 > t_hor + 0.20:
                    continue
                if not (seg.is_frag or seg.owner_id != e.id or seg.bounces >= 1):
                    continue
                mx = seg.x0 + seg.dx * 0.5 - e.x
                my = seg.y0 + seg.dy * 0.5 - e.y
                lim = sqrt(seg.dx * seg.dx + seg.dy * seg.dy) * 0.5 + cull_r
                if mx * mx + my * my <= lim * lim:
                    local_hazards.append(seg)

            hyps: list[EscapeHyp] = []
            for mv, tn in self._ESC_MANEUVERS:
                x, y, a = e.x, e.y, e.angle
                dead = False
                for step_i in range(2):
                    t_s0 = step_i * half_t
                    t_s1 = t_s0 + half_t + (0.14 if step_i == 1 else 0.0)
                    a = (a + tn * turn_spd * half_t) % tau
                    vx_h = cos(a) * (mv * spd)
                    vy_h = sin(a) * (mv * spd)
                    dx = vx_h * half_t
                    dy = vy_h * half_t
                    w = walls.sweep(x, y, dx, dy, tank_r)
                    if w is not None:
                        dx *= w[0]
                        dy *= w[0]
                    nx, ny = x + dx, y + dy
                    if not dead and local_hazards:
                        tvx = dx / half_t
                        tvy = dy / half_t
                        for seg in local_hazards:
                            if seg.t1 < t_s0 - EPS or seg.t0 > t_s1 + EPS:
                                continue
                            ov0 = t_s0 if t_s0 > seg.t0 else seg.t0
                            ov1 = t_s1 if t_s1 < seg.t1 else seg.t1
                            ov_dt = ov1 - ov0
                            if ov_dt <= EPS:
                                continue
                            u_t = min(1.0, (ov0 - t_s0) / half_t)
                            tx0, ty0 = x + dx * u_t, y + dy * u_t
                            u_b = (ov0 - seg.t0) / max(EPS, seg.t1 - seg.t0)
                            bx0, by0 = seg.x0 + seg.dx * u_b, seg.y0 + seg.dy * u_b
                            rdx = (seg.vx - tvx) * ov_dt
                            rdy = (seg.vy - tvy) * ov_dt
                            hr = tank_r + seg.radius + 9.0
                            if sweep_circle(bx0, by0, rdx, rdy, tx0, ty0, hr) is not None:
                                dead = True
                                break
                    x, y = nx, ny
                if not dead and self.own_guided is not None:
                    gx, gy = float(self.own_guided["x"]), float(self.own_guided["y"])
                    if hypot(x - gx, y - gy) < 75.0 and walls.clear(x, y, gx, gy):
                        dead = True
                merged = False
                for prev_h in hyps:
                    if hypot(prev_h.x - x, prev_h.y - y) < 10.0:
                        if not dead:
                            prev_h.alive = True
                        merged = True
                        break
                if not merged:
                    evx = cos(a) * (mv * spd)
                    evy = sin(a) * (mv * spd)
                    hyps.append(EscapeHyp(x, y, evx, evy, not dead))

            live_hyps = [h for h in hyps if h.alive]
            trapped_ratio = 1.0 - (len(live_hyps) / max(1, len(hyps)))
            self.escape_sets[e.id] = EnemyEscapeSet(e.id, t_hor, hyps, live_hyps, trapped_ratio)

    def _compute_crossfire_field(self):
        n = self.maze.n
        enemies = list(self.enemies.values())
        if len(enemies) <= 1:
            self.crossfire_cost = [0.0] * n
            self.enemy_isolation = {e.id: 0.0 for e in enemies}
            return

        e_cells = [(e, self.maze.cell_of(e.x, e.y)) for e in enemies]
        dist_m = self.maze.dist
        los_m = self.maze.cell_los
        centers = self.maze.centers
        costs = [0.0] * n

        for c in range(n):
            cx, cy = centers[c]
            threat_angles: list[float] = []
            los_cnt = 0
            close_cnt = 0
            for e, ec in e_cells:
                d = dist_m[ec][c]
                has_los = los_m[ec][c]
                is_laser = (e.inferred_item == "laser")
                if d <= 4 or (has_los and (d <= 6 or is_laser)):
                    threat_angles.append(atan2(e.y - cy, e.x - cx))
                    if has_los and (d <= 5 or is_laser):
                        los_cnt += 1
                    if d <= 2:
                        close_cnt += 1
            nt = len(threat_angles)
            if nt >= 2:
                max_spread = 0.0
                for i in range(nt):
                    ai = threat_angles[i]
                    for j in range(i + 1, nt):
                        sp = abs(angle_diff(ai, threat_angles[j]))
                        if sp > max_spread:
                            max_spread = sp
                cost = (nt - 1) * 20.0 + max(0, close_cnt - 1) * 48.0
                if max_spread >= 1.35:
                    cost += 130.0 + (max_spread - 1.35) * 72.0
                if los_cnt >= 2:
                    cost += (los_cnt - 1) * (85.0 if max_spread >= 1.15 else 38.0)
                costs[c] = cost
        self.crossfire_cost = costs

        iso: dict[int, float] = {}
        for e, ec in e_cells:
            other_close = 0.0
            for oe, oec in e_cells:
                if oe.id == e.id:
                    continue
                od = dist_m[ec][oec]
                if od <= 2:
                    other_close += 165.0
                elif od == 3:
                    other_close += 80.0
                elif od == 4 or los_m[ec][oec]:
                    other_close += 36.0
            iso[e.id] = other_close
        self.enemy_isolation = iso


# =============================================================================
# 3. Guided Cruise-Missile Autopilot (240 u/s, 9.9 rad/s, 4.5s)
# =============================================================================

class GuidedAutopilot:
    _PRIMS = (
        (0, 28, 0), (-1, 28, -1), (1, 28, 1),
        (-1, 1, 0), (1, 1, 0), (-1, 2, 0), (1, 2, 0),
        (-1, 4, 0), (1, 4, 0), (-1, 6, 0), (1, 6, 0),
        (-1, 9, 0), (1, 9, 0), (-1, 13, 0), (1, 13, 0),
        (-1, 18, 0), (1, 18, 0),
        (-1, 4, 1), (1, 4, -1), (-1, 8, 1), (1, 8, -1),
        (-1, 12, 1), (1, 12, -1), (0, 5, -1), (0, 5, 1),
    )

    def __init__(self, rules: dict, walls: FastWalls, maze: MazeGraph):
        self.walls = walls
        self.maze = maze
        self.tps = float(rules["ticks_per_second"])
        self.dt = 1.0 / self.tps
        tank = rules["tank"]
        bullet = rules["bullet"]
        power = rules["powerups"]
        self.tank_r = float(tank["radius"])
        self.muzzle_offset = float(tank["muzzle_offset"])
        self.mr = float(bullet["radius"])
        self.hit_r = self.tank_r + self.mr
        self.speed = float(power.get("guided_speed", 240.0))
        self.turn_speed = float(power.get("guided_turn_speed", 9.9))
        self.step_speed = self.speed * self.dt
        self.turn_step = self.turn_speed * self.dt
        self.life_ticks = int(power.get("guided_life_ticks", 270))

    def _pick_target(self, x: float, y: float, enemies: list[EnemyTrack]) -> EnemyTrack | None:
        sc = self.maze.cell_of(x, y)
        best, best_cost = None, 1e18
        for e in enemies:
            ec = self.maze.cell_of(e.x, e.y)
            cost = self.maze.dist[sc][ec] * self.maze.cs + hypot(e.x - x, e.y - y) * 0.25
            if e.shield_ticks > 30:
                cost += 260.0
            if e.has_guided_active:
                cost -= 85.0
            if self.maze.dead_depth[ec] > 0:
                cost -= 70.0
            if e.est_ammo <= 2:
                cost -= 70.0
            if len(enemies) >= 2 and any(
                oe.id != e.id and self.maze.dist[ec][self.maze.cell_of(oe.x, oe.y)] <= 2
                for oe in enemies
            ):
                cost -= 45.0
            if cost < best_cost:
                best_cost, best = cost, e
        return best

    def _waypoint(self, x: float, y: float, target: EnemyTrack) -> tuple[float, float]:
        tx, ty = target.x, target.y
        if self.walls.clear(x, y, tx, ty, self.mr + 2.2):
            lead_t = min(0.36, hypot(tx - x, ty - y) / max(1.0, self.speed))
            lx, ly = tx + target.vx * lead_t, ty + target.vy * lead_t
            if (self.walls.clear(tx, ty, lx, ly, self.tank_r - 2.0)
                    and self.walls.clear(x, y, lx, ly, self.mr + 2.2)):
                return lx, ly
            return tx, ty
        c = self.maze.cell_of(x, y)
        pred_x, pred_y = tx + target.vx * 0.25, ty + target.vy * 0.25
        goal = (self.maze.cell_of(pred_x, pred_y)
                if self.walls.clear(tx, ty, pred_x, pred_y, self.tank_r - 2.0)
                else self.maze.cell_of(tx, ty))
        if c == goal:
            return tx, ty
        path = self.maze.cell_path(c, goal)
        if len(path) <= 1:
            return tx, ty
        chosen = self.maze.centers[path[1]]
        for cell in path[1:min(len(path), 10)]:
            px, py = self.maze.centers[cell]
            if self.walls.clear(x, y, px, py, self.mr + 9.5):
                chosen = (px, py)
            else:
                break
        return chosen

    def can_launch_safely(self, x: float, y: float, angle: float,
                          enemies: list[EnemyTrack], allies: list[dict] = (),
                          stale_hold: bool = False) -> bool:
        """Gate guided launch so we NEVER disarm our body in front of an unengaged nearby threat!"""
        if not enemies:
            return False
        mx, my = x + cos(angle) * self.muzzle_offset, y + sin(angle) * self.muzzle_offset
        if not self.walls.clear(x, y, mx, my, self.mr):
            return False
        if self.walls.sweep(mx, my, cos(angle) * 24.0, sin(angle) * 24.0, self.mr) is not None:
            return False

        my_cell = self.maze.cell_of(x, y)
        nearest_e = min(
            enemies,
            key=lambda e: self.maze.dist[my_cell][self.maze.cell_of(e.x, e.y)] * 80.0 + hypot(e.x - x, e.y - y) * 0.35,
        )
        near_ec = self.maze.cell_of(nearest_e.x, nearest_e.y)
        near_path_d = self.maze.path_dist_to_goal(x, y, nearest_e.x, nearest_e.y, near_ec, radius=self.tank_r)
        any_armed_los = any(
            (not e.has_guided_active) and (e.est_ammo > 0 or e.inferred_item in ("laser", "burst"))
            and hypot(e.x - x, e.y - y) < 260.0 and self.walls.clear(x, y, e.x, e.y)
            for e in enemies
        )

        # If any armed enemy is close (<225u path, or <175u when stale_hold, or direct LOS),
        # ONLY launch if this missile directly intercepts/threatens that exact closest enemy quickly.
        close_lim = 175.0 if stale_hold else 225.0
        close_defense_only = (near_path_d < close_lim) or any_armed_los
        target = nearest_e if close_defense_only else self._pick_target(mx, my, enemies)
        if target is None:
            return False

        goal_cell = self.maze.cell_of(target.x, target.y)
        max_reach = self.speed * (self.life_ticks * self.dt) * 0.85
        if self.maze.path_dist_to_goal(mx, my, target.x, target.y, goal_cell, radius=self.mr) > max_reach:
            return False

        if close_defense_only:
            wx, wy = self._waypoint(mx, my, nearest_e)
            if abs(angle_diff(atan2(wy - my, wx - mx), angle)) > 0.68:
                return False
            # Don't launch into close defense if a SECOND armed enemy is also right next to us
            other_close = any(
                e.id != nearest_e.id and not e.has_guided_active
                and self.maze.dist[my_cell][self.maze.cell_of(e.x, e.y)] <= 2
                for e in enemies
            )
            if other_close:
                return False

        walls, ss, ts, mr, hr, dt = self.walls, self.step_speed, self.turn_step, self.mr, self.hit_r, self.dt
        ally_r = self.hit_r + 5.0
        for t1, k1, t2 in self._PRIMS[:17]:
            px, py, pa = mx, my, angle
            crashed = False
            hit_ally = False
            for step in range(20):
                pa = (pa + (t1 if step < k1 else t2) * ts) % tau
                dx, dy = cos(pa) * ss, sin(pa) * ss
                wall = walls.sweep(px, py, dx, dy, mr)
                wf = wall[0] if wall is not None else 2.0
                for al in allies:
                    af = sweep_circle(px, py, dx, dy,
                                      float(al["x"]) + float(al["vx"]) * (step * dt),
                                      float(al["y"]) + float(al["vy"]) * (step * dt), ally_r)
                    if af is not None and af < wf - EPS:
                        hit_ally = True
                        break
                if hit_ally:
                    break
                for e in enemies:
                    if close_defense_only and e.id != nearest_e.id:
                        continue
                    hf = sweep_circle(px, py, dx, dy, e.x + e.vx * (step * dt), e.y + e.vy * (step * dt), hr)
                    if hf is not None and hf < wf - EPS:
                        return True
                if wall is not None:
                    crashed = True
                    break
                px += dx
                py += dy
            if not crashed and not hit_ally:
                if not close_defense_only:
                    return True
                # In close defense, verify end of 20-tick rollout genuinely closed distance on nearest_e
                end_d = self.maze.path_dist_to_goal(px, py, nearest_e.x, nearest_e.y, near_ec, radius=mr)
                if end_d < near_path_d - 42.0:
                    return True
        return False

    def best_launch_angle(self, x: float, y: float, cur_angle: float,
                          enemies: list[EnemyTrack], allies: list[dict] = (),
                          stale_hold: bool = False) -> float | None:
        target = self._pick_target(x, y, enemies)
        if target is None:
            return None
        wx, wy = self._waypoint(x, y, target)
        desired = atan2(wy - y, wx - x)
        best_ang, best_sc = None, -1e18
        for k in range(16):
            ang = (desired + k * (tau / 16.0)) % tau
            if not self.can_launch_safely(x, y, ang, enemies, allies, stale_hold=stale_hold):
                continue
            sc = -abs(angle_diff(ang, cur_angle)) * 1.4 - abs(angle_diff(ang, desired)) * 0.85
            if sc > best_sc:
                best_sc, best_ang = sc, ang
        return best_ang

    def choose_turn(self, shot: dict, enemies: list[EnemyTrack], allies: list[dict] = ()) -> int:
        if not enemies:
            return 0
        gx, gy, ga = float(shot["x"]), float(shot["y"]), float(shot["angle"])
        horizon = min(28, max(1, int(shot.get("life_ticks", 28))))
        target = self._pick_target(gx, gy, enemies)
        if target is None:
            return 0
        tx, ty = target.x, target.y
        goal_cell = self.maze.cell_of(tx, ty)
        wx, wy = self._waypoint(gx, gy, target)
        start_d = self.maze.path_dist_to_goal(gx, gy, tx, ty, goal_cell, radius=self.mr)
        walls, ss, ts, mr, hr, dt = self.walls, self.step_speed, self.turn_step, self.mr, self.hit_r, self.dt
        ally_r = self.hit_r + 5.0
        near_allies = [
            al for al in allies
            if int(al.get("shield_ticks", 0)) <= 24 and hypot(float(al["x"]) - gx, float(al["y"]) - gy) < 170.0
        ]

        best_turn, best_val = 0, -1e18
        for t1, k1, t2 in self._PRIMS:
            x, y, a = gx, gy, ga
            crashed, crash_step = False, horizon
            hit_step, hit_unsh, hit_ally = -1, False, False
            min_wd = 99.0
            for step in range(horizon):
                a = (a + (t1 if step < k1 else t2) * ts) % tau
                dx, dy = cos(a) * ss, sin(a) * ss
                wall = walls.sweep(x, y, dx, dy, mr)
                wf = wall[0] if wall is not None else 2.0
                if near_allies:
                    for al in near_allies:
                        af = sweep_circle(x, y, dx, dy,
                                          float(al["x"]) + float(al["vx"]) * (step * dt),
                                          float(al["y"]) + float(al["vy"]) * (step * dt), ally_r)
                        if af is not None and af < wf - EPS:
                            hit_ally = True
                            crash_step = step
                            break
                    if hit_ally:
                        break
                best_hf = wf
                for e in enemies:
                    hf = sweep_circle(x, y, dx, dy, e.x + e.vx * (step * dt), e.y + e.vy * (step * dt), hr)
                    if hf is not None and hf < best_hf - EPS:
                        best_hf = hf
                        hit_step = step
                        hit_unsh = (e.shield_ticks <= step)
                if hit_step >= 0:
                    x += dx * best_hf
                    y += dy * best_hf
                    break
                if wall is not None:
                    crashed, crash_step = True, step
                    x += dx * wf
                    y += dy * wf
                    break
                x += dx
                y += dy
                if step in (5, 12, 20):
                    wd = walls.min_wall_dist(x, y)
                    if wd < min_wd:
                        min_wd = wd
            end_d = self.maze.path_dist_to_goal(x, y, tx, ty, goal_cell, radius=self.mr)
            if hit_ally:
                val = -20000.0 + crash_step * 50.0
            elif hit_step >= 0:
                val = 7500.0 - hit_step * 45.0 + (340.0 if hit_unsh else 0.0)
            elif crashed:
                val = -12500.0 + crash_step * 95.0 + (start_d - end_d) * 0.5
            else:
                desired = atan2(wy - y, wx - x)
                err = abs(angle_diff(desired, a))
                val = (start_d - end_d) * 6.8 - err * 32.0
                if walls.sweep(x, y, cos(a) * 24.0, sin(a) * 24.0, mr) is not None:
                    val -= 90.0
                wd_end = walls.min_wall_dist(x, y)
                if wd_end < min_wd:
                    min_wd = wd_end
                if min_wd < 15.0:
                    val -= (15.0 - min_wd) * 12.5
                if t1 == 0 and err < 0.12:
                    val += 0.8
            if val > best_val:
                best_val, best_turn = val, t1
        return best_turn

    def launch_turn(self, x: float, y: float, angle: float,
                    enemies: list[EnemyTrack], allies: list[dict] = ()) -> int:
        mx, my = x + cos(angle) * self.muzzle_offset, y + sin(angle) * self.muzzle_offset
        return self.choose_turn({"x": mx, "y": my, "angle": angle, "life_ticks": self.life_ticks}, enemies, allies)


# =============================================================================
# 4. WeaponBrain: Bullets, Laser, Burst Bomb & Guided Integration
# =============================================================================

@dataclass(slots=True)
class WeaponPlan:
    kind: str            # "laser" | "burst" | "bullet"
    angle: float
    angle_err: float
    score: float
    fire_now: bool
    target_id: int = -1
    bounces: int = 0
    tti: float = 0.0
    recommended_turn: int = 0
    is_checkmate: bool = False


class WeaponBrain:
    """Unified ballistics engine with ally-safety, reload discipline & deterministic 16-frag physics."""

    def __init__(self, self_id: int, rules: dict, walls: FastWalls, maze: MazeGraph):
        self.self_id = self_id
        self.rules = rules
        self.walls = walls
        self.maze = maze
        self.tps = float(rules["ticks_per_second"])
        self.dt = 1.0 / self.tps
        tank = rules["tank"]
        bullet = rules["bullet"]
        power = rules["powerups"]
        self.tank_r = float(tank["radius"])
        self.muzzle_offset = float(tank["muzzle_offset"])
        self.fwd_speed = float(tank["forward_speed"])
        self.rev_speed = float(tank["reverse_speed"])
        self.turn_speed = float(tank["turn_speed"])
        self.d_ang = self.turn_speed * self.dt
        self.bullet_r = float(bullet["radius"])
        self.bullet_speed = float(bullet["speed"])
        self.laser_max_bounces = int(power["laser_max_bounces"])
        self.laser_budget = (self.laser_max_bounces + 1) * hypot(walls.width, walls.height)
        self.burst_r = float(power.get("burst_radius", 4.0))
        self.burst_speed = float(power.get("burst_speed", 290.0))
        self.burst_life = int(power.get("burst_life_ticks", 108))
        self.frag_count = int(power.get("burst_frag_count", 16))
        self.frag_r = float(power.get("burst_frag_radius", 1.5))
        self.frag_speed = float(power.get("burst_frag_speed", 460.0))
        self.frag_life = int(power.get("burst_frag_life_ticks", 45))
        self.frag_max_bounces = int(power.get("burst_frag_max_bounces", 3))
        self.guided = GuidedAutopilot(rules, walls, maze)

    def muzzle_point(self, x: float, y: float, angle: float, radius: float) -> tuple[float, float] | None:
        mx = x + cos(angle) * self.muzzle_offset
        my = y + sin(angle) * self.muzzle_offset
        return (mx, my) if self.walls.clear(x, y, mx, my, radius) else None

    def steer(self, angle: float, move: int, turn: int) -> tuple[float, float, float]:
        angle = (angle + turn * self.d_ang) % tau
        spd = move * (self.fwd_speed if move >= 0 else self.rev_speed)
        return angle, cos(angle) * spd, sin(angle) * spd

    # ---- A. Hitscan Rebound Laser ----

    def trace_laser(self, x: float, y: float, angle: float, tanks: list[dict],
                    ally_ids: set[int] = frozenset(),
                    max_bounces: int | None = None,
                    hit_radius: float | None = None) -> tuple[list[int], int, float, bool]:
        start = self.muzzle_point(x, y, angle, 0.0)
        if start is None:
            return [], 0, 0.0, False
        px, py = start
        vx, vy = cos(angle), sin(angle)
        rem = self.laser_budget
        bounces = 0
        limit_b = self.laser_max_bounces if max_bounces is None else max_bounces
        tr = self.tank_r if hit_radius is None else hit_radius
        friendly_tr = self.tank_r + 2.0
        total_dist = 0.0
        walls = self.walls

        while rem > EPS:
            dx, dy = vx * rem, vy * rem
            wall = walls.sweep(px, py, dx, dy, 0.0)
            wall_t = wall[0] if wall is not None else 2.0
            hit_t = 2.0
            hits: list[int] = []
            for t in tanks:
                tid = int(t["id"])
                if tid == self.self_id and bounces == 0:
                    continue
                is_friendly = (tid == self.self_id) or (tid in ally_ids)
                rad_t = friendly_tr if is_friendly else tr
                ht = sweep_circle(px, py, dx, dy, float(t["x"]), float(t["y"]), rad_t)
                if ht is None or ht >= wall_t - EPS:
                    continue
                if ht < hit_t - EPS:
                    hit_t, hits = ht, [tid]
                elif abs(ht - hit_t) <= EPS:
                    hits.append(tid)
            if hits:
                bad = (self.self_id in hits) or any(tid in ally_ids for tid in hits)
                return hits, bounces, total_dist + rem * hit_t, bad
            if wall is None:
                return [], bounces, total_dist + rem, False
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

    def is_laser_safe_and_solid(self, px: float, py: float, a: float,
                                other_post: list[dict], ehits: list[int],
                                ally_ids: set[int]) -> tuple[bool, bool]:
        friendlies = [{"id": self.self_id, "x": px, "y": py}] + [
            t for t in other_post if int(t["id"]) in ally_ids
        ]
        solid_hits, _, _, solid_bad = self.trace_laser(
            px, py, a, [{"id": self.self_id, "x": px, "y": py}] + other_post,
            ally_ids=ally_ids, hit_radius=max(6.0, self.tank_r - 3.6),
        )
        is_solid = (not solid_bad) and any(tid in ehits for tid in solid_hits)
        if is_solid:
            return True, True
        _, _, _, miss_bad = self.trace_laser(px, py, a, friendlies, ally_ids=ally_ids)
        return (not miss_bad), False

    def find_instant_laser(self, self_tank: dict, obs_tanks: list[dict],
                           enemies: list[EnemyTrack], ally_ids: set[int],
                           urgent: bool = False) -> tuple[int, int, float] | None:
        dt = self.dt
        sx, sy, sa = float(self_tank["x"]), float(self_tank["y"]), float(self_tank["angle"])
        enemy_map = {e.id: e for e in enemies}
        has_unshielded = any(e.shield_ticks == 0 for e in enemies)
        other_post = []
        for t in obs_tanks:
            tid = int(t["id"])
            if tid == self.self_id:
                continue
            dx, dy = float(t["vx"]) * dt, float(t["vy"]) * dt
            w = self.walls.sweep(float(t["x"]), float(t["y"]), dx, dy, self.tank_r)
            sp = w[0] if w is not None else 1.0
            other_post.append({"id": tid, "x": float(t["x"]) + dx * sp, "y": float(t["y"]) + dy * sp})

        best, best_sc = None, -1e9
        for mv in (1, -1, 0):
            for tn in (0, -1, 1):
                a, vx, vy = self.steer(sa, mv, tn)
                dx, dy = vx * dt, vy * dt
                w = self.walls.sweep(sx, sy, dx, dy, self.tank_r)
                sp = w[0] if w is not None else 1.0
                px, py = sx + dx * sp, sy + dy * sp
                hits, bounces, dist, hit_friendly = self.trace_laser(
                    px, py, a, [{"id": self.self_id, "x": px, "y": py}] + other_post, ally_ids=ally_ids
                )
                if hit_friendly or not hits:
                    continue
                ehits = [tid for tid in hits if tid in enemy_map]
                if not ehits:
                    continue
                safe_ok, is_solid = self.is_laser_safe_and_solid(px, py, a, other_post, ehits, ally_ids)
                if not safe_ok:
                    continue
                if not is_solid and not urgent:
                    if all(hypot(enemy_map[tid].vx, enemy_map[tid].vy) > 95.0 for tid in ehits):
                        mid_h, _, _, mid_bad = self.trace_laser(
                            px, py, a, [{"id": self.self_id, "x": px, "y": py}] + other_post,
                            ally_ids=ally_ids, hit_radius=self.tank_r - 2.0,
                        )
                        if mid_bad or not any(tid in ehits for tid in mid_h):
                            continue
                unsh = [tid for tid in ehits if enemy_map[tid].shield_ticks == 0]
                if not unsh and not urgent:
                    if has_unshielded:
                        continue
                    min_sh = min((enemy_map[tid].shield_ticks for tid in ehits), default=0)
                    if min_sh <= 140:
                        continue
                g_bonus = sum(90.0 for tid in ehits if enemy_map[tid].has_guided_active)
                l_bonus = sum(110.0 for tid in ehits if enemy_map[tid].inferred_item == "laser")
                mv_bonus = 6.0 if mv != 0 else 0.0
                sc = (len(unsh) * 250.0 + len(ehits) * 85.0 + (65.0 if is_solid else 0.0)
                      + g_bonus + l_bonus + mv_bonus - bounces * 8.0 - dist * 0.03)
                if sc > best_sc:
                    best_sc, best = sc, (mv, tn, sc)
        return best

    def plan_laser(self, self_tank: dict, world: WorldModel, deadline: float) -> WeaponPlan | None:
        sx, sy, sa = float(self_tank["x"]), float(self_tank["y"]), float(self_tank["angle"])
        enemies = list(world.enemies.values())
        ally_ids = world.ally_ids
        best: WeaponPlan | None = None
        enemy_sh = {e.id: e.shield_ticks for e in enemies}
        for n_abs in range(1, 30):
            if perf_counter() > deadline:
                break
            t_fut = n_abs * self.dt
            tanks_fut = [{"id": self.self_id, "x": sx, "y": sy}]
            for al in world.allies:
                adx, ady = float(al["vx"]) * t_fut, float(al["vy"]) * t_fut
                wa = self.walls.sweep(float(al["x"]), float(al["y"]), adx, ady, self.tank_r)
                spa = wa[0] if wa is not None else 1.0
                tanks_fut.append({"id": int(al["id"]), "x": float(al["x"]) + adx * spa, "y": float(al["y"]) + ady * spa})
            for e in enemies:
                edx, edy = e.vx * t_fut, e.vy * t_fut
                w = self.walls.sweep(e.x, e.y, edx, edy, self.tank_r)
                sp = w[0] if w is not None else 1.0
                tanks_fut.append({"id": e.id, "x": e.x + edx * sp, "y": e.y + edy * sp})
            for sign in (-1, 1):
                ang = (sa + sign * n_abs * self.d_ang) % tau
                hits, bounces, dist, hit_bad = self.trace_laser(
                    sx, sy, ang, tanks_fut, ally_ids=ally_ids, max_bounces=12
                )
                if hit_bad or not hits:
                    continue
                ehits = [tid for tid in hits if tid in enemy_sh]
                if not ehits:
                    continue
                tid = ehits[0]
                sh_pen = 120.0 if enemy_sh.get(tid, 0) > n_abs else 0.0
                sc = 490.0 - n_abs * 11.0 - bounces * 8.5 - dist * 0.032 - sh_pen
                if best is None or sc > best.score:
                    best = WeaponPlan("laser", ang, sign * n_abs * self.d_ang, sc,
                                      False, tid, bounces, t_fut, sign, True)
            if best is not None and n_abs >= 5 and best.score > 385.0:
                break
        return best

    # ---- B. Lead & Mirror Reflection Solvers ----

    def solve_lead(self, sx: float, sy: float, ex: float, ey: float,
                   evx: float, evy: float, speed: float) -> tuple[float, float] | None:
        rx, ry = ex - sx, ey - sy
        a = evx * evx + evy * evy - speed * speed
        b = 2.0 * (rx * evx + ry * evy)
        c = rx * rx + ry * ry
        t = None
        if abs(a) <= EPS:
            if b < -EPS:
                t = -c / b
        else:
            disc = b * b - 4.0 * a * c
            if disc >= 0.0:
                sd = sqrt(disc)
                cands = [v for v in ((-b - sd) / (2.0 * a), (-b + sd) / (2.0 * a)) if v > 0.0]
                if cands:
                    t = min(cands)
        if t is None or t > 1.75:
            return None
        t_adj = max(0.0, t - self.muzzle_offset / speed)
        ix, iy = ex + evx * t_adj, ey + evy * t_adj
        w = self.walls.sweep(ex, ey, ix - ex, iy - ey, self.tank_r)
        if w is not None:
            ix = ex + (ix - ex) * w[0]
            iy = ey + (iy - ey) * w[0]
            t_adj = max(0.0, (hypot(ix - sx, iy - sy) - self.muzzle_offset) / speed)
        return atan2(iy - sy, ix - sx), t_adj

    def mirror_angles(self, sx: float, sy: float, tx: float, ty: float,
                      vx: float = 0.0, vy: float = 0.0, speed: float = 360.0) -> list[float]:
        angles: list[float] = []
        r_lim = 430.0
        h_planes: list[float] = []
        v_planes: list[float] = []
        seen_h: set[int] = set()
        seen_v: set[int] = set()
        dist = hypot(tx - sx, ty - sy)
        t_bank = clamp((dist * 1.15) / max(1.0, speed), 0.10, 1.00)
        px_e, py_e = tx + vx * t_bank, ty + vy * t_bank
        if hypot(vx, vy) > 15.0:
            w = self.walls.sweep(tx, ty, px_e - tx, py_e - ty, self.tank_r)
            if w is not None:
                px_e = tx + (px_e - tx) * w[0]
                py_e = ty + (py_e - ty) * w[0]
            targets = ((px_e, py_e), (tx, ty))
        else:
            targets = ((tx, ty),)
        for wy, _, _ in self.walls.h_walls:
            if abs(wy - sy) > r_lim and abs(wy - ty) > r_lim:
                continue
            k = int(round(wy))
            if k in seen_h:
                continue
            seen_h.add(k)
            h_planes.append(wy)
            for gx, gy in targets:
                angles.append(atan2(2.0 * wy - gy - sy, gx - sx))
        for wx, _, _ in self.walls.v_walls:
            if abs(wx - sx) > r_lim and abs(wx - tx) > r_lim:
                continue
            k = int(round(wx))
            if k in seen_v:
                continue
            seen_v.add(k)
            v_planes.append(wx)
            for gx, gy in targets:
                angles.append(atan2(gy - sy, 2.0 * wx - gx - sx))
        if dist < 360.0:
            mid_x, mid_y = 0.5 * (sx + tx), 0.5 * (sy + ty)
            h_planes.sort(key=lambda wy: abs(wy - mid_y))
            v_planes.sort(key=lambda wx: abs(wx - mid_x))
            gx, gy = targets[0]
            for wy in h_planes[:4]:
                my = 2.0 * wy - gy
                for wx in v_planes[:4]:
                    angles.append(atan2(my - sy, 2.0 * wx - gx - sx))
        return angles

    # ---- C. Normal Bullets: Direct-LOS Duel Priority, Checkmate Pincers & Reload Harvester ----

    def is_bullet_safe(self, x: float, y: float, vx_self: float, vy_self: float,
                       angle: float, allies: list[dict] = (), horizon: float = 1.30,
                       extra_pad: float = 0.0, max_bounces: int = 6) -> bool:
        start = self.muzzle_point(x, y, angle, self.bullet_r)
        if start is None:
            return False
        px, py = start
        ux, uy = cos(angle), sin(angle)
        vx, vy = ux * self.bullet_speed, uy * self.bullet_speed
        rem = horizon
        t_cur = 0.0
        bounces = 0
        walls = self.walls
        b_rad = self.bullet_r
        danger_r = self.tank_r + b_rad + 5.2 + extra_pad
        danger_r2 = danger_r * danger_r
        ally_r = self.tank_r + b_rad + 3.8

        fx1_dx, fy1_dy = vx_self * 0.24, vy_self * 0.24
        fw1 = walls.sweep(x, y, fx1_dx, fy1_dy, self.tank_r)
        sp1 = fw1[0] if fw1 is not None else 1.0
        fx1, fy1 = x + fx1_dx * sp1, y + fy1_dy * sp1

        while rem > EPS and bounces <= max_bounces:
            dx, dy = vx * rem, vy * rem
            wall = walls.sweep(px, py, dx, dy, b_rad)
            wt = wall[0] if wall is not None else 1.0
            seg_dt = rem * wt
            seg_dx, seg_dy = dx * wt, dy * wt
            if allies and bounces <= 2 and t_cur < 0.85:
                for al in allies:
                    if int(al.get("shield_ticks", 0)) > int((t_cur + seg_dt) * self.tps) + 8:
                        continue
                    ax, ay = float(al["x"]), float(al["y"])
                    avx, avy = float(al["vx"]), float(al["vy"])
                    if sweep_circle(px, py, seg_dx - avx * seg_dt, seg_dy - avy * seg_dt,
                                    ax + avx * t_cur, ay + avy * t_cur, ally_r) is not None:
                        return False
                    if bounces == 0 and sweep_circle(px, py, seg_dx, seg_dy, ax, ay, ally_r - 0.8) is not None:
                        return False
            if bounces >= 1 and seg_dt > EPS:
                if t_cur < 0.65 and point_seg_dist_sq(x, y, px, py, px + seg_dx, py + seg_dy) <= danger_r2:
                    return False
                if t_cur < 1.05 and point_seg_dist_sq(fx1, fy1, px, py, px + seg_dx, py + seg_dy) <= danger_r2:
                    return False
                sx0, sy0 = x + vx_self * t_cur, y + vy_self * t_cur
                if sweep_circle(px, py, seg_dx - vx_self * seg_dt, seg_dy - vy_self * seg_dt,
                                sx0, sy0, danger_r) is not None:
                    return False
            if wall is None:
                break
            frac, normals = wall
            seg_len = hypot(seg_dx, seg_dy)
            px += seg_dx
            py += seg_dy
            t_cur += seg_dt
            bounces += 1
            nvx, nvy = reflect_velocity(vx, vy, normals)
            if bounces == 1 and seg_len < 48.0:
                if (nvx * (-ux) + nvy * (-uy)) / max(1.0, self.bullet_speed) > 0.62:
                    return False
            vx, vy = nvx, nvy
            rem *= (1.0 - frac)
        return True

    def eval_bullet_angle(
        self, x: float, y: float, vx_self: float, vy_self: float, angle: float,
        world: WorldModel, ammo: int, boxes: list[dict],
        allow_self_risk: bool = False, reload_ticks: int = 0,
    ) -> tuple[float, int, int, float, bool]:
        """Single source of truth for normal bullet value. Returns (score, eid, bounces, tti, is_cm)."""
        tight_wall = self.walls.min_wall_dist(x, y) < 17.5
        in_own_dead_end = self.maze.dead_depth[self.maze.cell_of(x, y)] > 0
        if not allow_self_risk:
            if world.own_close_bullets >= 2 or in_own_dead_end:
                # Prevent flooding tight pockets / dead-ends with self-lethal ricochets!
                if not self.is_bullet_safe(x, y, vx_self, vy_self, angle, world.allies,
                                           horizon=1.85, extra_pad=1.5, max_bounces=8):
                    return -1e9, -1, 0, 99.0, False
            elif not self.is_bullet_safe(x, y, vx_self, vy_self, angle, world.allies,
                                         extra_pad=(1.2 if tight_wall else 0.0)):
                return -1e9, -1, 0, 99.0, False
        elif not self.is_bullet_safe(x, y, vx_self, vy_self, angle, world.allies, horizon=0.28):
            return -1e9, -1, 0, 99.0, False

        start = self.muzzle_point(x, y, angle, self.bullet_r)
        if start is None:
            return -1e9, -1, 0, 99.0, False

        enemies = list(world.enemies.values())
        if not enemies:
            return -1e9, -1, 0, 99.0, False

        # Identify immediate close-LOS threats so we NEVER shoot 2-bounce trick shots away from a duel!
        imm_los_angles: list[float] = []
        for e in enemies:
            de0 = hypot(e.x - x, e.y - y)
            if de0 <= 235.0 and (not e.has_guided_active) and self.walls.clear(x, y, e.x, e.y):
                imm_los_angles.append(atan2(e.y - y, e.x - x))

        low_ammo = (ammo <= 2)
        mid_ammo = (ammo <= 4)
        near_full_reload = (ammo <= 5 and 0 < reload_ticks <= 96)
        in_salvo = (world.tick - world.own_last_bullet_tick <= 14)
        max_t = 0.45 if low_ammo else (0.72 if mid_ammo else 0.98)
        max_b = 0 if (ammo == 1 or in_own_dead_end or tight_wall) else (
            1 if (low_ammo or mid_ammo or world.own_close_bullets >= 2 or imm_los_angles) else 2
        )
        walls = self.walls
        b_rad = self.bullet_r
        hit_r = self.tank_r + b_rad

        px, py = start
        vx, vy = cos(angle) * self.bullet_speed, sin(angle) * self.bullet_speed
        rem = max_t
        t_cur = 0.0
        bnc = 0
        segs: list[tuple[float, float, float, float, float, float, int]] = []
        while rem > EPS:
            dx, dy = vx * rem, vy * rem
            wall = walls.sweep(px, py, dx, dy, b_rad)
            wt = wall[0] if wall is not None else 1.0
            seg_dt = rem * wt
            seg_dx, seg_dy = dx * wt, dy * wt
            if seg_dt > EPS:
                segs.append((t_cur, seg_dt, px, py, seg_dx, seg_dy, bnc))
            if wall is None or bnc >= max_b:
                break
            frac, normals = wall
            px += seg_dx
            py += seg_dy
            t_cur += seg_dt
            bnc += 1
            vx, vy = reflect_velocity(vx, vy, normals)
            rem *= (1.0 - frac)

        if not segs:
            return -1e9, -1, 0, 99.0, False

        best_sc = -1e9
        best_eid = -1
        best_bnc = 0
        best_tti = 99.0
        best_cm = False

        for e in enemies:
            direct_hit = False
            lead_quality = 0.0
            miss_d = hit_r
            hit_tti = 99.0
            hit_bnc = 0
            e_spd = hypot(e.vx, e.vy)
            for s_t0, s_dt, sx0, sy0, sdx, sdy, sb in segs:
                eff_r = max(self.tank_r * 0.86, hit_r - min(1.8, s_t0 * 1.4))
                # 1.0x linear moving lead
                ex0, ey0 = e.x + e.vx * s_t0, e.y + e.vy * s_t0
                rdx, rdy = sdx - e.vx * s_dt, sdy - e.vy * s_dt
                ht = sweep_circle(sx0, sy0, rdx, rdy, ex0, ey0, eff_r)
                if ht is not None:
                    t_imp = s_t0 + ht * s_dt
                    ix, iy = e.x + e.vx * t_imp, e.y + e.vy * t_imp
                    if walls.clear(e.x, e.y, ix, iy, self.tank_r - 1.5):
                        direct_hit = True
                        lead_quality = 1.0
                        hit_tti = t_imp
                        hit_bnc = sb
                        rl2 = rdx * rdx + rdy * rdy
                        u_cl = 0.0 if rl2 <= EPS else clamp(((ex0 - sx0) * rdx + (ey0 - sy0) * rdy) / rl2, 0.0, 1.0)
                        miss_d = hypot(sx0 + u_cl * rdx - ex0, sy0 + u_cl * rdy - ey0)
                        break
                # 0.55x braking / cornering lead
                if s_t0 < 0.65 and e_spd > 45.0:
                    evx2, evy2 = e.vx * 0.55, e.vy * 0.55
                    ex2, ey2 = e.x + evx2 * s_t0, e.y + evy2 * s_t0
                    rdx2, rdy2 = sdx - evx2 * s_dt, sdy - evy2 * s_dt
                    ht2 = sweep_circle(sx0, sy0, rdx2, rdy2, ex2, ey2, eff_r)
                    if ht2 is not None:
                        t_imp2 = s_t0 + ht2 * s_dt
                        ix2, iy2 = e.x + evx2 * t_imp2, e.y + evy2 * t_imp2
                        if walls.clear(e.x, e.y, ix2, iy2, self.tank_r - 1.5):
                            direct_hit = True
                            lead_quality = 0.76
                            hit_tti = t_imp2
                            hit_bnc = sb
                            rl2 = rdx2 * rdx2 + rdy2 * rdy2
                            u_cl = 0.0 if rl2 <= EPS else clamp(((ex2 - sx0) * rdx2 + (ey2 - sy0) * rdy2) / rl2, 0.0, 1.0)
                            miss_d = hypot(sx0 + u_cl * rdx2 - ex2, sy0 + u_cl * rdy2 - ey2)
                            break
                # Stationary / point-blank check
                if (e_spd < 50.0 and s_t0 < 0.62) or s_t0 < 0.20:
                    ht0 = sweep_circle(sx0, sy0, sdx, sdy, e.x, e.y, eff_r)
                    if ht0 is not None:
                        direct_hit = True
                        lead_quality = 0.88 if e_spd < 50.0 else 0.92
                        hit_tti = s_t0 + ht0 * s_dt
                        hit_bnc = sb
                        rl2 = sdx * sdx + sdy * sdy
                        u_cl = 0.0 if rl2 <= EPS else clamp(((e.x - sx0) * sdx + (e.y - sy0) * sdy) / rl2, 0.0, 1.0)
                        miss_d = hypot(sx0 + u_cl * sdx - e.x, sy0 + u_cl * sdy - e.y)
                        break

            # Escape-Set Checkmate Coverage
            esc = world.escape_sets.get(e.id)
            live_covered = 0
            esc_tti = 99.0
            esc_bnc = 0
            if esc is not None and esc.live_hyps:
                live_n = len(esc.live_hyps)
                t_h = esc.t_horizon
                for h in esc.live_hyps:
                    for s_t0, s_dt, sx0, sy0, sdx, sdy, sb in segs:
                        if s_t0 > t_h + 0.28:
                            break
                        if s_t0 + s_dt < t_h - 0.26:
                            continue
                        ht_e = sweep_circle(sx0, sy0, sdx, sdy, h.x, h.y, hit_r + 2.8)
                        if ht_e is not None:
                            live_covered += 1
                            t_hit = s_t0 + ht_e * s_dt
                            if t_hit < esc_tti:
                                esc_tti = t_hit
                                esc_bnc = sb
                            break
            else:
                live_n = 0

            cov_ratio = (live_covered / live_n) if live_n > 0 else 0.0
            esc_trapped = (esc.trapped_ratio if esc is not None else 0.0)
            cm_tti_lim = 0.45 if low_ammo else 0.78
            is_cm = (live_n > 0 and esc_tti <= cm_tti_lim and esc_bnc <= 1) and (
                (live_n <= 3 and cov_ratio >= 0.50)
                or cov_ratio >= 0.66
                or (esc_trapped >= 0.28 and live_covered >= 2 and cov_ratio >= 0.45 and esc_tti <= 0.58)
            )
            dist_e = hypot(e.x - x, e.y - y)

            # 2-Shot Tight Pincer Follow-Up (Shot #2 only, when ammo >= 4 & dist <= 215u)
            is_pincer_2 = False
            fan_tti = 99.0
            fan_bnc = 0
            if (not direct_hit and in_salvo and world.own_last_shot_target == e.id
                    and world.own_volley_idx == 1 and ammo >= 4 and dist_e <= 215.0):
                ang_sp = abs(angle_diff(angle, world.own_last_shot_angle))
                if 0.09 <= ang_sp <= 0.36:
                    if live_covered >= 2 and esc_tti <= 0.60 and esc_bnc <= 1:
                        is_pincer_2 = True
                        fan_tti = esc_tti
                        fan_bnc = esc_bnc
                    else:
                        for s_t0, s_dt, sx0, sy0, sdx, sdy, sb in segs:
                            if sb > 0 or s_t0 > 0.52:
                                break
                            ex0, ey0 = e.x + e.vx * s_t0, e.y + e.vy * s_t0
                            rdx, rdy = sdx - e.vx * s_dt, sdy - e.vy * s_dt
                            ht_f = sweep_circle(sx0, sy0, rdx, rdy, ex0, ey0, hit_r + 16.0)
                            if ht_f is not None:
                                is_pincer_2 = True
                                fan_tti = s_t0 + ht_f * s_dt
                                fan_bnc = sb
                                break

            valid_pinch = (not direct_hit) and (
                is_cm or is_pincer_2
                or (ammo >= 5 and live_covered >= 2 and esc_trapped >= 0.28 and esc_tti <= 0.58 and esc_bnc <= 1)
                or (ammo >= 6 and live_covered >= 3 and esc_tti <= 0.62 and esc_bnc <= 1)
            )
            if not direct_hit and not valid_pinch:
                continue

            if e.shield_ticks > 28 and ammo <= 5:
                continue

            tti = hit_tti if direct_hit else (fan_tti if is_pincer_2 else esc_tti)
            bnc_used = hit_bnc if direct_hit else (fan_bnc if is_pincer_2 else esc_bnc)

            # Never fire a bank shot angled away when an armed enemy is in immediate 0-bounce LOS!
            if imm_los_angles and bnc_used >= 1 and not (is_cm and tti <= 0.34):
                if min(abs(angle_diff(angle, la)) for la in imm_los_angles) > 0.52:
                    continue

            ec = self.maze.cell_of(e.x, e.y)
            in_dead_end = self.maze.dead_depth[ec] > 0
            distracted = abs(angle_diff(atan2(y - e.y, x - e.x), e.angle)) > 1.15
            vulnerable = (in_dead_end or distracted or e.has_guided_active
                          or e.has_burst_active or e.est_ammo <= 1)
            box_hot = bool(boxes and any(self.maze.dist[ec][self.maze.cell_of(float(b["x"]), float(b["y"]))] <= 2 for b in boxes))

            if not allow_self_risk:
                if ammo <= 1 and 0 < reload_ticks <= 42 and not is_cm:
                    if not (direct_hit and bnc_used == 0 and tti <= 0.30 and miss_d <= 8.5):
                        continue
                if near_full_reload and not is_cm and not is_pincer_2:
                    crisp_close = direct_hit and bnc_used == 0 and tti <= 0.44 and miss_d <= 9.5
                    crisp_vuln = direct_hit and (vulnerable or box_hot) and bnc_used <= 1 and tti <= 0.54 and miss_d <= 9.8
                    if not (crisp_close or crisp_vuln):
                        continue
                if not is_cm and not is_pincer_2 and not vulnerable and not box_hot:
                    if dist_e > 285.0 and e_spd > 80.0 and (bnc_used > 0 or miss_d > 9.0):
                        continue
                if ammo <= 1:
                    if not (is_cm and tti <= 0.36) and not (direct_hit and bnc_used == 0 and tti <= 0.34 and miss_d <= 8.5):
                        continue
                elif low_ammo:
                    if not (is_cm and tti <= 0.48) and not (direct_hit and bnc_used == 0 and tti <= 0.45 and miss_d <= 9.8):
                        if not (direct_hit and in_dead_end and bnc_used <= 1 and tti <= 0.46):
                            continue
                elif mid_ammo:
                    if not is_cm and not is_pincer_2:
                        if dist_e > 255.0 and not vulnerable and not box_hot:
                            continue
                        if dist_e > 195.0 and bnc_used > 0 and not vulnerable:
                            continue
                        crisp_mid_direct = (direct_hit and bnc_used == 0 and tti <= 0.45 and miss_d <= 11.2)
                        if not crisp_mid_direct and not (direct_hit and bnc_used <= 1 and tti <= 0.66 and miss_d <= 10.2):
                            continue
                else:
                    if not is_cm and not is_pincer_2 and bnc_used >= 2 and (tti > 0.72 or dist_e > 245.0 or miss_d > 9.0):
                        continue

            sc = 0.0
            if direct_hit:
                center_bonus = max(0.0, hit_r - miss_d) * 5.6
                sc += (175.0 + 32.0 * lead_quality + center_bonus) - tti * 95.0 - bnc_used * 32.0
            elif is_pincer_2:
                sc += 205.0 - tti * 82.0 - bnc_used * 25.0
            else:
                sc += 128.0 - tti * 78.0 - bnc_used * 30.0

            # Strong direct-LOS threat bonus (win face-to-face duels immediately!)
            if bnc_used == 0 and dist_e <= 235.0 and self.walls.clear(x, y, e.x, e.y):
                sc += 62.0

            if live_n > 0 and live_covered > 0:
                sc += live_covered * 24.0 + cov_ratio * 76.0
                if is_cm:
                    sc += 118.0 + (esc.trapped_ratio * 70.0 if esc is not None else 0.0)
                elif esc is not None and esc.trapped_ratio >= 0.35:
                    sc += 46.0

            if in_salvo and world.own_last_shot_target == e.id:
                ang_spread = abs(angle_diff(angle, world.own_last_shot_angle))
                if 0.09 <= ang_spread <= 0.32 and dist_e < 230.0:
                    sc += 48.0
                elif ang_spread < 0.065 and dist_e > 115.0:
                    sc -= 75.0

            if in_dead_end:
                sc += 52.0
                if direct_hit and tti <= 0.58:
                    is_cm = True
            if e.has_guided_active:
                sc += 85.0
            elif e.has_burst_active:
                sc += 50.0
            if e.est_ammo <= 1:
                sc += 65.0
            if e.inferred_item == "laser":
                sc += 55.0
            if e.shield_ticks > 28:
                sc -= 70.0
            if distracted:
                sc += 38.0
            if box_hot:
                sc += 52.0

            min_floor = 135.0 if low_ammo else (112.0 if mid_ammo else 92.0)
            if not allow_self_risk and not is_cm and not is_pincer_2 and sc < min_floor:
                continue

            if sc > best_sc:
                best_sc, best_eid, best_bnc, best_tti, best_cm = sc, e.id, bnc_used, tti, is_cm

        return best_sc, best_eid, best_bnc, best_tti, best_cm

    def plan_bullet(self, self_tank: dict, world: WorldModel, ammo: int,
                    boxes: list[dict], deadline: float) -> WeaponPlan | None:
        if ammo <= 0 or not world.enemies:
            return None
        sx, sy, sa = float(self_tank["x"]), float(self_tank["y"]), float(self_tank["angle"])
        svx, svy = float(self_tank["vx"]), float(self_tank["vy"])
        enemies = list(world.enemies.values())
        tick = world.tick

        cands: list[tuple[float, float]] = [(sa, 55.0)]
        has_imm_los = False
        for e in enemies:
            dist = hypot(e.x - sx, e.y - sy)
            has_los = self.walls.clear(sx, sy, e.x, e.y)
            if has_los and dist <= 235.0 and not e.has_guided_active:
                has_imm_los = True
            los_boost = 45.0 if (has_los and dist <= 245.0) else 0.0
            cands.append((atan2(e.y - sy, e.x - sx), 32.0 + los_boost))
            lead = self.solve_lead(sx, sy, e.x, e.y, e.vx, e.vy, self.bullet_speed)
            if lead is not None:
                cands.append((lead[0], 54.0 + los_boost))
                if abs(e.d_angle) > 0.022 and hypot(e.vx, e.vy) > 55.0:
                    rot = clamp(e.d_angle * lead[1] * self.tps * 0.48, -0.48, 0.48)
                    cr, sr = cos(rot), sin(rot)
                    cvx, cvy = e.vx * cr - e.vy * sr, e.vx * sr + e.vy * cr
                    cl = self.solve_lead(sx, sy, e.x, e.y, cvx, cvy, self.bullet_speed)
                    if cl is not None:
                        cands.append((cl[0], 46.0 + los_boost))
                hl = self.solve_lead(sx, sy, e.x, e.y, e.vx * 0.55, e.vy * 0.55, self.bullet_speed)
                if hl is not None:
                    cands.append((hl[0], 38.0 + los_boost))
                if (ammo >= 4 and dist <= 205.0
                        and tick - world.own_last_bullet_tick <= 14
                        and world.own_last_shot_target == e.id and world.own_volley_idx == 1):
                    spread = clamp(28.0 / max(70.0, dist), 0.11, 0.24)
                    cands.append(((lead[0] + spread) % tau, 64.0))
                    cands.append(((lead[0] - spread) % tau, 64.0))
            in_e_salvo = (tick - world.own_last_bullet_tick <= 15 and world.own_last_shot_target == e.id)
            if (in_e_salvo or hypot(e.vx, e.vy) > 65.0) and dist <= 240.0 and ammo >= 4:
                rv_sgn = -1.0 if (e.vx * cos(e.angle) + e.vy * sin(e.angle)) >= -10.0 else 1.0
                rvx = e.x + rv_sgn * cos(e.angle) * 48.0
                rvy = e.y + rv_sgn * sin(e.angle) * 48.0
                wrv = self.walls.sweep(e.x, e.y, rvx - e.x, rvy - e.y, self.tank_r)
                if wrv is not None:
                    rvx = e.x + (rvx - e.x) * wrv[0]
                    rvy = e.y + (rvy - e.y) * wrv[0]
                cands.append((atan2(rvy - sy, rvx - sx), 60.0 if in_e_salvo else 36.0))
            esc = world.escape_sets.get(e.id)
            if esc is not None and esc.live_hyps:
                esc_prio = 65.0 if (esc.trapped_ratio >= 0.28 or len(esc.live_hyps) <= 3) else 38.0
                cx_l = sum(h.x for h in esc.live_hyps) / len(esc.live_hyps)
                cy_l = sum(h.y for h in esc.live_hyps) / len(esc.live_hyps)
                cands.append((atan2(cy_l - sy, cx_l - sx), esc_prio + 4.0))
                for h in esc.live_hyps:
                    cands.append((atan2(h.y - sy, h.x - sx), esc_prio))
            if dist < 440.0 and ammo >= 3 and not has_imm_los:
                for mang in self.mirror_angles(sx, sy, e.x, e.y, e.vx, e.vy, self.bullet_speed)[:8]:
                    cands.append((mang, 18.0))

        if ammo >= 4:
            for n in (-8, -5, -3, -2, -1, 1, 2, 3, 5, 8):
                cands.append(((sa + n * self.d_ang) % tau, 10.0))

        cands.sort(key=lambda item: (-item[1] * 0.018 + abs(angle_diff(item[0], sa))))
        max_cands = 10 if perf_counter() > deadline - 0.003 else 16
        filtered: list[float] = []
        for ang, _ in cands:
            if not any(abs(angle_diff(ang, pa)) < 0.038 for pa in filtered):
                filtered.append(ang)
            if len(filtered) >= max_cands:
                break

        best: WeaponPlan | None = None
        tested_steps: set[int] = set()
        rel_ticks = int(self_tank.get("reload_ticks", 0))
        for ci, ang in enumerate(filtered):
            if perf_counter() > deadline:
                break
            raw_err = angle_diff(ang, sa)
            f_steps = raw_err / self.d_ang
            n0 = int(floor(f_steps))
            n1 = n0 + 1
            pair = (n0, n1) if abs(f_steps - n0) <= abs(n1 - f_steps) else (n1, n0)
            steps_to_try = pair if ci < 5 else (pair[0],)
            for n_steps in steps_to_try:
                if n_steps in tested_steps or abs(n_steps) > 32:
                    continue
                tested_steps.add(n_steps)
                disc_ang = (sa + n_steps * self.d_ang) % tau
                sc, eid, bnc, tti, is_cm = self.eval_bullet_angle(
                    sx, sy, svx, svy, disc_ang, world, ammo, boxes, reload_ticks=rel_ticks
                )
                if eid == -1 or sc <= 0.0:
                    continue
                if n_steps == 0:
                    e_hit = world.enemies.get(eid)
                    t_dist = hypot(e_hit.x - sx, e_hit.y - sy) if e_hit else 220.0
                    if not world.is_shot_spaced(tick, disc_ang, t_dist, is_cm, ammo, eid):
                        continue
                turn_ticks = abs(n_steps)
                tot_sc = sc - turn_ticks * 2.8 - (60.0 if (ammo <= 2 and turn_ticks > 9) else 0.0)
                if best is None or tot_sc > best.score:
                    rec_t = 1 if n_steps > 0 else (-1 if n_steps < 0 else 0)
                    best = WeaponPlan("bullet", disc_ang, n_steps * self.d_ang, tot_sc,
                                      n_steps == 0, eid, bnc, tti, rec_t, is_cm)
        return best

    # ---- D. Burst Bomb: Deterministic 16-Ray Fragment Safety, Airburst & Anti-Disarm ----

    def _check_burst_friendly_safe(self, bx: float, by: float, bvx: float, bvy: float,
                                   sx: float, sy: float, svx: float, svy: float,
                                   has_shield: bool, allies: list[dict] = (),
                                   advance_s: float = 0.0) -> bool:
        walls = self.walls
        base = atan2(bvy, bvx) if (bvx or bvy) else 0.0
        n = self.frag_count
        f_spd = self.frag_speed
        f_r = self.frag_r
        f_life = self.frag_life * self.dt
        f_max_b = self.frag_max_bounces
        self_r = self.tank_r + f_r + 6.2
        ally_r = self.tank_r + f_r + 3.8
        unshielded_allies = [
            (
                float(a["x"]) + float(a["vx"]) * advance_s,
                float(a["y"]) + float(a["vy"]) * advance_s,
                float(a["vx"]), float(a["vy"]),
            )
            for a in allies
            if int(a.get("shield_ticks", 0)) <= int((advance_s + 0.45) * self.tps)
        ]
        if has_shield and not unshielded_allies:
            return True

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
                wf = wall[0] if wall is not None else 1.0
                sdx, sdy = dx * wf, dy * wf
                sdt = rem * wf
                if not has_shield:
                    if sweep_circle(px, py, sdx, sdy, sx, sy, self_r) is not None:
                        return False
                    if svx != 0.0 or svy != 0.0:
                        if sweep_circle(px, py, sdx - svx * sdt, sdy - svy * sdt,
                                        sx + svx * t_cur, sy + svy * t_cur, self_r - 0.5) is not None:
                            return False
                for ax, ay, avx, avy in unshielded_allies:
                    if sweep_circle(px, py, sdx, sdy, ax, ay, ally_r) is not None:
                        return False
                    if sweep_circle(px, py, sdx - avx * sdt, sdy - avy * sdt,
                                    ax + avx * t_cur, ay + avy * t_cur, ally_r - 0.5) is not None:
                        return False
                if wall is None or bnc >= f_max_b:
                    break
                px += sdx
                py += sdy
                t_cur += sdt
                bnc += 1
                vx, vy = reflect_velocity(vx, vy, wall[1])
                rem *= (1.0 - wf)
        return True

    def _verify_burst_self_escape(self, sx: float, sy: float, sa: float,
                                  bx: float, by: float, bvx: float, bvy: float,
                                  tti: float, has_shield: bool,
                                  allies: list[dict]) -> tuple[int, bool]:
        if has_shield and not allies:
            return 5, True
        walls = self.walls
        step_dt = 2.0 * self.dt
        steps = max(1, int(round(tti * self.tps * 0.5)))
        t_step = self.turn_speed * step_dt
        tank_r = self.tank_r
        safe_cnt = 0
        has_cover = False
        for mv, tn in ((-1, -1), (-1, 1), (1, -1), (1, 1), (-1, 0), (1, 0), (0, 0)):
            ex, ey, ea = sx, sy, sa
            for _ in range(steps):
                ea = (ea + tn * t_step) % tau
                spd = mv * self.fwd_speed
                dx, dy = cos(ea) * spd * step_dt, sin(ea) * spd * step_dt
                w = walls.sweep(ex, ey, dx, dy, tank_r)
                if w is not None:
                    dx *= w[0]
                    dy *= w[0]
                ex += dx
                ey += dy
            blocked = not walls.clear(ex, ey, bx, by)
            if hypot(bx - ex, by - ey) < 58.0 and not blocked and not has_shield:
                continue
            evx = cos(ea) * (mv * self.fwd_speed) * 0.45
            evy = sin(ea) * (mv * self.fwd_speed) * 0.45
            if self._check_burst_friendly_safe(bx, by, bvx, bvy, ex, ey, evx, evy,
                                               has_shield, allies, advance_s=tti):
                safe_cnt += 1
                if blocked:
                    has_cover = True
                if safe_cnt >= 2 and has_cover:
                    break
        return safe_cnt, has_cover

    def eval_burst_launch(
        self, sx: float, sy: float, ang: float, world: WorldModel,
        self_shield_ticks: int, ammo: int, allow_desperate: bool = False,
    ) -> tuple[float, int, int, float]:
        """Exact Burst launch evaluator with enemy-impact auto-detonation & close-range anti-disarm."""
        start = self.muzzle_point(sx, sy, ang, self.burst_r)
        if start is None:
            return -1e9, -1, 0, 99.0
        enemies = list(world.enemies.values())
        if not enemies:
            return -1e9, -1, 0, 99.0

        min_e_dist = min(hypot(e.x - sx, e.y - sy) for e in enemies)
        held_ticks = world.tick - world.own_item_held_since
        urgent_clear = allow_desperate or (min_e_dist < 130.0) or (held_ticks >= 95 and min_e_dist < 240.0)

        px, py = start
        vx, vy = cos(ang) * self.burst_speed, sin(ang) * self.burst_speed
        max_bnc = 2 if urgent_clear else 1
        rem = min(self.burst_life * self.dt, 1.25 if urgent_clear else 0.98)
        t_cur = 0.0
        bnc = 0
        best_sc = -1e9
        best_eid = -1
        best_bnc = 0
        best_tti = 99.0
        walls = self.walls
        ally_hit_r = self.tank_r + self.burst_r + 4.0
        enemy_hit_r = self.tank_r + self.burst_r
        first_leg = True

        while rem > EPS and bnc <= max_bnc:
            dx, dy = vx * rem, vy * rem
            wall = walls.sweep(px, py, dx, dy, self.burst_r)
            wf = wall[0] if wall is not None else 1.0
            sdx, sdy = dx * wf, dy * wf
            sdt = rem * wf
            seg_len = hypot(sdx, sdy)
            if first_leg:
                if seg_len < 28.0:
                    return -1e9, -1, 0, 99.0
                first_leg = False
            if bnc >= 1 and t_cur < 0.75:
                if sqrt(point_seg_dist_sq(sx, sy, px, py, px + sdx, py + sdy)) < 62.0:
                    return -1e9, -1, 0, 99.0

            # Never collide the mother shell directly into an unshielded ally
            for al in world.allies:
                ax, ay = float(al["x"]) + float(al["vx"]) * t_cur, float(al["y"]) + float(al["vy"]) * t_cur
                if sweep_circle(px, py, sdx - float(al["vx"]) * sdt, sdy - float(al["vy"]) * sdt,
                                ax, ay, ally_hit_r) is not None:
                    return -1e9, -1, 0, 99.0

            # Check if mother shell auto-detonates on an enemy along this leg!
            imp_u = 2.0
            imp_e = None
            for e in enemies:
                ex0, ey0 = e.x + e.vx * t_cur, e.y + e.vy * t_cur
                ht_imp = sweep_circle(px, py, sdx - e.vx * sdt, sdy - e.vy * sdt, ex0, ey0, enemy_hit_r)
                if ht_imp is not None and ht_imp < imp_u:
                    imp_u = ht_imp
                    imp_e = e

            if imp_e is not None:
                # Shell auto-detonates at impact point! Verify self/ally 16-frag safety at impact!
                ix = px + sdx * imp_u
                iy = py + sdy * imp_u
                tti = t_cur + sdt * imp_u
                sh_at_det = (self_shield_ticks > int(tti * self.tps) + 18)
                safe_cnt, has_cover = self._verify_burst_self_escape(
                    sx, sy, ang, ix, iy, vx, vy, tti, sh_at_det, world.allies
                )
                if safe_cnt >= (1 if allow_desperate else 2) or (safe_cnt >= 1 and has_cover):
                    # Direct impact + 16 frags at point-blank (pierces enemy shield too!)
                    sc = 275.0 - tti * 105.0 - bnc * 12.0 + (45.0 if has_cover else 0.0) + min(safe_cnt, 3) * 12.0
                    if sc > best_sc:
                        best_sc, best_eid, best_bnc, best_tti = sc, imp_e.id, bnc, tti
                break  # Mother shell terminates on enemy impact!

            l2 = sdx * sdx + sdy * sdy
            for e in enemies:
                ec = self.maze.cell_of(e.x, e.y)
                trapped = self.maze.dead_depth[ec] > 0
                pu0 = 0.0 if l2 <= EPS else clamp(((e.x - px) * sdx + (e.y - py) * sdy) / l2, 0.0, 1.0)
                t_est = t_cur + pu0 * sdt
                ex_p, ey_p = e.x + e.vx * t_est, e.y + e.vy * t_est
                we = walls.sweep(e.x, e.y, ex_p - e.x, ey_p - e.y, self.tank_r)
                if we is not None:
                    ex_p = e.x + (ex_p - e.x) * we[0]
                    ey_p = e.y + (ey_p - e.y) * we[0]
                pu = 0.0 if l2 <= EPS else clamp(((ex_p - px) * sdx + (ey_p - py) * sdy) / l2, 0.0, 1.0)
                # If enemy is very close (<110u), evaluate airburst point slightly PAST enemy (>=88u from us)
                if pu < 1.0 and hypot(px + pu * sdx - sx, py + pu * sdy - sy) < 86.0 and seg_len > 65.0:
                    pu = clamp(pu + 45.0 / max(1.0, seg_len), 0.0, 1.0)
                cx, cy = px + pu * sdx, py + pu * sdy
                tti = t_cur + pu * sdt
                if tti < 0.16:
                    continue
                tti_lim = 1.08 if urgent_clear else (0.68 if (bnc == 0 and not trapped) else 0.82)
                if tti > tti_lim:
                    continue
                ex_p, ey_p = e.x + e.vx * tti, e.y + e.vy * tti
                we2 = walls.sweep(e.x, e.y, ex_p - e.x, ey_p - e.y, self.tank_r)
                if we2 is not None:
                    ex_p = e.x + (ex_p - e.x) * we2[0]
                    ey_p = e.y + (ey_p - e.y) * we2[0]

                d_e = hypot(cx - ex_p, cy - ey_p)
                d_lim = 135.0 if urgent_clear else 88.0
                if d_e > d_lim or not walls.clear(cx, cy, ex_p, ey_p):
                    continue

                enemy_sh = (e.shield_ticks > int(tti * self.tps) + 18)
                if enemy_sh and not urgent_clear and d_e > 28.0:
                    continue

                raw_sc = 248.0 - d_e * 1.25 - tti * 100.0 - bnc * 12.0
                if trapped:
                    raw_sc += 58.0
                elif self.maze.degree[ec] <= 2:
                    raw_sc += 22.0
                if e.has_guided_active:
                    raw_sc += 55.0
                if urgent_clear and ammo >= 3:
                    raw_sc += 35.0  # Unlocks full normal magazine in close combat!
                if enemy_sh and d_e > 28.0:
                    raw_sc -= 45.0

                if raw_sc + 75.0 <= best_sc:
                    continue

                sh_at_det = (self_shield_ticks > int(tti * self.tps) + 18)
                safe_cnt, has_cover = self._verify_burst_self_escape(
                    sx, sy, ang, cx, cy, vx, vy, tti, sh_at_det, world.allies
                )
                if not (safe_cnt >= (1 if allow_desperate else 2) or (safe_cnt >= 1 and has_cover)):
                    continue
                sc = raw_sc + (48.0 if has_cover else 0.0) + min(safe_cnt, 3) * 12.0
                if sc > best_sc:
                    best_sc, best_eid, best_bnc, best_tti = sc, e.id, bnc, tti

            if wall is None:
                break
            px += sdx
            py += sdy
            t_cur += sdt
            bnc += 1
            vx, vy = reflect_velocity(vx, vy, wall[1])
            rem *= (1.0 - wf)
        return best_sc, best_eid, best_bnc, best_tti

    def plan_burst(self, self_tank: dict, world: WorldModel, deadline: float,
                   allow_desperate: bool = False) -> WeaponPlan | None:
        if not world.enemies:
            return None
        sx, sy, sa = float(self_tank["x"]), float(self_tank["y"]), float(self_tank["angle"])
        self_sh = int(self_tank.get("shield_ticks", 0))
        ammo = int(self_tank.get("ammo", 0))
        max_d = 460.0 if allow_desperate else 360.0
        close_e = [e for e in world.enemies.values() if hypot(e.x - sx, e.y - sy) <= max_d]
        if not close_e:
            return None

        min_e_dist = min(hypot(e.x - sx, e.y - sy) for e in close_e)
        cands: list[float] = [sa]
        for e in close_e:
            ang_e = atan2(e.y - sy, e.x - sx)
            cands.append(ang_e)
            # Off-axis bypass angles (vital when enemy is <130u so shell flies safely past/beside them!)
            for off in (0.28, -0.28, 0.48, -0.48):
                cands.append((ang_e + off) % tau)
            lead = self.solve_lead(sx, sy, e.x, e.y, e.vx, e.vy, self.burst_speed)
            if lead is not None:
                cands.append(lead[0])
            for mang in self.mirror_angles(sx, sy, e.x, e.y, e.vx * 0.6, e.vy * 0.6, self.burst_speed)[:10]:
                cands.append(mang)
        for n in range(-8, 9):
            if n != 0:
                cands.append((sa + n * self.d_ang) % tau)

        cands.sort(key=lambda a: abs(angle_diff(a, sa)))
        filtered: list[float] = []
        for ang in cands:
            if not any(abs(angle_diff(ang, pa)) < 0.048 for pa in filtered):
                filtered.append(ang)
            if len(filtered) >= 24:
                break

        min_accept = 65.0 if (allow_desperate or min_e_dist < 130.0) else 108.0
        best: WeaponPlan | None = None
        for ang in filtered:
            if perf_counter() > deadline:
                break
            n_steps = round(angle_diff(ang, sa) / self.d_ang)
            if abs(n_steps) > 28:
                continue
            disc_ang = (sa + n_steps * self.d_ang) % tau
            sc, eid, bnc, tti = self.eval_burst_launch(
                sx, sy, disc_ang, world, self_sh, ammo, allow_desperate=allow_desperate
            )
            if eid == -1 or sc < min_accept:
                continue
            tot_sc = sc - abs(n_steps) * 3.0
            if best is None or tot_sc > best.score:
                rec_t = 1 if n_steps > 0 else (-1 if n_steps < 0 else 0)
                best = WeaponPlan("burst", disc_ang, n_steps * self.d_ang, tot_sc,
                                  n_steps == 0, eid, bnc, tti, rec_t, True)
        return best

    def eval_burst_detonation(
        self, bx: float, by: float, bvx: float, bvy: float,
        self_tank: dict, world: WorldModel, advance_ticks: int = 1,
    ) -> tuple[bool, int, int, float, float, bool]:
        """Exact 16-ray detonation evaluator aligned with referee same-tick fragment advance."""
        sx, sy = float(self_tank["x"]), float(self_tank["y"])
        svx, svy = float(self_tank["vx"]), float(self_tank["vy"])
        has_sh = int(self_tank.get("shield_ticks", 0)) > (self.frag_life + 4)
        e_shift = max(0, advance_ticks - 1) * self.dt
        if not self._check_burst_friendly_safe(bx, by, bvx, bvy, sx, sy, svx, svy,
                                               has_sh, world.allies, advance_s=e_shift):
            return True, 0, 0, 99.0, -1e9, False

        walls = self.walls
        base = atan2(bvy, bvx) if (bvx or bvy) else 0.0
        n = self.frag_count
        f_spd = self.frag_speed
        f_r = self.frag_r
        f_life = self.frag_life * self.dt
        f_max_b = self.frag_max_bounces
        enemy_r = self.tank_r + f_r + 0.5

        e_poses = []
        for e in world.enemies.values():
            # At advance_ticks == 1 (detonate THIS tick), enemies have moved 1 tick (post-move)
            step_s = advance_ticks * self.dt
            ex, ey = e.x + e.vx * step_s, e.y + e.vy * step_s
            if e.vx != 0.0 or e.vy != 0.0:
                we = walls.sweep(e.x, e.y, ex - e.x, ey - e.y, self.tank_r)
                if we is not None:
                    ex = e.x + (ex - e.x) * we[0]
                    ey = e.y + (ey - e.y) * we[0]
            e_poses.append((e.id, ex, ey, e.vx, e.vy, max(0, e.shield_ticks - advance_ticks)))

        hit_ids: set[int] = set()
        sh_ticks: dict[int, list[int]] = {}
        frag_hits = 0
        best_tti = 99.0
        kill_score = 0.0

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
                wf = wall[0] if wall is not None else 1.0
                sdx, sdy = dx * wf, dy * wf
                sdt = rem * wf
                best_t = 2.0
                best_ep = None
                for ep in e_poses:
                    eid, ex, ey, evx, evy, _ = ep
                    # First tick of frag checks against stationary post-move enemy; subsequent ticks relative
                    ht = sweep_circle(px, py, sdx - evx * sdt, sdy - evy * sdt,
                                      ex + evx * t_cur, ey + evy * t_cur, enemy_r)
                    if ht is not None and ht < best_t:
                        best_t, best_ep = ht, ep
                if best_ep is not None:
                    eid, _, _, _, _, esh = best_ep
                    tti = t_cur + best_t * sdt
                    first_e = eid not in hit_ids
                    hit_ids.add(eid)
                    frag_hits += 1
                    if tti < best_tti:
                        best_tti = tti
                    w = (135.0 if first_e else 45.0) - tti * 100.0 - bnc * 12.0
                    if esh > int(tti * self.tps):
                        sh_ticks.setdefault(eid, []).append(int(tti * self.tps))
                        if first_e:
                            w *= 0.40
                    kill_score += max(8.0, w)
                    break
                if wall is None or bnc >= f_max_b:
                    break
                px += sdx
                py += sdy
                t_cur += sdt
                bnc += 1
                vx, vy = reflect_velocity(vx, vy, wall[1])
                rem *= (1.0 - wf)

        pierces = False
        for tlist in sh_ticks.values():
            if len(tlist) >= 2:
                tlist.sort()
                if any(tlist[i + 1] - tlist[i] == 0 for i in range(len(tlist) - 1)):
                    pierces = True
                    kill_score += 110.0
                    break

        return False, len(hit_ids), frag_hits, best_tti, kill_score, pierces

    def should_detonate_burst(self, own_burst: dict, post_self: dict, world: WorldModel) -> bool:
        if not world.enemies:
            return False
        bx, by = float(own_burst["x"]), float(own_burst["y"])
        bvx, bvy = float(own_burst["vx"]), float(own_burst["vy"])
        life = int(own_burst["life_ticks"])
        ammo = int(post_self.get("ammo", 0))
        sx, sy = float(post_self["x"]), float(post_self["y"])

        sh0, e0, f0, tti0, sc0, pierce0 = self.eval_burst_detonation(
            bx, by, bvx, bvy, post_self, world, advance_ticks=1
        )
        if sh0:
            return False
        has_full_sh = int(post_self.get("shield_ticks", 0)) > (self.frag_life + 4)
        self_burst_d = hypot(bx - sx, by - sy)
        if not has_full_sh and self_burst_d < 165.0:
            static_self = {**post_self, "vx": 0.0, "vy": 0.0}
            sh_static, _, _, _, _, _ = self.eval_burst_detonation(
                bx, by, bvx, bvy, static_self, world, advance_ticks=1
            )
            if sh_static:
                return False

        nbx, nby = bx + bvx * self.dt, by + bvy * self.dt
        min_los_d0 = 9999.0
        approaching = False
        passing_close = False
        los_enemies_now: list[EnemyTrack] = []
        min_self_enemy_d = min(hypot(e.x - sx, e.y - sy) for e in world.enemies.values())
        for e in world.enemies.values():
            ex1, ey1 = e.x + e.vx * self.dt, e.y + e.vy * self.dt
            if self.walls.clear(bx, by, ex1, ey1):
                los_enemies_now.append(e)
                d0 = hypot(bx - ex1, by - ey1)
                d1 = hypot(nbx - (ex1 + e.vx * self.dt), nby - (ey1 + e.vy * self.dt))
                if d0 < min_los_d0:
                    min_los_d0 = d0
                if d0 > 70.0 and d1 < d0 - 0.4 and life > 6:
                    approaching = True
                if d0 <= 96.0 and d1 > d0 + 0.25:
                    passing_close = True

        fx, fy, fvx, fvy = bx, by, bvx, bvy
        better_soon = False
        next_unsafe = False
        enemy_breaking_los = False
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
            if los_enemies_now and not enemy_breaking_los:
                t_sh = (1 + step) * self.dt
                for le in los_enemies_now:
                    lex, ley = le.x + le.vx * t_sh, le.y + le.vy * t_sh
                    if not self.walls.clear(fx, fy, lex, ley):
                        enemy_breaking_los = True
                        break
            sh_k, ek, _, _, sck, pk = self.eval_burst_detonation(
                fx, fy, fvx, fvy, post_self, world, advance_ticks=1 + step
            )
            if step == 1 and sh_k:
                next_unsafe = True
            if not sh_k and (ek > e0 or (pk and not pierce0) or sck > sc0 + 18.0):
                better_soon = True
                break

        if enemy_breaking_los and e0 >= 1 and tti0 <= 0.34:
            return True
        if next_unsafe and e0 >= 1 and (has_full_sh or self_burst_d >= 82.0):
            return True
        if approaching and not enemy_breaking_los and e0 < 2 and not pierce0 and min_los_d0 > 78.0 and f0 < 2:
            return False
        if passing_close and (e0 >= 1 or min_los_d0 <= 80.0):
            return True
        if e0 >= 2 or pierce0 or (e0 >= 1 and (min_los_d0 <= 78.0 or tti0 <= 0.25 or life <= 4)):
            return True
        if e0 >= 1 and not better_soon and (tti0 <= 0.38 or f0 >= 2 or sc0 >= 88.0):
            return True
        # If an enemy is dueling our tank at close range (<120u) and burst is safely away, pop it to unlock 8 bullets!
        if min_self_enemy_d < 115.0 and ammo >= 3 and hypot(bx - sx, by - sy) >= 95.0 and life <= 92:
            return True
        return False


# =============================================================================
# 5. UnifiedMotionPlanner: Non-Stalling Rollout, Tangential Duel & Kiting
# =============================================================================

def _build_primitives() -> tuple[tuple[int, int, int, int, int], ...]:
    prims: list[tuple[int, int, int, int, int]] = []
    # 9 constant primitives (prioritize moving primitives over stationary!)
    for m in (1, -1, 0):
        for t in (0, -1, 1):
            prims.append((m, t, 36, m, t))
    # Smooth arcs (4, 9, 15 ticks)
    for m in (1, -1):
        for t in (-1, 1):
            for k1 in (4, 9, 15):
                prims.append((m, t, k1, m, 0))
    # Juke reversals
    for k1 in (5, 9):
        prims.append((-1, 0, k1, 1, 0))
        prims.append((1, 0, k1, -1, 0))
    # S-weaves
    for k1 in (5, 10):
        prims.append((1, -1, k1, 1, 1))
        prims.append((1, 1, k1, 1, -1))
        prims.append((-1, -1, k1, -1, 1))
        prims.append((-1, 1, k1, -1, -1))
    # Curved peek-and-pullback reversals
    for k1 in (6, 10):
        prims.append((1, -1, k1, -1, 1))
        prims.append((1, 1, k1, -1, -1))
        prims.append((-1, -1, k1, 1, 1))
        prims.append((-1, 1, k1, 1, -1))
    # Short 4-tick pivot-dash (only when safe out of combat)
    for t in (-1, 1):
        prims.append((0, t, 4, 1, 0))
        prims.append((0, t, 4, -1, 0))
    return tuple(dict.fromkeys(prims))


ROLLOUT_PRIMITIVES = _build_primitives()


class UnifiedMotionPlanner:
    """Conflict-free macro objective planner + 1-tick exact close-horizon physics rollout."""

    def __init__(self, self_id: int, rules: dict, walls: FastWalls, maze: MazeGraph,
                 world: WorldModel, weapons: WeaponBrain):
        self.self_id = self_id
        self.walls = walls
        self.maze = maze
        self.world = world
        self.weapons = weapons
        self.tps = float(rules["ticks_per_second"])
        self.dt = 1.0 / self.tps
        self.tank_r = float(rules["tank"]["radius"])
        self.muzzle_offset = float(rules["tank"]["muzzle_offset"])
        self.hit_r = self.tank_r + float(rules["bullet"]["radius"])
        self.fwd_speed = float(rules["tank"]["forward_speed"])
        self.rev_speed = float(rules["tank"]["reverse_speed"])
        self.turn_speed = float(rules["tank"]["turn_speed"])
        self.bullet_speed = float(rules["bullet"]["speed"])
        self.guided_speed = float(rules["powerups"].get("guided_speed", 240.0))
        self.ticks_per_cell = (float(walls.cell_size) / max(60.0, self.fwd_speed)) * self.tps * 1.12

        self.last_move = 0
        self.last_turn = 0
        self.last_safe_transit = False
        self.anchor_x = -999.0
        self.anchor_y = -999.0
        self.stall_ticks = 0
        self.escape_until = -1
        self.escape_cell = -1

    def _pick_prey(self, my_cell: int, sx: float, sy: float,
                   has_shield: bool, has_laser: bool) -> EnemyTrack:
        enemies = list(self.world.enemies.values())
        iso = self.world.enemy_isolation

        def key_fn(e: EnemyTrack) -> float:
            ec = self.maze.cell_of(e.x, e.y)
            cost = self.maze.dist[my_cell][ec] * 78.0 + hypot(e.x - sx, e.y - sy) * 0.24
            cost += iso.get(e.id, 0.0) * (0.35 if has_shield else 1.0)
            if e.has_guided_active:
                cost -= 235.0
            elif e.has_burst_active:
                cost -= 130.0
            if e.est_ammo <= 1:
                cost -= 145.0
            elif e.est_ammo == 2:
                cost -= 65.0
            if self.maze.dead_depth[ec] > 0:
                cost -= 125.0
            esc = self.world.escape_sets.get(e.id)
            if esc is not None and esc.trapped_ratio >= 0.40:
                cost -= 95.0 * esc.trapped_ratio
            if not has_shield and not has_laser:
                if e.inferred_item == "laser":
                    cost += 260.0
                elif e.shield_ticks > 30:
                    cost += 185.0
                elif e.inferred_item == "guided":
                    cost += 110.0
            elif e.shield_ticks > 30:
                cost += 110.0
            if abs(angle_diff(atan2(sy - e.y, sx - e.x), e.angle)) > 1.20:
                cost -= 70.0
            return cost

        return min(enemies, key=key_fn)

    def _find_attack_cell(self, my_cell: int, target: EnemyTrack,
                          desired_d: int, want_los: bool, has_shield: bool) -> int:
        ec = self.maze.cell_of(target.x, target.y)
        best_c = self.maze.dead_exit[my_cell] if self.maze.dead_depth[my_cell] > 0 else my_cell
        best_s = -1e9
        los_row = self.maze.cell_los[ec]
        cf = self.world.crossfire_cost
        enemies = list(self.world.enemies.values())

        for c in range(self.maze.n):
            if self.maze.dead_depth[c] > 0:
                continue
            d_ec = self.maze.dist[ec][c]
            disarmed_prey = target.has_guided_active or (target.est_ammo == 0 and target.inferred_item is None)
            if (d_ec == 0 and not (has_shield or disarmed_prey)) or d_ec > 6:
                continue
            d_me = self.maze.dist[my_cell][c]
            has_los = los_row[c]
            sc = -abs(d_ec - desired_d) * 26.0 - d_me * 13.0
            sc -= cf[c] * (0.25 if has_shield else 1.0)
            if want_los:
                if desired_d <= 1:
                    sc += 72.0 if (d_ec == 1 and has_los) else (58.0 if has_los else (24.0 if d_ec <= 2 else 0.0))
                else:
                    sc += 78.0 if (has_los and d_ec >= 2) else (36.0 if (has_los and d_ec == 1) else 22.0)
            elif not has_los:
                sc += 45.0
            sc += self.maze.degree[c] * 21.0
            if self.world.own_last_item is None or (self.world.own_last_item == "shield" and not has_shield):
                box_soon = self.world.box_window_soon(self.world.tick)
                box_w = (18.0 if len(enemies) >= 2 else 14.0) if box_soon else (9.5 if len(enemies) >= 2 else 7.5)
                sc -= self.maze.avg_box_dist[c] * box_w
            if not has_shield:
                for oe in enemies:
                    if oe.id != target.id and oe.inferred_item == "laser":
                        oec = self.maze.cell_of(oe.x, oe.y)
                        if self.maze.cell_los[oec][c] or self.maze.dist[oec][c] <= 3:
                            sc -= 150.0
            if sc > best_s:
                best_s, best_c = sc, c
        return best_c

    def _find_max_separation_cell(self, my_cell: int, threats: list[int], min_turns: int = 2) -> int:
        """Pick a cycle escape cell maximizing separation & corner cover from ALL threat cells."""
        best_c = self.maze.dead_exit[my_cell] if self.maze.dead_depth[my_cell] > 0 else my_cell
        best_s = -1e9
        cf = self.world.crossfire_cost
        cur_d = min((self.maze.dist[tc][my_cell] for tc in threats), default=4)
        for c in range(self.maze.n):
            if self.maze.dead_depth[c] > 0:
                continue
            d_me = self.maze.dist[my_cell][c]
            if d_me > 7 or (d_me == 0 and cur_d <= 5):
                continue
            nh = self.maze.next_hop[my_cell][c]
            if nh in threats and my_cell not in threats:
                continue
            min_d_th = min((self.maze.dist[tc][c] for tc in threats), default=6)
            min_trn = min((self.maze.turns_between[tc][c] for tc in threats), default=2)
            any_los = any(self.maze.cell_los[tc][c] for tc in threats)
            nh_d = min((self.maze.dist[tc][nh] for tc in threats), default=4)
            step_away = (nh_d - cur_d) * 38.0
            sc = (min(min_d_th, 8) * 34.0
                  + min(min_trn, 3) * (46.0 if min_turns >= 2 else 30.0)
                  + step_away
                  - (145.0 if any_los else 0.0)
                  - self.world.laser_danger_cells.get(c, 0.0) * 180.0
                  - d_me * 9.5
                  - cf[c] * 0.70
                  + self.maze.degree[c] * 16.0)
            if sc > best_s:
                best_s, best_c = sc, c
        return best_c

    def _find_box_ambush_cell(self, my_cell: int, box_cell: int) -> int:
        best_c = self.maze.dead_exit[my_cell] if self.maze.dead_depth[my_cell] > 0 else my_cell
        best_s = -1e9
        los_row = self.maze.cell_los[box_cell]
        cf = self.world.crossfire_cost
        for c in range(self.maze.n):
            if self.maze.dead_depth[c] > 0:
                continue
            d_box = self.maze.dist[box_cell][c]
            if d_box < 2 or d_box > 3:
                continue
            sc = (-abs(d_box - 2.0) * 24.0
                  - self.maze.dist[my_cell][c] * 13.0
                  + (85.0 if los_row[c] else 0.0)
                  + self.maze.degree[c] * 15.0
                  - cf[c] * 0.85)
            if sc > best_s:
                best_s, best_c = sc, c
        return best_c

    def choose_objective(self, obs: dict, self_tank: dict) -> tuple[float, float, str, float]:
        sx, sy = float(self_tank["x"]), float(self_tank["y"])
        my_cell = self.maze.cell_of(sx, sy)
        tick = int(obs["tick"])
        time_left = int(obs["time_left_ticks"])
        held_item = self_tank["item"]
        ammo = int(self_tank["ammo"])
        has_shield = int(self_tank["shield_ticks"]) > 30
        has_laser = (held_item == "laser")
        enemies = list(self.world.enemies.values())
        num_enemies = len(enemies)

        # ---- 1. VICTORY BUFFER SURVIVAL ----
        if num_enemies == 0:
            return sx, sy, "SURVIVE_BUFFER", 0.0

        nearest_e = min(
            enemies,
            key=lambda e: self.maze.dist[my_cell][self.maze.cell_of(e.x, e.y)] * 80.0 + hypot(e.x - sx, e.y - sy) * 0.25,
        )
        near_ec = self.maze.cell_of(nearest_e.x, nearest_e.y)
        near_d = self.maze.dist[my_cell][near_ec]

        # ---- 2. IMMEDIATE SPECIAL THREATS ----
        # 2a. Incoming enemy guided missile: snipe helpless shooter if right here, else continuous multi-corner flee!
        if self.world.enemy_guided and not has_shield:
            near_g = min(self.world.enemy_guided, key=lambda g: hypot(float(g["x"]) - sx, float(g["y"]) - sy))
            g_cell = self.maze.cell_of(float(near_g["x"]), float(near_g["y"]))
            g_dist = self.maze.dist[my_cell][g_cell]
            owner = self.world.enemies.get(int(near_g["owner_id"]))
            owner_d = self.maze.dist[my_cell][self.maze.cell_of(owner.x, owner.y)] if owner else 99
            if (owner is not None and owner_d <= 2 and owner_d < g_dist
                    and (has_laser or (held_item is None and ammo >= 2))):
                cx, cy = self.maze.centers[self._find_attack_cell(my_cell, owner, 1, True, has_shield)]
                return cx, cy, "HUNT_DUEL", 75.0
            if g_dist <= 8:
                threats = [g_cell] + ([self.maze.cell_of(owner.x, owner.y)] if owner and owner_d <= 3 else [])
                cx, cy = self.maze.centers[self._find_max_separation_cell(my_cell, threats, min_turns=2)]
                return cx, cy, "SURVIVE_EVADE", 0.0

        # 2b. Enemy burst shell or imminent own burst auto-detonation
        if not has_shield:
            if self.world.enemy_bursts:
                nb = min(self.world.enemy_bursts, key=lambda b: hypot(float(b["x"]) - sx, float(b["y"]) - sy))
                if hypot(float(nb["x"]) - sx, float(nb["y"]) - sy) < 235.0 and (
                    self.walls.clear(sx, sy, float(nb["x"]), float(nb["y"])) or int(nb["life_ticks"]) <= 40
                ):
                    bc = self.maze.cell_of(float(nb["x"]), float(nb["y"]))
                    cx, cy = self.maze.centers[self._find_max_separation_cell(my_cell, [bc], min_turns=1)]
                    return cx, cy, "SURVIVE_EVADE", 0.0
            if self.world.own_burst is not None:
                ob = self.world.own_burst
                obx, oby = float(ob["x"]), float(ob["y"])
                obd = hypot(obx - sx, oby - sy)
                if int(ob["life_ticks"]) <= 22 and obd < 190.0:
                    bc = self.maze.cell_of(obx, oby)
                    cx, cy = self.maze.centers[self._find_max_separation_cell(my_cell, [bc], min_turns=1)]
                    return cx, cy, "SURVIVE_OWN_BURST", 0.0

        # 2c. Never linger inside a 1-exit dead-end pocket!
        if self.maze.dead_depth[my_cell] > 0 and not has_shield:
            if not (held_item is None and obs["boxes"]
                    and any(self.maze.cell_of(float(b["x"]), float(b["y"])) == my_cell for b in obs["boxes"])):
                cx, cy = self.maze.centers[self.maze.dead_exit[my_cell]]
                return cx, cy, "SURVIVE_EVADE", 0.0

        # ---- 3. UNARMED / GUIDED-IN-FLIGHT MAX-SEPARATION KITING ----
        # While our guided missile is flying, our trigger is 100% LOCKED -> actively flee ALL enemies!
        if self.world.own_guided is not None:
            armed_cells = [
                self.maze.cell_of(e.x, e.y) for e in enemies
                if not e.has_guided_active
            ] or [near_ec]
            cx, cy = self.maze.centers[self._find_max_separation_cell(my_cell, armed_cells, min_turns=2)]
            return cx, cy, "KITE_UNARMED", 220.0

        # ---- 4. CRATE CONTENTION & VALUE JUDGMENT ----
        if obs["boxes"]:
            best_box = None
            best_score = -1e9
            best_contested = False
            ambush_cell = -1
            prio_map = {"laser": 2.35, "shield": 1.95, "burst": 1.85, "guided": 1.75}
            for b in obs["boxes"]:
                bx, by = float(b["x"]), float(b["y"])
                bc = self.maze.cell_of(bx, by)
                my_d = self.maze.dist[my_cell][bc]
                if my_d * self.ticks_per_cell > int(b["life_ticks"]) - 12:
                    continue
                # Yield crate to a clearly closer empty-slot teammate in team mode
                if self.world.allies:
                    ally_closer = any(
                        self.maze.dist[self.maze.cell_of(float(al["x"]), float(al["y"]))][bc] + 1 < my_d
                        for al in self.world.allies
                    )
                    if ally_closer:
                        continue
                min_ed = min(self.maze.dist[self.maze.cell_of(e.x, e.y)][bc] for e in enemies)
                cf_box = self.world.crossfire_cost[bc]
                if not has_shield and cf_box >= 270.0 and my_d > min_ed:
                    continue
                if min_ed + 2 <= my_d:
                    if b["kind"] == "laser" and min_ed <= 3 and (my_d <= 7 or num_enemies == 1) and not has_shield and not has_laser:
                        cx, cy = self.maze.centers[self._find_max_separation_cell(my_cell, [bc], min_turns=2)]
                        return cx, cy, "KITE_LASER", 240.0
                    if held_item is None and ammo >= 4 and my_d <= 5 and min_ed <= 3:
                        ambush_cell = bc
                    continue
                # Can grab if slot is empty OR we hold shield (contest laser up to 5 cells, other non-shield up to 3)
                can_swap_sh = (
                    held_item == "shield" and not has_shield and b["kind"] != "shield"
                    and my_d <= (5 if b["kind"] == "laser" else 3)
                )
                if held_item is not None and not can_swap_sh:
                    continue
                if self.maze.dead_depth[bc] > 0 and min_ed <= my_d and not has_shield:
                    continue
                sc = prio_map.get(b["kind"], 1.0) * 250.0 - my_d * 19.0 + (min_ed - my_d) * 30.0 - cf_box * 0.38
                if b["kind"] == "laser":
                    sc += 95.0
                if sc > best_score:
                    best_score = sc
                    best_box = b
                    best_contested = (min_ed <= my_d + 1) or (min_ed <= 2)
            if best_box is not None and best_score > 0.0:
                return float(best_box["x"]), float(best_box["y"]), ("CONTEST_BOX" if best_contested else "GRAB_BOX"), 0.0
            if ambush_cell >= 0 and not has_shield:
                cx, cy = self.maze.centers[self._find_box_ambush_cell(my_cell, ambush_cell)]
                return cx, cy, "AMBUSH_BOX", 150.0

        # ---- 5. TACTICAL KITING (GUIDED PREP, ENEMY LASER, ENEMY SHIELD, LOW AMMO RELOAD) ----
        if held_item == "guided":
            if near_d > 8:
                prey = self._pick_prey(my_cell, sx, sy, has_shield, has_laser)
                cx, cy = self.maze.centers[self._find_attack_cell(my_cell, prey, 5, False, has_shield)]
                return cx, cy, "HUNT_DUEL", 210.0
            armed_cells = [self.maze.cell_of(e.x, e.y) for e in enemies]
            cx, cy = self.maze.centers[self._find_max_separation_cell(my_cell, armed_cells, min_turns=2)]
            return cx, cy, "KITE_UNARMED", 210.0

        if not has_shield and not has_laser and time_left > 900:
            laser_foes = [e for e in enemies if e.inferred_item == "laser"]
            if laser_foes:
                lf = min(laser_foes, key=lambda e: self.maze.dist[my_cell][self.maze.cell_of(e.x, e.y)])
                lfc = self.maze.cell_of(lf.x, lf.y)
                lf_d = self.maze.dist[my_cell][lfc]
                in_laser_lane = self.world.laser_danger_cells.get(my_cell, 0.0) >= 0.72
                if (in_laser_lane
                        or self.maze.cell_los[my_cell][lfc]
                        or (lf_d <= 6 and self.maze.turns_between[my_cell][lfc] < 2)
                        or (lf_d <= 5 and num_enemies == 1)):
                    cx, cy = self.maze.centers[self._find_max_separation_cell(my_cell, [lfc], min_turns=2)]
                    return cx, cy, "KITE_LASER", 240.0
            if nearest_e.shield_ticks > 30 and near_d <= 3 and held_item != "burst":
                cx, cy = self.maze.centers[self._find_max_separation_cell(my_cell, [near_ec], min_turns=1)]
                return cx, cy, "KITE_UNARMED", 205.0
            # Critical Reload Protection: never engage an outgunning enemy on empty/critical ammo!
            if held_item is None and (
                (ammo <= 2 and near_d <= 4
                 and nearest_e.est_ammo > ammo
                 and not nearest_e.has_guided_active)
                or (ammo == 0 and any(
                    self.maze.dist[my_cell][self.maze.cell_of(e.x, e.y)] <= 5 and not e.has_guided_active
                    for e in enemies
                ))
            ):
                cx, cy = self.maze.centers[self._find_max_separation_cell(my_cell, [near_ec], min_turns=2)]
                return cx, cy, "KITE_UNARMED", 195.0

        # ---- 6. HUNT_DUEL (Stage-Adaptive Smart Offense) ----
        prey = self._pick_prey(my_cell, sx, sy, has_shield, has_laser)
        prey_cell = self.maze.cell_of(prey.x, prey.y)
        prey_trapped = self.maze.dead_depth[prey_cell] > 0
        prey_disarmed = prey.has_guided_active or (prey.est_ammo == 0 and prey.inferred_item is None and ammo >= 3)

        if has_shield or prey_disarmed:
            desired_d, standoff = 1, 68.0
        elif has_laser:
            desired_d, standoff = 3, 175.0
        elif held_item == "burst":
            desired_d, standoff = 2, 155.0
        elif prey_trapped and ammo >= 3:
            desired_d, standoff = 1, 118.0
        else:
            sudden_death = (time_left < 1800)
            if sudden_death:
                desired_d, standoff = 1, 112.0
            elif num_enemies == 1:
                if (ammo >= prey.est_ammo + 2 or prey.est_ammo <= 1) and prey.shield_ticks <= 30:
                    desired_d, standoff = 1, 122.0
                else:
                    desired_d, standoff = 2, 148.0
            else:
                desired_d, standoff = 2, 165.0

        # Anti-stall watchdog
        if hypot(sx - self.anchor_x, sy - self.anchor_y) > 20.0 or tick - self.world.own_last_bullet_tick <= 12:
            self.anchor_x, self.anchor_y = sx, sy
            self.stall_ticks = 0
        else:
            self.stall_ticks += 1
        if self.stall_ticks >= 28 and tick > self.escape_until:
            cands = [nb for nb in self.maze.neighbors[my_cell] if nb != prey_cell and self.maze.dead_depth[nb] == 0]
            if not cands:
                cands = [nb for nb in self.maze.neighbors[my_cell] if self.maze.dead_depth[nb] == 0]
            self.escape_cell = cands[0] if cands else my_cell
            self.escape_until = tick + 32
            self.stall_ticks = 0
            self.anchor_x, self.anchor_y = sx, sy
        if tick <= self.escape_until and self.escape_cell >= 0:
            cx, cy = self.maze.centers[self.escape_cell]
            return cx, cy, "HUNT_DUEL", standoff

        atk_c = self._find_attack_cell(my_cell, prey, desired_d, True, has_shield)
        cx, cy = self.maze.centers[atk_c]
        return cx, cy, "HUNT_DUEL", standoff

    def select_action(
        self, obs: dict, self_tank: dict, plan: WeaponPlan | None, deadline: float
    ) -> tuple[int, int, bool, int, float]:
        sx, sy, sa = float(self_tank["x"]), float(self_tank["y"]), float(self_tank["angle"])
        tick = int(obs["tick"])
        shielded = int(self_tank["shield_ticks"]) > 10
        held_item = self_tank["item"]
        ammo_cur = int(self_tank["ammo"])
        enemies = list(self.world.enemies.values())

        tx, ty, mode, standoff = self.choose_objective(obs, self_tank)
        in_buffer = (mode == "SURVIVE_BUFFER")
        is_box = mode in ("GRAB_BOX", "CONTEST_BOX")
        is_kite = mode in ("SURVIVE_EVADE", "SURVIVE_OWN_BURST", "KITE_UNARMED", "KITE_LASER")
        goal_cell = self.maze.cell_of(tx, ty)
        start_path_d = 0.0 if in_buffer else self.maze.path_dist_to_goal(sx, sy, tx, ty, goal_cell)

        # Tight corner hug against guided missiles to scrape them onto wall corners!
        wp_clear = self.tank_r + (1.6 if (mode == "SURVIVE_EVADE" and self.world.enemy_guided) else 2.6)
        if in_buffer:
            wx, wy, start_wp_d, wp_ang = sx, sy, 0.0, sa
        else:
            wx, wy = self.maze.next_waypoint(sx, sy, tx, ty, clearance=wp_clear)
            start_wp_d = hypot(wx - sx, wy - sy)
            wp_ang = atan2(wy - sy, wx - sx) if start_wp_d > 1.0 else sa

        horizon = 34
        horizon_s = horizon * self.dt
        cull_pad = self.fwd_speed * horizon_s + 145.0
        local_segs = []
        for seg in self.world.proj_segs:
            if not seg.can_hit_self or seg.t0 > horizon_s + 0.06:
                continue
            mx, my = seg.x0 + seg.dx * 0.5, seg.y0 + seg.dy * 0.5
            if hypot(mx - sx, my - sy) <= hypot(seg.dx, seg.dy) * 0.5 + cull_pad:
                local_segs.append((
                    seg.t0, seg.t1, seg.x0, seg.y0, seg.dx, seg.dy,
                    seg.vx, seg.vy, 1.0 / max(EPS, seg.t1 - seg.t0), seg.radius
                ))

        # Only fear enemy bursts OR own burst when close to auto-detonating!
        hazard_bursts = list(self.world.enemy_bursts)
        if self.world.own_burst is not None and int(self.world.own_burst["life_ticks"]) <= 24:
            hazard_bursts.append(self.world.own_burst)
        near_bursts = [b for b in hazard_bursts if hypot(float(b["x"]) - sx, float(b["y"]) - sy) <= 320.0]

        guided_paths = self.world.enemy_guided_paths
        laser_rays = self.world.laser_rays
        near_enemies = []
        any_los_armed = False
        min_e_euclid = 9999.0
        closest_los_ang: float | None = None
        closest_los_d = 9999.0
        for e in enemies:
            d = hypot(e.x - sx, e.y - sy)
            if d < min_e_euclid:
                min_e_euclid = d
            if d < 420.0:
                hl = self.walls.clear(sx, sy, e.x, e.y)
                armed = (not e.has_guided_active) and (e.est_ammo > 0 or e.inferred_item in ("laser", "burst"))
                if hl and armed and d < 300.0:
                    any_los_armed = True
                    if d < closest_los_d:
                        closest_los_d = d
                        closest_los_ang = atan2(e.y - sy, e.x - sx)
                near_enemies.append((e, hl, armed, cos(e.angle), sin(e.angle)))

        walls = self.walls
        dt = self.dt
        tank_r = self.tank_r
        warn_r = self.hit_r + 21.0
        imm_r2 = (self.hit_r + 18.0) ** 2
        immediate_danger = (
            any(hypot(float(g["x"]) - sx, float(g["y"]) - sy) < 220.0 for g, _ in guided_paths)
            or any(hypot(float(b["x"]) - sx, float(b["y"]) - sy) < 195.0 and walls.clear(sx, sy, float(b["x"]), float(b["y"]))
                   for b in near_bursts)
            or any(s[0] < 0.42 and point_seg_dist_sq(sx, sy, s[2], s[3], s[2] + s[4], s[3] + s[5]) <= imm_r2
                   for s in local_segs)
        )
        under_fire = bool(local_segs) or bool(guided_paths) or bool(near_bursts)
        forbid_stationary = (
            not in_buffer
            and (under_fire or any_los_armed or min_e_euclid < 175.0 or bool(laser_rays) or is_kite)
        )

        want_aim = (
            not in_buffer
            and plan is not None
            and not is_kite
            and not is_box
            and plan.score > 60.0
        )
        commit_aim = (
            want_aim and plan is not None and not immediate_danger
            and (
                plan.kind in ("laser", "burst")
                or plan.is_checkmate
                or (plan.bounces == 0 and plan.tti <= 0.55 and abs(plan.angle_err) <= self.weapons.d_ang * 7.0)
                or (plan.tti <= 0.68 and abs(plan.angle_err) <= self.weapons.d_ang * 6.5 and plan.bounces <= 1)
            )
        )
        guided_ang = None
        if (not in_buffer and held_item == "guided" and self.world.own_guided is None and enemies
                and not is_kite):
            stale_g = (tick - self.world.own_item_held_since > 180)
            if not self.weapons.guided.can_launch_safely(sx, sy, sa, enemies, self.world.allies, stale_hold=stale_g):
                guided_ang = self.weapons.guided.best_launch_angle(
                    sx, sy, sa, enemies, self.world.allies, stale_hold=stale_g
                )

        deadband = 4.0 if is_box else 16.0
        eff_start = start_path_d if start_path_d > deadband else deadband
        can_snap = (
            not in_buffer and mode != "GRAB_BOX" and held_item is None and self.world.own_guided is None
            and not bool(self_tank["fire_latched"]) and ammo_cur > 0 and min_e_euclid <= 460.0
            and not (plan is not None and (plan.is_checkmate or (plan.kind == "bullet" and plan.tti <= 0.42 and plan.bounces == 0)))
        )
        snap_cache: dict[tuple[int, int], float] = {}
        los_cache: dict[tuple[int, int, int], bool] = {}
        pd_cache: dict[tuple[int, int], float] = {}
        walls_clear = walls.clear
        maze_pd = self.maze.path_dist_to_goal
        exact_cutoff = 16 if immediate_danger else 10
        cf = self.world.crossfire_cost
        is_duel = (len(enemies) == 1)

        # Nose-first ONLY during out-of-combat long transit (>255u & no LOS); inside combat range allow
        # full bidirectional peek-and-reverse kiting & tangential strafing!
        long_transit_fwd = (
            not in_buffer and not immediate_danger and not any_los_armed and not is_kite
            and min_e_euclid > 255.0 and start_path_d > 140.0
        )

        best_score = -1e18
        best_action = (0, 0)
        best_hit_tick = -1
        best_clearance = 99.0
        all_hit_soon = True

        # Pre-bind constants for inner rollout loop speed
        turn_spd = self.turn_speed
        fwd_spd = self.fwd_speed
        rev_spd = self.rev_speed
        walls_sweep = walls.sweep
        box_mode_flag = is_box
        for idx, (m1, t1, k1, m2, t2) in enumerate(ROLLOUT_PRIMITIVES):
            if idx >= 12 and perf_counter() > deadline:
                break
            if not under_fire and not in_buffer and not any_los_armed:
                if m1 != 0 and m2 == -m1:
                    continue
            x, y, a = sx, sy, sa
            first_hit = 999
            min_clr = 99.0
            early_clr = 99.0
            burst_pen = 0.0
            threat_pen = 0.0
            snags = 0
            wall_stalled_t0 = False
            min_wd = 99.0
            min_pd = eff_start
            early_pd = eff_start
            reached = in_buffer or (start_path_d <= deadband + 2.0)
            a_at_6 = sa
            step_t = 0.0
            t_idx = 0

            while t_idx < horizon:
                st = 1 if t_idx < exact_cutoff else 2
                if t_idx + st > horizon:
                    st = horizon - t_idx
                if t_idx < k1:
                    mv, tn = m1, t1
                else:
                    mv, tn = m2, t2
                sub_dt = dt * st
                a += tn * turn_spd * sub_dt
                if mv == 0:
                    dx = dy = 0.0
                else:
                    step_len = (fwd_spd if mv > 0 else -rev_spd) * sub_dt
                    dx = cos(a) * step_len
                    dy = sin(a) * step_len
                wall = walls_sweep(x, y, dx, dy, tank_r)
                if wall is not None:
                    frac = wall[0]
                    if t_idx == 0 and mv != 0 and frac < 0.50:
                        wall_stalled_t0 = True
                    if frac < 0.85 and mv != 0:
                        snags += st
                    dx *= frac
                    dy *= frac
                nx, ny = x + dx, y + dy
                t_end = step_t + sub_dt
                if t_idx == 5:
                    a_at_6 = a

                # 1. Exact projectile segment sweep
                if local_segs:
                    mx_t = 0.5 * (x + nx)
                    my_t = 0.5 * (y + ny)
                    min_clr2 = min_clr * min_clr
                    early_clr2 = early_clr * early_clr
                    pad_t0 = 1.5 if t_idx == 0 else 1.9
                    for s_t0, s_t1, s_x0, s_y0, s_dx, s_dy, s_vx, s_vy, s_inv, s_pr in local_segs:
                        if s_t1 < step_t - EPS or s_t0 > t_end + EPS:
                            continue
                        ov0 = step_t if step_t > s_t0 else s_t0
                        ov1 = t_end if t_end < s_t1 else s_t1
                        ov_dt = ov1 - ov0
                        if ov_dt <= EPS:
                            continue
                        bu0 = (ov0 - s_t0) * s_inv
                        bx0 = s_x0 + s_dx * bu0
                        by0 = s_y0 + s_dy * bu0
                        sdx = s_vx * ov_dt
                        sdy = s_vy * ov_dt
                        sl2 = sdx * sdx + sdy * sdy
                        if sl2 <= EPS:
                            ex_d, ey_d = nx - bx0, ny - by0
                            d2 = ex_d * ex_d + ey_d * ey_d
                        else:
                            u_p = ((nx - bx0) * sdx + (ny - by0) * sdy) / sl2
                            if u_p < 0.0:
                                u_p = 0.0
                            elif u_p > 1.0:
                                u_p = 1.0
                            qx = bx0 + u_p * sdx - nx
                            qy = by0 + u_p * sdy - ny
                            d2 = qx * qx + qy * qy
                        lr = tank_r + s_pr + pad_t0
                        if st == 2 and d2 < (lr + 16.0) * (lr + 16.0):
                            if sl2 <= EPS:
                                ex_m, ey_m = mx_t - bx0, my_t - by0
                                d2_mid = ex_m * ex_m + ey_m * ey_m
                            else:
                                u_m = ((mx_t - bx0) * sdx + (my_t - by0) * sdy) / sl2
                                if u_m < 0.0:
                                    u_m = 0.0
                                elif u_m > 1.0:
                                    u_m = 1.0
                                qxm = bx0 + u_m * sdx - mx_t
                                qym = by0 + u_m * sdy - my_t
                                d2_mid = qxm * qxm + qym * qym
                            if d2_mid < d2:
                                d2 = d2_mid
                        if d2 <= lr * lr:
                            ht = t_idx + int((ov0 - step_t) * self.tps)
                            if ht < first_hit:
                                first_hit = ht
                            min_clr = 0.0
                            min_clr2 = 0.0
                            if t_idx < 18:
                                early_clr = 0.0
                                early_clr2 = 0.0
                        else:
                            if d2 < min_clr2:
                                min_clr2 = d2
                                min_clr = sqrt(d2)
                            if t_idx < 18 and d2 < early_clr2:
                                early_clr2 = d2
                                early_clr = sqrt(d2)

                # 2. Hazard burst shell avoidance
                if near_bursts and t_idx in (2, 8, 16, 26) and not shielded:
                    nx_b = int(nx) >> 2
                    ny_b = int(ny) >> 2
                    for bi, b in enumerate(near_bursts):
                        bx_t = float(b["x"]) + float(b["vx"]) * t_end
                        by_t = float(b["y"]) + float(b["vy"]) * t_end
                        dx_b, dy_b = nx - bx_t, ny - by_t
                        if dx_b * dx_b + dy_b * dy_b < 195.0 * 195.0:
                            lkey = (1000 + bi, nx_b, ny_b)
                            b_vis = los_cache.get(lkey)
                            if b_vis is None:
                                b_vis = walls_clear(nx, ny, float(b["x"]), float(b["y"]))
                                los_cache[lkey] = b_vis
                            if b_vis:
                                bd = sqrt(dx_b * dx_b + dy_b * dy_b)
                                urg = 2.5 if int(b["life_ticks"]) <= 36 else 2.0
                                burst_pen += (195.0 - bd) * 2.4 * urg

                # 3. Maze-homing enemy guided missile check
                if guided_paths:
                    for g, pts in guided_paths:
                        if not pts:
                            continue
                        p_i = t_idx if t_idx < len(pts) else len(pts) - 1
                        gmx, gmy = pts[p_i]
                        gd = hypot(nx - gmx, ny - gmy)
                        unc_r = self.hit_r + 9.0 + min(48.0, t_idx * 1.35)
                        if gd < unc_r:
                            if gd < self.hit_r + 8.0 and t_idx < first_hit:
                                first_hit = t_idx
                            elif gd * 0.70 < min_clr:
                                min_clr = gd * 0.70

                # 4. Enemy 11-ray laser fan & unfired turn-and-shoot bullet danger cone
                if not shielded:
                    if laser_rays and t_idx in (1, 3, 7, 13):
                        rad_l = tank_r + 12.5
                        rad_l2 = rad_l * rad_l
                        for lr_seg in laser_rays:
                            bd2 = point_seg_dist_sq(nx, ny, lr_seg.x0, lr_seg.y0,
                                                    lr_seg.x0 + lr_seg.dx, lr_seg.y0 + lr_seg.dy)
                            if bd2 < rad_l2:
                                w_t = 42.0 if t_idx <= 3 else 22.0
                                threat_pen += (rad_l - sqrt(bd2)) * w_t * lr_seg.weight
                    if near_enemies and t_idx in (2, 6, 12, 20):
                        for e, has_los, armed, bdx, bdy in near_enemies:
                            if not armed:
                                continue
                            ex_t = e.x + e.vx * t_end
                            ey_t = e.y + e.vy * t_end
                            rx = nx - ex_t
                            ry = ny - ey_t
                            de2 = rx * rx + ry * ry
                            if de2 < 235.0 * 235.0:
                                if has_los:
                                    e_vis = True
                                else:
                                    lkey = (e.id, int(nx) >> 3, int(ny) >> 3)
                                    e_vis = los_cache.get(lkey)
                                    if e_vis is None:
                                        e_vis = walls_clear(ex_t, ey_t, nx, ny)
                                        los_cache[lkey] = e_vis
                                if e_vis:
                                    de = sqrt(de2)
                                    proj = rx * bdx + ry * bdy
                                    if de < 55.0 and proj > -8.0:
                                        threat_pen += (55.0 - de) * 16.0
                                    else:
                                        # Kinematic turn-and-shoot cone: can enemy turn & hit (nx, ny) by t_end?
                                        t_fly = max(0.0, de - self.muzzle_offset) / self.bullet_speed
                                        t_fire = t_end - t_fly
                                        if t_fire >= -0.05 and de < 185.0:
                                            ang_to_me = atan2(ry, rx)
                                            t_turn = abs(angle_diff(ang_to_me, e.angle)) / self.turn_speed
                                            slack = (t_fire + 0.06) - t_turn
                                            if slack > 0.0:
                                                box_s = 0.35 if is_box else 1.0
                                                threat_pen += min(slack * 140.0, 26.0) * ((185.0 - de) / 140.0) * box_s
                                        if proj > 0.0:
                                            perp = abs(rx * bdy - ry * bdx)
                                            rw = tank_r + 11.0
                                            if perp < rw:
                                                box_s = 0.35 if is_box else 1.0
                                                threat_pen += (rw - perp) * (3.6 if is_duel else 2.8) * box_s

                if t_idx in (3, 10, 22):
                    wd = walls.min_wall_dist(nx, ny)
                    if wd < min_wd:
                        min_wd = wd

                if not in_buffer and (t_idx in (6, 12, 20, 28) or t_idx + st >= horizon):
                    pkey = (int(nx) >> 3, int(ny) >> 3)
                    pd = pd_cache.get(pkey)
                    if pd is None:
                        pd = maze_pd(nx, ny, tx, ty, goal_cell)
                        pd_cache[pkey] = pd
                    if pd <= deadband + 2.0:
                        reached = True
                    eff_pd = pd if pd > deadband else deadband
                    if eff_pd < min_pd:
                        min_pd = eff_pd
                    if t_idx == 12:
                        early_pd = eff_pd

                if first_hit <= 1 and best_hit_tick > 1 and not in_buffer:
                    break
                x, y = nx, ny
                step_t = t_end
                t_idx += st

            if first_hit > 6:
                all_hit_soon = False
            if first_hit > best_hit_tick:
                best_hit_tick = first_hit

            # ==== UNIFIED ROLLOUT SCORING ====

            # 1. Exact Survival & Anti-Pinning
            score = -burst_pen - threat_pen
            if wall_stalled_t0:
                score -= 700.0
            if forbid_stationary and m1 == 0:
                score -= 235.0
            if first_hit < 999:
                score -= (5400.0 if not shielded else 480.0) - first_hit * (92.0 if not shielded else 10.0)
            if min_clr < warn_r:
                score -= (warn_r - min_clr) * ((28.0 if in_buffer else 17.5) if not shielded else 3.0)
            elif in_buffer:
                score += min(min_clr, 95.0) * 3.8
            if early_clr < warn_r and not shielded:
                score -= (warn_r - early_clr) * (16.0 if in_buffer else 11.0)

            if in_buffer:
                score -= snags * 24.0 + max(0.0, tank_r + 5.0 - min_wd) * 10.0
                if m1 == self.last_move and t1 == self.last_turn:
                    score += 4.0
                if score > best_score:
                    best_score, best_action, best_clearance = score, (m1, t1), min_clr
                continue

            for bi, b in enumerate(near_bursts):
                bx_f, by_f = float(b["x"]), float(b["y"])
                lkey = (2000 + bi, int(x) >> 2, int(y) >> 2)
                b_vis = los_cache.get(lkey)
                if b_vis is None:
                    b_vis = walls_clear(x, y, bx_f, by_f)
                    los_cache[lkey] = b_vis
                if not b_vis:
                    score += 135.0
                else:
                    score += (hypot(x - bx_f, y - by_f) - hypot(sx - bx_f, sy - by_f)) * 2.6
            for gi, (g, _) in enumerate(guided_paths):
                gx_f, gy_f = float(g["x"]), float(g["y"])
                score += (hypot(x - gx_f, y - gy_f) - hypot(sx - gx_f, sy - gy_f)) * 4.8
                lkey = (3000 + gi, int(x) >> 2, int(y) >> 2)
                g_vis = los_cache.get(lkey)
                if g_vis is None:
                    g_vis = walls_clear(x, y, gx_f, gy_f)
                    los_cache[lkey] = g_vis
                if not g_vis:
                    score += 95.0

            # 2. Anti-Crossfire, Laser-Corridor & Strict Dead-End Ban
            end_cell = self.maze.cell_of(x, y)
            if not shielded and cf[end_cell] > 0.0:
                score -= cf[end_cell] * (0.55 if is_box else 0.98)
            if not shielded and self.world.laser_danger_cells:
                ld = self.world.laser_danger_cells.get(end_cell, 0.0)
                if ld > 0.0:
                    score -= ld * (55.0 if is_box else 110.0)
            end_dd = self.maze.dead_depth[end_cell]
            if end_dd > 0 and not is_box:
                near_threat = under_fire or (min_e_euclid < 360.0)
                score -= end_dd * (720.0 if near_threat else 300.0)
                exit_c = self.maze.dead_exit[end_cell]
                if any(self.maze.dist[self.maze.cell_of(e.x, e.y)][exit_c] <= 3 for e in enemies):
                    score -= 580.0
            elif self.maze.degree[end_cell] >= 3:
                score += 24.0

            # 3. Objective Progress + Combat Standoff + Tangential Duel Strafe
            prog = 0.55 * (eff_start - early_pd) + 0.78 * (eff_start - min_pd)
            nav_w = (5.3 if is_box
                     else (4.5 if is_kite else 2.6))
            if commit_aim:
                nav_w *= 0.45
            if long_transit_fwd and first_hit == 999 and min_clr >= warn_r and not commit_aim and m1 == -1:
                prog *= 0.40
                score -= 95.0
            score += prog * nav_w

            if start_wp_d > 18.0 and not reached and not commit_aim:
                nav_ticks = min(8 if long_transit_fwd else 5, k1)
                a_nav = (sa + t1 * self.turn_speed * dt * nav_ticks) % tau
                ef = abs(angle_diff(wp_ang, a_nav))
                if long_transit_fwd:
                    score -= ef * 18.0
                else:
                    er = abs(angle_diff((wp_ang + pi) % tau, a_nav))
                    if closest_los_ang is not None and not is_box and held_item is None and ammo_cur >= 2:
                        if abs(angle_diff(closest_los_ang, (wp_ang + pi) % tau)) + 0.30 < abs(angle_diff(closest_los_ang, wp_ang)):
                            er -= 0.28
                    score -= (ef if ef < er else er) * (15.5 if is_box else 10.5)

            # Enforce safe standoff distance against armed enemies (prevents <95u point-blank suicide!)
            if standoff > 0.0 and not shielded:
                for e, has_los, armed, _, _ in near_enemies:
                    if not armed:
                        continue
                    if has_los:
                        e_vis = True
                    else:
                        lkey = (4000 + e.id, int(x) >> 3, int(y) >> 3)
                        e_vis = los_cache.get(lkey)
                        if e_vis is None:
                            e_vis = walls_clear(x, y, e.x, e.y)
                            los_cache[lkey] = e_vis
                    if e_vis:
                        de_end = hypot(x - e.x, y - e.y)
                        if de_end < standoff:
                            w_st = 2.4 if de_end < 105.0 else 1.35
                            score -= (standoff - de_end) * w_st

            # Tangential / oblique strafe bonus in close LOS duels when not actively snapping the trigger
            if (closest_los_ang is not None and closest_los_d < 245.0
                    and not shielded and not commit_aim and not is_box and m1 != 0):
                score += abs(sin(a_at_6 - closest_los_ang)) * 34.0

            # 4. Exact 1-Tick Weapon Alignment & Opportunistic Snap-Shot
            grazing = (not shielded and min_clr < self.hit_r + 5.0)
            if want_aim and plan is not None and first_hit == 999:
                a_1 = (sa + t1 * self.weapons.d_ang) % tau
                gain_ticks = (abs(plan.angle_err) - abs(angle_diff(plan.angle, a_1))) / max(EPS, self.weapons.d_ang)
                if grazing:
                    score += gain_ticks * 38.0
                elif immediate_danger:
                    score += gain_ticks * 82.0
                elif commit_aim:
                    w_aim = 180.0 if (plan.kind in ("laser", "burst") or plan.is_checkmate) else 155.0
                    score += gain_ticks * w_aim
                else:
                    score += gain_ticks * 84.0

            if can_snap and first_hit == 999 and not wall_stalled_t0:
                key_act = (m1, t1)
                snap_b = snap_cache.get(key_act)
                if snap_b is None:
                    a1, vx1, vy1 = self.weapons.steer(sa, m1, t1)
                    dx1, dy1 = vx1 * dt, vy1 * dt
                    w1 = walls.sweep(sx, sy, dx1, dy1, tank_r)
                    sp1 = w1[0] if w1 is not None else 1.0
                    px1, py1 = sx + dx1 * sp1, sy + dy1 * sp1
                    if self.weapons.muzzle_point(px1, py1, a1, self.weapons.bullet_r) is None:
                        snap_b = 0.0
                    else:
                        sc_s, eid_s, _, _, cm_s = self.weapons.eval_bullet_angle(
                            px1, py1, vx1, vy1, a1, self.world, ammo_cur, obs["boxes"],
                            reload_ticks=int(self_tank.get("reload_ticks", 0)),
                        )
                        if eid_s != -1 and sc_s > 0.0:
                            e_hit = self.world.enemies.get(eid_s)
                            td = hypot(e_hit.x - px1, e_hit.y - py1) if e_hit else 220.0
                            if mode == "CONTEST_BOX" and not cm_s and sc_s < 230.0:
                                snap_b = 0.0
                            elif self.world.is_shot_spaced(tick, a1, td, cm_s, ammo_cur, eid_s):
                                snap_b = clamp(sc_s * 0.65 + (60.0 if cm_s else 0.0), 0.0, 215.0)
                            else:
                                snap_b = 0.0
                        else:
                            snap_b = 0.0
                    snap_cache[key_act] = snap_b
                score += (snap_b * 0.55) if grazing else (snap_b * (0.65 if mode == "CONTEST_BOX" else (1.20 if is_duel else 1.0)))

            if guided_ang is not None and first_hit == 999:
                a_early = (sa + t1 * self.turn_speed * dt * min(6, k1)) % tau
                score += (abs(angle_diff(guided_ang, sa)) - abs(angle_diff(guided_ang, a_early))) * 210.0

            # 5. Clean Wall Clearance & Anti-Oscillation Momentum
            wall_pen_w = 5.5 if is_box else 10.5
            score -= snags * 25.0 + max(0.0, tank_r + 6.5 - min_wd) * wall_pen_w
            if m1 != 0 and self.last_move != 0 and not wall_stalled_t0:
                if m1 == self.last_move:
                    score += 12.0
                elif m1 == -self.last_move and not immediate_danger:
                    score -= 14.0
            if t1 == self.last_turn:
                score += 2.0

            if score > best_score:
                best_score, best_action, best_clearance = score, (m1, t1), min_clr

        self.last_move, self.last_turn = best_action
        near_box = bool(obs["boxes"] and any(
            hypot(float(b["x"]) - sx, float(b["y"]) - sy) < 150.0 for b in obs["boxes"]
        ))
        self.last_safe_transit = (
            long_transit_fwd
            and not under_fire
            and not bool(laser_rays)
            and not bool(self.world.enemy_guided)
            and not bool(self.world.enemy_bursts)
            and self.world.own_guided is None
            and self.world.own_burst is None
            and min_e_euclid > 340.0
            and not near_box
            and best_action[0] == 1
            and not walls.blocks(sx, sy, cos(sa) * self.fwd_speed * dt * 3.2,
                                 sin(sa) * self.fwd_speed * dt * 3.2, tank_r)
        )
        return best_action[0], best_action[1], all_hit_soon, best_hit_tick, best_clearance


# =============================================================================
# 6. Master Gemini v11 Controller
# =============================================================================

class GeminiBot:
    """Single-brain championship controller for Ruleset v0.17 (supports FFA & Team)."""

    def __init__(self, init_msg: dict, rng):
        self.rng = rng
        self.self_id = int(init_msg["self_id"])
        self.self_team = init_msg.get("self_team")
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
        self.world = WorldModel(self.self_id, self.rules, self.walls, self.maze, self.self_team)
        self.weapons = WeaponBrain(self.self_id, self.rules, self.walls, self.maze)
        self.planner = UnifiedMotionPlanner(
            self.self_id, self.rules, self.walls, self.maze, self.world, self.weapons
        )
        self.dt = 1.0 / float(self.rules["ticks_per_second"])
        self.tank_r = float(self.rules["tank"]["radius"])

    def _predict_post_tanks(self, obs: dict, move: int, turn: int) -> list[dict]:
        out = []
        dt = self.dt
        for t in obs["tanks"]:
            tid = int(t["id"])
            if tid == self.self_id:
                a, vx, vy = self.weapons.steer(float(t["angle"]), move, turn)
                dx, dy = vx * dt, vy * dt
                w = self.walls.sweep(float(t["x"]), float(t["y"]), dx, dy, self.tank_r)
                sp = w[0] if w is not None else 1.0
                out.append({"id": tid, "x": float(t["x"]) + dx * sp, "y": float(t["y"]) + dy * sp,
                            "angle": a, "vx": vx, "vy": vy})
            else:
                dx, dy = float(t["vx"]) * dt, float(t["vy"]) * dt
                w = self.walls.sweep(float(t["x"]), float(t["y"]), dx, dy, self.tank_r)
                sp = w[0] if w is not None else 1.0
                out.append({"id": tid, "x": float(t["x"]) + dx * sp, "y": float(t["y"]) + dy * sp,
                            "angle": float(t["angle"]), "vx": float(t["vx"]), "vy": float(t["vy"])})
        return out

    def _is_immediately_safe(self, sx: float, sy: float, sa: float, mv: int, tn: int) -> bool:
        """12-tick hazard & wall-stall guard before any 1-tick instant-fire override."""
        x, y, a = sx, sy, sa
        dt = self.dt
        for k in range(12):
            cur_mv = mv if k < 4 else mv
            cur_tn = tn if k == 0 else 0
            a, vx, vy = self.weapons.steer(a, cur_mv, cur_tn)
            dx, dy = vx * dt, vy * dt
            w = self.walls.sweep(x, y, dx, dy, self.tank_r)
            if w is not None:
                if k == 0 and mv != 0 and w[0] < 0.45:
                    return False
                dx *= w[0]
                dy *= w[0]
            nx, ny = x + dx, y + dy
            t0, t1 = k * dt, (k + 1) * dt
            for seg in self.world.proj_segs:
                if not seg.can_hit_self or seg.t1 < t0 - EPS or seg.t0 > t1 + EPS:
                    continue
                ov0 = t0 if t0 > seg.t0 else seg.t0
                ov1 = t1 if t1 < seg.t1 else seg.t1
                if ov1 <= ov0 + EPS:
                    continue
                bu = (ov0 - seg.t0) / max(EPS, seg.t1 - seg.t0)
                bx, by = seg.x0 + seg.dx * bu, seg.y0 + seg.dy * bu
                ov_dt = ov1 - ov0
                lr = self.tank_r + seg.radius + 2.6
                if point_seg_dist_sq(nx, ny, bx, by, bx + seg.vx * ov_dt, by + seg.vy * ov_dt) <= lr * lr:
                    return False
            for g, pts in self.world.enemy_guided_paths:
                if k < len(pts) and hypot(nx - pts[k][0], ny - pts[k][1]) <= self.tank_r + 14.0:
                    return False
            if k <= 3 and self.world.laser_rays:
                rl2 = (self.tank_r + 8.0) ** 2
                for lseg in self.world.laser_rays:
                    if lseg.weight >= 0.80 and point_seg_dist_sq(
                        nx, ny, lseg.x0, lseg.y0, lseg.x0 + lseg.dx, lseg.y0 + lseg.dy
                    ) <= rl2:
                        return False
            x, y = nx, ny
        return True

    def _should_activate_shield(self, obs: dict, self_tank: dict, post_self: dict,
                                imminent_hit: bool, best_hit_tick: int, best_clr: float) -> bool:
        if int(self_tank["shield_ticks"]) > 0:
            return False
        enemies = list(self.world.enemies.values())
        if not enemies:
            return (best_hit_tick < 65) or (best_clr < 42.0) or bool(self.world.proj_segs) or bool(self.world.active_bursts)
        if imminent_hit or best_hit_tick <= 14:
            return True
        psx, psy = post_self["x"], post_self["y"]
        my_cell = self.maze.cell_of(psx, psy)
        # Pop shield to free our item slot ONLY for strictly higher-value nearby boxes (never shield->shield!)
        if obs["boxes"]:
            for b in obs["boxes"]:
                bk = b["kind"]
                if bk == "shield":
                    continue
                if hypot(float(b["x"]) - psx, float(b["y"]) - psy) < 105.0:
                    if bk in ("laser", "guided") or (
                        bk == "burst" and any(hypot(e.x - psx, e.y - psy) < 280.0 for e in enemies)
                    ):
                        return True
        if any(hypot(float(g["x"]) - psx, float(g["y"]) - psy) < 205.0 for g in self.world.enemy_guided):
            return True
        if any(hypot(float(b["x"]) - psx, float(b["y"]) - psy) < 150.0 and self.walls.clear(psx, psy, float(b["x"]), float(b["y"]))
               for b in self.world.enemy_bursts):
            return True
        if self.world.laser_rays:
            rl2 = (self.tank_r + 16.0) ** 2
            for lseg in self.world.laser_rays:
                if lseg.weight >= 0.70 and point_seg_dist_sq(
                    psx, psy, lseg.x0, lseg.y0, lseg.x0 + lseg.dx, lseg.y0 + lseg.dy
                ) <= rl2:
                    return True
        if any(e.inferred_item == "laser" and hypot(e.x - psx, e.y - psy) < 480.0
               and self.walls.clear(psx, psy, e.x, e.y) for e in enemies):
            return True
        min_cd = min(self.maze.dist[my_cell][self.maze.cell_of(e.x, e.y)] for e in enemies)
        min_eu = min(hypot(e.x - psx, e.y - psy) for e in enemies)
        if min_eu < 195.0 and any(self.walls.clear(psx, psy, e.x, e.y) for e in enemies):
            return True
        if min_cd <= 2 and min_eu < 225.0:
            return True
        if int(obs["tick"]) - self.world.own_item_held_since > 105 and min_cd <= 3:
            return True
        return False

    def decide(self, obs: dict) -> dict:
        t_start = perf_counter()
        weapon_deadline = t_start + 0.009
        motion_deadline = t_start + 0.022

        try:
            self_tank = next((t for t in obs["tanks"] if int(t["id"]) == self.self_id), None)
            if self_tank is None:
                return {"move": 0, "turn": 0, "fire": False, "hold_ticks": 1, "missile_move": 0, "missile_turn": 0}

            self.world.update(obs, self_tank)
            enemies = list(self.world.enemies.values())
            own_guided = self.world.own_guided
            own_burst = self.world.own_burst
            tick = int(obs["tick"])
            held_item = self_tank["item"]
            item_ready = (int(self_tank["item_cooldown_ticks"]) == 0)
            can_trigger = (not bool(self_tank["fire_latched"])) and (own_guided is None)
            ammo = int(self_tank["ammo"])
            self_sh = int(self_tank["shield_ticks"])

            # 1. Independent guided cruise missile autopilot
            m_move, m_turn = (0, 0)
            if own_guided is not None and enemies:
                m_move, m_turn = 1, self.weapons.guided.choose_turn(own_guided, enemies, self.world.allies)

            # 2. Instant 1-tick Hitscan Laser Kill Override
            if own_burst is None and held_item == "laser" and item_ready and can_trigger and enemies:
                inst = self.weapons.find_instant_laser(
                    self_tank, obs["tanks"], enemies, self.world.ally_ids,
                    urgent=(int(obs["time_left_ticks"]) < 1500),
                )
                if inst is not None:
                    imv, itn, _ = inst
                    if self_sh > 4 or self._is_immediately_safe(
                        float(self_tank["x"]), float(self_tank["y"]), float(self_tank["angle"]), imv, itn
                    ):
                        self.planner.last_move, self.planner.last_turn = imv, itn
                        return {"move": imv, "turn": itn, "fire": True, "hold_ticks": 1,
                                "missile_move": m_move, "missile_turn": m_turn}

            # 3. Unified WeaponPlan
            plan: WeaponPlan | None = None
            burst_desp = (int(obs["time_left_ticks"]) < 750)
            if enemies and own_burst is None:
                if held_item == "laser" and item_ready:
                    plan = self.weapons.plan_laser(self_tank, self.world, weapon_deadline)
                elif held_item == "burst" and item_ready:
                    plan = self.weapons.plan_burst(self_tank, self.world, weapon_deadline, allow_desperate=burst_desp)
                    if can_trigger and plan is not None and abs(plan.angle_err) <= self.weapons.d_ang * 1.15:
                        sx_c, sy_c, sa_c = float(self_tank["x"]), float(self_tank["y"]), float(self_tank["angle"])
                        min_e_d = min(hypot(e.x - sx_c, e.y - sy_c) for e in enemies)
                        min_b = 65.0 if (burst_desp or min_e_d < 130.0) else 112.0
                        best_b, best_bv = None, -1e9
                        for bmv in (-1, 1, 0):
                            for btn in (plan.recommended_turn, 0, -1, 1):
                                if best_b is not None and btn not in (plan.recommended_turn, 0):
                                    continue
                                a1, vx1, vy1 = self.weapons.steer(sa_c, bmv, btn)
                                if abs(angle_diff(a1, plan.angle)) > self.weapons.d_ang * 0.80:
                                    continue
                                dx1, dy1 = vx1 * self.dt, vy1 * self.dt
                                w1 = self.walls.sweep(sx_c, sy_c, dx1, dy1, self.tank_r)
                                if w1 is not None and bmv != 0 and w1[0] < 0.45:
                                    continue
                                sp1 = w1[0] if w1 is not None else 1.0
                                px1, py1 = sx_c + dx1 * sp1, sy_c + dy1 * sp1
                                sc1, eid1, _, _ = self.weapons.eval_burst_launch(
                                    px1, py1, a1, self.world, self_sh, ammo, allow_desperate=burst_desp
                                )
                                if eid1 == -1 or sc1 < min_b:
                                    continue
                                if self_sh > 4 or self._is_immediately_safe(sx_c, sy_c, sa_c, bmv, btn):
                                    val1 = sc1 + (14.0 if bmv == -1 else (8.0 if bmv == 1 else 0.0))
                                    if val1 > best_bv:
                                        best_bv, best_b = val1, (bmv, btn)
                        if best_b is not None:
                            bmv, btn = best_b
                            self.planner.last_move, self.planner.last_turn = bmv, btn
                            return {"move": bmv, "turn": btn, "fire": True, "hold_ticks": 1,
                                    "missile_move": m_move, "missile_turn": m_turn}
                elif held_item is None and ammo > 0:
                    plan = self.weapons.plan_bullet(self_tank, self.world, ammo, obs["boxes"], weapon_deadline)
                    if (can_trigger and plan is not None
                            and (plan.is_checkmate or (plan.tti <= 0.48 and plan.bounces == 0 and plan.score >= 230.0))
                            and abs(plan.angle_err) <= self.weapons.d_ang * 1.15):
                        sx_c, sy_c, sa_c = float(self_tank["x"]), float(self_tank["y"]), float(self_tank["angle"])
                        rel_t = int(self_tank.get("reload_ticks", 0))
                        best_k, best_kv = None, -1e9
                        for kmv in (-1, 1, 0):
                            ktn = plan.recommended_turn
                            a1, vx1, vy1 = self.weapons.steer(sa_c, kmv, ktn)
                            dx1, dy1 = vx1 * self.dt, vy1 * self.dt
                            w1 = self.walls.sweep(sx_c, sy_c, dx1, dy1, self.tank_r)
                            if w1 is not None and kmv != 0 and w1[0] < 0.45:
                                continue
                            sp1 = w1[0] if w1 is not None else 1.0
                            px1, py1 = sx_c + dx1 * sp1, sy_c + dy1 * sp1
                            sc1, eid1, _, _, cm1 = self.weapons.eval_bullet_angle(
                                px1, py1, vx1, vy1, a1, self.world, ammo, obs["boxes"], reload_ticks=rel_t
                            )
                            if eid1 == -1 or sc1 < 205.0:
                                continue
                            e_hit1 = self.world.enemies.get(eid1)
                            td1 = hypot(e_hit1.x - px1, e_hit1.y - py1) if e_hit1 else 200.0
                            if not self.world.is_shot_spaced(tick, a1, td1, cm1, ammo, eid1):
                                continue
                            if self_sh > 4 or self._is_immediately_safe(sx_c, sy_c, sa_c, kmv, ktn):
                                val1 = sc1 + (12.0 if (td1 < 145.0 and kmv == -1) else (8.0 if kmv != 0 else 0.0))
                                if val1 > best_kv:
                                    best_kv, best_k = val1, (kmv, ktn, a1, eid1)
                        if best_k is not None:
                            kmv, ktn, a1, eid1 = best_k
                            self.planner.last_move, self.planner.last_turn = kmv, ktn
                            self.world.record_bullet_shot(tick, a1, eid1)
                            return {"move": kmv, "turn": ktn, "fire": True, "hold_ticks": 1,
                                    "missile_move": m_move, "missile_turn": m_turn}

            # 4. Run Exact-Physics Motion Rollout
            move, turn, imminent_hit, best_hit_tick, best_clr = self.planner.select_action(
                obs, self_tank, plan, motion_deadline
            )

            # 5. Post-Move Trigger Resolution
            fire = False
            if can_trigger:
                post_tanks = self._predict_post_tanks(obs, move, turn)
                post_self = next(t for t in post_tanks if int(t["id"]) == self.self_id)

                if own_burst is not None:
                    if enemies:
                        ps_full = {**self_tank, **post_self}
                        if self.weapons.should_detonate_burst(own_burst, ps_full, self.world):
                            fire = True

                elif held_item == "shield":
                    if item_ready and self._should_activate_shield(
                        obs, self_tank, post_self, imminent_hit, best_hit_tick, best_clr
                    ):
                        fire = True

                elif held_item == "laser" and enemies:
                    if item_ready:
                        hits, _, _, hit_bad = self.weapons.trace_laser(
                            post_self["x"], post_self["y"], post_self["angle"],
                            post_tanks, ally_ids=self.world.ally_ids,
                        )
                        if hits and not hit_bad:
                            ehits = [tid for tid in hits if tid in self.world.enemies]
                            other_p = [t for t in post_tanks if int(t["id"]) != self.self_id]
                            safe_ok, _ = self.weapons.is_laser_safe_and_solid(
                                post_self["x"], post_self["y"], post_self["angle"],
                                other_p, ehits, self.world.ally_ids,
                            )
                            unsh = any(self.world.enemies[tid].shield_ticks == 0 for tid in ehits)
                            if safe_ok and ehits and (unsh or imminent_hit or not any(e.shield_ticks == 0 for e in enemies)):
                                fire = True

                elif held_item == "burst" and enemies:
                    if item_ready:
                        b_desp = burst_desp or (imminent_hit and self_sh == 0)
                        min_ed = min(hypot(e.x - post_self["x"], e.y - post_self["y"]) for e in enemies)
                        sc_b, eid_b, _, _ = self.weapons.eval_burst_launch(
                            post_self["x"], post_self["y"], post_self["angle"],
                            self.world, self_sh, ammo, allow_desperate=b_desp,
                        )
                        if eid_b != -1 and sc_b >= (65.0 if (b_desp or min_ed < 130.0) else 112.0):
                            fire = True

                elif held_item == "guided" and enemies:
                    stale_g = (tick - self.world.own_item_held_since > 180)
                    if item_ready and not imminent_hit and self.weapons.guided.can_launch_safely(
                        post_self["x"], post_self["y"], post_self["angle"], enemies, self.world.allies,
                        stale_hold=stale_g,
                    ):
                        fire = True
                        m_move, m_turn = 1, self.weapons.guided.launch_turn(
                            post_self["x"], post_self["y"], post_self["angle"], enemies, self.world.allies
                        )

                elif held_item is None and ammo > 0 and enemies:
                    psx, psy, psa = post_self["x"], post_self["y"], post_self["angle"]
                    svx, svy = post_self["vx"], post_self["vy"]
                    desp = imminent_hit and (self_sh == 0)
                    sc_f, eid_f, _, _, cm_f = self.weapons.eval_bullet_angle(
                        psx, psy, svx, svy, psa, self.world, ammo, obs["boxes"],
                        allow_self_risk=desp, reload_ticks=int(self_tank.get("reload_ticks", 0)),
                    )
                    if eid_f != -1 and sc_f > 0.0:
                        e_hit = self.world.enemies.get(eid_f)
                        td = hypot(e_hit.x - psx, e_hit.y - psy) if e_hit else 220.0
                        e_vuln = bool(e_hit is not None and (
                            self.maze.dead_depth[self.maze.cell_of(e_hit.x, e_hit.y)] > 0
                            or e_hit.est_ammo <= 1
                            or e_hit.has_guided_active
                            or abs(angle_diff(atan2(psy - e_hit.y, psx - e_hit.x), e_hit.angle)) > 1.15
                        ))
                        if desp or self.world.is_shot_spaced(tick, psa, td, cm_f, ammo, eid_f, target_vulnerable=e_vuln):
                            fire = True
                            self.world.record_bullet_shot(tick, psa, eid_f)

            hold_n = (
                2 if (not fire and self.planner.last_safe_transit
                      and int(obs["time_left_ticks"]) >= 2
                      and self.world.own_guided is None
                      and self.world.own_burst is None
                      and held_item != "laser")
                else 1
            )
            return {
                "move": int(move),
                "turn": int(turn),
                "fire": bool(fire),
                "hold_ticks": hold_n,
                "missile_move": int(m_move),
                "missile_turn": int(m_turn),
            }
        except Exception:
            return {"move": 0, "turn": 0, "fire": False, "hold_ticks": 1, "missile_move": 0, "missile_turn": 0}


def build_strategy(init_msg: dict, rng):
    bot = GeminiBot(init_msg, rng)
    self_team = init_msg.get("self_team")
    if not self_team:
        return bot.decide
    try:
        from _team_guard import TeamFireGuard
        guard = TeamFireGuard(init_msg)
    except Exception:
        return bot.decide
    self_id = bot.self_id

    def decide_team(obs: dict) -> dict:
        action = bot.decide(obs)
        tanks = obs.get("tanks", [])
        self_tank = None
        allies = []
        enemies = []
        for t in tanks:
            tid = int(t["id"])
            if tid == self_id:
                self_tank = t
            elif t.get("team") == self_team:
                allies.append(t)
            else:
                enemies.append(t)
        if self_tank is None or not allies:
            return action
        return guard.filter_action(obs, self_tank, allies, enemies, action)

    return decide_team


if __name__ == "__main__":
    serve(build_strategy)
