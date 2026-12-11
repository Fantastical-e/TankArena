"""DeepSeek TankArena strategy.

A single-file, standard-library-only autonomous tank for TankArena v0.13.
The bot combines grid navigation, exact wall/ballistic geometry, proactive
duelling, power-up economy, persistent mine memory and an always-valid action
fallback.  It can be launched by the official protocol via ``serve`` and also
exposes ``build(init, rng)`` for the private offline test harness.
"""

from __future__ import annotations
import tankarena_sdk as _tankarena_sdk_team_mod
from _team_guard import serve_team as _team_guard_serve
_tankarena_sdk_team_mod.serve = _team_guard_serve

import heapq
import json
import math
import sys
import time
from collections import deque
from math import atan2, cos, hypot, pi, sin, tau

try:
    from tankarena_geometry import Walls, reflect_velocity, sweep_circle
    from tankarena_sdk import serve
except Exception:  # pragma: no cover - the official runner always provides them
    Walls = reflect_velocity = sweep_circle = None
    serve = None

EPS = 1e-8
INF = float("inf")
HALF_PI = pi / 2


def clamp(value, low, high):
    return low if value < low else high if value > high else value


def norm_angle(angle):
    """Normalise an angle to (-pi, pi]."""
    angle = (angle + pi) % tau - pi
    return pi if angle == -pi else angle


def angle_diff(a, b):
    return norm_angle(a - b)


def dist(ax, ay, bx, by):
    return hypot(ax - bx, ay - by)


def dist2(ax, ay, bx, by):
    return (ax - bx) ** 2 + (ay - by) ** 2


def segment_point_distance(ax, ay, bx, by, px, py):
    dx, dy = bx - ax, by - ay
    length2 = dx * dx + dy * dy
    if length2 <= EPS:
        return hypot(px - ax, py - ay)
    t = clamp(((px - ax) * dx + (py - ay) * dy) / length2, 0.0, 1.0)
    return hypot(px - (ax + t * dx), py - (ay + t * dy))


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


