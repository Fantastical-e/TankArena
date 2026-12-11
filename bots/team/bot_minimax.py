"""MiniMax strategy for TankArena (ruleset 0.13, protocol 4).

A single-file autonomous tank strategy.  Only the Python standard library and
the official ``tankarena_sdk`` / ``tankarena_geometry`` modules are used.

Design outline
--------------
* ``WallIndex``   - exact re-implementation of the referee wall queries on top
                    of a bucketed spatial index (identical results, far faster).
* bullet cache    - every bullet is traced once for its whole remaining life and
                    the resulting legs are reused on later ticks.
* threat model    - bullets, guided missiles and enemy barrels become "legs"
                    with a time span; candidate trajectories are checked
                    against them with the referee's own swept-circle semantics.
* navigation      - cell graph of the maze with all-pairs BFS distances.
* action choice   - a short receding-horizon simulation over 15 two-stage
                    plans scored by safety, navigation progress and aim.
"""
import tankarena_sdk as _tankarena_sdk_team_mod
from _team_guard import serve_team as _team_guard_serve
_tankarena_sdk_team_mod.serve = _team_guard_serve

from math import atan2, cos, hypot, pi, sin, tau
from os import environ
from sys import stderr
from time import perf_counter

from tankarena_geometry import sweep_circle
from tankarena_sdk import serve

EPS = 1e-8
PI = pi
TAU = tau
DEBUG = bool(environ.get("TANKARENA_DEBUG"))
INF = float("inf")


def ang_diff(a, b):
    """Signed smallest difference ``a - b`` in radians."""
    d = (a - b) % TAU
    if d > PI:
        d -= TAU
    return d


def reflect(vx, vy, normals):
    """Mirror a velocity over the contacting faces (referee semantics)."""
    nx, ny = normals[0]
    for ox, oy in normals[1:]:
        if abs(nx * oy - ny * ox) > EPS:
            return -vx, -vy
    dot = vx * nx + vy * ny
    return vx - 2.0 * dot * nx, vy - 2.0 * dot * ny


def seg_point_dist(px, py, ax, ay, bx, by):
    """Distance from point ``p`` to segment ``a-b``."""
    dx = bx - ax
    dy = by - ay
    dd = dx * dx + dy * dy
    if dd <= EPS:
        return hypot(px - ax, py - ay)
    t = ((px - ax) * dx + (py - ay) * dy) / dd
    if t <= 0.0:
        return hypot(px - ax, py - ay)
    if t >= 1.0:
        return hypot(px - bx, py - by)
    return hypot(px - (ax + dx * t), py - (ay + dy * t))


def closest_approach(px0, py0, dx, dy, ta, tb, ex, ey, evx, evy):
    """Smallest distance between two linearly moving points.

    The first point travels from ``p0`` to ``p0 + d`` while the time runs from
    ``ta`` to ``tb``; the second starts at ``e`` at time 0 with velocity ``ev``
    (units per tick).  Returns ``(distance, time)``.
    """
    span = tb - ta
    if span <= 1e-9:
        rx = px0 - (ex + evx * ta)
        ry = py0 - (ey + evy * ta)
        return hypot(rx, ry), ta
    bx = dx / span - evx
    by = dy / span - evy
    ax = px0 - ex - dx * ta / span
    ay = py0 - ey - dy * ta / span
    bb = bx * bx + by * by
    if bb <= 1e-12:
        t = ta
    else:
        t = -(ax * bx + ay * by) / bb
        if t < ta:
            t = ta
        elif t > tb:
            t = tb
    return hypot(ax + bx * t, ay + by * t), t


class WallIndex:
    """Bucketed re-implementation of :class:`tankarena_geometry.Walls`."""

    __slots__ = ("rects", "bucket", "ox", "oy", "bw", "bh", "grid", "stamp", "sid")

    def __init__(self, segments, width, arena_w, arena_h, pad=26.0, bucket=40.0):
        half = width / 2.0
        rects = []
        for x1, y1, x2, y2 in segments:
            rects.append((min(x1, x2) - half, min(y1, y2) - half,
                          max(x1, x2) + half, max(y1, y2) + half))
        self.rects = rects
        self.bucket = bucket
        self.ox = -pad - bucket
        self.oy = -pad - bucket
        self.bw = int((arena_w - self.ox) / bucket) + 3
        self.bh = int((arena_h - self.oy) / bucket) + 3
        grid = [[] for _ in range(self.bw * self.bh)]
        for i, (l, t, r, b) in enumerate(rects):
            x0 = self._bx(l - pad)
            x1 = self._bx(r + pad)
            y0 = self._by(t - pad)
            y1 = self._by(b + pad)
            for by in range(y0, y1 + 1):
                base = by * self.bw
                for bx in range(x0, x1 + 1):
                    grid[base + bx].append(i)
        self.grid = grid
        self.stamp = [0] * len(rects)
        self.sid = 0

    def _bx(self, value):
        i = int((value - self.ox) / self.bucket)
        if i < 0:
            return 0
        if i >= self.bw:
            return self.bw - 1
        return i

    def _by(self, value):
        i = int((value - self.oy) / self.bucket)
        if i < 0:
            return 0
        if i >= self.bh:
            return self.bh - 1
        return i

    def _cands(self, x, y, dx, dy):
        """Indices of every rectangle that can touch the swept segment."""
        grid = self.grid
        sid = self.sid = self.sid + 1
        stamp = self.stamp
        out = []
        bx = self._bx(x)
        by = self._by(y)
        ex = self._bx(x + dx)
        ey = self._by(y + dy)
        bw = self.bw
        if bx == ex and by == ey:
            for i in grid[by * bw + bx]:
                if stamp[i] != sid:
                    stamp[i] = sid
                    out.append(i)
            return out
        b = self.bucket
        stepx = 1 if dx > 0.0 else -1
        stepy = 1 if dy > 0.0 else -1
        if dx != 0.0:
            tdx = b / abs(dx)
            tmx = ((bx + (1 if dx > 0.0 else 0)) * b + self.ox - x) / dx
        else:
            tdx = tmx = INF
        if dy != 0.0:
            tdy = b / abs(dy)
            tmy = ((by + (1 if dy > 0.0 else 0)) * b + self.oy - y) / dy
        else:
            tdy = tmy = INF
        guard = 0
        while True:
            for i in grid[by * bw + bx]:
                if stamp[i] != sid:
                    stamp[i] = sid
                    out.append(i)
            if bx == ex and by == ey:
                break
            guard += 1
            if guard > 256:
                break
            if tmx < tmy:
                bx += stepx
                tmx += tdx
                if bx < 0 or bx >= bw:
                    break
            else:
                by += stepy
                tmy += tdy
                if by < 0 or by >= self.bh:
                    break
        out.sort()
        return out

    def sweep(self, x, y, dx, dy, radius=0.0):
        """First wall contact of a moving point/disk: ``(fraction, normals)``."""
        if dx * dx + dy * dy <= EPS * EPS:
            return None
        rects = self.rects
        ax0 = x if x < x + dx else x + dx
        ax1 = x + dx if x < x + dx else x
        ay0 = y if y < y + dy else y + dy
        ay1 = y + dy if y < y + dy else y
        best = INF
        normals = []
        if radius > 0.0:
            for i in self._cands(x, y, dx, dy):
                l, t, r, b = rects[i]
                if ax0 > r + radius + EPS or ax1 < l - radius - EPS:
                    continue
                if ay0 > b + radius + EPS or ay1 < t - radius - EPS:
                    continue
                if dx > EPS or dx < -EPS:
                    face = l - radius if dx > 0.0 else r + radius
                    tt = (face - x) / dx
                    if -EPS <= tt <= 1.0 + EPS:
                        yy = y + tt * dy
                        if t - EPS <= yy <= b + EPS:
                            nrm = (-1.0, 0.0) if dx > 0.0 else (1.0, 0.0)
                            if tt < best - EPS:
                                best = tt
                                normals = [nrm]
                            elif abs(tt - best) <= EPS:
                                if tt < best:
                                    best = tt
                                if nrm not in normals:
                                    normals.append(nrm)
                if dy > EPS or dy < -EPS:
                    face = t - radius if dy > 0.0 else b + radius
                    tt = (face - y) / dy
                    if -EPS <= tt <= 1.0 + EPS:
                        xx = x + tt * dx
                        if l - EPS <= xx <= r + EPS:
                            nrm = (0.0, -1.0) if dy > 0.0 else (0.0, 1.0)
                            if tt < best - EPS:
                                best = tt
                                normals = [nrm]
                            elif abs(tt - best) <= EPS:
                                if tt < best:
                                    best = tt
                                if nrm not in normals:
                                    normals.append(nrm)
                for cx, sx in ((l, -1.0), (r, 1.0)):
                    for cy, sy in ((t, -1.0), (b, 1.0)):
                        tt = sweep_circle(x, y, dx, dy, cx, cy, radius, overlap=False)
                        if tt is None:
                            continue
                        nx = x + tt * dx - cx
                        ny = y + tt * dy - cy
                        if sx * nx < -EPS or sy * ny < -EPS or nx * dx + ny * dy >= -EPS:
                            continue
                        ln = hypot(nx, ny)
                        if ln <= EPS:
                            continue
                        nrm = (nx / ln, ny / ln)
                        if tt < best - EPS:
                            best = tt
                            normals = [nrm]
                        elif abs(tt - best) <= EPS:
                            if tt < best:
                                best = tt
                            if nrm not in normals:
                                normals.append(nrm)
        else:
            for i in self._cands(x, y, dx, dy):
                l, t, r, b = rects[i]
                if ax0 > r + EPS or ax1 < l - EPS:
                    continue
                if ay0 > b + EPS or ay1 < t - EPS:
                    continue
                if abs(dx) <= EPS and not (l + EPS < x < r - EPS):
                    continue
                if abs(dy) <= EPS and not (t + EPS < y < b - EPS):
                    continue
                if abs(dx) <= EPS:
                    near_x = -INF
                    far_x = INF
                elif dx < 0.0:
                    near_x = (r - x) / dx
                    far_x = (l - x) / dx
                else:
                    near_x = (l - x) / dx
                    far_x = (r - x) / dx
                if abs(dy) <= EPS:
                    near_y = -INF
                    far_y = INF
                elif dy < 0.0:
                    near_y = (b - y) / dy
                    far_y = (t - y) / dy
                else:
                    near_y = (t - y) / dy
                    far_y = (b - y) / dy
                enter = near_x if near_x > near_y else near_y
                if not -EPS <= enter <= 1.0 + EPS:
                    continue
                far = far_x if far_x < far_y else far_y
                if far <= enter + EPS:
                    continue
                if abs(enter - near_x) <= EPS:
                    nrm = (-1.0, 0.0) if dx > 0.0 else (1.0, 0.0)
                    if enter < best - EPS:
                        best = enter
                        normals = [nrm]
                    elif abs(enter - best) <= EPS:
                        if enter < best:
                            best = enter
                        if nrm not in normals:
                            normals.append(nrm)
                if abs(enter - near_y) <= EPS:
                    nrm = (0.0, -1.0) if dy > 0.0 else (0.0, 1.0)
                    if enter < best - EPS:
                        best = enter
                        normals = [nrm]
                    elif abs(enter - best) <= EPS:
                        if enter < best:
                            best = enter
                        if nrm not in normals:
                            normals.append(nrm)
        if not normals:
            return None
        if best < 0.0:
            best = 0.0
        elif best > 1.0:
            best = 1.0
        return best, tuple(normals)

    def contains(self, x, y, radius=0.0):
        rects = self.rects
        for i in self.grid[self._by(y) * self.bw + self._bx(x)]:
            l, t, r, b = rects[i]
            if l + EPS < x < r - EPS and t + EPS < y < b - EPS:
                return True
            if radius > EPS:
                ddx = l - x if x < l else (x - r if x > r else 0.0)
                ddy = t - y if y < t else (y - b if y > b else 0.0)
                if ddx * ddx + ddy * ddy < (radius - EPS) ** 2:
                    return True
        return False

    def clear(self, x, y, tx, ty, radius=0.0):
        if self.contains(x, y, radius) or self.contains(tx, ty, radius):
            return False
        return self.sweep(x, y, tx - x, ty - y, radius) is None


