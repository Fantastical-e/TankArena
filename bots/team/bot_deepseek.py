'''DeepSeek TankArena strategy for ruleset v0.17.

A self-contained autonomous tank bot built around exact continuous ricochet
prediction, short-horizon evasive planning, grid navigation, power-up racing
and active dueling.  The same file is used for the individual and team seats;
team membership is derived from the init message.
'''
from __future__ import annotations

import heapq
import sys
import time
from collections import deque
from math import atan2, cos, hypot, pi, sin, sqrt, tau

try:
    from tankarena_geometry import reflect_velocity, sweep_circle
except Exception:
    reflect_velocity = None
    sweep_circle = None
try:
    from tankarena_sdk import serve
except Exception:
    serve = None

EPS = 1e-8
INF = float('inf')
TAU = 2.0 * pi
H_SAFE = 26
PRED_CAP = 36
SHOT_HORIZON = 90
SELF_HORIZON = 28


def clamp(value, low, high):
    return low if value < low else high if value > high else value


def wrap_angle(angle):
    angle = (angle + pi) % TAU - pi
    return pi if angle == -pi else angle


def seg_point_dist(ax, ay, bx, by, px, py):
    dx = bx - ax
    dy = by - ay
    length2 = dx * dx + dy * dy
    if length2 <= EPS:
        return hypot(px - ax, py - ay)
    t = ((px - ax) * dx + (py - ay) * dy) / length2
    if t < 0.0:
        t = 0.0
    elif t > 1.0:
        t = 1.0
    return hypot(px - (ax + t * dx), py - (ay + t * dy))


class FastWalls:
    '''Axis-aligned wall rectangles with a uniform-grid candidate index.'''

    def __init__(self, segments, width, arena_width, arena_height, cell):
        half = width * 0.5
        rects = []
        for x1, y1, x2, y2 in segments:
            rects.append((min(x1, x2) - half, min(y1, y2) - half,
                          max(x1, x2) + half, max(y1, y2) + half))
        self.rects = rects
        self.cell = float(cell)
        self.cols = max(1, int(round(arena_width / cell)))
        self.rows = max(1, int(round(arena_height / cell)))
        buckets = [[] for _ in range(self.cols * self.rows)]
        for idx, (l, t, r, b) in enumerate(rects):
            c0 = max(0, min(self.cols - 1, int(l / cell)))
            c1 = max(0, min(self.cols - 1, int((r - 1e-9) / cell)))
            r0 = max(0, min(self.rows - 1, int(t / cell)))
            r1 = max(0, min(self.rows - 1, int((b - 1e-9) / cell)))
            for rr in range(r0, r1 + 1):
                base = rr * self.cols
                for cc in range(c0, c1 + 1):
                    buckets[base + cc].append(idx)
        self.buckets = buckets
        self.marks = [0] * len(rects)
        self.stamp = 0

    def _gather(self, min_x, min_y, max_x, max_y):
        cell = self.cell
        c0 = int(min_x / cell)
        c1 = int(max_x / cell)
        r0 = int(min_y / cell)
        r1 = int(max_y / cell)
        cols = self.cols
        rows = self.rows
        if c0 < 0:
            c0 = 0
        elif c0 >= cols:
            c0 = cols - 1
        if c1 < 0:
            c1 = 0
        elif c1 >= cols:
            c1 = cols - 1
        if r0 < 0:
            r0 = 0
        elif r0 >= rows:
            r0 = rows - 1
        if r1 < 0:
            r1 = 0
        elif r1 >= rows:
            r1 = rows - 1
        if c0 > c1 or r0 > r1:
            return []
        self.stamp += 1
        if self.stamp > 1000000000:
            self.marks = [0] * len(self.marks)
            self.stamp = 1
        st = self.stamp
        marks = self.marks
        buckets = self.buckets
        cols = self.cols
        out = []
        for rr in range(r0, r1 + 1):
            base = rr * cols
            for cc in range(c0, c1 + 1):
                for idx in buckets[base + cc]:
                    if marks[idx] != st:
                        marks[idx] = st
                        out.append(idx)
        return out

    def sweep(self, x, y, dx, dy, radius=0.0):
        '''Mirror tankarena_geometry.Walls.sweep with an accelerated candidate set.'''
        if dx * dx + dy * dy <= EPS * EPS:
            return None
        if x <= x + dx:
            rx0, rx1 = x, x + dx
        else:
            rx0, rx1 = x + dx, x
        if y <= y + dy:
            ry0, ry1 = y, y + dy
        else:
            ry0, ry1 = y + dy, y
        cand = self._gather(rx0 - radius - EPS, ry0 - radius - EPS,
                            rx1 + radius + EPS, ry1 + radius + EPS)
        if not cand:
            return None
        best = INF
        normals = []

        def add(tt, nx, ny):
            nonlocal best, normals
            if tt < best - EPS:
                best = tt
                normals = [(nx, ny)]
            elif abs(tt - best) <= EPS:
                if tt < best:
                    best = tt
                if (nx, ny) not in normals:
                    normals.append((nx, ny))

        rects = self.rects
        for idx in cand:
            l, t, r, b = rects[idx]
            if (rx0 > r + radius + EPS or rx1 < l - radius - EPS or
                    ry0 > b + radius + EPS or ry1 < t - radius - EPS):
                continue
            if radius:
                if abs(dx) > EPS:
                    face = l - radius if dx > 0 else r + radius
                    tt = (face - x) / dx
                    if -EPS <= tt <= 1.0 + EPS and t - EPS <= y + tt * dy <= b + EPS:
                        add(tt, -1.0 if dx > 0 else 1.0, 0.0)
                if abs(dy) > EPS:
                    face = t - radius if dy > 0 else b + radius
                    tt = (face - y) / dy
                    if -EPS <= tt <= 1.0 + EPS and l - EPS <= x + tt * dx <= r + EPS:
                        add(tt, 0.0, -1.0 if dy > 0 else 1.0)
                for cx, sx in ((l, -1.0), (r, 1.0)):
                    for cy, sy in ((t, -1.0), (b, 1.0)):
                        tt = sweep_circle(x, y, dx, dy, cx, cy, radius, overlap=False)
                        if tt is None:
                            continue
                        nx = x + tt * dx - cx
                        ny = y + tt * dy - cy
                        if sx * nx < -EPS or sy * ny < -EPS or nx * dx + ny * dy >= -EPS:
                            continue
                        length = hypot(nx, ny)
                        if length > EPS:
                            add(tt, nx / length, ny / length)
            else:
                if ((abs(dx) <= EPS and not (l + EPS < x < r - EPS)) or
                        (abs(dy) <= EPS and not (t + EPS < y < b - EPS))):
                    continue
                if abs(dx) <= EPS:
                    near_x, far_x = -INF, INF
                elif dx < 0:
                    near_x, far_x = (r - x) / dx, (l - x) / dx
                else:
                    near_x, far_x = (l - x) / dx, (r - x) / dx
                if abs(dy) <= EPS:
                    near_y, far_y = -INF, INF
                elif dy < 0:
                    near_y, far_y = (b - y) / dy, (t - y) / dy
                else:
                    near_y, far_y = (t - y) / dy, (b - y) / dy
                enter = near_x if near_x > near_y else near_y
                exit_ = far_x if far_x < far_y else far_y
                if not (-EPS <= enter <= 1.0 + EPS) or exit_ <= enter + EPS:
                    continue
                if abs(enter - near_x) <= EPS:
                    add(enter, -1.0 if dx > 0 else 1.0, 0.0)
                if abs(enter - near_y) <= EPS:
                    add(enter, 0.0, -1.0 if dy > 0 else 1.0)
        if not normals:
            return None
        if best < 0.0:
            best = 0.0
        elif best > 1.0:
            best = 1.0
        return best, tuple(normals)

    def contains(self, x, y, radius=0.0):
        pad = radius if radius > 0 else 0.0
        cand = self._gather(x - pad - EPS, y - pad - EPS, x + pad + EPS, y + pad + EPS)
        for idx in cand:
            l, t, r, b = self.rects[idx]
            if l + EPS < x < r - EPS and t + EPS < y < b - EPS:
                return True
            if radius > EPS:
                dx = l - x if x < l else (x - r if x > r else 0.0)
                dy = t - y if y < t else (y - b if y > b else 0.0)
                if dx * dx + dy * dy < (radius - EPS) ** 2:
                    return True
        return False

    def clear(self, x, y, target_x, target_y, radius=0.0):
        return not (self.contains(x, y, radius) or
                    self.contains(target_x, target_y, radius) or
                    self.sweep(x, y, target_x - x, target_y - y, radius) is not None)