class Strategy:
    """Stateful policy.  One instance per process / per simulated seat."""

    def __init__(self, initial, rng):
        self.rng = rng
        self.self_id = int(initial["self_id"])
        self.match_id = initial.get("match_id", "")
        self.rules = initial["rules"]
        self.arena = initial["arena"]
        self.width = float(self.arena["width"])
        self.height = float(self.arena["height"])
        self.cell_size = float(self.arena.get("cell_size", 80))
        self.wall_width = float(self.arena.get("wall_width", 6))
        self.walls = Walls(self.arena["walls"], self.wall_width)

        tank_rules = self.rules["tank"]
        bullet_rules = self.rules["bullet"]
        power_rules = self.rules.get("powerups", {})
        self.radius = float(tank_rules["radius"])
        self.muzzle_offset = float(tank_rules["muzzle_offset"])
        self.speed = float(tank_rules["forward_speed"])
        self.reverse_speed = float(tank_rules.get("reverse_speed", self.speed))
        self.turn_speed = float(tank_rules["turn_speed"])
        self.ticks_per_second = float(self.rules.get("ticks_per_second", 60))
        self.turn_step = self.turn_speed / self.ticks_per_second
        self.step_forward = self.speed / self.ticks_per_second
        self.step_reverse = self.reverse_speed / self.ticks_per_second
        self.bullet_speed = float(bullet_rules["speed"])
        self.bullet_radius = float(bullet_rules["radius"])
        self.bullet_life = int(bullet_rules["life_ticks"])
        self.max_bounces = int(bullet_rules["max_bounces"])
        self.magazine_size = int(bullet_rules.get("magazine_size", 8))
        self.round_ticks = int(self.rules.get("round_limit_ticks", 10800))
        self.powerups_enabled = bool(self.rules.get("powerups_enabled", False))
        self.power = power_rules
        self.box_cooldown = 12
        self.laser_bounces = int(power_rules.get("laser_max_bounces", 12))
        self.guided_life = int(power_rules.get("guided_life_ticks", 360))
        self.shield_life = int(power_rules.get("shield_life_ticks", 480))
        self.burst_radius = float(power_rules.get("burst_radius", 4.0))
        self.burst_bounces = int(power_rules.get("burst_max_bounces", 8))
        self.frag_radius = float(power_rules.get("burst_frag_radius", 1.5))
        self.frag_bounces = int(power_rules.get("burst_frag_max_bounces", 3))
        self.box_radius = float(power_rules.get("box_radius", 6))

        self.cols = max(1, int(round(self.width / self.cell_size)))
        self.rows = max(1, int(round(self.height / self.cell_size)))
        self.cell_count = self.cols * self.rows
        self.centers = [
            ((cell % self.cols + 0.5) * self.cell_size,
             (cell // self.cols + 0.5) * self.cell_size)
            for cell in range(self.cell_count)
        ]
        self.neighbors = self._build_graph()
        self.cell_path_cache = {}
        self.guided_autopilot = _SharedGuidedAutopilot(self.arena, self.rules)

        self.tick = -1
        self.me = None
        self.enemies = []
        self.projectiles = []
        self.guided = None
        self.boxes = []
        self.mine_memory = {}          # id -> (x, y, owner, arm_at)
        self.own_bullet_segments = []
        self.vision_mines = set()
        self.box_memory = {}           # id -> (kind, x, y)
        self.enemy_item_guess = {}     # enemy id -> item kind
        self.enemy_last_item = {}
        self.target_id = None
        self.target_lock = 0
        self.route = []
        self.route_goal = None
        self.route_tick = -999
        self.route_blocked = ()
        self.dodge_action = None
        self.dodge_until = -1
        self.last_controls = (0, 0)
        self.stuck_counter = 0
        self.last_positions = []
        self.last_mine_place = -999
        self.mine_hold_since = -999
        self.was_mine_item = False
        self.last_shot_tick = -999
        self.aim_factor_index = 0
        self.aim_factors = (1.0, 0.6, 0.3)
        self.laser_aim_angle = None
        self.laser_aim_tick = -99
        self.los_until = -1
        self.los_target_id = None
        self.mode = "hunt"
        self.latencies = []
        self.last_error = None
        self.error_streak = 0
        self._deadline = 0.0

    # ------------------------------------------------------------------
    # Initial map analysis
    # ------------------------------------------------------------------
    def _build_graph(self):
        neighbours = [[] for _ in range(self.cell_count)]
        clearance = self.radius + 1.5
        for cell in range(self.cell_count):
            x, y = self.centers[cell]
            col, row = cell % self.cols, cell // self.cols
            if col + 1 < self.cols:
                other = cell + 1
                if self.walls.clear(x, y, *self.centers[other], clearance):
                    neighbours[cell].append(other)
                    neighbours[other].append(cell)
            if row + 1 < self.rows:
                other = cell + self.cols
                if self.walls.clear(x, y, *self.centers[other], clearance):
                    neighbours[cell].append(other)
                    neighbours[other].append(cell)
        return neighbours

    def cell_of(self, x, y):
        col = clamp(int(x // self.cell_size), 0, self.cols - 1)
        row = clamp(int(y // self.cell_size), 0, self.rows - 1)
        return row * self.cols + col

    def _blocked_cells(self):
        """Cells whose 80x80 square comes too close to a remembered mine.

        A mine is often laid exactly on a cell boundary; testing only cell
        centres would miss it, which is how a tank drives straight over a
        hidden mine it has correctly remembered.
        """
        blocked = set()
        margin = self.radius + 9.0
        half = self.cell_size * 0.5
        for _, (mx, my, _, _) in self.mine_memory.items():
            for cell, (x, y) in enumerate(self.centers):
                nx = clamp(mx, x - half, x + half)
                ny = clamp(my, y - half, y + half)
                if dist2(nx, ny, mx, my) < margin * margin:
                    blocked.add(cell)
        return blocked

    def _segment_mine_clear(self, ax, ay, bx, by, margin=25.0):
        for _, (mx, my, _, _) in self.mine_memory.items():
            if segment_point_distance(ax, ay, bx, by, mx, my) < margin:
                return False
        return True

    def _build_own_bullet_paths(self):
        """Full residual trajectories of our cannon rounds.

        A round may legally hit its owner after one bounce.  Knowing the entire
        remaining path lets the hull refuse to walk into its own ricochet,
        rather than discovering the collision half a second too late.
        """
        segments = []
        for shot in self.projectiles:
            if (int(shot.get("owner_id", -1)) != self.self_id
                    or shot.get("kind") != "bullet"):
                continue
            x, y = float(shot["x"]), float(shot["y"])
            angle = atan2(float(shot.get("vy", 0.0)), float(shot.get("vx", 0.0)))
            dx, dy = cos(angle), sin(angle)
            bounces = int(shot.get("bounces", 0))
            life = int(shot.get("life_ticks", 0))
            remaining = self.bullet_speed * max(0, life) / self.ticks_per_second
            elapsed = 0.0
            for _ in range(self.max_bounces + 1):
                if remaining <= EPS:
                    break
                wall = self.walls.sweep(x, y, dx * remaining, dy * remaining,
                                        self.bullet_radius)
                travel = remaining if wall is None else remaining * wall.fraction
                nx, ny = x + dx * travel, y + dy * travel
                duration = travel / max(EPS, self.bullet_speed)
                segments.append((x, y, nx, ny, elapsed, elapsed + duration))
                elapsed += duration
                if wall is None:
                    break
                x, y = nx, ny
                if bounces >= self.max_bounces:
                    break
                bounces += 1
                dx, dy = reflect_velocity(dx, dy, wall.normals)
                length = hypot(dx, dy)
                if length <= EPS:
                    break
                dx, dy = dx / length, dy / length
                remaining -= travel
        return segments

    def _own_path_clearance(self, x, y):
        if not self.own_bullet_segments:
            return 120.0
        best = 120.0
        horizon = 1.7
        for ax, ay, bx, by, t0, t1 in self.own_bullet_segments:
            dx, dy = bx - ax, by - ay
            length2 = dx * dx + dy * dy
            if length2 <= EPS:
                eta = t0
                d = hypot(x - ax, y - ay)
            else:
                u = clamp(((x - ax) * dx + (y - ay) * dy) / length2, 0.0, 1.0)
                d = hypot(x - (ax + u * dx), y - (ay + u * dy))
                eta = t0 + (t1 - t0) * u
            # Only the part of the path the round will actually sweep inside
            # the reaction horizon constrains movement.  Treating all twelve
            # future bounces as an instantaneous wall would park the tank.
            if eta <= horizon:
                clearance = d - (self.radius + 1.0)
                if clearance < best:
                    best = clearance
        return best

    def find_path(self, goal_cell, force=False):
        start = self.cell_of(self.me["x"], self.me["y"])
        goal_cell = int(clamp(goal_cell, 0, self.cell_count - 1))
        blocked = self._blocked_cells()
        blocked.discard(start)
        blocked.discard(goal_cell)
        key = (start, goal_cell, tuple(sorted(blocked)))
        if not force and key == self.cell_path_cache.get("key"):
            return list(self.cell_path_cache.get("path", []))
        if start == goal_cell:
            path = [start]
        else:
            path = self._astar(start, goal_cell, blocked)
            if path is None:
                path = self._astar(start, goal_cell, set())
            if path is None:
                path = [start]
        self.cell_path_cache = {"key": key, "path": list(path)}
        return path

    def _astar(self, start, goal, blocked):
        if start == goal:
            return [start]
        open_heap = [(0, 0, start)]
        came = {}
        cost = {start: 0}
        closed = set()
        while open_heap:
            _, g, cell = heapq.heappop(open_heap)
            if cell in closed:
                continue
            if cell == goal:
                path = [cell]
                while cell in came:
                    cell = came[cell]
                    path.append(cell)
                path.reverse()
                return path
            closed.add(cell)
            for nxt in self.neighbors[cell]:
                if nxt in blocked or nxt in closed:
                    continue
                ng = g + 1
                if ng < cost.get(nxt, 10 ** 9):
                    cost[nxt] = ng
                    came[nxt] = cell
                    h = abs(nxt % self.cols - goal % self.cols) + abs(nxt // self.cols - goal // self.cols)
                    heapq.heappush(open_heap, (ng + h, ng, nxt))
        return None

    def graph_distance(self, ax, ay, bx, by):
        path = self._astar(self.cell_of(ax, ay), self.cell_of(bx, by), set())
        return len(path) - 1 if path else 99

    # ------------------------------------------------------------------
    # Observation and memory
    # ------------------------------------------------------------------
    def observe(self, observation):
        self.tick = int(observation.get("tick", self.tick + 1))
        self.me = None
        self.enemies = []
        for tank in observation.get("tanks", []):
            if int(tank["id"]) == self.self_id:
                self.me = tank
            else:
                self.enemies.append(tank)
        if self.me is None:
            return False
        self.projectiles = list(observation.get("projectiles", []))
        self.guided = observation.get("guided_projectile")
        self.boxes = list(observation.get("boxes", []))
        self.own_bullet_segments = self._build_own_bullet_paths()

        alive_enemy_ids = {int(t["id"]) for t in self.enemies}

        # Box books and opponent item inference.
        seen = set()
        for box in self.boxes:
            bid = int(box["id"])
            seen.add(bid)
            self.box_memory[bid] = (box.get("kind"), float(box["x"]), float(box["y"]))
        for bid, (kind, bx, by) in list(self.box_memory.items()):
            if bid in seen:
                continue
            # A crate that is no longer listed before its natural expiry was
            # collected.  Attribute it to the nearest opponent if plausible.
            for enemy in self.enemies:
                if dist2(float(enemy["x"]), float(enemy["y"]), bx, by) < 48 * 48:
                    self.enemy_item_guess[int(enemy["id"])] = kind
            self.box_memory.pop(bid, None)
        for enemy in self.enemies:
            if float(enemy.get("shield_ticks", 0)) > 0:
                self.enemy_item_guess[int(enemy["id"])] = "shield"
        for shot in self.projectiles:
            if shot.get("kind") == "guided" and int(shot.get("owner_id", -1)) != self.self_id:
                self.enemy_item_guess[int(shot["owner_id"])] = "guided"

        # Track our own displacement to detect a wall wedge.
        self.last_positions.append((self.tick, float(self.me["x"]), float(self.me["y"])))
        while len(self.last_positions) > 24:
            self.last_positions.pop(0)

        # Forget very old inferred items; they may already have been fired.
        for eid, guess in list(self.enemy_item_guess.items()):
            if eid not in alive_enemy_ids:
                self.enemy_item_guess.pop(eid, None)
        return True

    # ------------------------------------------------------------------
    # Public decision entry point
    # ------------------------------------------------------------------
    def __call__(self, observation):
        started = time.perf_counter()
        self._deadline = started + 0.040
        try:
            if not self.observe(observation):
                return self._idle()
            action = self.decide()
            self.error_streak = 0
            # Strict protocol shape and values.
            move = int(clamp(action.get("move", 0), -1, 1))
            turn = int(clamp(action.get("turn", 0), -1, 1))
            missile_move = int(clamp(action.get("missile_move", 0), -1, 1))
            missile_turn = int(clamp(action.get("missile_turn", 0), -1, 1))
            fire = bool(action.get("fire", False))
            remaining = max(1, int(observation.get("time_left_ticks", 1)))
            hold = int(clamp(action.get("hold_ticks", 1), 1, remaining))
            return {"move": move, "turn": turn, "fire": fire,
                    "hold_ticks": hold, "missile_move": missile_move,
                    "missile_turn": missile_turn}
        except Exception as exc:
            self.last_error = repr(exc)
            self.error_streak += 1
            if self.error_streak >= 2:
                return self._fallback_action()
            return self._idle(observation)
        finally:
            elapsed = (time.perf_counter() - started) * 1000.0
            self.latencies.append(elapsed)
            if len(self.latencies) > 200:
                del self.latencies[:100]

    def _idle(self, observation=None):
        return {"move": 0, "turn": 0, "fire": False, "hold_ticks": 1,
                "missile_move": 0, "missile_turn": 0}

    def _fallback_action(self):
        """Last-resort motor policy if an advanced planner throws.

        It deliberately uses only arithmetic on the current observation, so a
        deterministic bug in the high-level planner cannot freeze the tank for
        the rest of the round.
        """
        if not self.me:
            return self._idle()
        if not self.enemies:
            return self._idle()
        x, y = float(self.me["x"]), float(self.me["y"])
        enemy = min(self.enemies, key=lambda e: dist2(x, y, float(e["x"]), float(e["y"])))
        desired = atan2(float(enemy["y"]) - y, float(enemy["x"]) - x)
        err = angle_diff(desired, float(self.me["angle"]))
        turn = 0 if abs(err) < 0.05 else (1 if err > 0 else -1)
        d = dist(x, y, float(enemy["x"]), float(enemy["y"]))
        move = 1 if d > 220 else (-1 if d < 105 else 0)
        return {"move": move, "turn": turn, "fire": False, "hold_ticks": 1,
                "missile_move": 0, "missile_turn": 0}

    # ------------------------------------------------------------------
    # Small geometry helpers
    # ------------------------------------------------------------------
    def muzzle(self, x, y, angle, radius=None):
        r = self.bullet_radius if radius is None else radius
        mx = x + cos(angle) * self.muzzle_offset
        my = y + sin(angle) * self.muzzle_offset
        if self.walls.clear(x, y, mx, my, r):
            return mx, my
        return None

    def lead_target(self, enemy, speed=None, origin=None, factor=1.0):
        speed = self.bullet_speed if speed is None else speed
        if origin is None:
            mx, my = float(self.me["x"]), float(self.me["y"])
        else:
            mx, my = origin
        ex, ey = float(enemy["x"]), float(enemy["y"])
        evx, evy = float(enemy.get("vx", 0.0)), float(enemy.get("vy", 0.0))
        px, py = ex, ey
        for _ in range(3):
            t = dist(mx, my, px, py) / max(1.0, speed)
            px, py = ex + evx * t * factor, ey + evy * t * factor
        return px, py

    def direct_shot(self, angle, enemy, lead=None):
        """True if firing at ``angle`` from the (already moved) pose hits."""
        mx, my = self.muzzle(float(self.me["x"]), float(self.me["y"]), angle)
        if mx is None:
            return False
        if lead is None:
            px, py = self.lead_target(enemy)
        else:
            px, py = lead
        # The target is a disc; a ray through its centre is sufficient because
        # the muzzle is outside the target.  A 1.5-unit safety margin avoids
        # grazing shots that a moving target would slip past.
        if not self.walls.clear(mx, my, px, py, self.bullet_radius + 0.5):
            return False
        travel = hypot(px - mx, py - my)
        aim = atan2(py - my, px - mx)
        lateral = abs(angle_diff(angle, aim)) * travel
        return lateral <= self.radius + self.bullet_radius - 2.0

    def _trace_ray(self, x, y, angle, radius, max_bounces, include_owner_after=1,
                   targets=None, max_distance=None):
        """Trace a straight/reflected ray, returning a target hit and path.

        Uses the same continuous collision ordering as the referee: a target
        exactly at a wall contact is not hit (the wall is processed first).
        """
        if targets is None:
            targets = []
        if max_distance is None:
            max_distance = (max_bounces + 1) * hypot(self.width, self.height)
        dx, dy = cos(angle), sin(angle)
        px, py = x, y
        travelled = 0.0
        bounces = 0
        points = [(px, py)]
        owner_id = self.self_id
        for _ in range(max_bounces + 2):
            remain = max_distance - travelled
            if remain <= EPS:
                return None, points
            wall = self.walls.sweep(px, py, dx * remain, dy * remain, radius)
            wall_t = wall.fraction if wall is not None else 1.0
            hit_t, hit_targets = 1.0, []
            for target in targets:
                tid = int(target["id"])
                if tid == owner_id and bounces < include_owner_after:
                    continue
                t = sweep_circle(px, py, dx * remain, dy * remain,
                                 float(target["x"]), float(target["y"]),
                                 radius + self.radius)
                if t is None or t >= wall_t - EPS:
                    continue
                if t < hit_t - EPS:
                    hit_t, hit_targets = t, [tid]
                elif abs(t - hit_t) <= EPS:
                    hit_targets.append(tid)
            if hit_targets:
                px += dx * remain * hit_t
                py += dy * remain * hit_t
                points.append((px, py))
                return hit_targets, points
            px += dx * remain * wall_t
            py += dy * remain * wall_t
            points.append((px, py))
            travelled += remain * wall_t
            if wall is None or bounces >= max_bounces:
                return None, points
            bounces += 1
            dx, dy = reflect_velocity(dx, dy, wall.normals)
            # Keep the ray unit-speed after reflection.
            length = hypot(dx, dy)
            if length <= EPS:
                return None, points
            dx, dy = dx / length, dy / length
        return None, points

    def laser_shot_here(self, angle, targets=None, pose=None):
        if pose is None:
            px0, py0 = float(self.me["x"]), float(self.me["y"])
        else:
            px0, py0 = pose[0], pose[1]
        muzzle = self.muzzle(px0, py0, angle, 0.0)
        if muzzle is None:
            return None
        mx, my = muzzle
        targets = list(self.enemies if targets is None else targets)
        # The owner becomes a legal target after the first bounce.  Including
        # the hull in the trace is essential: a banked laser that returns home
        # is suicide, not a clever shot.
        targets.append({"id": self.self_id, "x": px0, "y": py0})
        hits, points = self._trace_ray(mx, my, angle, 0.0, self.laser_bounces,
                                       1, targets)
        if not hits:
            return None
        if self.self_id in hits:
            return None
        # Prefer an unshielded victim; trace only reports the first hit anyway.
        return hits[0], points

    def bullet_hit_now(self, angle, enemy, lead=None, pose=None, factor=1.0):
        if pose is None:
            px0, py0 = float(self.me["x"]), float(self.me["y"])
        else:
            px0, py0 = pose[0], pose[1]
        muzzle = self.muzzle(px0, py0, angle)
        if muzzle is None:
            return None
        mx, my = muzzle
        if lead is None:
            lead = self.lead_target(enemy, origin=(px0, py0), factor=factor)
        px, py = lead
        # Ask the exact tracer whether the first body on this ray is the target.
        # The tracer's owner rule matches ordinary bullets.
        fake = [{"id": int(enemy["id"]), "x": px, "y": py},
                {"id": self.self_id, "x": px0, "y": py0}]
        hits, points = self._trace_ray(mx, my, angle, self.bullet_radius, self.max_bounces,
                                       1, fake, max_distance=900.0)
        if hits and int(enemy["id"]) in hits and self.self_id not in hits:
            # A hit on the predicted point is a good proxy for intercept.
            return points[-1]
        return None

    def _pose_after(self, move, turn):
        return self._simulate_controls(move, turn, 1)[0]

    def _shot_self_risk(self, pose):
        """Reject trajectories that loop back onto our own hull.

        A cannon round is a legal hit on its owner after the first bounce.  We
        trace the candidate ray without assuming the target is hit (the target
        may dodge), so a shot that would come home after a missed intercept is
        never fired.
        """
        muzzle = self.muzzle(pose[0], pose[1], pose[2])
        if muzzle is None:
            return True
        targets = [{"id": self.self_id, "x": pose[0], "y": pose[1]}]
        hits, _ = self._trace_ray(muzzle[0], muzzle[1], pose[2],
                                  self.bullet_radius, 12, 1, targets,
                                  max_distance=2400.0)
        return bool(hits)

    def can_shoot_after(self, move, turn, enemy, factor=1.0):
        pose = self._pose_after(move, turn)
        if self.bullet_hit_now(pose[2], enemy, pose=pose, factor=factor) is None:
            return False
        speed = hypot(float(enemy.get("vx", 0.0)), float(enemy.get("vy", 0.0)))
        distance = dist(pose[0], pose[1], float(enemy["x"]), float(enemy["y"]))
        if speed <= 22.0 or distance <= 200.0:
            # A stationary target cannot dodge the confirmed intercept, and at
            # knife range the confirmed intercept is worth the residual
            # ricochet risk.  Without this, the tank can be too shy to win the
            # final duel that decides the round.
            return True
        return not self._shot_self_risk(pose)

    # ------------------------------------------------------------------
    # Incoming fire prediction and dodging
    # ------------------------------------------------------------------
    def _predict_projectiles(self, horizon):
        """Return [(id, owner, [(t, x, y), ...]), ...] for nearby shots."""
        paths = []
        mx, my = float(self.me["x"]), float(self.me["y"])
        for shot in self.projectiles:
            kind = shot.get("kind")
            is_frag = kind == "frag"
            if not is_frag and int(shot.get("owner_id", -1)) == self.self_id and int(shot.get("bounces", 0)) == 0:
                continue
            sx, sy = float(shot["x"]), float(shot["y"])
            if dist2(sx, sy, mx, my) > 620 * 620:
                continue
            vx, vy = float(shot.get("vx", 0.0)), float(shot.get("vy", 0.0))
            if abs(vx) + abs(vy) <= EPS:
                continue
            life = int(shot.get("life_ticks", 1))
            bounces = int(shot.get("bounces", 0))
            x, y = sx, sy
            path = []
            if kind == "guided":
                # A hostile guided round is not a ballistic projectile.  Model
                # an optimal pursuer turning toward our current position; this
                # is deliberately more pessimistic than a straight-line trace.
                angle = float(shot.get("angle", atan2(vy, vx)))
                for t in range(1, min(horizon, life) + 1):
                    desired = atan2(my - y, mx - x)
                    err = angle_diff(desired, angle)
                    if abs(err) > 0.04:
                        angle += (1 if err > 0 else -1) * self.turn_step
                    dx = cos(angle) * self.speed / self.ticks_per_second
                    dy = sin(angle) * self.speed / self.ticks_per_second
                    wall = self.walls.sweep(x, y, dx, dy, self.bullet_radius)
                    if wall is not None:
                        break
                    x += dx
                    y += dy
                    path.append((t, x, y))
                if path:
                    paths.append((int(shot.get("id", -1)), int(shot.get("owner_id", -1)), path))
                continue
            pr = self.burst_radius if kind == "burst" else (self.frag_radius if is_frag else self.bullet_radius)
            mb = self.burst_bounces if kind == "burst" else (self.frag_bounces if is_frag else self.max_bounces)
            for t in range(1, min(horizon, life) + 1):
                remaining = 1.0
                for _ in range(3):
                    dx, dy = vx * remaining / self.ticks_per_second, vy * remaining / self.ticks_per_second
                    wall = self.walls.sweep(x, y, dx, dy, pr)
                    if wall is None:
                        x += dx
                        y += dy
                        break
                    x += dx * wall.fraction
                    y += dy * wall.fraction
                    if bounces >= mb:
                        vx = vy = 0.0
                        break
                    bounces += 1
                    vx, vy = reflect_velocity(vx, vy, wall.normals)
                    remaining *= 1.0 - wall.fraction
                path.append((t, x, y))
                if abs(vx) + abs(vy) <= EPS:
                    break
            if path:
                paths.append((int(shot.get("id", -1)), int(shot.get("owner_id", -1)), path))
        return paths

    def _simulate_controls(self, move, turn, ticks, start=None):
        if start is None:
            x, y, angle = float(self.me["x"]), float(self.me["y"]), float(self.me["angle"])
        else:
            x, y, angle = start
        positions = []
        for _ in range(ticks):
            angle = (angle + turn * self.turn_step) % tau
            speed = self.speed if move >= 0 else self.reverse_speed
            dx = cos(angle) * speed / self.ticks_per_second * move
            dy = sin(angle) * speed / self.ticks_per_second * move
            wall = self.walls.sweep(x, y, dx, dy, self.radius)
            span = wall.fraction if wall is not None else 1.0
            x += dx * span
            y += dy * span
            positions.append((x, y, angle))
        return positions

    def threat_scan(self):
        horizon = 42
        paths = self._predict_projectiles(horizon)
        if not paths:
            return [], INF
        mx, my = float(self.me["x"]), float(self.me["y"])
        danger = INF
        for _, _, path in paths:
            for t, px, py in path:
                d = dist(px, py, mx, my)
                if d - (self.radius + self.bullet_radius) < danger:
                    danger = d - (self.radius + self.bullet_radius)
                if t > 22:
                    break
        return paths, danger

    def _mine_clearance(self, x, y):
        best = 120.0
        for _, (mx, my, _, _) in self.mine_memory.items():
            d = dist(x, y, mx, my) - (self.radius + 4.0)
            if d < best:
                best = d
        return best

    def choose_dodge(self, fire_paths):
        if not fire_paths:
            return None
        horizon = min(24, max(len(p) for _, _, p in fire_paths))
        if horizon < 1:
            return None
        candidates = []
        previous = self.last_controls
        x0, y0 = float(self.me["x"]), float(self.me["y"])
        nearest = min(self.enemies,
                      key=lambda e: dist2(x0, y0, float(e["x"]), float(e["y"])),
                      default=None)
        target_bearing = None
        start_target_dist = 0.0
        if nearest is not None:
            target_bearing = atan2(float(nearest["y"]) - y0, float(nearest["x"]) - x0)
            start_target_dist = dist(x0, y0, float(nearest["x"]), float(nearest["y"]))
        for move in (-1, 0, 1):
            for turn in (-1, 0, 1):
                sim = self._simulate_controls(move, turn, horizon)
                min_bullet = 90.0
                hit_ticks = 0
                for t, px, py in ((i + 1, v[1], v[2]) for i, v in enumerate(sim)):
                    x, y, _ = sim[t - 1]
                    for _, _, path in fire_paths:
                        if t - 1 >= len(path):
                            continue
                        bp = path[t - 1]
                        gap = dist(x, y, bp[1], bp[2]) - (self.radius + self.bullet_radius)
                        if gap < min_bullet:
                            min_bullet = gap
                        if gap < 1.0:
                            hit_ticks += 1
                mine = min(self._mine_clearance(v[0], v[1]) for v in sim)
                # Prefer actions that keep moving and do not immediately drive
                # into a wall.  The bullet gap dominates everything else.
                wall_penalty = 0.0
                for i in range(1, len(sim)):
                    if dist2(sim[i][0], sim[i][1], sim[i - 1][0], sim[i - 1][1]) < 0.15:
                        wall_penalty += 7.0
                score = (min(60.0, min_bullet) * 7.0 - hit_ticks * 220.0
                         + min(35.0, mine) * 3.2 - wall_penalty)
                if (move, turn) == previous:
                    # Commit to one evasion direction instead of oscillating
                    # forward/backward at a wall while ricochets close in.
                    score += 22.0
                if move == 0:
                    # A stationary dodge is only a last resort; it cannot
                    # outrun a stream of ricochets and it leaves the hull
                    # parked against a wall.
                    score -= 9.0
                else:
                    score += 4.0
                ex, ey, ea = sim[-1]
                candidates.append((score, move, turn, sim[0][2], ex, ey))
        if not candidates:
            return None
        best_score = max(c[0] for c in candidates)
        # Safety first, but among near-equally safe evasions choose the one
        # that brings the hull gun onto the threat immediately.  This turns a
        # blind bullet-dance into a counter-attack instead of a retreat into a
        # dead end.  The 12-point allowance is less than the cost of grazing
        # fire, so it cannot override a genuinely dangerous option.
        pool = [c for c in candidates if c[0] >= best_score - 12.0]
        if target_bearing is not None:
            def tactical_key(c):
                aim_error = abs(angle_diff(target_bearing, c[3]))
                room = dist(c[4], c[5], float(nearest["x"]), float(nearest["y"]))
                return (aim_error, -room, -c[0])
            chosen = min(pool, key=tactical_key)
        else:
            chosen = max(pool, key=lambda c: c[0])
        return chosen[1], chosen[2]

    def _immediate_threat(self, fire_paths):
        if not fire_paths:
            return False
        mx, my = float(self.me["x"]), float(self.me["y"])
        for _, _, path in fire_paths:
            for t, px, py in path[:16]:
                if dist(px, py, mx, my) < self.radius + self.bullet_radius + 22:
                    return True
        return False

    # ------------------------------------------------------------------
    # Movement routing
    # ------------------------------------------------------------------
    def _set_route(self, goal_cell, goal_xy=None):
        if self.route_goal is None or self.route_goal != (goal_cell, goal_xy) or self.tick - self.route_tick > 10:
            self.route = self.find_path(goal_cell)
            self.route_goal = (goal_cell, goal_xy)
            self.route_tick = self.tick

    def _route_target(self, goal_xy):
        """Return a safe look-ahead point along the cell route."""
        gx, gy = goal_xy
        goal_cell = self.cell_of(gx, gy)
        self._set_route(goal_cell, goal_xy)
        x, y = float(self.me["x"]), float(self.me["y"])
        if not self.route:
            return gx, gy
        # Walk the route and choose the farthest point still line-visible.
        index = 0
        best = self.centers[self.route[0]]
        while index < len(self.route):
            cx, cy = self.centers[self.route[index]]
            if dist2(x, y, cx, cy) < 14 * 14:
                index += 1
                continue
            if (self.walls.clear(x, y, cx, cy, self.radius + 1.2)
                    and self._segment_mine_clear(x, y, cx, cy)):
                best = (cx, cy)
                index += 1
            else:
                break
        if (index >= len(self.route) and self.walls.clear(x, y, gx, gy, self.radius + 1.0)
                and self._segment_mine_clear(x, y, gx, gy)):
            return gx, gy
        return best

    def move_towards(self, tx, ty, stop_distance=7.0, reverse_if_behind=True):
        x, y = float(self.me["x"]), float(self.me["y"])
        angle = float(self.me["angle"])
        desired = atan2(ty - y, tx - x)
        err = angle_diff(desired, angle)
        d = dist(x, y, tx, ty)
        if d <= stop_distance:
            return 0, 0
        # Inside a 74-unit corridor it is safe to turn while creeping once the
        # error is modest; for large errors rotate in place to avoid corner
        # clipping and the classic wall-hugging jitter.
        if abs(err) > 0.62:
            turn = 1 if err > 0 else -1
            if reverse_if_behind and abs(err) > 2.35:
                # Reversing is dramatically faster than a 180-degree pirouette.
                return -1, -turn
            return 0, turn
        turn = 0
        if abs(err) > 0.045:
            turn = 1 if err > 0 else -1
        return 1, turn

    def _combat_move(self, enemy, distance):
        x, y = float(self.me["x"]), float(self.me["y"])
        angle = float(self.me["angle"])
        desired = atan2(float(enemy["y"]) - y, float(enemy["x"]) - x)
        err = angle_diff(desired, angle)
        turn = 1 if err > 0 else -1
        forward_clear = not self._wall_ahead(angle, 28.0)
        backward_clear = not self._wall_ahead(angle + pi, 28.0)

        # A tank that stops to pirouette in the open is a free kill.  While the
        # hull is far from the target bearing, translate along whichever
        # heading has an "away" component (or at least a lateral one) so the
        # opponent's lead and dodge solution keeps changing.
        if abs(err) > 0.62:
            forward_away = -cos(angle - desired)
            backward_away = -cos(angle + pi - desired)
            if distance < 500:
                if forward_clear and (forward_away > 0.15 or not backward_clear):
                    return 1, turn
                if backward_clear and (backward_away > 0.15 or not forward_clear):
                    return -1, turn
            return 0, turn

        if distance > 250 and forward_clear:
            return 1, (turn if abs(err) > 0.05 else 0)
        if distance < 105 and backward_clear:
            return -1, (turn if abs(err) > 0.05 else 0)
        # In the preferred band, hold a stable firing platform.  Small heading
        # corrections are still made, but the hull does not jitter.
        if abs(err) > 0.035:
            return 0, turn
        return 0, 0

    def _wall_ahead(self, angle, distance):
        wall = self.walls.sweep(float(self.me["x"]), float(self.me["y"]),
                                cos(angle) * distance, sin(angle) * distance,
                                self.radius + 1.0)
        return wall is not None

    # ------------------------------------------------------------------
    # Item and combat fire decisions
    # ------------------------------------------------------------------
    def _best_laser_angle(self):
        started = time.perf_counter()
        x, y = float(self.me["x"]), float(self.me["y"])
        # Direct/lead rays first; this is both the most common and cheapest case.
        candidates = []
        for enemy in self.enemies:
            if float(enemy.get("shield_ticks", 0)) > 0:
                continue
            ex, ey = float(enemy["x"]), float(enemy["y"])
            centre = atan2(ey - y, ex - x)
            candidates.extend((centre, centre - 0.030, centre + 0.030))
        for angle in candidates:
            hit = self.laser_shot_here(angle)
            if hit is not None:
                target = next((e for e in self.enemies if int(e["id"]) == hit[0]), None)
                if target is not None and float(target.get("shield_ticks", 0)) <= 0:
                    return angle, hit[0]
        # Bank search: 32 directions, nearest-to-current first.  The cap is an
        # explicit latency firewall (the rule allows 50 ms; we target < 30 ms
        # end-to-end even when no twelve-bounce solution exists).
        deadline = started + 0.017
        step = tau / 32.0
        current = float(self.me["angle"])
        order = [0]
        for i in range(1, 17):
            order.append(i)
            order.append(-i)
        for i in order:
            if time.perf_counter() > deadline:
                break
            angle = (current + i * step) % tau
            hit = self.laser_shot_here(angle)
            if hit is not None:
                target = next((e for e in self.enemies if int(e["id"]) == hit[0]), None)
                if target is not None and float(target.get("shield_ticks", 0)) <= 0:
                    return angle, hit[0]
        return None

    def _laser_action(self):
        me = self.me
        if me.get("fire_latched") or float(me.get("item_cooldown_ticks", 0)) > 0:
            return None
        if self.tick - self.laser_aim_tick > 6:
            found = self._best_laser_angle()
            self.laser_aim_tick = self.tick
            self.laser_aim_angle = found[0] if found else None
        if self.laser_aim_angle is None:
            return None
        target_angle = self.laser_aim_angle
        current = float(me["angle"])
        err = angle_diff(target_angle, current)
        if abs(err) <= 0.105:
            for turn in (0, 1, -1):
                actual = (current + turn * self.turn_step) % tau
                hit = self.laser_shot_here(actual)
                if hit is not None:
                    target = next((e for e in self.enemies if int(e["id"]) == hit[0]), None)
                    if target is not None and float(target.get("shield_ticks", 0)) <= 0:
                        return {"fire": True, "turn": turn, "move": 0}
            # The cached bank path has gone stale; fall back to ordinary play
            # and force a fresh geometry search next tick.
            self.laser_aim_angle = None
            self.laser_aim_tick = -99
            return None
        return {"turn": 1 if err > 0 else -1, "move": 0, "fire": False}

    def _counterfire(self, move, turn):
        """Return True if this exact dodge pose can also land an attack."""
        me = self.me
        if me.get("fire_latched"):
            return False
        pose = self._pose_after(move, turn)
        if me.get("item") == "laser":
            hit = self.laser_shot_here(pose[2], pose=pose)
            if hit is not None:
                target = next((e for e in self.enemies if int(e["id"]) == hit[0]), None)
                return (target is not None
                        and float(target.get("shield_ticks", 0)) <= 0)
            return False
        if me.get("item") is not None:
            return False
        if int(me.get("ammo", 0)) <= 0:
            return False
        salvo_cap = 4 if len(self.enemies) <= 1 else 3
        if int(me.get("active_projectiles", 0)) >= salvo_cap:
            return False
        factor = self.aim_factors[self.aim_factor_index % len(self.aim_factors)]
        for _, enemy in self._best_direct_aim()[:2]:
            if self.bullet_hit_now(pose[2], enemy, pose=pose, factor=factor) is not None:
                self.aim_factor_index += 1
                return True
        return False

    def _best_direct_aim(self):
        best = []
        for enemy in self.enemies:
            ex, ey = float(enemy["x"]), float(enemy["y"])
            d = dist(float(self.me["x"]), float(self.me["y"]), ex, ey)
            if d < 25 or d > 900:
                continue
            score = d - (120 if float(enemy.get("shield_ticks", 0)) <= 0 else 0)
            best.append((score, enemy))
        best.sort(key=lambda item: item[0])
        return best

    def _bank_shot(self):
        """Find a modest bank shot when no direct line exists."""
        if self.tick - self.last_shot_tick < 9:
            return None
        x, y = float(self.me["x"]), float(self.me["y"])
        for enemy in sorted(self.enemies,
                            key=lambda e: dist(x, y, float(e["x"]), float(e["y"])))[:2]:
            if dist(x, y, float(enemy["x"]), float(enemy["y"])) > 330:
                continue
            # A bank against a moving target is usually a wasted round that
            # comes back to threaten its owner.  Reserve banks for genuinely
            # anchored targets (stationary turrets, campers, shield holders).
            if hypot(float(enemy.get("vx", 0.0)), float(enemy.get("vy", 0.0))) > 22.0:
                continue
            base = atan2(float(enemy["y"]) - y, float(enemy["x"]) - x)
            for offset in (0.0, 0.12, -0.12, 0.24, -0.24, 0.4, -0.4, 0.62, -0.62):
                angle = base + offset
                muzzle = self.muzzle(x, y, angle)
                if muzzle is None:
                    continue
                mx, my = muzzle
                fake = [{"id": int(enemy["id"]), "x": float(enemy["x"]), "y": float(enemy["y"])}]
                hits, _ = self._trace_ray(mx, my, angle, self.bullet_radius, 4, 1,
                                          fake + [{"id": self.self_id, "x": x, "y": y}],
                                          max_distance=800.0)
                if hits and int(enemy["id"]) in hits:
                    return angle
        return None

    def _bullet_fire(self, move=0, allow_bank=True):
        me = self.me
        if me.get("item") is not None:
            # With a power-up in the slot the trigger uses the power-up.  Do
            # not accidentally dump a mine or launch a guided round while
            # trying to fire a cannon shell.
            return False, None
        if me.get("fire_latched"):
            return False, None
        if int(me.get("ammo", 0)) <= 0:
            return False, None
        # A single missed round can bounce for ten seconds; one-round-only
        # therefore disarms the tank for the rest of a duel.  Keep a bounded
        # salvo (wider in a duel, tighter in a crowded four-way) and rely on
        # the full-path self-risk filter plus dynamic ricochet avoidance to
        # prevent self-kills.
        salvo_cap = 4 if len(self.enemies) <= 1 else 3
        if int(me.get("active_projectiles", 0)) >= salvo_cap:
            return False, None
        # Test the exact post-movement, post-turn pose against the predicted
        # intercept.  This is what makes firing while moving safe and accurate:
        # the referee moves the hull before it spawns the projectile.  Successive
        # rounds deliberately use full, 60% and 30% velocity lead: a turning
        # opponent defeats a pure straight-line intercept, while a fleeing one
        # needs the full lead.
        factor = self.aim_factors[self.aim_factor_index % len(self.aim_factors)]
        for _, enemy in self._best_direct_aim()[:2]:
            ex, ey = float(enemy["x"]), float(enemy["y"])
            dx, dy = ex - float(me["x"]), ey - float(me["y"])
            d = hypot(dx, dy)
            evx, evy = float(enemy.get("vx", 0.0)), float(enemy.get("vy", 0.0))
            # Long-range shots at a laterally moving target are lottery tickets
            # and their misses become ricochets that threaten us.  Keep those
            # rounds for close range or for a target whose motion is nearly
            # radial (easy lead).
            if d > 175.0:
                inv = 1.0 / max(1.0, d)
                perp_speed = abs(dx * inv * evy - dy * inv * evx)
                if perp_speed > 55.0:
                    continue
            if d > 520.0:
                continue
            for turn in (0, 1, -1):
                if self.can_shoot_after(move, turn, enemy, factor=factor):
                    self.aim_factor_index += 1
                    return True, turn
        # A bank shot is worth trying only when the enemy is close and the line
        # is blocked; random long-range banks mostly feed the opponent's dodge.
        # It is also only fired from a stationary hull: moving 2.67 units after
        # the geometry check can shift a bank path past a corner, and a missed
        # bank is exactly how a tank shoots itself after four reflections.
        if not allow_bank or move != 0:
            return False, None
        angle = self._bank_shot()
        if angle is not None:
            err = angle_diff(angle, float(me["angle"]))
            if abs(err) < 0.055:
                return True, 0
        return False, None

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

    def _guided_action(self):
        """Control an in-flight guided projectile with shared cruise autopilot."""
        shot = self.guided
        if not shot:
            return None
        turn = self.guided_autopilot.choose_turn(shot, self._guided_enemies())
        return 1, turn

    def _missile_path(self, x, y, goal):
        start = self.cell_of(x, y)
        return self._astar(start, goal, set())

    def _try_shield(self, threat_level, engaged):
        me = self.me
        if me.get("item") != "shield" or me.get("fire_latched"):
            return False
        if float(me.get("shield_ticks", 0)) > 0:
            return False
        if float(me.get("item_cooldown_ticks", 0)) > 0:
            return False
        activate = threat_level < 48
        if engaged and not activate:
            mx, my = float(me["x"]), float(me["y"])
            nearest = min(self.enemies,
                          key=lambda e: dist2(mx, my, float(e["x"]), float(e["y"])),
                          default=None)
            if nearest is not None:
                d = dist(mx, my, float(nearest["x"]), float(nearest["y"]))
                line = self.walls.clear(mx, my, float(nearest["x"]),
                                        float(nearest["y"]), self.bullet_radius + 0.5)
                activate = line or d < 250.0
        if activate:
            return True
        return False

    def _try_mine(self, target, distance):
        me = self.me
        if me.get("item") != "mine" or me.get("fire_latched"):
            return False
        if int(me.get("item_charges", 0)) <= 0:
            return False
        if not target or distance > 245:
            return False
        x, y = float(me["x"]), float(me["y"])
        angle = float(me["angle"])
        # Only lay a mine when the pursuer is behind us and the rear point is
        # open; this makes the mine a genuine trap rather than a self hazard.
        tx, ty = float(target["x"]), float(target["y"])
        if cos(angle) * (tx - x) + sin(angle) * (ty - y) > -30:
            return False
        rear = (x - cos(angle) * self.muzzle_offset, y - sin(angle) * self.muzzle_offset)
        if not self.walls.clear(x, y, rear[0], rear[1], 0.0):
            return False
        if dist(rear[0], rear[1], tx, ty) > 230:
            return False
        if self.tick - self.last_mine_place < 13:
            return False
        if float(me.get("item_cooldown_ticks", 0)) > 0:
            return False
        return True

    def _dump_mine(self, target_distance):
        """Spend a remaining mine charge to unlock the cannon again.

        The mine slot blocks ordinary fire.  If an opponent is in front, the
        rear placement is no longer a trap, but holding the charge forever is
        worse than dropping it: the tank would enter a gunfight unable to shoot.
        """
        me = self.me
        if me.get("item") != "mine" or me.get("fire_latched"):
            return False
        if int(me.get("item_charges", 0)) <= 0 or target_distance > 480.0:
            return False
        if float(me.get("item_cooldown_ticks", 0)) > 0:
            return False
        if self.tick - self.last_mine_place < 22:
            return False
        if self.tick - self.mine_hold_since < 30:
            return False
        x, y = float(me["x"]), float(me["y"])
        angle = float(me["angle"])
        rear = (x - cos(angle) * self.muzzle_offset, y - sin(angle) * self.muzzle_offset)
        if not self.walls.clear(x, y, rear[0], rear[1], 0.0):
            return False
        if not self._segment_mine_clear(x, y, rear[0], rear[1], 1.0):
            return False
        return True

    def _try_launch_guided(self, target, distance):
        me = self.me
        if me.get("item") != "guided" or me.get("fire_latched"):
            return False
        if float(me.get("item_cooldown_ticks", 0)) > 0:
            return False
        return self.guided_autopilot.can_launch(
            float(me["x"]), float(me["y"]), float(me["angle"]), self._guided_enemies()
        )

    # ------------------------------------------------------------------
    # High-level mode selection
    # ------------------------------------------------------------------
    def _select_target(self):
        me = self.me
        x, y = float(me["x"]), float(me["y"])
        living = [e for e in self.enemies if float(e.get("shield_ticks", 0)) >= 0]
        if not living:
            return None
        guided_owner = next((int(s.get("owner_id", -1)) for s in self.projectiles
                             if s.get("kind") == "guided"
                             and int(s.get("owner_id", -1)) != self.self_id), -1)
        scored = []
        for enemy in living:
            d = dist(x, y, float(enemy["x"]), float(enemy["y"]))
            cell_d = self.graph_distance(x, y, float(enemy["x"]), float(enemy["y"]))
            shield = float(enemy.get("shield_ticks", 0))
            score = cell_d * 75.0 + d * 0.35 + (220.0 if shield > 0 else 0.0)
            if int(enemy["id"]) == guided_owner:
                # Killing the controller erases its missile immediately.
                score -= 210.0
            if int(enemy["id"]) == self.target_id:
                score -= 90.0
            scored.append((score, enemy))
        scored.sort(key=lambda item: item[0])
        chosen = scored[0][1]
        if self.target_id != int(chosen["id"]):
            self.target_id = int(chosen["id"])
            self.target_lock = self.tick
        return chosen

    def _box_priority(self):
        me = self.me
        if not self.boxes or me.get("item") is not None:
            return None
        x, y = float(me["x"]), float(me["y"])
        best = None
        for box in self.boxes:
            bx, by = float(box["x"]), float(box["y"])
            d = dist(x, y, bx, by)
            life = int(box.get("life_ticks", 0))
            if life <= 25 and d > 260:
                continue
            kind = box.get("kind")
            value = {"laser": 210.0, "shield": 230.0, "burst": 205.0, "guided": 190.0}.get(kind, 150.0)
            # Do not suicide into a contested crate when an enemy is much closer.
            closest_enemy = min((dist(float(e["x"]), float(e["y"]), bx, by) for e in self.enemies),
                                default=INF)
            score = d - value * 0.55 + (160.0 if closest_enemy + 35 < d else 0.0)
            if best is None or score < best[0]:
                best = (score, box, d)
        return best

    def decide(self):
        me = self.me
        fire_paths, threat = self.threat_scan()
        x, y = float(me["x"]), float(me["y"])
        angle = float(me["angle"])
        time_left = self.round_ticks - self.tick
        enemy_dist = min((dist(x, y, float(e["x"]), float(e["y"])) for e in self.enemies), default=INF)
        target = self._select_target()
        target_dist = dist(x, y, float(target["x"]), float(target["y"])) if target else INF

        # 1. Unavoidable incoming fire: emergency translation beats every
        #    offensive objective.  A held shield is spent only if no kinematic
        #    escape exists.
        if self._immediate_threat(fire_paths):
            dodge = self.choose_dodge(fire_paths)
            if dodge is None:
                dodge = (0, 0)
            move, turn = dodge
            # A held shield is worth spending on any incoming shot that is
            # already inside the reaction window; a charge is cheaper than a
            # guaranteed elimination.
            if self._try_shield(threat, True):
                return self._finish(move, turn, True, self._guided_action())
            # Do not let a long bullet-dance turn into a no-damage stalemate:
            # if this exact dodge pose can also land a protective counter-shot,
            # take it.  A mine charge is the next-best trigger use: placing it
            # while evading eventually frees the cannon instead of leaving the
            # tank unarmed for the entire exchange.
            fire = self._counterfire(move, turn)
            return self._finish(move, turn, fire, self._guided_action())
        if threat < 10 and self._try_shield(threat, True):
            return self._finish(0, 0, True, self._guided_action())

        # 2. Laser is an instant, unavoidable finisher.  Take the shot before
        #    ordinary navigation can waste the one charge.
        if me.get("item") == "laser":
            laser = self._laser_action()
            if laser is not None:
                return self._finish(laser["move"], laser["turn"], laser["fire"], None)
            # No line yet: reposition toward the nearest target while keeping
            # the charge.  A laser held at the end of the round is worthless.
            if target is not None and target_dist < 620:
                mv = self._combat_move(target, target_dist)
                return self._finish(mv[0], mv[1], False, None)

        # 3. Guided projectile piloting is independent from the hull.
        missile = self._guided_action()
        if missile is not None:
            # While the missile flies the trigger is locked; drive to cover or
            # toward a crate, but never press fire.
            goal = self._box_priority()
            if goal is not None:
                bx, by = float(goal[1]["x"]), float(goal[1]["y"])
                wx, wy = self._route_target((bx, by))
                mv = self.move_towards(wx, wy, 6.0)
            elif target is not None:
                mv = self._combat_move(target, target_dist)
            else:
                mv = (0, 0)
            return self._finish(mv[0], mv[1], False, missile)

        engaged = target is not None and target_dist < 560
        if self._try_shield(threat, engaged):
            return self._finish(0, 0, True, None)

        # 4. Guided launch from a safe angle; it is a chasing, cover-ignoring
        #    weapon and is especially good at breaking a stalemate.
        if me.get("item") == "guided" and self._try_launch_guided(target, target_dist):
            launch_t = self.guided_autopilot.launch_turn(
                float(me["x"]), float(me["y"]), float(me["angle"]), self._guided_enemies()
            )
            return self._finish(0, 0, True, (1, launch_t))

        # 5. Burst item is handled by the shared burst adapter.
        if me.get("item") == "burst":
            pass

        # 6. Crate economy.  With an item already in hand a crate is only a
        #    destination after the item is spent, so this check is intentionally
        #    below immediate combat tools.
        goal = self._box_priority()
        if goal is not None:
            _, box, box_d = goal
            # If a duel is already at knife range, do not turn our back on it.
            if not (engaged and target_dist < 150) or box_d < target_dist:
                bx, by = float(box["x"]), float(box["y"])
                wx, wy = self._route_target((bx, by))
                mv = self.move_towards(wx, wy, 3.0)
                fire, turn = self._bullet_fire(mv[0], allow_bank=(mv[0] == 0))
                if fire and turn is not None:
                    return self._finish(mv[0], turn, True, None)
                return self._finish(mv[0], mv[1], False, None)

        # 7. Combat / hunt.
        if target is not None:
            line = self.walls.clear(x, y, float(target["x"]), float(target["y"]),
                                    self.bullet_radius + 0.5)
            # Bullet line of sight is not tank line of sight.  A hull facing a
            # wall corner can shoot over it geometrically while being unable to
            # drive forward; treating that as a combat stance deadlocks the
            # tank.  Use the grid route whenever the body is blocked.
            blocked_ahead = self._wall_ahead(angle, 30.0)
            if line and (not blocked_ahead or target_dist < 105):
                # LOS at a corner can flicker on and off every few ticks as
                # the hull turns.  Committing briefly to the aim prevents the
                # classic "start turning / lose LOS / route away / repeat"
                # oscillation.
                self.los_until = self.tick + 28
                self.los_target_id = int(target["id"])
            committed = (self.tick < self.los_until
                         and self.los_target_id == int(target["id"])
                         and target_dist < 400)
            if (line or committed) and (not blocked_ahead or target_dist < 105):
                mv = self._combat_move(target, target_dist)
            else:
                wx, wy = self._route_target((float(target["x"]), float(target["y"])))
                mv = self.move_towards(wx, wy, 4.0)
            fire, aim_turn = self._bullet_fire(mv[0], allow_bank=(mv[0] == 0))
            if fire:
                if aim_turn is not None:
                    return self._finish(mv[0], aim_turn, True, None)
                return self._finish(mv[0], mv[1], True, None)
            if aim_turn is not None and abs(aim_turn) > 0:
                # Aim-only correction when the hull is deliberately stationary.
                if mv[0] == 0:
                    mv = (0, aim_turn)
            return self._finish(mv[0], mv[1], False, None)

        return self._finish(0, 0, False, None)

    def _finish(self, move, turn, fire, missile):
        # Never press the trigger into a latched state; the observation tells us
        # the referee would ignore it and waste a response.
        if fire and self.me is not None and self.me.get("fire_latched"):
            fire = False
        # Final kinematic guard against remembered mines and the full residual
        # paths of our own ricochets.  Path smoothing and reactive dodges can
        # both propose a step across a hazard that is not a wall; this overlay
        # is the last line of defence.  If it changes the controls the shot is
        # cancelled because the muzzle heading moves.
        if self.me is not None and (self.mine_memory or self.own_bullet_segments):
            def hazard(x, y):
                return min(self._mine_clearance(x, y),
                           self._own_path_clearance(x, y))
            pose = self._simulate_controls(int(move), int(turn), 1)[0]
            clearance = hazard(pose[0], pose[1])
            if clearance < 3.0:
                best = (clearance, int(move), int(turn))
                for alt_move in (-1, 0, 1):
                    for alt_turn in (-1, 0, 1):
                        alt = self._simulate_controls(alt_move, alt_turn, 1)[0]
                        alt_clearance = hazard(alt[0], alt[1])
                        if alt_clearance > best[0] + 0.01:
                            best = (alt_clearance, alt_move, alt_turn)
                if (best[1], best[2]) != (int(move), int(turn)):
                    move, turn, fire = best[1], best[2], False
        if missile is None:
            missile = (0, 0)
        self.last_controls = (int(move), int(turn))
        return {"move": int(move), "turn": int(turn), "fire": bool(fire),
                "hold_ticks": 1, "missile_move": int(missile[0]),
                "missile_turn": int(missile[1])}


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


def build(initial, rng):
    return _SharedBufferEvader(initial, Strategy(initial, rng))


def main():
    if serve is None:
        raise SystemExit("TankArena SDK is not available")
    serve(build)


if __name__ == "__main__":
    main()