def trace_legs(walls, x, y, vx, vy, ticks, radius, bounces, max_bounces, legs):
    """Append ``(t0, t1, x0, y0, x1, y1, bounce_index)`` legs to ``legs``."""
    t = 0.0
    rem = float(ticks)
    guard = 0
    while rem > 1e-9 and guard < 64:
        guard += 1
        dx = vx * rem
        dy = vy * rem
        hit = walls.sweep(x, y, dx, dy, radius)
        if hit is None:
            legs.append((t, t + rem, x, y, x + dx, y + dy, bounces))
            x += dx
            y += dy
            break
        f, normals = hit
        px = x + dx * f
        py = y + dy * f
        legs.append((t, t + rem * f, x, y, px, py, bounces))
        x, y = px, py
        if bounces >= max_bounces:
            break
        bounces += 1
        vx, vy = reflect(vx, vy, normals)
        t += rem * f
        rem *= (1.0 - f)
    return x, y, vx, vy, bounces


class _SharedGuidedAutopilot:
    """Identical v0.14 constant-forward cruise guided-missile autopilot."""

    _PRIMS = (
        (0, 18, 0),
        (-1, 18, -1), (1, 18, 1),
        (-1, 2, 0), (1, 2, 0),
        (-1, 4, 0), (1, 4, 0),
        (-1, 6, 0), (1, 6, 0),
        (-1, 9, 0), (1, 9, 0),
        (-1, 12, 0), (1, 12, 0),
        (-1, 4, 1), (1, 4, -1),
        (-1, 8, 1), (1, 8, -1),
    )

    def __init__(self, arena, rules):
        from collections import deque
        from math import atan2, cos, hypot, pi, sin, tau
        from tankarena_geometry import Walls, sweep_circle

        self._atan2 = atan2
        self._cos = cos
        self._hypot = hypot
        self._pi = pi
        self._sin = sin
        self._tau = tau
        self._sweep_circle = sweep_circle

        self.width = float(arena["width"])
        self.height = float(arena["height"])
        self.cell = float(arena.get("cell_size", 80))
        self.wall_hw = float(arena.get("wall_width", 6)) * 0.5
        self.walls = Walls(arena["walls"], float(arena.get("wall_width", 6)))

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

        self.cols = max(1, int(round(self.width / self.cell)))
        self.rows = max(1, int(round(self.height / self.cell)))
        n = self.cols * self.rows
        self.cx = [((c % self.cols) + 0.5) * self.cell for c in range(n)]
        self.cy = [((c // self.cols) + 0.5) * self.cell for c in range(n)]
        adj = [[] for _ in range(n)]
        for c in range(n):
            col, row = c % self.cols, c // self.cols
            if col + 1 < self.cols:
                nb = c + 1
                if self.walls.clear(self.cx[c], self.cy[c], self.cx[nb], self.cy[nb]):
                    adj[c].append(nb)
                    adj[nb].append(c)
            if row + 1 < self.rows:
                nb = c + self.cols
                if self.walls.clear(self.cx[c], self.cy[c], self.cx[nb], self.cy[nb]):
                    adj[c].append(nb)
                    adj[nb].append(c)
        self.dist = []
        self.nxt = []
        for src in range(n):
            d = [999] * n
            nxt = [-1] * n
            d[src] = 0
            nxt[src] = src
            q = deque([src])
            while q:
                u = q.popleft()
                du = d[u] + 1
                for v in adj[u]:
                    if d[v] == 999:
                        d[v] = du
                        nxt[v] = v if u == src else nxt[u]
                        q.append(v)
            self.dist.append(d)
            self.nxt.append(nxt)

        self._segments = [
            (min(x1, x2), min(y1, y2), max(x1, x2), max(y1, y2))
            for x1, y1, x2, y2 in arena["walls"]
        ]

    def _cell_of(self, x, y):
        c = int(x // self.cell)
        r = int(y // self.cell)
        if c < 0:
            c = 0
        elif c >= self.cols:
            c = self.cols - 1
        if r < 0:
            r = 0
        elif r >= self.rows:
            r = self.rows - 1
        return r * self.cols + c

    def _ang_diff(self, target, angle):
        return (target - angle + self._pi) % self._tau - self._pi

    def _min_wall_dist(self, x, y):
        best = 999.0
        hw = self.wall_hw
        hypot = self._hypot
        for ax, ay, bx, by in self._segments:
            cx = ax if x < ax else (bx if x > bx else x)
            cy = ay if y < ay else (by if y > by else y)
            d = hypot(x - cx, y - cy) - hw
            if d < best:
                best = d
        return best

    def _path_dist(self, x, y, gx, gy, goal_cell):
        c = self._cell_of(x, y)
        if c == goal_cell:
            return self._hypot(gx - x, gy - y)
        d_cells = self.dist[c][goal_cell]
        if d_cells >= 999:
            return self._hypot(gx - x, gy - y) + 400.0
        nb = self.nxt[c][goal_cell]
        return (d_cells - 1) * self.cell + self._hypot(self.cx[nb] - x, self.cy[nb] - y)

    def _pick_target(self, x, y, enemies):
        sc = self._cell_of(x, y)
        best = None
        best_cost = 1e18
        for enemy in enemies:
            ex, ey, evx, evy, shield = enemy
            ec = self._cell_of(ex, ey)
            cost = self.dist[sc][ec] * self.cell + self._hypot(ex - x, ey - y) * 0.25
            if shield > 25:
                cost += 140.0
            if cost < best_cost:
                best_cost = cost
                best = enemy
        return best

    def _waypoint(self, x, y, target):
        tx, ty, tvx, tvy, _ = target
        if self.walls.clear(x, y, tx, ty, self.mr + 2.0):
            lead_t = min(0.35, self._hypot(tx - x, ty - y) / max(1.0, self.speed))
            lx, ly = tx + tvx * lead_t, ty + tvy * lead_t
            if (self.walls.clear(tx, ty, lx, ly, self.tank_r - 2.0)
                    and self.walls.clear(x, y, lx, ly, self.mr + 2.0)):
                return lx, ly
            return tx, ty
        c = self._cell_of(x, y)
        goal = self._cell_of(tx, ty)
        if c == goal or self.dist[c][goal] >= 999:
            return tx, ty
        path = []
        cur = c
        while cur != goal and len(path) < 16:
            cur = self.nxt[cur][goal]
            if cur < 0:
                break
            path.append(cur)
        if not path:
            return tx, ty
        chosen = (self.cx[path[0]], self.cy[path[0]])
        for cell in path:
            px, py = self.cx[cell], self.cy[cell]
            if self.walls.clear(x, y, px, py, self.mr + 8.0):
                chosen = (px, py)
            else:
                break
        return chosen

    def can_launch(self, x, y, angle, enemies):
        if not enemies:
            return False
        mx = x + self._cos(angle) * self.muzzle_offset
        my = y + self._sin(angle) * self.muzzle_offset
        if not self.walls.clear(x, y, mx, my, self.mr):
            return False
        target = self._pick_target(mx, my, enemies)
        if target is None:
            return False
        goal_cell = self._cell_of(target[0], target[1])
        max_reach = self.speed * (self.life_ticks * self.dt) * 0.85
        if self._path_dist(mx, my, target[0], target[1], goal_cell) > max_reach:
            return False
        walls = self.walls
        sweep_circle = self._sweep_circle
        cos, sin, tau = self._cos, self._sin, self._tau
        step_speed, turn_step, mr, hit_r, dt = self.step_speed, self.turn_step, self.mr, self.hit_r, self.dt
        for t1, k1, t2 in self._PRIMS:
            px, py, pa = mx, my, angle
            crashed = False
            for step in range(18):
                tn = t1 if step < k1 else t2
                pa = (pa + tn * turn_step) % tau
                dx = cos(pa) * step_speed
                dy = sin(pa) * step_speed
                wall = walls.sweep(px, py, dx, dy, mr)
                wf = wall.fraction if wall is not None else 2.0
                for ex, ey, evx, evy, _ in enemies:
                    hf = sweep_circle(px, py, dx, dy, ex + evx * (step * dt), ey + evy * (step * dt), hit_r)
                    if hf is not None and hf < wf - 1e-8:
                        return True
                if wall is not None:
                    crashed = True
                    break
                px += dx
                py += dy
            if not crashed:
                return True
        return False

    def choose_turn(self, shot, enemies):
        if not enemies:
            return 0
        gx = float(shot["x"])
        gy = float(shot["y"])
        ga = float(shot["angle"])
        horizon = min(18, max(1, int(shot.get("life_ticks", 18))))
        target = self._pick_target(gx, gy, enemies)
        if target is None:
            return 0
        tx, ty = target[0], target[1]
        goal_cell = self._cell_of(tx, ty)
        wx, wy = self._waypoint(gx, gy, target)
        start_d = self._path_dist(gx, gy, tx, ty, goal_cell)

        walls = self.walls
        sweep_circle = self._sweep_circle
        cos, sin, atan2, tau = self._cos, self._sin, self._atan2, self._tau
        step_speed, turn_step, mr, hit_r, dt = self.step_speed, self.turn_step, self.mr, self.hit_r, self.dt
        best_turn = 0
        best_val = -1e18
        for t1, k1, t2 in self._PRIMS:
            x, y, a = gx, gy, ga
            crashed = False
            crash_step = horizon
            hit_step = -1
            hit_unshielded = False
            for step in range(horizon):
                tn = t1 if step < k1 else t2
                a = (a + tn * turn_step) % tau
                dx = cos(a) * step_speed
                dy = sin(a) * step_speed
                wall = walls.sweep(x, y, dx, dy, mr)
                wf = wall.fraction if wall is not None else 2.0
                best_hf = wf
                for ex, ey, evx, evy, shield in enemies:
                    hf = sweep_circle(x, y, dx, dy, ex + evx * (step * dt), ey + evy * (step * dt), hit_r)
                    if hf is not None and hf < best_hf - 1e-8:
                        best_hf = hf
                        hit_step = step
                        hit_unshielded = (shield <= step)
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
            end_d = self._path_dist(x, y, tx, ty, goal_cell)
            if hit_step >= 0:
                val = 6000.0 - hit_step * 45.0 + (200.0 if hit_unshielded else 0.0)
            elif crashed:
                val = -10000.0 + crash_step * 90.0 + (start_d - end_d) * 0.5
            else:
                desired = atan2(wy - y, wx - x)
                err = abs(self._ang_diff(desired, a))
                val = (start_d - end_d) * 6.0 - err * 28.0
                if walls.sweep(x, y, cos(a) * 16.0, sin(a) * 16.0, mr) is not None:
                    val -= 60.0
                wd = self._min_wall_dist(x, y)
                if wd < 14.0:
                    val -= (14.0 - wd) * 10.0
                if t1 == 0 and err < 0.12:
                    val += 0.5
            if val > best_val:
                best_val = val
                best_turn = t1
        return best_turn

    def launch_turn(self, x, y, angle, enemies):
        mx = x + self._cos(angle) * self.muzzle_offset
        my = y + self._sin(angle) * self.muzzle_offset
        return self.choose_turn({"x": mx, "y": my, "angle": angle, "life_ticks": self.life_ticks}, enemies)


class Bot:
    """The MiniMax tank."""

    HORIZON = 26
    STAY_HORIZON = 70
    AIM_PERIOD = 5
    AIM_TICKS = 170
    AIM_BOUNCES = 3

    def __init__(self, init, rng):
        self.rng = rng
        self.me_id = init["self_id"]
        arena = init["arena"]
        self.width = arena["width"]
        self.height = arena["height"]
        self.cell = arena["cell_size"]
        rules = init["rules"]
        self.rules = rules
        tps = rules["ticks_per_second"]
        self.tps = tps
        self.round_ticks = rules["round_limit_ticks"]
        tank = rules["tank"]
        self.tr = float(tank["radius"])
        self.muzzle = float(tank["muzzle_offset"])
        self.fwd = tank["forward_speed"] / tps
        self.rev = tank["reverse_speed"] / tps
        self.turn_step = tank["turn_speed"] / tps
        bullet = rules["bullet"]
        self.br = float(bullet["radius"])
        self.bspeed = bullet["speed"] / tps
        self.blife = bullet["life_ticks"]
        self.bmax = bullet["max_bounces"]
        self.mag = bullet["magazine_size"]
        power = rules["powerups"]
        self.powerups_on = bool(rules["powerups_enabled"])
        self.pu_cooldown = power["cooldown_ticks"]
        self.shield_life = power["shield_life_ticks"]
        self.guided_life = power["guided_life_ticks"]
        self.walls = WallIndex(arena["walls"], arena["wall_width"],
                               self.width, self.height)
        self.guided_autopilot = _SharedGuidedAutopilot(arena, rules)

        # --- maze graph -------------------------------------------------
        self.cols = max(1, int(round(self.width / self.cell)))
        self.rows = max(1, int(round(self.height / self.cell)))
        self.ncells = self.cols * self.rows
        self.cxs = [((c % self.cols) + 0.5) * self.cell for c in range(self.ncells)]
        self.cys = [((c // self.cols) + 0.5) * self.cell for c in range(self.ncells)]
        adj = [[] for _ in range(self.ncells)]
        for c in range(self.ncells):
            cx = c % self.cols
            cy = c // self.cols
            if cx + 1 < self.cols:
                n = c + 1
                if self.walls.clear(self.cxs[c], self.cys[c], self.cxs[n], self.cys[n]):
                    adj[c].append(n)
                    adj[n].append(c)
            if cy + 1 < self.rows:
                n = c + self.cols
                if self.walls.clear(self.cxs[c], self.cys[c], self.cxs[n], self.cys[n]):
                    adj[c].append(n)
                    adj[n].append(c)
        self.adj = adj
        self.exits = [len(a) for a in adj]
        self.dist = [self._bfs(c) for c in range(self.ncells)]
        self._build_clearance()

        # --- runtime state ----------------------------------------------
        self.bcache = {}
        self.mines = {}
        self.mine_list = []
        self.tick = 0
        self.me = None
        self.enemies = []
        self.projectiles = []
        self.boxes = []
        self.guided = None
        self.threat_legs = []
        self.soft_legs = []
        self.goal_cell = None
        self.goal_dist = None
        self.goal_next = None
        self.aim_angle = None
        self.aim_tick = -999
        self.aim_kind = None
        self.aim_hit = False
        self.last_plan = None
        self.last_turn = 0
        self.anchor = None
        self.anchor_tick = 0
        self.contact_tick = 0
        self.item_tick = 0
        self.last_item = None
        self.stuck_ticks = 0
        self.last_move = 0
        self.aim_hold = 0
        self.aim_block_until = -1
        self.last_pos = (0.0, 0.0)
        self.last_mine_tick = -999
        self.pending = []
        self.enemy_track = {}
        self.deadline = 0.0
        self.plan_log = []
        self.stats = {"decisions": 0, "max_ms": 0.0, "ema_ms": 3.5}

    # ------------------------------------------------------------------
    # helpers
    # ------------------------------------------------------------------
    def _bfs(self, source):
        dist = [9999] * self.ncells
        dist[source] = 0
        queue = [source]
        head = 0
        adj = self.adj
        while head < len(queue):
            c = queue[head]
            head += 1
            d = dist[c] + 1
            for n in adj[c]:
                if dist[n] > d:
                    dist[n] = d
                    queue.append(n)
        return dist

    def _build_clearance(self):
        """Distance from a coarse lattice to the nearest wall face."""
        step = 16.0
        gw = int(self.width / step) + 2
        gh = int(self.height / step) + 2
        grid = [999.0] * (gw * gh)
        reach = 64.0
        for l, t, r, b in self.walls.rects:
            gx0 = max(0, int((l - reach) / step))
            gx1 = min(gw - 1, int((r + reach) / step) + 1)
            gy0 = max(0, int((t - reach) / step))
            gy1 = min(gh - 1, int((b + reach) / step) + 1)
            for gy in range(gy0, gy1 + 1):
                y = gy * step
                row = gy * gw
                for gx in range(gx0, gx1 + 1):
                    x = gx * step
                    dx = l - x if x < l else (x - r if x > r else 0.0)
                    dy = t - y if y < t else (y - b if y > b else 0.0)
                    d = hypot(dx, dy)
                    if d < grid[row + gx]:
                        grid[row + gx] = d
        self.clear_grid = grid
        self.clear_step = step
        self.clear_w = gw
        self.clear_h = gh

    def clearance(self, x, y):
        gx = int(x / self.clear_step + 0.5)
        gy = int(y / self.clear_step + 0.5)
        if gx < 0:
            gx = 0
        elif gx >= self.clear_w:
            gx = self.clear_w - 1
        if gy < 0:
            gy = 0
        elif gy >= self.clear_h:
            gy = self.clear_h - 1
        return self.clear_grid[gy * self.clear_w + gx]

    def cell_of(self, x, y):
        cx = int(x / self.cell)
        cy = int(y / self.cell)
        if cx < 0:
            cx = 0
        elif cx >= self.cols:
            cx = self.cols - 1
        if cy < 0:
            cy = 0
        elif cy >= self.rows:
            cy = self.rows - 1
        return cy * self.cols + cx

    def next_hop(self, source, goal):
        if source == goal:
            return None
        base = self.dist[source][goal]
        best = None
        for n in self.adj[source]:
            if self.dist[n][goal] == base - 1:
                best = n
                break
        return best

    def potential(self, x, y):
        """Remaining path length to the goal, wall aware."""
        c = self.cell_of(x, y)
        hop = self.goal_next[c]
        base = self.goal_dist[c] * self.cell
        if hop is None:
            return base + hypot(x - self.cxs[c], y - self.cys[c])
        if self.walls.clear(x, y, self.cxs[hop], self.cys[hop], self.tr):
            return base + hypot(x - self.cxs[hop], y - self.cys[hop])
        # the straight line is blocked: fall back to walking through our own cell
        return base + self.cell + hypot(x - self.cxs[c], y - self.cys[c])

    def set_goal(self, goal_cell):
        self.goal_cell = goal_cell
        nxt = []
        for c in range(self.ncells):
            nxt.append(self.next_hop(c, goal_cell))
        self.goal_next = nxt
        self.goal_dist = list(self.dist[goal_cell])

    def log(self, *parts):
        if DEBUG:
            print("[minimax]", *parts, file=stderr, flush=True)

    # ------------------------------------------------------------------
    # observation handling
    # ------------------------------------------------------------------
    def observe(self, obs):
        self.tick = obs["tick"]
        self.projectiles = obs["projectiles"]
        self.boxes = obs["boxes"]
        self.guided = obs.get("guided_projectile")
        me = None
        enemies = []
        for tank in obs["tanks"]:
            if tank["id"] == self.me_id:
                me = tank
            else:
                enemies.append(tank)
        self.me = me
        self.enemies = enemies
        alive = set()
        for e in enemies:
            alive.add(e["id"])
            track = self.enemy_track.get(e["id"])
            if track is None:
                self.enemy_track[e["id"]] = [e["x"], e["y"], 0]
                continue
            if hypot(e["x"] - track[0], e["y"] - track[1]) > 12.0:
                track[0] = e["x"]
                track[1] = e["y"]
                track[2] = 0
            else:
                track[2] += 1
        for eid in list(self.enemy_track):
            if eid not in alive:
                del self.enemy_track[eid]

    def refresh_mines(self):
        self.mine_list = []

    # ------------------------------------------------------------------
    # threats
    # ------------------------------------------------------------------
    def build_threats(self, horizon):
        legs = []
        soft = []
        walls = self.walls
        for shot in self.projectiles:
            kind = shot["kind"]
            if kind in ("bullet", "burst", "frag"):
                is_frag = kind == "frag"
                is_burst = kind == "burst"
                pr = (float(self.rules["powerups"].get("burst_radius", 4.0)) if is_burst
                      else float(self.rules["powerups"].get("burst_frag_radius", 1.5)) if is_frag
                      else self.br)
                mb = (int(self.rules["powerups"].get("burst_max_bounces", 8)) if is_burst
                      else int(self.rules["powerups"].get("burst_frag_max_bounces", 3)) if is_frag
                      else self.bmax)
                traced = []
                trace_legs(walls, shot["x"], shot["y"], shot["vx"] / self.tps,
                           shot["vy"] / self.tps, min(shot["life_ticks"], horizon + 2), pr,
                           shot["bounces"], mb, traced)
                mine = shot["owner_id"] == self.me_id
                for leg in traced:
                    t0 = leg[0]
                    t1 = leg[1]
                    if t1 < 0.0 or t0 > horizon:
                        continue
                    if not is_frag and mine and leg[6] == 0:
                        continue
                    legs.append((t0, t1, leg[2], leg[3], leg[4], leg[5]))
            elif kind == "guided" and shot["owner_id"] != self.me_id:
                vx = shot["vx"] / self.tps
                vy = shot["vy"] / self.tps
                if vx * vx + vy * vy > 1e-9:
                    traced = []
                    trace_legs(walls, shot["x"], shot["y"], vx, vy, 45, self.br, 0, 0, traced)
                    for leg in traced:
                        legs.append((leg[0], leg[1], leg[2], leg[3], leg[4], leg[5]))
                soft.append((0.0, 45.0, shot["x"], shot["y"], shot["x"], shot["y"]))
        for enemy in self.enemies:
            if enemy.get("shield_ticks", 0) > 0:
                pass
            mx = enemy["x"] + cos(enemy["angle"]) * self.muzzle
            my = enemy["y"] + sin(enemy["angle"]) * self.muzzle
            if not walls.clear(enemy["x"], enemy["y"], mx, my, self.br):
                continue
            traced = []
            trace_legs(walls, mx, my, cos(enemy["angle"]) * self.bspeed,
                       sin(enemy["angle"]) * self.bspeed, 75, self.br, 0, 0, traced)
            for leg in traced:
                soft.append((leg[0], leg[1], leg[2], leg[3], leg[4], leg[5]))
        self.threat_legs = legs
        self.soft_legs = soft

    @staticmethod
    def traj_hit(points, legs, radius):
        """First tick (1 based) at which a leg passes within ``radius``."""
        if not legs:
            return 999
        x0 = y0 = INF
        x1 = y1 = -INF
        for px, py, _ in points:
            if px < x0:
                x0 = px
            if px > x1:
                x1 = px
            if py < y0:
                y0 = py
            if py > y1:
                y1 = py
        x0 -= radius
        y0 -= radius
        x1 += radius
        y1 += radius
        best = 999
        for t0, t1, lx0, ly0, lx1, ly1 in legs:
            if (lx0 if lx0 < lx1 else lx1) > x1 or (lx1 if lx1 > lx0 else lx0) < x0:
                continue
            if (ly0 if ly0 < ly1 else ly1) > y1 or (ly1 if ly1 > ly0 else ly0) < y0:
                continue
            span = t1 - t0
            if span <= 1e-9:
                continue
            ux = (lx1 - lx0) / span
            uy = (ly1 - ly0) / span
            for index, (px, py, _) in enumerate(points):
                tick = index + 1
                if tick >= best:
                    break
                a = tick - 1 - t0
                b = tick - t0
                if b <= 0.0 or a >= span:
                    continue
                if a < 0.0:
                    a = 0.0
                if b > span:
                    b = span
                if seg_point_dist(px, py, lx0 + ux * a, ly0 + uy * a,
                                  lx0 + ux * b, ly0 + uy * b) < radius:
                    best = tick
                    break
        return best

    @staticmethod
    def window_hit(px, py, legs, ta, tb, radius):
        """Earliest time in ``[ta, tb]`` a leg passes within ``radius`` of p."""
        best = None
        for t0, t1, lx0, ly0, lx1, ly1 in legs:
            span = t1 - t0
            if span <= 1e-9:
                continue
            a = ta - t0
            b = tb - t0
            if b <= 0.0 or a >= span:
                continue
            if a < 0.0:
                a = 0.0
            if b > span:
                b = span
            ax = lx0 + (lx1 - lx0) * a / span
            ay = ly0 + (ly1 - ly0) * a / span
            bx = lx0 + (lx1 - lx0) * b / span
            by = ly0 + (ly1 - ly0) * b / span
            dx = bx - ax
            dy = by - ay
            dd = dx * dx + dy * dy
            if dd <= EPS:
                t = ta
                d = hypot(px - ax, py - ay)
            else:
                u = ((px - ax) * dx + (py - ay) * dy) / dd
                if u <= 0.0:
                    u = 0.0
                elif u >= 1.0:
                    u = 1.0
                d = hypot(px - (ax + dx * u), py - (ay + dy * u))
                t = ta + u * (b - a)
            if d < radius and (best is None or t < best):
                best = t
        return best

    # ------------------------------------------------------------------
    # goal selection
    # ------------------------------------------------------------------
    def mine_cells(self):
        flags = [False] * self.ncells
        for mx, my, _arm, _owner in self.mine_list:
            for c in range(self.ncells):
                if hypot(mx - self.cxs[c], my - self.cys[c]) < 52.0:
                    flags[c] = True
        return flags

    def camp_cell(self, my_cell, enemy_cells, blocked):
        best = my_cell
        best_score = -1e9
        for c in range(self.ncells):
            if blocked[c]:
                continue
            near = 99
            for ec in enemy_cells:
                d = self.dist[ec][c]
                if d < near:
                    near = d
            score = min(near, 9) * 2.2 + self.exits[c] * 0.9 - self.dist[my_cell][c] * 0.45
            if c == self.goal_cell:
                score += 1.6
            if score > best_score:
                best_score = score
                best = c
        return best

    def choose_goal(self, obs):
        me = self.me
        my_cell = self.cell_of(me["x"], me["y"])
        enemies = self.enemies
        count = len(enemies)
        blocked = self.mine_cells()
        enemy_cells = [self.cell_of(e["x"], e["y"]) for e in enemies]
        left = obs["time_left_ticks"]

        if self.boxes:
            pick = None
            pick_d = 9999
            for box in self.boxes:
                bc = self.cell_of(box["x"], box["y"])
                d = self.dist[my_cell][bc]
                if d * 30 > box["life_ticks"] - 10:
                    continue
                if blocked[bc] and d > 0:
                    continue
                lost = False
                for ec in enemy_cells:
                    if self.dist[ec][bc] < d - 1:
                        lost = True
                        break
                if lost:
                    continue
                if d < pick_d:
                    pick_d = d
                    pick = bc
            if pick is not None and pick_d <= 7:
                return "box", pick

        if count == 0:
            return "idle", my_cell
        if count == 1:
            return "hunt", enemy_cells[0]
        if left < 42 * self.tps:
            nearest = min(enemy_cells, key=lambda ec: self.dist[my_cell][ec])
            return "hunt", nearest
        # a target that neither moves nor has friends nearby is free points
        prey = self.pick_prey(my_cell, enemy_cells)
        if prey is not None:
            return "hunt", prey
        # Camping is only worth it while somebody else is doing the killing.
        # If nobody has come near us for a long while the round is stalling
        # towards a zero-score timeout, so go and start the fight ourselves.
        if self.tick - self.contact_tick > 540 and left > 900:
            nearest = min(enemy_cells, key=lambda ec: self.dist[my_cell][ec])
            return "hunt", nearest
        return "camp", self.camp_cell(my_cell, enemy_cells, blocked)

    def pick_prey(self, my_cell, enemy_cells):
        best = None
        best_score = 0.0
        for i, e in enumerate(self.enemies):
            track = self.enemy_track.get(e["id"])
            if track is None:
                continue
            still_ticks = track[2]
            lonely = True
            for j, other in enumerate(self.enemies):
                if j == i:
                    continue
                if hypot(other["x"] - e["x"], other["y"] - e["y"]) < 300.0:
                    lonely = False
                    break
            if still_ticks < 90 and not lonely:
                continue
            d = self.dist[my_cell][enemy_cells[i]]
            score = (still_ticks / 90.0) + (1.5 if lonely else 0.0) - d * 0.35
            if score > best_score:
                best_score = score
                best = enemy_cells[i]
        return best

    # ------------------------------------------------------------------
    # shooting
    # ------------------------------------------------------------------
    def targets(self, lead_scale=1.0):
        out = []
        for e in self.enemies:
            out.append((e["id"], e["x"], e["y"],
                        e["vx"] / self.tps * lead_scale, e["vy"] / self.tps * lead_scale,
                        e.get("shield_ticks", 0)))
        return out

    def eval_shot(self, cx, cy, ang, speed, radius, ticks, max_b, tgts, self_r):
        """Trace a shot fired from the muzzle of a tank at ``(cx, cy)`` facing ``ang``.

        Returns ``(hit_time, hit_distance, target_id, self_hit_time)``.
        """
        ox = cx + cos(ang) * self.muzzle
        oy = cy + sin(ang) * self.muzzle
        if not self.walls.clear(cx, cy, ox, oy, radius):
            return None, 1e9, -1, None
        legs = []
        trace_legs(self.walls, ox, oy, cos(ang) * speed, sin(ang) * speed,
                   ticks, radius, 0, max_b, legs)
        me = self.me
        sx, sy = me["x"], me["y"]
        self_t = None
        min_d = 1e9
        for t0, t1, x0, y0, x1, y1, bi in legs:
            if bi >= 1 and self_t is None:
                d, t = closest_approach(x0, y0, x1 - x0, y1 - y0, t0, t1, sx, sy, 0.0, 0.0)
                if d < self_r:
                    self_t = t
            best_leg = None
            for tid, ex, ey, evx, evy, _shield in tgts:
                d, t = closest_approach(x0, y0, x1 - x0, y1 - y0, t0, t1, ex, ey, evx, evy)
                if d < min_d:
                    min_d = d
                if best_leg is None or t < best_leg[0]:
                    best_leg = (t, d, tid)
            if best_leg is not None:
                reach = self.reach_for(best_leg[0], best_leg[2], tgts)
                if best_leg[1] < reach and (self_t is None or self_t > best_leg[0]):
                    return best_leg[0], best_leg[1], best_leg[2], self_t
        return None, min_d, -1, self_t

    def self_hit_after_fire(self, ang, points):
        """Would a bullet fired now along ``ang`` come back into our own path?

        Only legs after the first bounce can hurt the shooter.  ``points`` is
        the trajectory we are about to drive, so this catches the case where
        the shot is safe if we stand still but not if we keep moving.
        """
        me = self.me
        ox = me["x"] + cos(ang) * self.muzzle
        oy = me["y"] + sin(ang) * self.muzzle
        legs = []
        trace_legs(self.walls, ox, oy, cos(ang) * self.bspeed, sin(ang) * self.bspeed,
                   min(self.AIM_TICKS, 240), self.br, 0, self.AIM_BOUNCES, legs)
        own = [(l[0], l[1], l[2], l[3], l[4], l[5]) for l in legs if l[6] >= 1]
        if not own:
            return False
        return self.traj_hit(points, own, self.tr + self.br + 1.5) < 999

    def reach_for(self, hit_t, tid, tgts, scale=1.0):
        """Acceptance radius for a bullet arriving at ``hit_t`` ticks."""
        speed = 0.0
        for t2, _x, _y, vx, vy, _shield in tgts:
            if t2 == tid:
                speed = hypot(vx, vy)
                break
        return 21.5 + 1.5 + 0.16 * speed * hit_t * scale

    def search_aim(self):
        """Look for the best firing direction (direct or banked)."""
        me = self.me
        if not self.enemies:
            return None, None, False
        nearest = min(hypot(e["x"] - me["x"], e["y"] - me["y"]) for e in self.enemies)
        if nearest > 760.0:
            return None, None, False
        laser = me["item"] == "laser"
        if laser:
            radius, speed, ticks, max_b, instant = 0.0, self.bspeed, 1, self.bmax, True
        else:
            radius, speed, ticks, max_b, instant = self.br, self.bspeed, self.AIM_TICKS, \
                self.AIM_BOUNCES, False
        tgts = self.targets(0.0 if instant else 1.0)
        cx, cy = me["x"], me["y"]
        self_r = self.tr + self.br + 6.0

        def score(ang):
            if instant:
                hit_t, dist, tid, self_t = self.eval_shot(cx, cy, ang, speed, radius,
                                                          400, max_b, tgts, self_r)
            else:
                hit_t, dist, tid, self_t = self.eval_shot(cx, cy, ang, speed, radius,
                                                          ticks, max_b, tgts, self_r)
            if self_t is not None and (hit_t is None or self_t <= hit_t):
                return 5000.0 + self_t, False
            if hit_t is None:
                return 900.0 + min(dist, 400.0), False
            bonus = 0.0
            for tid2, _x, _y, _vx, _vy, shield in tgts:
                if tid2 == tid and shield > 0:
                    bonus += 60.0
            return hit_t * 0.6 + dist * 1.5 + bonus - 200.0, True

        angles = []
        for e in self.enemies:
            for lead in (0.0, 8.0, 18.0, 32.0, 50.0):
                px = e["x"] + e["vx"] / self.tps * lead
                py = e["y"] + e["vy"] / self.tps * lead
                angles.append(atan2(py - cy, px - cx))
        steps = 44
        for i in range(steps):
            angles.append(i * TAU / steps)
        best = None
        best_s = 1e18
        best_hit = False
        for ang in angles:
            s, ok = score(ang)
            if s < best_s:
                best_s = s
                best = ang
                best_hit = ok
            if perf_counter() > self.deadline:
                break
        if best is not None:
            step = TAU / steps
            for k in range(-8, 9):
                if k == 0:
                    continue
                ang = best + step * k / 8.0
                s, ok = score(ang)
                if s < best_s:
                    best_s = s
                    best = ang
                    best_hit = ok
            # The hull can only ever point at base + k*turn_step, and the trigger
            # is pulled at the heading we will have after this tick's turn.  An
            # aim that sits off that grid can never be fired at: the bot would
            # park a fraction of a turn step away from it forever.  Snap to the
            # grid and re-verify there.
            base = me["angle"]
            k0 = round(ang_diff(best, base) / self.turn_step)
            g_best, g_s, g_hit = None, 1e18, False
            for k in (k0, k0 + 1, k0 - 1, k0 + 2, k0 - 2):
                ang = (base + k * self.turn_step) % TAU
                s, ok = score(ang)
                s += abs(k) * 0.8
                if s < g_s:
                    g_s, g_best, g_hit = s, ang, ok
            if g_best is not None:
                best, best_hit = g_best, g_hit
        return best, ("laser" if laser else "bullet"), best_hit

    # ------------------------------------------------------------------
    # candidate simulation
    # ------------------------------------------------------------------
    def simulate(self, turn1, move1, k1, turn2, move2):
        me = self.me
        x = me["x"]
        y = me["y"]
        ang = me["angle"]
        walls = self.walls
        radius = self.tr
        turn_step = self.turn_step
        points = []
        for i in range(self.HORIZON):
            if i < k1:
                turn, move = turn1, move1
            else:
                turn, move = turn2, move2
            ang = (ang + turn * turn_step) % TAU
            if move == 0:
                points.append((x, y, ang))
                continue
            speed = self.fwd if move > 0 else -self.rev
            dx = cos(ang) * speed
            dy = sin(ang) * speed
            hit = walls.sweep(x, y, dx, dy, radius)
            if hit is None:
                x += dx
                y += dy
            else:
                f = hit[0]
                x += dx * f
                y += dy * f
            points.append((x, y, ang))
        return points

    def plans(self):
        base = []
        for turn in (-1, 0, 1):
            for move in (-1, 0, 1):
                base.append((turn, move, 0, turn, move))
        base.append((-1, 0, 9, -1, 1))
        base.append((1, 0, 9, 1, 1))
        base.append((-1, 0, 9, -1, -1))
        base.append((1, 0, 9, 1, -1))
        base.append((-1, 1, 7, -1, -1))
        base.append((1, 1, 7, 1, -1))
        return base

    # ------------------------------------------------------------------
    # items
    # ------------------------------------------------------------------
    def mine_wanted(self, my_cell):
        me = self.me
        if self.tick - self.last_mine_tick < 34:
            return False
        if me["item_charges"] <= 0:
            return False
        mx = me["x"] - cos(me["angle"]) * self.muzzle
        my = me["y"] - sin(me["angle"]) * self.muzzle
        if not self.walls.clear(me["x"], me["y"], mx, my):
            return False
        for mxx, myy, _arm, _owner in self.mine_list:
            if hypot(mxx - mx, myy - my) < 60.0:
                return False
        for e in self.enemies:
            d = hypot(e["x"] - me["x"], e["y"] - me["y"])
            if d < 320.0:
                return True
        if self.exits[my_cell] <= 2 and me["item_charges"] >= 2:
            return True
        return False

    def _guided_enemies(self):
        return [
            (
                float(e["x"]),
                float(e["y"]),
                float(e.get("vx", 0.0)),
                float(e.get("vy", 0.0)),
                int(e.get("shield_ticks", 0)),
            )
            for e in self.enemies
        ]

    def missile_control(self):
        shot = self.guided
        if shot is None:
            return 0, 0
        turn = self.guided_autopilot.choose_turn(shot, self._guided_enemies())
        return 1, turn

    # ------------------------------------------------------------------
    # main decision
    # ------------------------------------------------------------------
    def fallback_action(self):
        """Cheap action used when the full planner blew up.

        Driving blindly is what loses rounds, but freezing is worse: at least
        keep heading for the goal so a transient bug costs a second, not the
        round.  Never fires, so it cannot self-kill.
        """
        try:
            me = self.me
            if me is not None and self.goal_next:
                c = self.cell_of(me["x"], me["y"])
                hop = self.goal_next[c]
                if hop is not None:
                    want = atan2(self.cys[hop] - me["y"], self.cxs[hop] - me["x"])
                    d = ang_diff(want, me["angle"])
                    turn = 1 if d > 0.08 else (-1 if d < -0.08 else 0)
                    move = 1 if abs(d) < 0.9 else 0
                    return {"move": move, "turn": turn, "fire": False, "hold_ticks": 1,
                            "missile_move": 0, "missile_turn": 0}
        except Exception:
            pass
        return {"move": 0, "turn": 0, "fire": False, "hold_ticks": 1,
                "missile_move": 0, "missile_turn": 0}

    def decide(self, obs):
        started = perf_counter()
        try:
            action = self._decide(obs, started)
        except Exception as exc:  # never forfeit: fall back to a safe idle
            if DEBUG:
                import traceback
                traceback.print_exc()
                print("[minimax] failure", repr(exc), file=stderr, flush=True)
            action = self.fallback_action()
        elapsed = perf_counter() - started
        self.stats["decisions"] += 1
        ms = elapsed * 1000.0
        if ms > self.stats["max_ms"]:
            self.stats["max_ms"] = ms
        # Running average of how long a decision actually takes on this machine.
        # The deadline below is scaled by it, so a loaded or slow judge shrinks
        # the search instead of blowing through the 50 ms limit.
        self.stats["ema_ms"] += (ms - self.stats["ema_ms"]) * 0.1
        return action

    def _decide(self, obs, started):
        # 21 ms of search on a machine where a decision averages 3.5 ms; if the
        # machine is slower than that, the budget shrinks proportionally (down
        # to 9 ms) so the hard 50 ms limit keeps a wide margin even under load.
        pace = max(1.0, self.stats["ema_ms"] / 3.5)
        self.deadline = started + max(0.009, 0.021 / pace)
        self.observe(obs)
        me = self.me
        if me is None:
            return {"move": 0, "turn": 0, "fire": False, "hold_ticks": 1,
                    "missile_move": 0, "missile_turn": 0}
        self.refresh_mines()
        if any(hypot(e["x"] - me["x"], e["y"] - me["y"]) < 420.0 for e in self.enemies):
            self.contact_tick = self.tick
        if me.get("item") != self.last_item:
            self.last_item = me.get("item")
            self.item_tick = self.tick

        # stuck detection: only counts while we are trying to drive somewhere
        moved = hypot(me["x"] - self.last_pos[0], me["y"] - self.last_pos[1])
        if moved >= 0.4:
            self.stuck_ticks = 0
        elif self.last_move != 0:
            self.stuck_ticks += 1
        self.last_pos = (me["x"], me["y"])

        self.build_threats(self.HORIZON + self.STAY_HORIZON)

        mode, goal_cell = self.choose_goal(obs)
        self.set_goal(goal_cell)
        mine_flags = self.mine_cells()
        field = self.goal_dist
        for c in range(self.ncells):
            if mine_flags[c] and c != goal_cell:
                field[c] += 40

        my_cell = self.cell_of(me["x"], me["y"])

        # ---- idleness watchdog ---------------------------------------
        # Every failure mode of a hand-tuned score function ends the same way:
        # "do nothing" wins by a hair and the bot sits in a corner until the
        # round times out.  Track real displacement and, once the bot has gone
        # nowhere for a while, make standing still expensive.  Hard threats
        # (40000) still outrank this, so dodging is never sacrificed.
        if self.anchor is None:
            self.anchor = (me["x"], me["y"])
            self.anchor_tick = self.tick
        elif hypot(me["x"] - self.anchor[0], me["y"] - self.anchor[1]) > 26.0:
            # 26 units, not a few: a bot that creeps two ticks and stops again
            # must not be able to reset the counter for free.  Normal driving
            # covers 26 units in ten ticks, so this never fires while moving.
            self.anchor = (me["x"], me["y"])
            self.anchor_tick = self.tick
        idle = self.tick - self.anchor_tick

        # ---- aiming -------------------------------------------------
        if self.tick - self.aim_tick >= self.AIM_PERIOD or self.aim_angle is None:
            ang, kind, has_hit = self.search_aim()
            self.aim_angle = ang
            self.aim_kind = kind
            self.aim_hit = has_hit
            self.aim_tick = self.tick
        aim_raw = self.aim_angle if self.aim_hit else None
        aim = aim_raw
        # A verified aim that never turns into a shot (muzzle pinned against a
        # wall, target slipping behind cover, shot cancelled as self-unsafe)
        # must not keep the bot parked -- while an aim is live the idleness
        # watchdog is switched off, so this is the only thing that can break the
        # deadlock.  Give the lining-up 120 ticks of credit, then ignore the
        # aim for 90 ticks so the bot actually goes somewhere.
        if aim is not None:
            if self.aim_hold > 120:
                self.aim_block_until = self.tick + 90
                self.aim_hold = 0
            if self.tick < self.aim_block_until:
                aim = None
        loose = self.aim_angle

        # ---- candidate evaluation -----------------------------------
        hit_radius = self.tr + self.br + 3.0
        mine_radius = self.tr + 9.0
        best = None
        best_score = -1e18
        best_hit = 999
        best_points = None
        shield_up = me.get("shield_ticks", 0) > 0
        for plan in self.plans():
            points = self.simulate(*plan)
            ex, ey, ea = points[-1]
            score = 0.0
            hit = self.traj_hit(points, self.threat_legs, hit_radius)
            soft = self.traj_hit(points, self.soft_legs, hit_radius)
            if shield_up and hit < 999:
                hit = 999
            if hit < 999:
                score -= 40000.0 + (self.HORIZON - hit) * 400.0
            if soft < 999:
                score -= 26.0
            # mines
            bad_mine = False
            for mx, my, arm, _owner in self.mine_list:
                if arm > self.tick + self.HORIZON:
                    continue
                for px, py, _ in points:
                    if hypot(px - mx, py - my) < mine_radius:
                        bad_mine = True
                        break
                if bad_mine:
                    break
            if bad_mine:
                score -= 60000.0
            # navigation
            nav = self.potential(ex, ey)
            w_nav = 1.0
            if aim is not None:
                w_nav = 0.75
            score -= nav * w_nav
            # aim alignment is judged on the heading we will have after this tick
            step_angle = (me["angle"] + plan[0] * self.turn_step) % TAU
            if aim is not None:
                # Aligning with a *verified* aim dominates everything except hard
                # threats.  A plan that turns away from it can never fire, and the
                # two mirror "turn 9 ticks then drive" plans otherwise score within
                # a few points of each other, so the hull twitches between two
                # angles forever and never reaches the firing angle.
                err_now = abs(ang_diff(me["angle"], aim))
                err_step = abs(ang_diff(step_angle, aim))
                score -= err_step * 240.0
                if err_step > err_now + 1e-6:
                    score -= 150.0
                elif err_step < err_now - 1e-6:
                    score += 6.0
            elif loose is not None:
                score -= abs(ang_diff(step_angle, loose)) * 5.0
            hop = self.goal_next[my_cell]
            if hop is not None:
                # Judge the direction the plan ends up *travelling* in, not the
                # barrel direction: a reverse-drive toward the next hop is just
                # as good as a forward one, and punishing it made the bot dither
                # between reversing and turning in place.  Plans that never move
                # are judged on the barrel, since the next move will be forward.
                # This term is measured from the current position on purpose --
                # measuring from the end position punishes overshooting the hop.
                want = atan2(self.cys[hop] - me["y"], self.cxs[hop] - me["x"])
                if not self.walls.clear(me["x"], me["y"], self.cxs[hop], self.cys[hop], self.tr):
                    want = atan2(self.cys[my_cell] - me["y"], self.cxs[my_cell] - me["x"])
                last_move = plan[4] if plan[2] > 0 else plan[1]
                travel = ea if last_move >= 0 else (ea + PI) % TAU
                score -= abs(ang_diff(travel, want)) * (22.0 if aim is None else 3.0)
            # Wall clearance is read from a coarse precomputed grid, so it is
            # only good to a few units; keep the term small and capped so the
            # quantisation error cannot outvote a 60-unit navigation gain.
            gap = self.clearance(ex, ey) - self.tr
            if gap < 6.0:
                score -= min(18.0, (6.0 - gap) * 2.5)
            # late danger if we simply stop here
            late = self.window_hit(ex, ey, self.threat_legs,
                                   self.HORIZON, self.HORIZON + self.STAY_HORIZON,
                                   hit_radius)
            if late is not None:
                score -= 1200.0 + (self.HORIZON + self.STAY_HORIZON - late) * 12.0
            # enemy proximity and exposure.  Enemies move, and a chaser closes
            # 69 units inside the planning horizon -- far enough to walk from
            # "comfortable" straight into the 45.5 unit point-blank kill zone.
            # So judge the distance against where the enemy will be, not where
            # it is standing right now.
            hsec = self.HORIZON / self.tps
            for e in self.enemies:
                px = e["x"] + e["vx"] * hsec
                py = e["y"] + e["vy"] * hsec
                d_now = hypot(e["x"] - me["x"], e["y"] - me["y"])
                d_end = hypot(px - ex, py - ey)
                d = min(d_now, d_end)
                if d < 170.0:
                    score -= (170.0 - d) * 1.1
                if d < 62.0:
                    score -= 1400.0
                if d < 48.0:
                    score -= 6000.0
                if d_end < 430.0 and self.walls.clear(px, py, ex, ey, 0.0):
                    score -= 30.0
                    # Standing in front of a gun that is already pointed at us is
                    # how a chaser wins: it fires the instant it lines up, and a
                    # bullet covers 100 units in 30 ticks -- too fast to react
                    # to afterwards.  Price the exposure by how well aligned the
                    # enemy's barrel is with where this plan leaves us.
                    want_e = atan2(ey - e["y"], ex - e["x"])
                    off = abs(ang_diff(e["angle"], want_e))
                    if off < 0.45:
                        score -= (0.45 - off) * 520.0 * (1.0 if d < 260.0 else 0.4)
            # progress sanity: punish plans that grind against a wall.  A drive
            # that goes nowhere is worse than turning, because the bot that keeps
            # pushing into a corner never rotates out of it.
            travelled = hypot(ex - me["x"], ey - me["y"])
            if plan[1] != 0 and travelled < 4.0:
                score -= 30.0
                if idle >= 40:
                    score -= 420.0
            if self.stuck_ticks > 12:
                if travelled < 6.0:
                    score -= 180.0
                if plan[0] == 0:
                    score -= 60.0
            # No "repeat the last plan" bonus: when two mirror plans score within
            # a few points of each other that bonus alternates between them and
            # produces a two-tick twitch.  Direction locking below is what keeps
            # the hull committed.
            # Anti-twitch: reversing the turn direction costs more than the few
            # points that separate the two mirror plans, so the hull cannot
            # oscillate between "turn left" and "turn right" forever.  The same
            # applies to the drive: alternating forward/reverse every tick is a
            # stationary bot that looks busy.
            if self.last_turn != 0 and plan[0] == -self.last_turn:
                score -= 40.0
            if self.last_move != 0 and plan[1] == -self.last_move:
                score -= 35.0
            # idleness watchdog: never let "do nothing" win for long.  Reward
            # real displacement rather than merely punishing stillness, so the
            # bot picks whatever direction is actually free instead of pushing
            # into the wall it is already touching.  It stays out of the way
            # while a verified aim is being lined up -- standing still to take
            # the shot is not idleness.
            if idle >= 40 and (aim is None or idle >= 300):
                # Standing still to take a shot is not idleness -- but five
                # seconds in the same spot means the shot is not happening.
                score += min(travelled, 40.0) * 8.0
                if plan[1] == 0 and plan[4] == 0:
                    score -= 350.0
            if DEBUG:
                self.plan_log.append((plan, round(ex, 1), round(ey, 1), round(ea, 2),
                                      hit, soft, round(nav, 1), round(score, 1),
                                      round(gap, 1), self.stuck_ticks))
            if score > best_score:
                best_score = score
                best = plan
                best_hit = hit
                best_points = points
            if perf_counter() > self.deadline:
                break

        if best is None:
            best = (0, 0, 0, 0, 0)
            best_points = [(me["x"], me["y"], me["angle"])] * self.HORIZON
            best_hit = 999
        self.last_plan = best
        self.last_turn = best[0]
        self.last_move = best[1]

        turn1, move1, k1, turn2, move2 = best
        # the action applied this tick is the first phase of the plan
        turn = turn1
        move = move1
        self.last_move = move
        next_angle = (me["angle"] + turn * self.turn_step) % TAU

        # ---- trigger -------------------------------------------------
        fire = False
        latched = me.get("fire_latched", False)
        item = me.get("item")
        cooldown = me.get("item_cooldown_ticks", 0)
        mx = me["x"] + cos(next_angle) * self.muzzle
        my = me["y"] + sin(next_angle) * self.muzzle
        muzzle_ok = self.walls.clear(me["x"], me["y"], mx, my, self.br)

        shot_ready = False
        shot_self = False
        shot_target = -1
        shot_time = 0.0
        if aim is not None and self.enemies:
            tgts = self.targets(0.0 if self.aim_kind == "laser" else 1.0)
            if self.aim_kind == "laser":
                hit_t, dist, tid, self_t = self.eval_shot(
                    me["x"], me["y"], next_angle, self.bspeed, 0.0, 400, self.bmax,
                    tgts, self.tr + 6.0)
                reach = 21.5 + 1.0
            else:
                hit_t, dist, tid, self_t = self.eval_shot(
                    me["x"], me["y"], next_angle, self.bspeed, self.br,
                    min(self.AIM_TICKS, 240), self.AIM_BOUNCES, tgts,
                    self.tr + self.br + 6.0)
                reach = self.reach_for(hit_t if hit_t is not None else 240, tid, tgts, 1.15)
            if self_t is not None and (hit_t is None or self_t <= hit_t):
                shot_self = True
            if hit_t is not None and dist < reach and not shot_self:
                shot_ready = True
                shot_target = tid
                shot_time = hit_t
        if shot_ready and shot_target >= 0:
            for pend_id, pend_tick in self.pending:
                if pend_id == shot_target and pend_tick >= self.tick:
                    shot_ready = False
                    break

        if latched:
            fire = False
        elif item is not None and self.powerups_on:
            # Holding a power-up disables the gun completely: the trigger only
            # uses the item.  Sitting on a shield forever therefore means never
            # shooting again, so every item has a patience limit after which it
            # gets spent no matter what.
            stale = self.tick - self.item_tick
            if cooldown > 0:
                fire = False
            elif item == "shield":
                threatened = best_hit <= 14
                close = any(hypot(e["x"] - me["x"], e["y"] - me["y"]) < 210.0
                            for e in self.enemies)
                fire = bool(threatened or (close and len(self.enemies) == 1)
                            or stale > 150)
            elif item == "laser":
                fire = bool(shot_ready or stale > 200)
            elif item == "burst":
                fire = False
            elif item == "guided":
                gx, gy = best_points[0][0], best_points[0][1]
                fire = self.guided_autopilot.can_launch(
                    gx, gy, next_angle, self._guided_enemies()
                )
        else:
            fire = bool(shot_ready and muzzle_ok and me.get("ammo", 0) > 0)

        if fire and item is None and not muzzle_ok:
            fire = False
        # A bullet can only hurt us after its first bounce, and eval_shot only
        # checks that against a tank standing still.  We are about to drive
        # along best_points, so re-check the bounce legs against that path --
        # this is what keeps the self-kill count at zero.
        if fire and item != "guided" and self.aim_kind != "laser" and best_points is not None:
            if self.self_hit_after_fire(next_angle, best_points):
                fire = False
        if fire and shot_ready and shot_target >= 0:
            self.pending.append((shot_target, self.tick + shot_time + 4))
            if len(self.pending) > 16:
                self.pending = [p for p in self.pending if p[1] >= self.tick]

        m_move, m_turn = self.missile_control()
        if self.guided is not None:
            fire = False
        elif fire and item == "guided":
            gx, gy = best_points[0][0], best_points[0][1]
            m_move, m_turn = 1, self.guided_autopilot.launch_turn(
                gx, gy, next_angle, self._guided_enemies()
            )

        if aim_raw is None or fire or self.tick < self.aim_block_until:
            self.aim_hold = 0
        else:
            self.aim_hold += 1

        return {"move": int(move), "turn": int(turn), "fire": bool(fire),
                "hold_ticks": 1, "missile_move": int(m_move), "missile_turn": int(m_turn)}


class _SharedBufferEvader:
    """Identical v0.15 burst-bomb usage/evasion & 1s survival buffer adapter (fair across Codex/DeepSeek/MiniMax)."""

    _PRIMS = (
        (0, 0, 34, 0, 0),
        (1, 0, 34, 1, 0), (-1, 0, 34, -1, 0),
        (1, -1, 34, 1, -1), (1, 1, 34, 1, 1),
        (-1, -1, 34, -1, -1), (-1, 1, 34, -1, 1),
        (0, -1, 34, 0, -1), (0, 1, 34, 0, 1),
        (1, -1, 6, 1, 0), (1, 1, 6, 1, 0),
        (-1, -1, 6, -1, 0), (-1, 1, 6, -1, 0),
        (1, -1, 12, 1, 0), (1, 1, 12, 1, 0),
        (-1, -1, 12, -1, 0), (-1, 1, 12, -1, 0),
        (-1, 0, 6, 1, 0), (1, 0, 6, -1, 0),
        (1, 0, 6, 0, 0), (-1, 0, 6, 0, 0),
        (1, -1, 6, 1, 1), (1, 1, 6, 1, -1),
        (-1, -1, 6, -1, 1), (-1, 1, 6, -1, -1),
        (0, -1, 5, 1, 0), (0, 1, 5, 1, 0),
    )

    def __init__(self, init_msg, inner):
        from math import atan2, cos, hypot, pi, sin, sqrt, tau
        from tankarena_geometry import Walls, reflect_velocity, sweep_circle

        self._atan2 = atan2
        self._cos = cos
        self._hypot = hypot
        self._pi = pi
        self._sin = sin
        self._sqrt = sqrt
        self._tau = tau
        self._reflect = reflect_velocity
        self._sweep_circle = sweep_circle

        self.inner = inner
        self.self_id = int(init_msg["self_id"])
        arena = init_msg["arena"]
        rules = init_msg["rules"]
        self.walls = Walls(arena["walls"], float(arena.get("wall_width", 6)))
        self.h_walls = []
        self.v_walls = []
        seen_h, seen_v = set(), set()
        for x1, y1, x2, y2 in arena["walls"]:
            if abs(y1 - y2) <= 1e-6:
                k = int(round(y1))
                if k not in seen_h:
                    seen_h.add(k)
                    self.h_walls.append(float(y1))
            elif abs(x1 - x2) <= 1e-6:
                k = int(round(x1))
                if k not in seen_v:
                    seen_v.add(k)
                    self.v_walls.append(float(x1))
        self.tps = float(rules["ticks_per_second"])
        self.dt = 1.0 / self.tps
        tank = rules["tank"]
        bullet = rules["bullet"]
        power = rules.get("powerups", {})
        self.tank_r = float(tank["radius"])
        self.muzzle_offset = float(tank["muzzle_offset"])
        self.fwd_speed = float(tank["forward_speed"])
        self.rev_speed = float(tank.get("reverse_speed", self.fwd_speed))
        self.turn_speed = float(tank["turn_speed"])
        self.bullet_r = float(bullet["radius"])
        self.max_bounces = int(bullet["max_bounces"])
        self.burst_r = float(power.get("burst_radius", 4.0))
        self.burst_speed = float(power.get("burst_speed", 195.0))
        self.burst_life = int(power.get("burst_life_ticks", 150))
        self.burst_max_b = int(power.get("burst_max_bounces", 8))
        self.frag_count = int(power.get("burst_frag_count", 16))
        self.frag_r = float(power.get("burst_frag_radius", 1.5))
        self.frag_speed = float(power.get("burst_frag_speed", 320.0))
        self.frag_life = int(power.get("burst_frag_life_ticks", 60))
        self.frag_max_b = int(power.get("burst_frag_max_bounces", 3))
        self.last_act = (0, 0)
        self.burst_held_since = -1
        self.was_burst_item = False

    def _angle_diff(self, a, b):
        return (a - b + self._pi) % self._tau - self._pi

    def _predict_hazards(self, obs, sx, sy, horizon=38):
        segs = []
        walls = self.walls
        reflect = self._reflect
        hypot = self._hypot
        dt = self.dt
        sid = self.self_id
        for p in obs["projectiles"]:
            kind = p["kind"]
            if kind == "guided":
                continue
            px, py = float(p["x"]), float(p["y"])
            if hypot(px - sx, py - sy) > 400.0:
                continue
            vx, vy = float(p["vx"]), float(p["vy"])
            cur_b = int(p["bounces"])
            owner = int(p["owner_id"])
            is_frag = kind == "frag"
            is_burst = kind == "burst"
            pr = self.burst_r if is_burst else (self.frag_r if is_frag else self.bullet_r)
            max_b = self.burst_max_b if is_burst else (self.frag_max_b if is_frag else self.max_bounces)
            rem = min(int(p["life_ticks"]), horizon + 4) * dt
            t_cur = 0.0
            while rem > 1e-8:
                dx, dy = vx * rem, vy * rem
                hit = walls.sweep(px, py, dx, dy, pr)
                can_hit = is_frag or owner != sid or cur_b >= 1
                if hit is None:
                    if can_hit:
                        segs.append((t_cur, t_cur + rem, px, py, dx, dy, vx, vy, 1.0 / max(1e-8, rem), pr))
                    break
                frac = hit.fraction
                seg_dt = rem * frac
                nx, ny = px + dx * frac, py + dy * frac
                if seg_dt > 1e-8 and can_hit:
                    segs.append((t_cur, t_cur + seg_dt, px, py, nx - px, ny - py, vx, vy, 1.0 / seg_dt, pr))
                px, py = nx, ny
                t_cur += seg_dt
                if cur_b >= max_b:
                    break
                cur_b += 1
                vx, vy = reflect(vx, vy, hit.normals)
                rem *= (1.0 - frac)
        return segs

    def _eval_detonation(self, bx, by, bvx, bvy, me, enemies):
        walls = self.walls
        reflect = self._reflect
        sweep_c = self._sweep_circle
        cos, sin, tau = self._cos, self._sin, self._tau
        base = self._atan2(bvy, bvx) if (bvx or bvy) else 0.0
        n = self.frag_count
        f_spd = self.frag_speed
        f_r = self.frag_r
        f_life = min(self.frag_life, 46) * self.dt
        f_max_b = self.frag_max_b
        sx, sy = float(me["x"]), float(me["y"])
        sfx = sx + float(me.get("vx", 0.0)) * 0.16
        sfy = sy + float(me.get("vy", 0.0)) * 0.16
        self_r = self.tank_r + f_r + 5.5
        enemy_r = self.tank_r + f_r + 1.0
        hit_ids = set()
        frag_hits = 0
        best_tti = 99.0
        for idx in range(n):
            ang = (base + idx * tau / n) % tau
            px, py = bx, by
            vx, vy = cos(ang) * f_spd, sin(ang) * f_spd
            rem = f_life
            t_cur = 0.0
            bnc = 0
            while rem > 1e-8:
                dx, dy = vx * rem, vy * rem
                wall = walls.sweep(px, py, dx, dy, f_r)
                w_frac = wall.fraction if wall is not None else 1.0
                seg_dx, seg_dy = dx * w_frac, dy * w_frac
                seg_dt = rem * w_frac
                if (sweep_c(px, py, seg_dx, seg_dy, sx, sy, self_r) is not None
                        or sweep_c(px, py, seg_dx, seg_dy, sfx, sfy, self_r) is not None):
                    return True, 0, 0, 99.0
                best_t = 2.0
                best_e = -1
                for e in enemies:
                    ex0 = float(e["x"]) + float(e.get("vx", 0.0)) * t_cur
                    ey0 = float(e["y"]) + float(e.get("vy", 0.0)) * t_cur
                    rdx = seg_dx - float(e.get("vx", 0.0)) * seg_dt
                    rdy = seg_dy - float(e.get("vy", 0.0)) * seg_dt
                    ht = sweep_c(px, py, rdx, rdy, ex0, ey0, enemy_r)
                    if ht is not None and ht < best_t:
                        best_t = ht
                        best_e = int(e["id"])
                if best_e != -1:
                    hit_ids.add(best_e)
                    frag_hits += 1
                    tti = t_cur + best_t * seg_dt
                    if tti < best_tti:
                        best_tti = tti
                    break
                if wall is None or bnc >= f_max_b:
                    break
                px += seg_dx
                py += seg_dy
                t_cur += seg_dt
                bnc += 1
                vx, vy = reflect(vx, vy, wall.normals)
                rem *= (1.0 - w_frac)
        return False, len(hit_ids), frag_hits, best_tti

    def _eval_burst_angle(self, sx, sy, ang, enemies):
        cos, sin, hypot = self._cos, self._sin, self._hypot
        walls = self.walls
        ux, uy = cos(ang), sin(ang)
        mx = sx + ux * self.muzzle_offset
        my = sy + uy * self.muzzle_offset
        if not walls.clear(sx, sy, mx, my, self.burst_r):
            return -1e9
        px, py = mx, my
        vx, vy = ux * self.burst_speed, uy * self.burst_speed
        rem = 1.55
        t_cur = 0.0
        bnc = 0
        best_score = -50.0
        first_leg = True
        while rem > 1e-8 and bnc <= 2:
            dx, dy = vx * rem, vy * rem
            wall = walls.sweep(px, py, dx, dy, self.burst_r)
            w_frac = wall.fraction if wall is not None else 1.0
            seg_dx, seg_dy = dx * w_frac, dy * w_frac
            seg_dt = rem * w_frac
            seg_len = hypot(seg_dx, seg_dy)
            if first_leg:
                if seg_len < 36.0:
                    return -1e9
                first_leg = False
            if bnc >= 1 and t_cur < 0.65:
                l2 = seg_dx * seg_dx + seg_dy * seg_dy
                pu = 0.0 if l2 <= 1e-8 else max(0.0, min(1.0, ((sx - px) * seg_dx + (sy - py) * seg_dy) / l2))
                if hypot(px + pu * seg_dx - sx, py + pu * seg_dy - sy) < 70.0:
                    return -1e9
            l2 = seg_dx * seg_dx + seg_dy * seg_dy
            for e in enemies:
                ex, ey = float(e["x"]), float(e["y"])
                pu = 0.0 if l2 <= 1e-8 else max(0.0, min(1.0, ((ex - px) * seg_dx + (ey - py) * seg_dy) / l2))
                cx, cy = px + pu * seg_dx, py + pu * seg_dy
                d_e = hypot(cx - ex, cy - ey)
                d_s = hypot(cx - sx, cy - sy)
                if d_e < 115.0 and d_s > 64.0 and walls.clear(cx, cy, ex, ey):
                    sc = 150.0 - d_e * 0.9 - (t_cur + pu * seg_dt) * 45.0 - bnc * 16.0
                    if sc > best_score:
                        best_score = sc
            if wall is None:
                break
            px += seg_dx
            py += seg_dy
            t_cur += seg_dt
            bnc += 1
            vx, vy = self._reflect(vx, vy, wall.normals)
            rem *= (1.0 - w_frac)
        return best_score

    def _best_burst_angle(self, sx, sy, sa, enemies):
        atan2, hypot = self._atan2, self._hypot
        cur_sc = self._eval_burst_angle(sx, sy, sa, enemies)
        best_ang, best_sc = sa, cur_sc
        cands = []
        for e in enemies:
            ex, ey = float(e["x"]), float(e["y"])
            if hypot(ex - sx, ey - sy) > 520.0:
                continue
            cands.append(atan2(ey - sy, ex - sx))
            for wy in self.h_walls:
                if abs(wy - sy) < 340.0 and abs(wy - ey) < 340.0:
                    cands.append(atan2(2.0 * wy - ey - sy, ex - sx))
            for wx in self.v_walls:
                if abs(wx - sx) < 340.0 and abs(wx - ex) < 340.0:
                    cands.append(atan2(ey - sy, 2.0 * wx - ex - sx))
        for ang in cands[:20]:
            sc = self._eval_burst_angle(sx, sy, ang, enemies)
            if sc > best_sc:
                best_sc = sc
                best_ang = ang
        return best_ang, best_sc, cur_sc

    def _evade(self, obs, me, active_bursts=(), in_buffer=False):
        sx, sy, sa = float(me["x"]), float(me["y"]), float(me["angle"])
        segs = self._predict_hazards(obs, sx, sy, 36)
        walls = self.walls
        cos, sin, sqrt, tau, hypot = self._cos, self._sin, self._sqrt, self._tau, self._hypot
        dt, tps, tr = self.dt, self.tps, self.tank_r
        fwd, rev, turn_spd = self.fwd_speed, self.rev_speed, self.turn_speed
        warn_r = tr + self.bullet_r + 16.0
        shielded = int(me.get("shield_ticks", 0)) > 6

        best_score = -1e18
        best_act = (0, 0)
        best_hit_tick = -1
        best_clear = 99.0
        for m1, t1, k1, m2, t2 in self._PRIMS:
            x, y, a = sx, sy, sa
            first_hit = 999
            min_clr = 99.0
            burst_pen = 0.0
            snags = 0
            step_t = 0.0
            t_idx = 0
            while t_idx < 34:
                st = 1 if t_idx < 16 else 2
                if t_idx + st > 34:
                    st = 34 - t_idx
                mv = m1 if t_idx < k1 else m2
                tn = t1 if t_idx < k1 else t2
                sub_dt = dt * st
                a = (a + tn * turn_spd * sub_dt) % tau
                spd = mv * (fwd if mv >= 0 else rev)
                dx, dy = cos(a) * spd * sub_dt, sin(a) * spd * sub_dt
                wall = walls.sweep(x, y, dx, dy, tr)
                if wall is not None:
                    frac = wall.fraction
                    if frac < 0.85 and mv != 0:
                        snags += st
                    dx *= frac
                    dy *= frac
                nx, ny = x + dx, y + dy
                t_end = step_t + sub_dt
                if segs:
                    inv_sub = 1.0 / sub_dt
                    tvx, tvy = dx * inv_sub, dy * inv_sub
                    for s_t0, s_t1, s_x0, s_y0, s_dx, s_dy, s_vx, s_vy, s_inv, s_pr in segs:
                        if s_t1 < step_t - 1e-8 or s_t0 > t_end + 1e-8:
                            continue
                        ov0 = step_t if step_t > s_t0 else s_t0
                        ov1 = t_end if t_end < s_t1 else s_t1
                        ov_dt = ov1 - ov0
                        if ov_dt <= 1e-8:
                            continue
                        u0 = (ov0 - step_t) * inv_sub
                        tx0, ty0 = x + dx * u0, y + dy * u0
                        bu = (ov0 - s_t0) * s_inv
                        bx0, by0 = s_x0 + s_dx * bu, s_y0 + s_dy * bu
                        rdx, rdy = (s_vx - tvx) * ov_dt, (s_vy - tvy) * ov_dt
                        l2 = rdx * rdx + rdy * rdy
                        if l2 <= 1e-8:
                            ex_d, ey_d = tx0 - bx0, ty0 - by0
                        else:
                            pu = ((tx0 - bx0) * rdx + (ty0 - by0) * rdy) / l2
                            pu = 0.0 if pu < 0.0 else (1.0 if pu > 1.0 else pu)
                            ex_d, ey_d = bx0 + pu * rdx - tx0, by0 + pu * rdy - ty0
                        d2 = ex_d * ex_d + ey_d * ey_d
                        lr = tr + s_pr + 2.2
                        if d2 <= lr * lr:
                            ht = t_idx + int((ov0 - step_t) * tps)
                            if ht < first_hit:
                                first_hit = ht
                            min_clr = 0.0
                        elif d2 < min_clr * min_clr:
                            min_clr = sqrt(d2)
                if active_bursts and t_idx in (4, 10, 18, 28):
                    for b in active_bursts:
                        bx_p = float(b["x"]) + float(b["vx"]) * t_end
                        by_p = float(b["y"]) + float(b["vy"]) * t_end
                        bd = hypot(nx - bx_p, ny - by_p)
                        if bd < 175.0 and walls.clear(nx, ny, float(b["x"]), float(b["y"])):
                            urg = 1.9 if int(b["life_ticks"]) <= 45 else 1.2
                            burst_pen += (175.0 - bd) * 2.8 * urg
                x, y = nx, ny
                step_t = t_end
                t_idx += st

            if first_hit > best_hit_tick:
                best_hit_tick = first_hit
            score = -burst_pen
            if first_hit < 999:
                score -= (5200.0 if not shielded else 460.0) - first_hit * (90.0 if not shielded else 10.0)
            if min_clr < warn_r:
                score -= (warn_r - min_clr) * (28.0 if not shielded else 3.0)
            else:
                score += min(min_clr, 95.0) * 3.5
            score -= snags * 18.0
            if (m1, t1) == self.last_act:
                score += 2.0
            if score > best_score:
                best_score = score
                best_act = (m1, t1)
                best_clear = min_clr

        self.last_act = best_act
        fire = False
        if (me.get("item") == "shield" and not me.get("fire_latched")
                and int(me.get("item_cooldown_ticks", 0)) == 0 and int(me.get("shield_ticks", 0)) == 0):
            if in_buffer and (best_hit_tick < 65 or best_clear < 42.0 or bool(segs) or bool(active_bursts)):
                fire = True
            elif not in_buffer and best_hit_tick <= 14:
                fire = True
        return {
            "move": best_act[0], "turn": best_act[1], "fire": fire,
            "hold_ticks": 1, "missile_move": 0, "missile_turn": 0,
        }, best_hit_tick

    def __call__(self, obs):
        tanks = obs.get("tanks", ())
        me = next((t for t in tanks if t["id"] == self.self_id), None)
        if me is None:
            return self.inner(obs)
        tick = int(obs["tick"])
        enemies = [t for t in tanks if t["id"] != self.self_id]
        projs = obs.get("projectiles", ())
        sx, sy, sa = float(me["x"]), float(me["y"]), float(me["angle"])
        hypot = self._hypot

        active_bursts = [p for p in projs if p["kind"] == "burst"]
        own_burst = obs.get("burst_projectile")
        if own_burst is None:
            own_burst = next((p for p in active_bursts if p["owner_id"] == self.self_id), None)

        if not enemies:
            act, _ = self._evade(obs, me, active_bursts, in_buffer=True)
            return act

        is_burst_item = me.get("item") == "burst"
        if is_burst_item and not self.was_burst_item:
            self.burst_held_since = tick
        self.was_burst_item = is_burst_item

        near_frags = any(p["kind"] == "frag" and hypot(p["x"] - sx, p["y"] - sy) < 235.0 for p in projs)
        near_bursts = [
            b for b in active_bursts
            if (hypot(b["x"] - sx, b["y"] - sy) < 185.0 and self.walls.clear(sx, sy, b["x"], b["y"]))
            or (int(b["life_ticks"]) <= 38 and hypot(b["x"] - sx, b["y"] - sy) < 210.0)
        ]
        evade_act = None
        if near_frags or near_bursts:
            evade_act, _ = self._evade(obs, me, near_bursts or active_bursts, in_buffer=False)

        if own_burst is not None:
            base = evade_act if evade_act is not None else self.inner(obs)
            if evade_act is not None and obs.get("guided_projectile") is not None:
                inner_act = self.inner(obs)
                base["missile_move"] = inner_act["missile_move"]
                base["missile_turn"] = inner_act["missile_turn"]
            fire = False
            if not me.get("fire_latched") and obs.get("guided_projectile") is None:
                bx, by = float(own_burst["x"]), float(own_burst["y"])
                bvx, bvy = float(own_burst["vx"]), float(own_burst["vy"])
                self_hit, e_hits, f_hits, best_tti = self._eval_detonation(bx, by, bvx, bvy, me, enemies)
                if not self_hit:
                    nbx, nby = bx + bvx * self.dt, by + bvy * self.dt
                    _, ne_hits, nf_hits, _ = self._eval_detonation(nbx, nby, bvx, bvy, me, enemies)
                    if e_hits >= 1 and (best_tti <= 0.42 or ne_hits < e_hits or (ne_hits == e_hits and nf_hits < f_hits)):
                        fire = True
                    elif e_hits >= 1 and int(own_burst["life_ticks"]) <= 6:
                        fire = True
                    else:
                        for e in enemies:
                            ex, ey = float(e["x"]), float(e["y"])
                            d0 = hypot(bx - ex, by - ey)
                            d1 = hypot(nbx - ex, nby - ey)
                            if d0 < 120.0 and d1 > d0 + 0.5 and self.walls.clear(bx, by, ex, ey):
                                fire = True
                                break
            return {
                "move": int(base["move"]), "turn": int(base["turn"]), "fire": bool(fire),
                "hold_ticks": 1,
                "missile_move": int(base.get("missile_move", 0)),
                "missile_turn": int(base.get("missile_turn", 0)),
            }

        if is_burst_item:
            base = evade_act if evade_act is not None else self.inner(obs)
            mv, tn = int(base["move"]), int(base["turn"])
            fire = False
            if (not me.get("fire_latched") and int(me.get("item_cooldown_ticks", 0)) == 0
                    and obs.get("guided_projectile") is None):
                pa = (sa + tn * self.turn_speed * self.dt) % self._tau
                spd = mv * (self.fwd_speed if mv >= 0 else self.rev_speed)
                dx, dy = self._cos(pa) * spd * self.dt, self._sin(pa) * spd * self.dt
                w = self.walls.sweep(sx, sy, dx, dy, self.tank_r)
                sp = w.fraction if w is not None else 1.0
                px, py = sx + dx * sp, sy + dy * sp
                post_sc = self._eval_burst_angle(px, py, pa, enemies)
                held_for = tick - self.burst_held_since
                if post_sc >= 45.0 or (held_for > 155 and post_sc > -60.0):
                    fire = True
                elif evade_act is None:
                    best_ang, best_sc, _ = self._best_burst_angle(sx, sy, sa, enemies)
                    if best_sc >= 45.0:
                        err = self._angle_diff(best_ang, sa)
                        tn = 1 if err > 0.04 else (-1 if err < -0.04 else 0)
            return {
                "move": mv, "turn": tn, "fire": bool(fire),
                "hold_ticks": 1,
                "missile_move": int(base.get("missile_move", 0)),
                "missile_turn": int(base.get("missile_turn", 0)),
            }

        if evade_act is not None:
            if obs.get("guided_projectile") is not None:
                inner_act = self.inner(obs)
                evade_act["missile_move"] = inner_act["missile_move"]
                evade_act["missile_turn"] = inner_act["missile_turn"]
            return evade_act

        return self.inner(obs)


def build(init, rng):
    return _SharedBufferEvader(init, Bot(init, rng).decide)


if __name__ == "__main__":
    serve(build)