def build_grid(walls, cols, rows, cell):
    n = cols * rows
    centers = [((c % cols + 0.5) * cell, (c // cols + 0.5) * cell) for c in range(n)]
    adj = [[] for _ in range(n)]
    for c in range(n):
        col = c % cols
        row = c // cols
        x, y = centers[c]
        if col + 1 < cols and walls.clear(x, y, x + cell, y, 0.0):
            adj[c].append(c + 1)
            adj[c + 1].append(c)
        if row + 1 < rows and walls.clear(x, y, x, y + cell, 0.0):
            adj[c].append(c + cols)
            adj[c + cols].append(c)
    dist = []
    for src in range(n):
        row = [-1] * n
        row[src] = 0
        queue = deque([src])
        while queue:
            u = queue.popleft()
            du = row[u] + 1
            for v in adj[u]:
                if row[v] < 0:
                    row[v] = du
                    queue.append(v)
        dist.append(row)
    return centers, adj, dist


class Strategy:
    def __init__(self, initial, rng):
        self.self_id = int(initial.get('self_id', 0))
        self.rng = rng
        arena = initial.get('arena') or {}
        rules = initial.get('rules') or {}
        self.width = float(arena.get('width', 1120))
        self.height = float(arena.get('height', 640))
        self.cell = float(arena.get('cell_size', 80))
        self.wall_width = float(arena.get('wall_width', 6))
        self.walls = FastWalls(arena.get('walls', []), self.wall_width,
                               self.width, self.height, self.cell)
        self.cols = max(1, int(round(self.width / self.cell)))
        self.rows = max(1, int(round(self.height / self.cell)))
        self.tps = float(rules.get('ticks_per_second', 60))
        self.dt = 1.0 / self.tps
        self.round_ticks = int(rules.get('round_limit_ticks', 10800))
        self.finish_buffer = int(rules.get('finish_buffer_ticks', 60))
        self.powerups_enabled = bool(rules.get('powerups_enabled', True))
        tank = rules.get('tank') or {}
        bullet = rules.get('bullet') or {}
        power = rules.get('powerups') or {}
        self.tank_r = float(tank.get('radius', 14))
        self.muzzle_offset = float(tank.get('muzzle_offset', 19))
        self.forward_speed = float(tank.get('forward_speed', 205))
        self.reverse_speed = float(tank.get('reverse_speed', 205))
        self.turn_speed = float(tank.get('turn_speed', 6.2))
        self.turn_step = self.turn_speed * self.dt
        self.bullet_r = float(bullet.get('radius', 2.0))
        self.bullet_speed = float(bullet.get('speed', 360))
        self.bullet_life = int(bullet.get('life_ticks', 360))
        self.bullet_bounces = int(bullet.get('max_bounces', 12))
        self.laser_bounces = int(power.get('laser_max_bounces', 12))
        self.mag_size = int(bullet.get('magazine_size', 8))
        self.burst_r = float(power.get('burst_radius', 4.0))
        self.burst_speed = float(power.get('burst_speed', 290))
        self.burst_life = int(power.get('burst_life_ticks', 108))
        self.burst_bounces = int(power.get('burst_max_bounces', 8))
        self.frag_count = int(power.get('burst_frag_count', 16))
        self.frag_r = float(power.get('burst_frag_radius', 1.5))
        self.frag_speed = float(power.get('burst_frag_speed', 460))
        self.frag_life = int(power.get('burst_frag_life_ticks', 45))
        self.frag_bounces = int(power.get('burst_frag_max_bounces', 3))
        self.guided_speed = float(power.get('guided_speed', 240))
        self.guided_turn = float(power.get('guided_turn_speed', 9.9))
        self.guided_life = int(power.get('guided_life_ticks', 270))
        self.shield_life = int(power.get('shield_life_ticks', 390))
        self.box_life = int(power.get('box_life_ticks', 720))
        self.box_r = float(power.get('box_radius', 6))
        self.box_interval = int(power.get('box_interval_ticks', 600))
        self.box_interval_max = int(power.get('box_interval_max_ticks', 840))
        self.teams = initial.get('teams')
        self.team_map = None
        self.team_id = None
        if isinstance(self.teams, (list, tuple)):
            self.team_map = {i: team for i, team in enumerate(self.teams)}
            if 0 <= self.self_id < len(self.teams):
                self.team_id = self.teams[self.self_id]
        elif isinstance(self.teams, dict):
            self.team_map = {int(k): v for k, v in self.teams.items()}
            self.team_id = self.team_map.get(self.self_id)
        self.centers, self.adj, self.dist = build_grid(self.walls, self.cols, self.rows, self.cell)
        self.cell_n = len(self.centers)
        self.tick = -1
        self.time_left = self.round_ticks
        self.me = None
        self.enemies = []
        self.allies = []
        self.tanks = []
        self.projectiles = []
        self.boxes = []
        self.guided = None
        self.own_burst = None
        self.my_team = None
        self.box_seen = {}
        self.box_commit = None
        self.enemy_guess = {}
        self.last_move = 0
        self.last_turn = 0
        self.item_prev = None
        self.item_ticks = 0
        self.position_history = []
        self.last_controls = (0, 0)
        self.error_count = 0
        self.decisions = 0
        self.latency_sum = 0.0
        self.latency_max = 0.0
        self.burst_launch_tick = -1000
        self.retreating = False
        self.retreat_cell = None
        self.retreat_until = 0
        self.survive_cell = None
        self.survive_until = 0

    # ------------------------------------------------------------------
    # Observation maintenance
    # ------------------------------------------------------------------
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

    def _is_ally(self, tank):
        if self.team_map is not None:
            tid = int(tank.get('id', -1))
            if tid in self.team_map and self.self_id in self.team_map:
                return self.team_map[tid] == self.team_map[self.self_id]
            return False
        if self.my_team is None:
            return False
        return tank.get('team') == self.my_team

    def _is_ally_id(self, seat):
        try:
            seat = int(seat)
        except Exception:
            return False
        if self.team_map is not None and self.self_id in self.team_map:
            return self.team_map.get(seat) == self.team_map.get(self.self_id)
        if self.my_team is None:
            return False
        for tank in self.tanks:
            if int(tank.get('id', -1)) == seat:
                return tank.get('team') == self.my_team
        return False

    def _update_boxes(self):
        current = {}
        for box in self.boxes:
            current[int(box.get('id', -1))] = box
        for bid, prev in self.box_seen.items():
            if bid in current:
                continue
            try:
                life = int(prev.get('life_ticks', 0))
            except Exception:
                life = 0
            if life <= 3:
                continue
            kind = prev.get('kind')
            bx = float(prev.get('x', 0.0))
            by = float(prev.get('y', 0.0))
            if self.me is not None and self.me.get('item') == kind:
                if hypot(float(self.me.get('x', 0.0)) - bx, float(self.me.get('y', 0.0)) - by) <= 42.0:
                    continue
            for e in self.enemies:
                if hypot(float(e.get('x', 0.0)) - bx, float(e.get('y', 0.0)) - by) <= 34.0:
                    self.enemy_guess[int(e.get('id', -1))] = (kind, self.tick)
                    break
        self.box_seen = current

    def _observe(self, obs):
        self.tick = int(obs.get('tick', self.tick + 1))
        self.time_left = int(obs.get('time_left_ticks', max(0, self.round_ticks - self.tick)))
        tanks = obs.get('tanks') or []
        self.me = None
        for tank in tanks:
            if int(tank.get('id', -1)) == self.self_id:
                self.me = tank
                break
        if self.me is None:
            return False
        self.my_team = self.me.get('team')
        if self.team_map is not None and self.self_id in self.team_map:
            self.my_team = self.team_map[self.self_id]
        self.enemies = []
        self.allies = []
        for tank in tanks:
            if int(tank.get('id', -1)) == self.self_id:
                continue
            if self._is_ally(tank):
                self.allies.append(tank)
            else:
                self.enemies.append(tank)
        self.tanks = tanks
        self.projectiles = list(obs.get('projectiles') or [])
        self.boxes = list(obs.get('boxes') or [])
        self.guided = obs.get('guided_projectile')
        self.own_burst = obs.get('burst_projectile')
        if self.guided is not None and int(self.guided.get('owner_id', self.self_id)) != self.self_id:
            self.guided = None
        if self.own_burst is not None and int(self.own_burst.get('owner_id', self.self_id)) != self.self_id:
            self.own_burst = None
        self._update_boxes()
        for shot in self.projectiles:
            kind = shot.get('kind')
            owner = int(shot.get('owner_id', -1))
            if owner != self.self_id and kind == 'guided':
                self.enemy_guess[owner] = ('guided', self.tick)
        for enemy in self.enemies:
            if int(enemy.get('shield_ticks', 0)) > 0:
                self.enemy_guess[int(enemy.get('id', -1))] = ('shield', self.tick)
        item = self.me.get('item')
        if item is not None and item == self.item_prev:
            self.item_ticks += 1
        else:
            self.item_ticks = 0
        self.item_prev = item
        alive_ids = {int(e.get('id', -1)) for e in self.enemies}
        for eid in list(self.enemy_guess.keys()):
            if eid not in alive_ids:
                del self.enemy_guess[eid]
        self.position_history.append((float(self.me.get('x', 0.0)), float(self.me.get('y', 0.0))))
        if len(self.position_history) > 48:
            self.position_history.pop(0)
        return True

    # ------------------------------------------------------------------
    # Geometry and prediction helpers
    # ------------------------------------------------------------------
    def _muzzle(self, x, y, angle, radius):
        mx = x + cos(angle) * self.muzzle_offset
        my = y + sin(angle) * self.muzzle_offset
        if self.walls.clear(x, y, mx, my, radius):
            return mx, my
        return None

    def _aim_angle(self, x, y, attack):
        ex = attack['ex'] + attack['vx'] * self.dt
        ey = attack['ey'] + attack['vy'] * self.dt
        speed = attack['speed']
        if speed is None:
            return atan2(ey - y, ex - x)
        t = 0.0
        for _ in range(4):
            px = ex + attack['vx'] * t
            py = ey + attack['vy'] * t
            t = hypot(px - x, py - y) / speed
        if t > 1.3:
            t = 1.3
        px = ex + attack['vx'] * t
        py = ey + attack['vy'] * t
        return atan2(py - y, px - x)

    def _aim_target(self, target):
        ex = float(target.get('x', 0.0))
        ey = float(target.get('y', 0.0))
        tvx = float(target.get('vx', 0.0))
        tvy = float(target.get('vy', 0.0))
        item = self.me.get('item') if self.me is not None else None
        if item == 'laser':
            aim_speed = None
        elif item == 'burst':
            aim_speed = self.burst_speed
        elif item == 'guided':
            aim_speed = self.guided_speed
        else:
            aim_speed = self.bullet_speed
        if int(self.me.get('shield_ticks', 0)) > 0:
            ideal = 150.0
        elif int(target.get('shield_ticks', 0)) > 0:
            ideal = 330.0
        elif item == 'laser':
            ideal = 190.0
        elif len(self.enemies) >= 3:
            ideal = 245.0
        else:
            ideal = 215.0
        return {'ex': ex, 'ey': ey, 'vx': tvx, 'vy': tvy,
                'speed': aim_speed, 'ideal': ideal, 'target': target}

    def _select_target(self):
        if not self.enemies:
            return None
        x = float(self.me.get('x', 0.0))
        y = float(self.me.get('y', 0.0))
        my_cell = self._cell_of(x, y)
        best = None
        best_score = None
        for enemy in self.enemies:
            ex = float(enemy.get('x', 0.0))
            ey = float(enemy.get('y', 0.0))
            ecell = self._cell_of(ex, ey)
            gd = self.dist[my_cell][ecell]
            if gd < 0:
                gd = 99
            eu = hypot(ex - x, ey - y)
            los = self.walls.clear(x, y, ex, ey, 0.0)
            shield = int(enemy.get('shield_ticks', 0)) > 0
            score = gd + eu * 0.002
            if los:
                score -= 1.6
            if shield:
                score += 2.5
            if best_score is None or score < best_score:
                best_score = score
                best = enemy
        return best

    def _choose_box(self):
        if not self.powerups_enabled or not self.boxes:
            self.box_commit = None
            return None
        if self.me.get('item') is not None or self.guided is not None or self.own_burst is not None:
            self.box_commit = None
            return None
        if self.box_commit is not None:
            for box in self.boxes:
                if int(box.get('id', -1)) == self.box_commit:
                    return box
            self.box_commit = None
        x = float(self.me.get('x', 0.0))
        y = float(self.me.get('y', 0.0))
        my_cell = self._cell_of(x, y)
        best = None
        best_score = None
        for box in self.boxes:
            bx = float(box.get('x', 0.0))
            by = float(box.get('y', 0.0))
            bcell = self._cell_of(bx, by)
            dmy = self.dist[my_cell][bcell]
            if dmy < 0:
                continue
            try:
                life = int(box.get('life_ticks', 0))
            except Exception:
                life = 0
            eta = dmy * (self.cell / self.forward_speed) * self.tps * 1.15 + 10.0
            if eta > life + 15:
                continue
            enemy_min = 99
            for enemy in self.enemies:
                ecell = self._cell_of(float(enemy.get('x', 0.0)), float(enemy.get('y', 0.0)))
                d = self.dist[ecell][bcell]
                if d >= 0 and d < enemy_min:
                    enemy_min = d
            if enemy_min < dmy - 3.5:
                continue
            concede = False
            for ally in self.allies:
                if ally.get('item') is not None:
                    continue
                acell = self._cell_of(float(ally.get('x', 0.0)), float(ally.get('y', 0.0)))
                da = self.dist[acell][bcell]
                if da >= 0 and da <= dmy - 2 and da <= enemy_min + 1:
                    concede = True
                    break
            if concede:
                continue
            score = dmy - enemy_min * 0.15
            if best_score is None or score < best_score:
                best_score = score
                best = box
        if best is not None:
            self.box_commit = int(best.get('id', -1))
        return best

    def _enemy_threat_near(self, x, y, limit=430.0):
        for enemy in self.enemies:
            ex = float(enemy.get('x', 0.0))
            ey = float(enemy.get('y', 0.0))
            d = hypot(ex - x, ey - y)
            if d < 260.0:
                return True
            if d < limit and self.walls.clear(x, y, ex, ey, 0.0):
                return True
        return False

    def _choose_retreat_cell(self):
        x = float(self.me.get('x', 0.0))
        y = float(self.me.get('y', 0.0))
        my_cell = self._cell_of(x, y)
        enemy_cells = [self._cell_of(float(e.get('x', 0.0)), float(e.get('y', 0.0)))
                       for e in self.enemies]
        if not enemy_cells:
            return None
        best = None
        best_score = None
        for cell in range(self.cell_n):
            if cell == my_cell:
                continue
            dme = self.dist[my_cell][cell]
            if dme < 0:
                continue
            nearest = 99
            for ec in enemy_cells:
                d = self.dist[cell][ec]
                if 0 <= d < nearest:
                    nearest = d
            if nearest == 99:
                continue
            score = nearest * 1.0 - dme * 0.18
            degree = len(self.adj[cell])
            if degree <= 1:
                score -= 1.0
            elif degree >= 3:
                score += 0.3
            if best_score is None or score > best_score:
                best_score = score
                best = cell
        return best

    def _waypoint_from(self, x, y, gx, gy):
        u = self._cell_of(x, y)
        g = self._cell_of(gx, gy)
        if u == g:
            return gx, gy
        row = self.dist[u]
        if row[g] < 0:
            return gx, gy
        best_v = None
        best_d = 10 ** 9
        for v in self.adj[u]:
            d = self.dist[v][g]
            if d >= 0 and d < best_d:
                best_d = d
                best_v = v
        if best_v is None:
            return gx, gy
        return self.centers[best_v]

    def _waypoint_for(self, gx, gy):
        x = float(self.me.get('x', 0.0))
        y = float(self.me.get('y', 0.0))
        return self._waypoint_from(x, y, gx, gy)

    def _path_centers(self, x, y, gx, gy, limit=3):
        u = self._cell_of(x, y)
        g = self._cell_of(gx, gy)
        out = []
        for _ in range(limit):
            if u == g:
                break
            row = self.dist[u]
            if row[g] < 0:
                break
            best_v = None
            best_d = 10 ** 9
            for v in self.adj[u]:
                d = self.dist[v][g]
                if d >= 0 and d < best_d:
                    best_d = d
                    best_v = v
            if best_v is None:
                break
            out.append(self.centers[best_v])
            u = best_v
        if u == g:
            out.append((gx, gy))
        return out

    def _rollout_constant(self, x, y, angle, move, turn, horizon):
        poses = []
        first_angle = angle
        if move > 0:
            speed = self.forward_speed
        elif move < 0:
            speed = -self.reverse_speed
        else:
            speed = 0.0
        for k in range(horizon):
            angle = angle + turn * self.turn_step
            if k == 0:
                first_angle = angle
            if speed != 0.0:
                dx = cos(angle) * speed * self.dt
                dy = sin(angle) * speed * self.dt
                wall = self.walls.sweep(x, y, dx, dy, self.tank_r)
                frac = wall[0] if wall is not None else 1.0
                x += dx * frac
                y += dy * frac
            poses.append((x, y))
        return poses, first_angle

    def _objective(self, mode, goal_xy, attack, base_move, base_turn,
                   x0, y0, nx, ny, nangle, move, turn):
        score = 0.0
        if move == base_move:
            score += 0.55
        elif base_move != 0 and move == -base_move:
            score -= 0.35
        if turn == base_turn:
            score += 0.55
        elif base_turn != 0 and turn == -base_turn:
            score -= 0.45
        if move > 0:
            expected = self.forward_speed * self.dt
        elif move < 0:
            expected = self.reverse_speed * self.dt
        else:
            expected = 0.0
        moved = hypot(nx - x0, ny - y0)
        if move != 0 and moved < expected * 0.35:
            score -= 0.90
        if move == self.last_move and turn == self.last_turn:
            score += 0.02
        if (mode == 'box' or mode == 'travel' or mode == 'retreat' or mode == 'opening') and goal_xy is not None:
            wx, wy = goal_xy
            d0 = hypot(wx - x0, wy - y0)
            d1 = hypot(wx - nx, wy - ny)
            score += (d0 - d1) * 0.18
        elif mode == 'attack' and attack is not None:
            aim = self._aim_angle(nx, ny, attack)
            score += cos(wrap_angle(aim - nangle)) * 0.70
            tex = attack['ex'] + attack['vx'] * self.dt
            tey = attack['ey'] + attack['vy'] * self.dt
            dist = hypot(tex - nx, tey - ny)
            score -= abs(dist - attack['ideal']) * 0.003
        return score

    # ------------------------------------------------------------------
    # Projectile forecasting and short-horizon safety
    # ------------------------------------------------------------------
    def _predict_projectiles(self, horizon):
        me = self.me
        mx = float(me.get('x', 0.0))
        my = float(me.get('y', 0.0))
        out = []
        for shot in self.projectiles:
            kind = shot.get('kind', 'bullet')
            owner = int(shot.get('owner_id', -1))
            if kind == 'guided' and owner == self.self_id:
                continue
            x = float(shot.get('x', 0.0))
            y = float(shot.get('y', 0.0))
            vx = float(shot.get('vx', 0.0))
            vy = float(shot.get('vy', 0.0))
            if kind == 'bullet':
                radius = self.bullet_r
                max_b = self.bullet_bounces
                speed = self.bullet_speed
            elif kind == 'frag':
                radius = self.frag_r
                max_b = self.frag_bounces
                speed = self.frag_speed
            elif kind == 'burst':
                radius = self.burst_r
                max_b = self.burst_bounces
                speed = self.burst_speed
            elif kind == 'guided':
                radius = self.bullet_r
                max_b = 0
                speed = self.guided_speed
            else:
                continue
            try:
                life = int(shot.get('life_ticks', 1))
                bounces = int(shot.get('bounces', 0))
            except Exception:
                continue
            reach = (speed + self.forward_speed) * self.dt * horizon + self.tank_r + radius + 70.0
            if hypot(x - mx, y - my) > reach:
                continue
            gx0, gy0 = x, y
            gvx0, gvy0 = vx, vy
            glife = life
            gang0 = shot.get('angle')
            if gang0 is None:
                gang0 = atan2(vy, vx) if (vx or vy) else 0.0
            else:
                gang0 = float(gang0)
            segs = []
            positions = []
            for _ in range(horizon):
                if life <= 0:
                    break
                x0, y0 = x, y
                b_start = bounces
                rem = self.dt
                expired = False
                while rem > 1e-12:
                    dx = vx * rem
                    dy = vy * rem
                    wall = self.walls.sweep(x, y, dx, dy, radius)
                    frac = wall[0] if wall is not None else 1.0
                    x += dx * frac
                    y += dy * frac
                    if wall is None:
                        rem = 0.0
                        break
                    rem *= (1.0 - frac)
                    if bounces >= max_b:
                        expired = True
                        rem = 0.0
                        break
                    vx, vy = reflect_velocity(vx, vy, wall[1])
                    bounces += 1
                    if rem <= 1e-12:
                        break
                life -= 1
                if kind == 'guided' and owner == self.self_id:
                    allowed = False
                elif kind == 'frag':
                    allowed = True
                elif owner == self.self_id and kind in ('bullet', 'burst'):
                    allowed = b_start > 0
                else:
                    allowed = True
                segs.append((x0, y0, x, y, allowed))
                positions.append((x, y))
                if expired or life <= 0:
                    break
            out.append((radius, kind, owner, segs, positions))
            if kind == 'guided' and owner != self.self_id and not self._is_ally_id(owner):
                x = gx0
                y = gy0
                ang = gang0
                life2 = glife
                psegs = []
                ppos = []
                turn_step = self.guided_turn * self.dt
                for _ in range(horizon):
                    if life2 <= 0:
                        break
                    desired = atan2(my - y, mx - x)
                    err = wrap_angle(desired - ang)
                    if err > turn_step:
                        ang += turn_step
                    elif err < -turn_step:
                        ang -= turn_step
                    else:
                        ang += err
                    px0, py0 = x, y
                    dx = cos(ang) * self.guided_speed * self.dt
                    dy = sin(ang) * self.guided_speed * self.dt
                    wall = self.walls.sweep(x, y, dx, dy, radius)
                    frac = wall[0] if wall is not None else 1.0
                    x += dx * frac
                    y += dy * frac
                    life2 -= 1
                    psegs.append((px0, py0, x, y, True))
                    ppos.append((x, y))
                    if wall is not None:
                        break
                out.append((radius, 'guided', owner, psegs, ppos))
        return out

    def _hazard_for_poses(self, poses, preds, horizon):
        earliest = horizon + 1
        near = 0.0
        for radius, kind, owner, segs, positions in preds:
            hit_r = self.tank_r + radius + 1.5
            if kind == 'guided' and owner != self.self_id:
                hit_r += 5.0
            limit = min(horizon, len(segs))
            for k in range(limit):
                x0, y0, x1, y1, allowed = segs[k]
                if not allowed:
                    continue
                px, py = poses[k]
                d = seg_point_dist(x0, y0, x1, y1, px, py)
                if d <= hit_r:
                    if k + 1 < earliest:
                        earliest = k + 1
                    break
                gap = d - hit_r
                if gap < 12.0:
                    near += (12.0 - gap) * 0.08 / (k + 1)
            if kind == 'burst':
                for k in range(min(horizon, len(positions))):
                    px, py = poses[k]
                    bx, by = positions[k]
                    d = hypot(px - bx, py - by)
                    if d < 40.0:
                        near += (40.0 - d) * 0.18 / (k + 1)
                    elif d < 110.0:
                        near += (110.0 - d) * 0.012 / (k + 1)
            if kind == 'guided' and owner != self.self_id:
                for k in range(min(horizon, len(positions))):
                    px, py = poses[k]
                    gx, gy = positions[k]
                    d = hypot(px - gx, py - gy)
                    if d < 150.0:
                        near += (150.0 - d) * 0.025 / (k + 1)
        return earliest, near

    def _burst_hazard_preds(self, horizon):
        out = []
        mx = float(self.me.get('x', 0.0))
        my = float(self.me.get('y', 0.0))
        for shot in self.projectiles:
            if shot.get('kind') != 'burst':
                continue
            owner = int(shot.get('owner_id', -1))
            if owner == self.self_id:
                continue
            bx = float(shot.get('x', 0.0))
            by = float(shot.get('y', 0.0))
            if hypot(bx - mx, by - my) > 360.0:
                continue
            vx = float(shot.get('vx', 0.0))
            vy = float(shot.get('vy', 0.0))
            base_angle = atan2(vy, vx) if (vx or vy) else 0.0
            paths = self._fragment_paths(bx, by, base_angle, horizon)
            for path in paths:
                segs = []
                positions = []
                for x0, y0, x1, y1 in path:
                    segs.append((x0, y0, x1, y1, True))
                    positions.append((x1, y1))
                out.append((self.frag_r, 'frag', owner, segs, positions))
        return out

    # ------------------------------------------------------------------
    # Gun solutions
    # ------------------------------------------------------------------
    def _bullet_shot(self, px, py, angle, include_enemies=True,
                     self_limit=SELF_HORIZON, ally_limit=SHOT_HORIZON, max_ticks=SHOT_HORIZON,
                     radius_pad=0.0, freeze_allies=False):
        muzzle = self._muzzle(px, py, angle, self.bullet_r)
        if muzzle is None:
            return None
        targets = []
        targets.append({'kind': 0, 'id': self.self_id, 'x': px, 'y': py,
                        'vx': 0.0, 'vy': 0.0, 'shield': 0, 'limit': self_limit})
        for ally in self.allies:
            targets.append({'kind': 1, 'id': int(ally.get('id', -1)),
                            'x': float(ally.get('x', 0.0)), 'y': float(ally.get('y', 0.0)),
                            'vx': 0.0 if freeze_allies else float(ally.get('vx', 0.0)),
                            'vy': 0.0 if freeze_allies else float(ally.get('vy', 0.0)),
                            'shield': 0, 'limit': ally_limit})
        if include_enemies:
            for enemy in self.enemies:
                targets.append({'kind': 2, 'id': int(enemy.get('id', -1)),
                                'x': float(enemy.get('x', 0.0)), 'y': float(enemy.get('y', 0.0)),
                                'vx': float(enemy.get('vx', 0.0)), 'vy': float(enemy.get('vy', 0.0)),
                                'shield': int(enemy.get('shield_ticks', 0)), 'limit': max_ticks})
        x, y = muzzle
        vx = cos(angle) * self.bullet_speed
        vy = sin(angle) * self.bullet_speed
        bounces = 0
        life = self.bullet_life
        tick = 0
        while tick < max_ticks and life > 0:
            tick += 1
            step = tick if tick < PRED_CAP else PRED_CAP
            for tgt in targets:
                tgt['tx'] = tgt['x'] + tgt['vx'] * self.dt * step
                tgt['ty'] = tgt['y'] + tgt['vy'] * self.dt * step
            rem = self.dt
            expired = False
            while rem > 1e-12:
                dx = vx * rem
                dy = vy * rem
                wall = self.walls.sweep(x, y, dx, dy, self.bullet_r)
                wf = wall[0] if wall is not None else 1.0
                hit_frac = wf
                hit_targets = []
                for tgt in targets:
                    if tick > tgt['limit']:
                        continue
                    if tgt['kind'] == 0 and bounces == 0:
                        continue
                    h = sweep_circle(x, y, dx, dy, tgt['tx'], tgt['ty'],
                                     self.tank_r + self.bullet_r + radius_pad)
                    if h is None or h >= wf - EPS:
                        continue
                    if h < hit_frac - EPS:
                        hit_frac = h
                        hit_targets = [tgt]
                    elif abs(h - hit_frac) <= EPS:
                        hit_targets.append(tgt)
                if hit_targets:
                    return tick, hit_targets, bounces
                x += dx * hit_frac
                y += dy * hit_frac
                if wall is None:
                    rem = 0.0
                    break
                rem *= (1.0 - hit_frac)
                if bounces >= self.bullet_bounces:
                    expired = True
                    break
                vx, vy = reflect_velocity(vx, vy, wall[1])
                bounces += 1
                if rem <= 1e-12:
                    break
            life -= 1
            if expired or life <= 0:
                break
        return None

    def _shield_active_for_hit(self, target, tick):
        return int(target.get('shield', 0)) > (tick - 1)

    def _should_fire_bullet(self, px, py, angle):
        me = self.me
        try:
            ammo = int(me.get('ammo', 0))
        except Exception:
            ammo = 0
        if ammo <= 0:
            return False
        result = self._bullet_shot(px, py, angle)
        if result is None:
            return False
        tick, targets, bounces = result
        for tgt in targets:
            if tgt['kind'] != 2:
                return False
        unshielded = 0
        shielded = 0
        for tgt in targets:
            if self._shield_active_for_hit(tgt, tick):
                shielded += 1
            else:
                unshielded += 1
        if self.allies and bounces > 1:
            return False
        if unshielded == 0 and ammo < 5:
            return False
        if unshielded == 0 and tick > 24:
            return False
        if tick <= 12:
            allowed = ammo >= 1
        elif tick <= 24:
            allowed = ammo >= 3
        elif tick <= 40:
            allowed = ammo >= 5
        else:
            allowed = ammo >= 7
        if not allowed:
            return False
        if self.allies:
            harm = self._bullet_shot(px, py, angle, include_enemies=False,
                                     self_limit=60, ally_limit=self.bullet_life,
                                     max_ticks=self.bullet_life, radius_pad=10.0,
                                     freeze_allies=True)
            if harm is not None:
                return False
        return True

    def _laser_targets(self, px, py):
        targets = [{'kind': 0, 'id': self.self_id, 'x': px, 'y': py, 'shield': 0}]
        for ally in self.allies:
            targets.append({'kind': 1, 'id': int(ally.get('id', -1)),
                            'x': float(ally.get('x', 0.0)) + float(ally.get('vx', 0.0)) * self.dt,
                            'y': float(ally.get('y', 0.0)) + float(ally.get('vy', 0.0)) * self.dt,
                            'shield': 0})
        for enemy in self.enemies:
            targets.append({'kind': 2, 'id': int(enemy.get('id', -1)),
                            'x': float(enemy.get('x', 0.0)) + float(enemy.get('vx', 0.0)) * self.dt,
                            'y': float(enemy.get('y', 0.0)) + float(enemy.get('vy', 0.0)) * self.dt,
                            'shield': int(enemy.get('shield_ticks', 0))})
        return targets

    def _first_hit_ray(self, x, y, direction, radius, max_bounces, targets):
        vx = cos(direction)
        vy = sin(direction)
        time = (max_bounces + 1) * hypot(self.width, self.height)
        bounces = 0
        while time > EPS:
            dx = vx * time
            dy = vy * time
            wall = self.walls.sweep(x, y, dx, dy, radius)
            wall_time = wall[0] if wall is not None else INF
            hit_time = INF
            hits = []
            for tgt in targets:
                if tgt['kind'] == 0 and bounces == 0:
                    continue
                h = sweep_circle(x, y, dx, dy, tgt['x'], tgt['y'], radius + self.tank_r)
                if h is None or h >= wall_time - EPS:
                    continue
                if h < hit_time - EPS:
                    hit_time = h
                    hits = [tgt]
                elif abs(hit_time - h) <= EPS:
                    hits.append(tgt)
            if hits:
                return hits, bounces, (x + dx * hit_time, y + dy * hit_time)
            if wall is None:
                return None, bounces, (x + dx, y + dy)
            x += dx * wall_time
            y += dy * wall_time
            if bounces >= max_bounces:
                return None, bounces, (x, y)
            bounces += 1
            vx, vy = reflect_velocity(vx, vy, wall[1])
            time *= (1.0 - wall_time)
        return None, bounces, (x, y)

    def _laser_outcome(self, px, py, angle):
        muzzle = self._muzzle(px, py, angle, 0.0)
        if muzzle is None:
            return None
        targets = self._laser_targets(px, py)
        hits, bounces, point = self._first_hit_ray(muzzle[0], muzzle[1], angle, 0.0,
                                                   self.laser_bounces, targets)
        if not hits:
            return []
        return hits

    def _should_fire_laser(self, px, py, angle):
        hits = self._laser_outcome(px, py, angle)
        if not hits:
            return False
        for tgt in hits:
            if tgt['kind'] != 2:
                return False
        unshielded = 0
        for tgt in hits:
            if int(tgt.get('shield', 0)) <= 0:
                unshielded += 1
        return unshielded > 0

    def _laser_hazard_hits(self, px, py, angle):
        muzzle = self._muzzle(px, py, angle, 0.0)
        if muzzle is None:
            return None
        targets = [t for t in self._laser_targets(px, py) if t['kind'] != 2]
        hits, bounces, point = self._first_hit_ray(muzzle[0], muzzle[1], angle, 0.0,
                                                   self.laser_bounces, targets)
        if not hits:
            return []
        return hits

    # ------------------------------------------------------------------
    # Power-up usage
    # ------------------------------------------------------------------
    def _lead_direction(self, px, py, target, speed):
        ex = float(target.get('x', 0.0))
        ey = float(target.get('y', 0.0))
        tvx = float(target.get('vx', 0.0))
        tvy = float(target.get('vy', 0.0))
        ex += tvx * self.dt
        ey += tvy * self.dt
        if speed is None:
            return atan2(ey - py, ex - px)
        t = 0.0
        for _ in range(3):
            qx = ex + tvx * t
            qy = ey + tvy * t
            t = hypot(qx - px, qy - py) / speed
        if t > 1.3:
            t = 1.3
        return atan2(ey + tvy * t - py, ex + tvx * t - px)

    def _ally_in_cone(self, px, py, angle, length, half_angle):
        for ally in self.allies:
            ax = float(ally.get('x', 0.0))
            ay = float(ally.get('y', 0.0))
            d = hypot(ax - px, ay - py)
            if d < length and abs(wrap_angle(atan2(ay - py, ax - px) - angle)) < half_angle:
                return True
        return False

    def _should_use_shield(self):
        me = self.me
        if int(me.get('shield_ticks', 0)) > 0:
            return False
        x = float(me.get('x', 0.0))
        y = float(me.get('y', 0.0))
        if not self.enemies:
            for shot in self.projectiles:
                if shot.get('kind') == 'guided' and int(shot.get('owner_id', -1)) == self.self_id:
                    continue
                if hypot(float(shot.get('x', 0.0)) - x, float(shot.get('y', 0.0)) - y) < 180.0:
                    return True
            return False
        if self.item_ticks > 90:
            return True
        for shot in self.projectiles:
            if shot.get('kind') == 'guided' and int(shot.get('owner_id', -1)) == self.self_id:
                continue
            if hypot(float(shot.get('x', 0.0)) - x, float(shot.get('y', 0.0)) - y) < 190.0:
                return True
        target = self._select_target()
        if target is not None:
            if hypot(float(target.get('x', 0.0)) - x, float(target.get('y', 0.0)) - y) < 380.0:
                return True
        return False

    def _should_launch_burst(self, px, py, angle):
        target = self._select_target()
        if target is None:
            return False
        tx = float(target.get('x', 0.0))
        ty = float(target.get('y', 0.0))
        tvx = float(target.get('vx', 0.0))
        tvy = float(target.get('vy', 0.0))
        d = hypot(tx - px, ty - py)
        if d < 140.0 or d > 540.0:
            return False
        desired = self._lead_direction(px, py, target, self.burst_speed)
        if abs(wrap_angle(desired - angle)) > 0.5:
            return False
        if self._muzzle(px, py, angle, self.burst_r) is None:
            return False
        txp = tx + tvx * self.dt
        typ = ty + tvy * self.dt
        if not self.walls.clear(px, py, txp, typ, self.burst_r):
            return False
        if self._ally_in_cone(px, py, angle, 300.0, 0.3):
            return False
        if self.allies:
            for ally in self.allies:
                ax = float(ally.get('x', 0.0))
                ay = float(ally.get('y', 0.0))
                if hypot(ax - txp, ay - typ) < 220.0:
                    return False
        return True

    def _should_launch_guided(self, px, py, angle):
        target = self._select_target()
        if target is None:
            return False
        if int(target.get('shield_ticks', 0)) > 0:
            return False
        tx = float(target.get('x', 0.0))
        ty = float(target.get('y', 0.0))
        tvx = float(target.get('vx', 0.0))
        tvy = float(target.get('vy', 0.0))
        d = hypot(tx - px, ty - py)
        if d > 520.0:
            return False
        if self._muzzle(px, py, angle, self.bullet_r) is None:
            return False
        if self.walls.sweep(px, py, cos(angle) * 60.0, sin(angle) * 60.0, self.bullet_r) is not None:
            return False
        if self._ally_in_cone(px, py, angle, 280.0, 0.34):
            return False
        txp = tx + tvx * self.dt
        typ = ty + tvy * self.dt
        if not self.walls.clear(px, py, txp, typ, self.bullet_r):
            return False
        desired = self._lead_direction(px, py, target, self.guided_speed)
        if abs(wrap_angle(desired - angle)) > 0.40:
            return False
        if self.allies:
            for ally in self.allies:
                ax = float(ally.get('x', 0.0))
                ay = float(ally.get('y', 0.0))
                if seg_point_dist(px, py, txp, typ, ax, ay) < 30.0:
                    return False
        return True

    def _fragment_paths(self, x, y, base_angle, max_ticks=None):
        paths = []
        if max_ticks is None:
            limit = min(self.frag_life, 46)
        else:
            limit = min(self.frag_life, int(max_ticks), 46)
        for i in range(self.frag_count):
            ang = base_angle + i * TAU / self.frag_count
            vx = cos(ang) * self.frag_speed
            vy = sin(ang) * self.frag_speed
            px, py = x, y
            bounces = 0
            life = self.frag_life
            segs = []
            for _ in range(limit):
                if life <= 0:
                    break
                x0, y0 = px, py
                rem = self.dt
                expired = False
                while rem > 1e-12:
                    dx = vx * rem
                    dy = vy * rem
                    wall = self.walls.sweep(px, py, dx, dy, self.frag_r)
                    frac = wall[0] if wall is not None else 1.0
                    px += dx * frac
                    py += dy * frac
                    if wall is None:
                        rem = 0.0
                        break
                    rem *= (1.0 - frac)
                    if bounces >= self.frag_bounces:
                        expired = True
                        rem = 0.0
                        break
                    vx, vy = reflect_velocity(vx, vy, wall[1])
                    bounces += 1
                    if rem <= 1e-12:
                        break
                life -= 1
                segs.append((x0, y0, px, py))
                if expired or life <= 0:
                    break
            paths.append(segs)
        return paths

    def _burst_detonate_now(self, px, py, angle, move, turn):
        burst = self.own_burst
        if burst is None:
            return False
        bx = float(burst.get('x', 0.0))
        by = float(burst.get('y', 0.0))
        vx = float(burst.get('vx', 0.0))
        vy = float(burst.get('vy', 0.0))
        nearest = INF
        for enemy in self.enemies:
            d = hypot(float(enemy.get('x', 0.0)) - bx, float(enemy.get('y', 0.0)) - by)
            if d < nearest:
                nearest = d
        try:
            life = int(burst.get('life_ticks', 999))
        except Exception:
            life = 999
        if nearest > 250.0 and life > 3:
            return False
        base_angle = atan2(vy, vx) if (vx or vy) else 0.0
        paths = self._fragment_paths(bx, by, base_angle)
        hit_r = self.tank_r + self.frag_r
        if hypot(bx - px, by - py) < 240.0:
            return False
        own_positions = [(px, py)]
        if self.frag_life > 1:
            future, _ = self._rollout_constant(px, py, angle, move, turn,
                                               min(self.frag_life - 1, 45))
            own_positions.extend(future)
        self_hit = False
        ally_hit = False
        enemy_hit = False
        for path in paths:
            for k, (x0, y0, x1, y1) in enumerate(path):
                step = k + 1
                if not self_hit:
                    if step - 1 < len(own_positions):
                        ox, oy = own_positions[step - 1]
                    else:
                        ox, oy = own_positions[-1]
                    if seg_point_dist(x0, y0, x1, y1, ox, oy) <= hit_r + 8.0:
                        self_hit = True
                if not ally_hit:
                    frozen = step if step < PRED_CAP else PRED_CAP
                    for ally in self.allies:
                        ax = float(ally.get('x', 0.0)) + float(ally.get('vx', 0.0)) * self.dt * frozen
                        ay = float(ally.get('y', 0.0)) + float(ally.get('vy', 0.0)) * self.dt * frozen
                        if seg_point_dist(x0, y0, x1, y1, ax, ay) <= hit_r:
                            ally_hit = True
                            break
                if not enemy_hit:
                    frozen = step if step < PRED_CAP else PRED_CAP
                    for enemy in self.enemies:
                        ax = float(enemy.get('x', 0.0)) + float(enemy.get('vx', 0.0)) * self.dt * frozen
                        ay = float(enemy.get('y', 0.0)) + float(enemy.get('vy', 0.0)) * self.dt * frozen
                        if seg_point_dist(x0, y0, x1, y1, ax, ay) <= hit_r:
                            enemy_hit = True
                            break
                if self_hit or ally_hit:
                    return False
                if enemy_hit:
                    return True
        return False

    def _missile_desired(self, mx, my, target):
        tx = float(target.get('x', 0.0))
        ty = float(target.get('y', 0.0))
        tvx = float(target.get('vx', 0.0))
        tvy = float(target.get('vy', 0.0))
        txp = tx + tvx * self.dt
        typ = ty + tvy * self.dt
        if self.walls.clear(mx, my, txp, typ, self.bullet_r + 2.0):
            t = 0.0
            for _ in range(3):
                qx = txp + tvx * t
                qy = typ + tvy * t
                t = hypot(qx - mx, qy - my) / self.guided_speed
            if t > self.guided_life * self.dt * 0.8:
                t = self.guided_life * self.dt * 0.8
            ix = txp + tvx * t
            iy = typ + tvy * t
            if self.walls.clear(mx, my, ix, iy, self.bullet_r + 1.0):
                return atan2(iy - my, ix - mx)
        waypoints = self._path_centers(mx, my, tx, ty, 3)
        chosen = None
        for wx, wy in waypoints:
            if self.walls.clear(mx, my, wx, wy, self.bullet_r + 2.0):
                chosen = (wx, wy)
            else:
                break
        if chosen is None:
            cx, cy = self.centers[self._cell_of(mx, my)]
            if hypot(cx - mx, cy - my) > 4.0 and self.walls.clear(mx, my, cx, cy, self.bullet_r + 1.0):
                chosen = (cx, cy)
        if chosen is None:
            return atan2(typ - my, txp - mx)
        return atan2(chosen[1] - my, chosen[0] - mx)

    def _guided_safe_turn(self, mx, my, mang, desired):
        options = []
        horizon = 10
        for first in (-1, 0, 1):
            x, y, ang = mx, my, mang
            hit_step = None
            err0 = 9.0
            for step in range(horizon):
                if step == 0:
                    turn = first
                else:
                    err = wrap_angle(desired - ang)
                    turn = 1 if err > 0.05 else (-1 if err < -0.05 else 0)
                ang = (ang + turn * self.guided_turn * self.dt) % TAU
                if step == 0:
                    err0 = abs(wrap_angle(desired - ang))
                dx = cos(ang) * self.guided_speed * self.dt
                dy = sin(ang) * self.guided_speed * self.dt
                wall = self.walls.sweep(x, y, dx, dy, self.bullet_r)
                frac = wall[0] if wall is not None else 1.0
                x += dx * frac
                y += dy * frac
                if wall is not None and frac < 1.0 - 1e-9:
                    hit_step = step
                    break
            if hit_step is None:
                options.append((1, -err0, first))
            else:
                options.append((0, float(-hit_step), first))
        options.sort(reverse=True)
        return options[0][2]

    def _missile_turn(self):
        gp = self.guided
        if gp is None:
            return 0
        mx = float(gp.get('x', 0.0))
        my = float(gp.get('y', 0.0))
        mang = float(gp.get('angle', atan2(float(gp.get('vy', 0.0)), float(gp.get('vx', 0.0)))))
        target = self._select_target()
        if target is None:
            return 0
        desired = self._missile_desired(mx, my, target)
        return self._guided_safe_turn(mx, my, mang, desired)

    def _decide_fire(self, px, py, angle, move, turn):
        me = self.me
        if bool(me.get('fire_latched', False)):
            return False
        if self.guided is not None:
            return False
        if self.own_burst is not None:
            return self._burst_detonate_now(px, py, angle, move, turn)
        item = me.get('item')
        try:
            cooldown = int(me.get('item_cooldown_ticks', 0))
        except Exception:
            cooldown = 0
        if item == 'shield':
            if cooldown <= 0 and self._should_use_shield():
                return True
            return False
        if item == 'laser':
            if cooldown <= 0:
                hits = self._laser_outcome(px, py, angle)
                if hits is not None:
                    hazard = self._laser_hazard_hits(px, py, angle)
                    if hazard is None or hazard:
                        return False
                    if hits:
                        if all(hit['kind'] == 2 for hit in hits):
                            if any(int(hit.get('shield', 0)) <= 0 for hit in hits):
                                return True
                            if self.item_ticks > 240:
                                return True
                    elif self.item_ticks > 180:
                        return True
            return False
        if item == 'burst':
            if cooldown <= 0 and self._should_launch_burst(px, py, angle):
                return True
            return False
        if item == 'guided':
            if cooldown <= 0 and self._should_launch_guided(px, py, angle):
                return True
            return False
        return self._should_fire_bullet(px, py, angle)

    # ------------------------------------------------------------------
    # Main decision
    # ------------------------------------------------------------------
    def _decide(self, obs):
        if not self._observe(obs):
            return {'move': 0, 'turn': 0, 'fire': False, 'hold_ticks': 1,
                    'missile_move': 0, 'missile_turn': 0}
        me = self.me
        x = float(me.get('x', 0.0))
        y = float(me.get('y', 0.0))
        angle = float(me.get('angle', 0.0))
        item = me.get('item')
        try:
            ammo_now = int(me.get('ammo', 0))
        except Exception:
            ammo_now = 0
        try:
            reload_now = int(me.get('reload_ticks', 0))
        except Exception:
            reload_now = 0
        if self.retreating:
            if (reload_now <= 0 or ammo_now >= self.mag_size or item not in (None, 'shield')
                    or not self.enemies):
                self.retreating = False
        elif (item in (None, 'shield') and ammo_now == 0 and self.enemies
              and self._enemy_threat_near(x, y)):
            self.retreating = True
        mode = 'buffer'
        goal_xy = None
        attack = None
        box = self._choose_box()
        target = self._select_target()
        if box is not None:
            mode = 'box'
            goal_xy = self._waypoint_for(float(box.get('x', 0.0)), float(box.get('y', 0.0)))
        elif self.tick < 590 and self.enemies:
            mode = 'opening'
            my_cell = self._cell_of(x, y)
            if (self.survive_cell is None or self.tick >= self.survive_until
                    or self.survive_cell == my_cell):
                new_cell = self._choose_retreat_cell()
                if new_cell is not None:
                    self.survive_cell = new_cell
                    self.survive_until = self.tick + 45
            if self.survive_cell is not None:
                gx, gy = self.centers[self.survive_cell]
                goal_xy = self._waypoint_from(x, y, gx, gy)
            else:
                goal_xy = (x, y)
        elif self.retreating:
            mode = 'retreat'
            my_cell = self._cell_of(x, y)
            if (self.retreat_cell is None or self.tick >= self.retreat_until
                    or self.retreat_cell == my_cell):
                new_cell = self._choose_retreat_cell()
                if new_cell is not None:
                    self.retreat_cell = new_cell
                    self.retreat_until = self.tick + 45
            if self.retreat_cell is not None:
                gx, gy = self.centers[self.retreat_cell]
                goal_xy = self._waypoint_from(x, y, gx, gy)
            else:
                goal_xy = (x, y)
        else:
            self.retreat_cell = None
            attack_range = 285.0
            if item in ('laser', 'guided', 'burst'):
                attack_range = 470.0
            if int(me.get('shield_ticks', 0)) > 0 or self.guided is not None or self.own_burst is not None:
                attack_range = 330.0
            if target is not None:
                ex = float(target.get('x', 0.0))
                ey = float(target.get('y', 0.0))
                d = hypot(ex - x, ey - y)
                if d < attack_range and self.walls.clear(x, y, ex, ey, 0.0):
                    mode = 'attack'
                    attack = self._aim_target(target)
                else:
                    mode = 'travel'
                    goal_xy = self._waypoint_for(ex, ey)
        base_move = 0
        base_turn = 0
        if (mode == 'box' or mode == 'travel' or mode == 'retreat' or mode == 'opening') and goal_xy is not None:
            wx, wy = goal_xy
            err = wrap_angle(atan2(wy - y, wx - x) - angle)
            if abs(err) >= 0.06:
                base_turn = 1 if err > 0 else -1
            if abs(err) <= 0.90:
                base_move = 1
            elif abs(err) >= 2.50:
                base_move = -1
        elif mode == 'attack' and attack is not None:
            aim = self._aim_angle(x, y, attack)
            err = wrap_angle(aim - angle)
            if abs(err) >= 0.05:
                base_turn = 1 if err > 0 else -1
            tex = attack['ex'] + attack['vx'] * self.dt
            tey = attack['ey'] + attack['vy'] * self.dt
            dist = hypot(tex - x, tey - y)
            ideal = attack['ideal']
            if dist > ideal + 30.0:
                base_move = 1
            elif dist < ideal - 30.0:
                base_move = -1
            else:
                base_move = self.last_move if self.last_move != 0 else 1
        if base_move != 0 and (mode == 'attack' or mode == 'retreat' or mode == 'opening'):
            probe, _ = self._rollout_constant(x, y, angle, base_move, base_turn, 1)
            moved = hypot(probe[0][0] - x, probe[0][1] - y)
            if base_move > 0:
                expected = self.forward_speed * self.dt
            else:
                expected = self.reverse_speed * self.dt
            if moved < expected * 0.35:
                base_move = -base_move
        preds = self._predict_projectiles(H_SAFE)
        preds.extend(self._burst_hazard_preds(H_SAFE))
        best_key = None
        best_move = 0
        best_turn = 0
        best_pose = (x, y)
        best_angle = angle
        for move in (-1, 0, 1):
            for turn in (-1, 0, 1):
                poses, first_angle = self._rollout_constant(x, y, angle, move, turn, H_SAFE)
                earliest, near = self._hazard_for_poses(poses, preds, H_SAFE)
                nx, ny = poses[0]
                score = self._objective(mode, goal_xy, attack, base_move, base_turn,
                                        x, y, nx, ny, first_angle, move, turn)
                score -= 0.05 * near
                score += self.rng.random() * 0.002
                if earliest > H_SAFE:
                    key = (1, 0.0, score)
                else:
                    key = (0, float(earliest), score)
                if best_key is None or key > best_key:
                    best_key = key
                    best_move = move
                    best_turn = turn
                    best_pose = (nx, ny)
                    best_angle = first_angle
        px, py = best_pose
        if self.enemies:
            fire = self._decide_fire(px, py, best_angle, best_move, best_turn)
        else:
            fire = False
        if self.retreating and me.get('item') is None and self.own_burst is None and self.guided is None:
            fire = False
        missile_turn = self._missile_turn() if self.guided is not None else 0
        if fire and bool(me.get('fire_latched', False)):
            fire = False
        self.last_move = best_move
        self.last_turn = best_turn
        self.last_controls = (best_move, best_turn)
        return {'move': int(best_move), 'turn': int(best_turn), 'fire': bool(fire),
                'hold_ticks': 1, 'missile_move': 0, 'missile_turn': int(missile_turn)}

    def __call__(self, observation):
        started = time.perf_counter()
        self.decisions += 1
        try:
            action = self._decide(observation)
        except Exception:
            self.error_count += 1
            action = {'move': 0, 'turn': 0, 'fire': False, 'hold_ticks': 1,
                      'missile_move': 0, 'missile_turn': 0}
        elapsed = time.perf_counter() - started
        self.latency_sum += elapsed
        if elapsed > self.latency_max:
            self.latency_max = elapsed
        return {'move': int(clamp(int(action.get('move', 0)), -1, 1)),
                'turn': int(clamp(int(action.get('turn', 0)), -1, 1)),
                'fire': bool(action.get('fire', False)),
                'hold_ticks': 1,
                'missile_move': 0,
                'missile_turn': int(clamp(int(action.get('missile_turn', 0)), -1, 1))}


def build(initial, rng):
    return Strategy(initial, rng).__call__


def main():
    if serve is None:
        raise RuntimeError('TankArena SDK is not available')
    serve(build)


if __name__ == '__main__':
    main()
