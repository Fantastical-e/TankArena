"""TankArena v4 strategy. Distances are arena units and prediction times are ticks."""
import tankarena_sdk as _tankarena_sdk_team_mod
from _team_guard import serve_team as _team_guard_serve
_tankarena_sdk_team_mod.serve = _team_guard_serve

from collections import deque
from dataclasses import dataclass, field
from heapq import heappop, heappush
from math import atan2, ceil, cos, floor, hypot, pi, sin, tau
from time import perf_counter

from tankarena_sdk import Walls, reflect_velocity, serve, sweep_circle


EPS = 1e-8
CONTROLS = ((0, 0), (1, 0), (-1, 0), (1, -1), (1, 1),
            (-1, -1), (-1, 1), (0, -1), (0, 1))
REACTION = 4
DODGE_TICKS = 34
SHOT_TICKS = 88
Pose = tuple[float, float, float]
Point = tuple[float, float]
Control = tuple[int, int]


def angle_error(angle, target):
    return (target - angle + pi) % tau - pi


def distance(a, b):
    return hypot(a[0] - b[0], a[1] - b[1])


def bearing(a, b):
    return atan2(b[1] - a[1], b[0] - a[0])


def turn_to_drive(angle, heading):
    error = abs(angle_error(angle, heading))
    return min(error, pi - error + 0.28)


def unit_clearance(x, y, dx, dy, cx, cy):
    length = dx * dx + dy * dy
    fraction = max(0.0, min(1.0, ((cx - x) * dx + (cy - y) * dy) / length)) if length else 0.0
    ox, oy = cx - x - dx * fraction, cy - y - dy * fraction
    return ox * ox + oy * oy


def impact_tick(time):
    return max(1, ceil(time - EPS))


def before_wall(fraction, ends_at_wall):
    return fraction is not None and (not ends_at_wall or fraction < 1 - EPS)


class Maze:
    """Use the same wall queries as the referee, with a small spatial index."""

    def __init__(self, arena, radius):
        width = arena["wall_width"]
        self.walls = Walls(arena["walls"], width)
        self.size = arena["cell_size"]
        self.cols = round(arena["width"] / self.size)
        self.rows = round(arena["height"] / self.size)
        self.centers = [
            ((col + 0.5) * self.size, (row + 0.5) * self.size)
            for row in range(self.rows) for col in range(self.cols)
        ]
        self.local = []
        self.faces = []
        for x, y in self.centers:
            reach = self.size * 0.5 + 48
            local = Walls((), width)
            local.rectangles = [
                rect for rect in self.walls.rectangles
                if rect[0] <= x + reach and rect[2] >= x - reach
                and rect[1] <= y + reach and rect[3] >= y - reach
            ]
            self.local.append(local)
        for left, top, right, bottom in self.walls.rectangles:
            if right - left >= bottom - top:
                self.faces.append((True, top, bottom, left, right))
            else:
                self.faces.append((False, left, right, top, bottom))

        self.links = [[] for _ in self.centers]
        for idx, (x, y) in enumerate(self.centers):
            for neighbor in (idx + 1, idx + self.cols):
                if neighbor >= len(self.centers) or (neighbor == idx + 1 and neighbor % self.cols == 0):
                    continue
                if self.clear(x, y, *self.centers[neighbor], radius + 0.5):
                    self.links[idx].append(neighbor)
                    self.links[neighbor].append(idx)
        self.distances = []
        for goal in range(len(self.centers)):
            steps = [len(self.centers)] * len(self.centers)
            steps[goal] = 0
            pending = deque([goal])
            while pending:
                here = pending.popleft()
                for there in self.links[here]:
                    if steps[there] > steps[here] + 1:
                        steps[there] = steps[here] + 1
                        pending.append(there)
            self.distances.append(steps)

    def cell(self, x, y):
        col = max(0, min(self.cols - 1, int(x // self.size)))
        row = max(0, min(self.rows - 1, int(y // self.size)))
        return row * self.cols + col

    def sweep(self, x, y, dx, dy, radius):
        walls = self.local[self.cell(x, y)] if max(abs(dx), abs(dy)) + radius + EPS < 48 else self.walls
        return walls.sweep(x, y, dx, dy, radius)

    def clear(self, x, y, xx, yy, radius):
        walls = (
            self.local[self.cell(x, y)]
            if max(abs(xx - x), abs(yy - y)) + radius + EPS < 48 else self.walls
        )
        return walls.clear(x, y, xx, yy, radius)

    def route_length(self, start, target):
        a, b = self.cell(*start[:2]), self.cell(*target[:2])
        steps = self.distances[b][a]
        if steps <= 1:
            return distance(start, target)
        return steps * self.size + 0.5 * (
            distance(start, self.centers[a]) + distance(target, self.centers[b])
        )

    def waypoint(self, start, target, radius):
        if self.clear(*start[:2], *target[:2], radius):
            return target[:2]
        node = self.cell(*start[:2])
        goal = self.cell(*target[:2])
        steps = self.distances[goal]
        point = self.centers[node]
        for _ in range(4):
            if not self.links[node]:
                break
            other = min(self.links[node], key=steps.__getitem__)
            if steps[other] >= steps[node]:
                break
            nxt = self.centers[other]
            if not self.clear(*start[:2], *nxt, radius):
                break
            node, point = other, nxt
        return point


class Physics:
    def __init__(self, arena, rules):
        tank, bullet, items = rules["tank"], rules["bullet"], rules["powerups"]
        self.rate = rules["ticks_per_second"]
        self.radius = tank["radius"]
        self.muzzle_offset = tank["muzzle_offset"]
        self.turn_step = tank["turn_speed"] / self.rate
        self.speed = {-1: -tank["reverse_speed"] / self.rate, 0: 0.0,
                      1: tank["forward_speed"] / self.rate}
        self.bullet_radius = bullet["radius"]
        self.bullet_step = bullet["speed"] / self.rate
        self.bullet_life = bullet["life_ticks"]
        self.bullet_bounces = bullet["max_bounces"]
        self.laser_bounces = items["laser_max_bounces"]
        self.laser_length = (self.laser_bounces + 1) * hypot(arena["width"], arena["height"])
        self.shield_life = items["shield_life_ticks"]
        self.burst_radius = items.get("burst_radius", 4.0)
        self.burst_bounces = items.get("burst_max_bounces", 8)
        self.frag_radius = items.get("burst_frag_radius", 1.5)
        self.frag_bounces = items.get("burst_frag_max_bounces", 3)
        self.missile_life = items["guided_life_ticks"]
        self.box_radius = items["box_radius"]
        self.maze = Maze(arena, self.radius)

    def step(self, pose, control, radius):
        x, y, angle = pose
        move, turn = control
        angle += turn * self.turn_step
        if not move:
            return x, y, angle
        dx, dy = self.speed[move] * cos(angle), self.speed[move] * sin(angle)
        wall = self.maze.sweep(x, y, dx, dy, radius)
        travel = wall.fraction if wall is not None else 1.0
        return x + dx * travel, y + dy * travel, angle

    def extend(self, path, control, ticks, radius):
        move, turn = control
        if ticks <= 0:
            return
        if move and turn:
            for _ in range(ticks):
                path.append(self.step(path[-1], control, radius))
            return
        x, y, angle = path[-1]
        if not move:
            delta = turn * self.turn_step
            path.extend((x, y, angle + step * delta) for step in range(1, ticks + 1))
            return
        dx, dy = self.speed[move] * cos(angle), self.speed[move] * sin(angle)
        wall = self.maze.sweep(x, y, dx * ticks, dy * ticks, radius)
        limit = ticks * wall.fraction if wall is not None else ticks
        for step in range(1, ticks + 1):
            traveled = min(step, limit)
            path.append((x + dx * traveled, y + dy * traveled, angle))

    def path(self, pose, control, ticks, radius, switch=None):
        path = [pose]
        first = ticks if switch is None else min(ticks, switch[0])
        self.extend(path, control, first, radius)
        if switch is not None:
            self.extend(path, switch[1], ticks - first, radius)
        return path

    def muzzle(self, pose, radius, rear=False):
        x, y, angle = pose
        offset = -self.muzzle_offset if rear else self.muzzle_offset
        position = x + offset * cos(angle), y + offset * sin(angle)
        if self.maze.clear(x, y, *position, radius):
            return position
        return None

    def movement(self, vx, vy, angle):
        speed = vx * cos(angle) + vy * sin(angle)
        return 1 if speed > 12 else -1 if speed < -12 else 0

    def legs(self, position, velocity, horizon, radius, bounces, limit):
        """Trace wall-to-wall, preserving the times and normals at each reflection."""
        x, y = position
        vx, vy = velocity
        start = 0.0
        for count in range(bounces, limit + 1):
            remaining = horizon - start
            if remaining <= EPS:
                return
            wall = self.maze.sweep(x, y, vx * remaining, vy * remaining, radius)
            duration = remaining if wall is None else wall.fraction * remaining
            end = start + duration
            if duration > EPS:
                yield Leg(start, end, x, y, vx, vy, count, wall is not None)
            if wall is None:
                return
            x, y = x + vx * duration, y + vy * duration
            vx, vy = reflect_velocity(vx, vy, wall.normals)
            start = end


@dataclass(slots=True, frozen=True)
class Leg:
    start: float
    end: float
    x: float
    y: float
    vx: float
    vy: float
    bounces: int
    wall: bool

    def segment(self, start, end):
        elapsed, duration = start - self.start, end - start
        return (self.x + self.vx * elapsed, self.y + self.vy * elapsed,
                self.vx * duration, self.vy * duration)


@dataclass(slots=True)
class Track:
    pose: Pose
    tick: int
    drive: int
    turn: int = 0
    turn_bias: float = 0.0
    last_shot: int = -1000
    shield: int = 0


@dataclass(slots=True)
class Hypothesis:
    weight: float
    path: list[Pose]


@dataclass(slots=True)
class Enemy:
    seat: int
    track: Track
    branches: list[Hypothesis] = field(default_factory=list)

    @property
    def pose(self):
        return self.track.pose

    @property
    def shield(self):
        return self.track.shield


class Opponents:
    def __init__(self, physics, seat):
        self.physics = physics
        self.seat = seat
        self.tracks = {}
        self.seen_shots = set()

    def observe(self, obs):
        tick = obs["tick"]
        new_shots = {
            shot["owner_id"] for shot in obs["projectiles"]
            if shot["id"] not in self.seen_shots
        }
        self.seen_shots = {shot["id"] for shot in obs["projectiles"]}
        seen = {}
        for tank in obs["tanks"]:
            seat = tank["id"]
            if seat == self.seat:
                continue
            pose = tank["x"], tank["y"], tank["angle"]
            drive = self.physics.movement(tank["vx"], tank["vy"], pose[2])
            old = self.tracks.get(seat)
            turn, bias, last_shot = 0, 0.0, -1000
            if old is not None:
                change = angle_error(old.pose[2], pose[2])
                increments = change / (max(1, tick - old.tick) * self.physics.turn_step)
                turn = 1 if increments > 0.30 else -1 if increments < -0.30 else 0
                bias = 0.78 * old.turn_bias + 0.22 * turn
                last_shot = old.last_shot
            seen[seat] = Track(pose, tick, drive, turn, bias,
                               tick if seat in new_shots else last_shot, tank["shield_ticks"])
        self.tracks = seen
        return [Enemy(seat, track) for seat, track in seen.items()]

    def predict(self, enemies, preferred, deadline):
        for enemy in enemies:
            track = enemy.track
            drive, turn = track.drive, track.turn
            moving = drive or 1
            side = 1 if track.turn_bias >= 0 else -1
            alternatives = [
                (0.42, (drive, turn), 13, (drive, 0)),
                (0.18, (drive, 0), 7, (0 if drive else 1, 0)),
                (0.15, (drive, 0), 5, (-moving, 0)),
                (0.13, (moving, side), 14, (moving, 0)),
                (0.12, (moving, -side), 14, (moving, 0)),
            ]
            for index, (weight, control, duration, after) in enumerate(alternatives):
                if index >= 2 and (enemy.seat != preferred and index >= 3 or perf_counter() >= deadline):
                    break
                path = self.physics.path(enemy.pose, control, SHOT_TICKS + 8,
                                         self.physics.radius, (duration, after))
                enemy.branches.append(Hypothesis(weight, path))
            total = sum(branch.weight for branch in enemy.branches)
            for branch in enemy.branches:
                branch.weight /= total


class Minefield:
    def __init__(self, physics):
        self.physics = physics
        self.memory = {}

    def observe(self, obs):
        pass

    def near(self, point, reach):
        return []

    def risk_at(self, point, radius):
        return 0.0

    def risk_between(self, source, target, radius):
        return 0.0

    def crossed(self, prev, pose, mine):
        return False


@dataclass(slots=True, frozen=True)
class Incoming:
    key: int
    x: float
    y: float
    dx: float
    dy: float
    wall: bool
    confidence: float = 1.0


@dataclass(slots=True)
class Hazards:
    bins: list[list[Incoming]]
    incomplete: bool
    threats_near: bool
    short_range: bool


@dataclass(slots=True)
class Exposure:
    contacts: list[tuple[int, int]]
    margin: float
    soft: float
    first_likely: int

    def outcome(self, shield):
        spent = False
        for step, count in self.contacts:
            if not spent and shield >= step:
                spent = True
                count -= 1
            if count:
                return step, spent
        return 0, spent


class Defense:
    def __init__(self, physics, seat, minefield):
        self.physics = physics
        self.seat = seat
        self.minefield = minefield
        self.contact_radius = physics.radius + physics.bullet_radius

    def forecast(self, obs, pose, deadline):
        bins = [[] for _ in range(DODGE_TICKS + 1)]
        ranked = []
        speed = self.physics.speed[1]
        margin = self.contact_radius + 14
        for shot in obs["projectiles"]:
            guided = shot["kind"] == "guided"
            if guided and shot["owner_id"] == self.seat:
                continue
            reach_per_step = speed + (speed if guided else self.physics.bullet_step)
            gap = hypot(shot["x"] - pose[0], shot["y"] - pose[1])
            soon = (gap - margin) / reach_per_step
            if soon <= min(DODGE_TICKS, shot["life_ticks"]):
                ranked.append((soon, shot["id"], shot))
        ranked.sort()
        count = 0
        obstacles = [tank for tank in obs["tanks"] if tank["id"] != self.seat]
        for _, _, shot in ranked:
            # Spend most of the forecast window on projectiles that can arrive first.
            if count >= 24 or count >= 3 and perf_counter() >= deadline:
                break
            if shot["kind"] == "guided":
                self._guided(shot, bins, pose)
            else:
                self._bullet(shot, bins, pose, obstacles)
            count += 1
        return Hazards(bins, count < len(ranked), bool(ranked), bool(ranked and ranked[0][0] < 12))

    def _bullet(self, shot, bins, origin, obstacles):
        own = shot["owner_id"] == self.seat
        kind = shot["kind"]
        is_frag = kind == "frag"
        horizon = min(DODGE_TICKS, shot["life_ticks"])
        velocity = shot["vx"] / self.physics.rate, shot["vy"] / self.physics.rate
        radius = (self.physics.burst_radius if kind == "burst"
                  else self.physics.frag_radius if is_frag
                  else self.physics.bullet_radius)
        max_b = (self.physics.burst_bounces if kind == "burst"
                 else self.physics.frag_bounces if is_frag
                 else self.physics.bullet_bounces)
        for leg in self.physics.legs((shot["x"], shot["y"]), velocity, horizon,
                                     radius, shot["bounces"], max_b):
            can_hit_us = is_frag or not own or bool(leg.bounces)
            for step in range(floor(leg.start + EPS) + 1, ceil(leg.end - EPS) + 1):
                start, end = max(leg.start, step - 1), min(leg.end, step)
                x, y, dx, dy = leg.segment(start, end)
                wall = leg.wall and end >= leg.end - EPS
                blocked = False
                if step == 1:
                    # Every possible next tank center is within one step of its observed center.
                    guaranteed_radius = self.contact_radius - self.physics.speed[1]
                    earliest = 1.0
                    for tank in obstacles:
                        if tank["id"] == shot["owner_id"] and leg.bounces == 0:
                            continue
                        contact = sweep_circle(x, y, dx, dy, tank["x"], tank["y"], guaranteed_radius)
                        if before_wall(contact, wall) and contact <= earliest:
                            blocked, earliest = True, contact
                    if blocked and earliest < 1:
                        dx, dy = dx * earliest, dy * earliest
                        wall = False
                reachable = self.contact_radius + 13 + step * self.physics.speed[1]
                if can_hit_us and abs(x - origin[0]) <= reachable and abs(y - origin[1]) <= reachable:
                    bins[step].append(Incoming(shot["id"], x, y, dx, dy, wall))
                if blocked:
                    return

    def _guided(self, shot, bins, origin):
        angle = shot["angle"]
        start = shot["x"], shot["y"], angle
        drive = self.physics.movement(shot["vx"], shot["vy"], angle)
        heading = bearing(start, origin)
        pursuit = drive or (1 if abs(angle_error(angle, heading)) < pi / 2 else -1)
        heading += pi if pursuit < 0 else 0
        steer = 1 if angle_error(angle, heading) > 0 else -1
        horizon = min(DODGE_TICKS, shot["life_ticks"])
        for move, turn, confidence in ((drive, 0, 0.75), (pursuit, steer, 0.52),
                                       (pursuit, -steer, 0.34)):
            if not move and turn == 0:
                horizon_this = min(horizon, 8)
            else:
                horizon_this = min(horizon, 19)
            path = self.physics.path(start, (move, turn), horizon_this, self.physics.bullet_radius,
                                     (9, (move, 0)))
            for step in range(1, len(path)):
                x, y = path[step - 1][:2]
                xx, yy = path[step][:2]
                bins[step].append(Incoming(shot["id"], x, y, xx - x, yy - y, False, confidence))

    def evaluate(self, path, hazards, mines, tick):
        contacts = []
        removed = set()
        spent_mines = set()
        margin, soft = 0.0, 0.0
        first_likely = 0
        radius = self.contact_radius
        cushion = radius + 10.0
        for step in range(1, len(path)):
            xx, yy = path[step][:2]
            hits = set()
            fade = 1.0 - 0.62 * (step - 1) / DODGE_TICKS
            for piece in hazards.bins[step]:
                if piece.key in removed or abs(xx - piece.x) > cushion + 5 or abs(yy - piece.y) > cushion + 5:
                    continue
                gap2 = unit_clearance(piece.x, piece.y, piece.dx, piece.dy, xx, yy)
                if gap2 > cushion * cushion:
                    continue
                gap = gap2 ** 0.5
                if piece.confidence < 1:
                    soft = max(soft, piece.confidence * fade * (cushion - gap) * 2.5)
                else:
                    margin = max(margin, fade * (cushion - gap) * 0.95)
                if gap2 > radius * radius + EPS:
                    continue
                contact = sweep_circle(piece.x, piece.y, piece.dx, piece.dy, xx, yy, radius)
                if before_wall(contact, piece.wall):
                    if piece.confidence == 1:
                        hits.add(piece.key)
                    elif piece.confidence >= 0.7 and not first_likely:
                        first_likely = step
            mine_hits = 0
            for index, mine in enumerate(mines):
                if index in spent_mines or tick + step - 1 < mine.armed_at:
                    continue
                if abs(xx - mine.x) > self.physics.radius + 2 or abs(yy - mine.y) > self.physics.radius + 2:
                    continue
                if self.minefield.crossed(path[step - 1], path[step], mine):
                    spent_mines.add(index)
                    mine_hits += 1
            if hits or mine_hits:
                contacts.append((step, len(hits) + mine_hits))
                removed.update(hits)
        return Exposure(contacts, margin, soft, first_likely)


@dataclass(slots=True, frozen=True)
class Route:
    waypoint: Point
    purpose: str


class Navigation:
    def __init__(self, physics, minefield, stall_ticks):
        self.physics = physics
        self.maze = physics.maze
        self.minefield = minefield
        self.stall_ticks = stall_ticks
        self.anchor = None
        self.flank = None
        self.route_cells = []
        self.route_key = None
        self.route_until = 0

    def arrival(self, pose, target):
        p = self.physics
        waypoint = self.maze.waypoint(pose, target, p.radius)
        if distance(pose, waypoint) < 4:
            waypoint = target
        direction = bearing(pose, waypoint)
        length = self.maze.route_length(pose, target)
        forward = length / p.speed[1] + abs(angle_error(pose[2], direction)) / p.turn_step
        reverse = length / -p.speed[-1] + abs(angle_error(pose[2], direction + pi)) / p.turn_step
        return min(forward, reverse)

    def exposure(self, point, enemies):
        score, seeing = 0.0, 0
        for enemy in enemies:
            gap = distance(point, enemy.pose)
            if gap >= 250 or not self.maze.clear(*point[:2], *enemy.pose[:2], 0):
                continue
            seeing += 1
            facing = abs(angle_error(enemy.pose[2], bearing(enemy.pose, point)))
            score += (250 - gap) / 22 + max(0.0, 0.95 - facing) * 13
        return score + 8 * max(0, seeing - 1)

    def target(self, pose, enemies, previous, tie):
        def cost(enemy):
            length = self.maze.route_length(pose, enemy.pose)
            direct = distance(pose, enemy.pose) < 260 and self.maze.clear(*pose[:2], *enemy.pose[:2], 0)
            return (length - 22 * direct + min(55, enemy.shield * 0.27)
                    - (25 if previous == enemy.seat else 0), tie[enemy.seat])
        return min(enemies, key=cost)

    def box_target(self, pose, enemies, boxes, deadline):
        p = self.physics
        for box in boxes[:1]:
            target = box["x"], box["y"]
            arrival = self.arrival(pose, target)
            if arrival > min(box["life_ticks"] - 14, 355):
                continue
            other = min(self.arrival(enemy.pose, target) for enemy in enemies)
            first = self.maze.waypoint(pose, target, p.radius)
            if perf_counter() >= deadline:
                return None
            danger = 0.65 * self.exposure(first, enemies) + self.exposure(target, enemies)
            danger += self.minefield.risk_between(pose, first, p.radius + 7)
            danger += self.minefield.risk_at(target, p.radius + 10)
            value = {"laser": 98, "shield": 94, "burst": 92, "guided": 88}.get(box["kind"], 82)
            wait = max(0.0, arrival - other + 12)
            if wait < 44 and danger + 0.13 * arrival + 1.35 * wait < value:
                return target
        return None

    def flank_target(self, pose, enemy, enemies, tick):
        p = self.physics
        if self.flank is not None:
            point, expiry = self.flank
            if tick < expiry and distance(pose, point) > 14:
                return point
            self.flank = None
            self.anchor = None
        if self.anchor is None or distance(pose, self.anchor[0]) > 27:
            self.anchor = pose, tick
        if tick - self.anchor[1] < self.stall_ticks:
            return None
        self.anchor = pose, tick
        cell = self.maze.cell(*pose[:2])
        nx, ny = sin(bearing(pose, enemy.pose)), -cos(bearing(pose, enemy.pose))
        positions = [(pose[0] + side * nx, pose[1] + side * ny) for side in (-52, 52)]
        considered = {cell, *self.maze.links[cell]}
        for other in self.maze.links[cell]:
            considered.update(self.maze.links[other])
        positions.extend(self.maze.centers[idx] for idx in sorted(considered))
        best, best_score = None, -float("inf")
        for point in positions:
            travel = self.maze.route_length(pose, point)
            if travel < 29 or travel > 210:
                continue
            idx = self.maze.cell(*point)
            if not self.maze.clear(*point, *self.maze.centers[idx], p.radius):
                continue
            mine = self.minefield.risk_at(point, p.radius + 13)
            if mine > 8:
                continue
            lateral = abs((point[0] - pose[0]) * nx + (point[1] - pose[1]) * ny)
            score = (0.5 * min(100, lateral) - 0.13 * travel - 0.12 * abs(distance(point, enemy.pose) - 130)
                     - self.exposure(point, enemies) + 4 * len(self.maze.links[idx]) - 3 * mine)
            if score > best_score:
                best, best_score = point, score
        if best is not None:
            self.flank = best, tick + 140
        return best

    def _crossing_cost(self, angle, direction):
        p = self.physics
        forward = self.maze.size / p.speed[1] + abs(angle_error(angle, direction)) / p.turn_step
        reverse = self.maze.size / -p.speed[-1] + abs(angle_error(angle, direction + pi)) / p.turn_step
        if forward <= reverse:
            return forward, direction
        return reverse, (direction + pi) % tau

    def _search(self, pose, goal, enemies, deadline):
        p, maze = self.physics, self.maze
        start = maze.cell(*pose[:2])
        steps = maze.distances[goal]
        queue, best, parents, costs, crossings = [], {}, {}, {}, {}
        for node in (start, *maze.links[start]):
            point = maze.centers[node]
            if not maze.clear(*pose[:2], *point, p.radius):
                continue
            gap = distance(pose, point)
            heading = bearing(pose, point) if gap > 7 else pose[2]
            cost = gap / p.speed[1] + turn_to_drive(pose[2], heading) / p.turn_step
            state = node, round(heading / (pi / 2)) % 4
            best[state], parents[state] = cost, None
            heappush(queue, (cost + steps[node] * maze.size / p.speed[1], cost, state, heading))
        frontier = None
        frontier_score = float("inf")
        for iteration in range(66):
            if not queue or iteration % 3 == 0 and perf_counter() >= deadline:
                break
            _, cost, state, angle = heappop(queue)
            node = state[0]
            if cost > best[state] + EPS:
                continue
            progress = steps[node] * 100 + cost * 0.1
            if progress < frontier_score:
                frontier, frontier_score = state, progress
            if node == goal:
                break
            here = maze.centers[node]
            for other in maze.links[node]:
                point = maze.centers[other]
                if other not in costs:
                    danger = self.exposure(point, enemies) + 2.8 * self.minefield.risk_at(point, p.radius + 14)
                    costs[other] = 0.57 * danger + (13 if len(maze.links[other]) == 1 and other != goal else 0)
                corridor = min(node, other), max(node, other)
                if corridor not in crossings:
                    crossings[corridor] = 3.2 * self.minefield.risk_between(here, point, p.radius + 8)
                edge, heading = self._crossing_cost(angle, bearing(here, point))
                new_cost = cost + edge + costs[other] + crossings[corridor]
                successor = other, round(heading / (pi / 2)) % 4
                if new_cost < best.get(successor, float("inf")):
                    best[successor], parents[successor] = new_cost, state
                    heappush(queue, (new_cost + steps[other] * maze.size / p.speed[1],
                                     new_cost, successor, heading))
        trail = []
        while frontier is not None:
            trail.append(frontier[0])
            frontier = parents[frontier]
        return trail[::-1]

    def waypoint(self, pose, target, enemies, tick, purpose, deadline):
        p, maze = self.physics, self.maze
        if (maze.clear(*pose[:2], *target[:2], p.radius)
                and not self.minefield.risk_between(pose, target, p.radius + 5)):
            return target
        start, goal = maze.cell(*pose[:2]), maze.cell(*target[:2])
        key = goal, purpose
        if (
            (tick >= self.route_until or self.route_key != key or start not in self.route_cells)
            and perf_counter() < deadline
        ):
            self.route_cells = self._search(pose, goal, enemies, deadline)
            self.route_key, self.route_until = key, tick + 12
        if self.route_key == key:
            trail = self.route_cells
            if start in trail:
                trail = trail[trail.index(start):]
            for idx in reversed(trail[:3]):
                point = maze.centers[idx]
                if (distance(pose, point) > 12 and maze.clear(*pose[:2], *point, p.radius)
                        and not self.minefield.risk_between(pose, point, p.radius + 5)):
                    return point
        point = maze.waypoint(pose, target, p.radius)
        if not self.minefield.risk_between(pose, point, p.radius + 5):
            return point
        exits = [maze.centers[node] for node in (start, *maze.links[start])]
        exits = [exit for exit in exits if distance(pose, exit) > 12
                 and maze.clear(*pose[:2], *exit, p.radius)
                 and not self.minefield.risk_between(pose, exit, p.radius + 5)]
        return min(exits, key=lambda exit: maze.route_length(exit, target) + self.exposure(exit, enemies),
                   default=pose[:2])

    def plan(self, pose, me, enemy, enemies, obs, deadline):
        p = self.physics
        tick = obs["tick"]
        if me["item"] is None and obs["boxes"]:
            box = self.box_target(pose, enemies, obs["boxes"], deadline)
            if box is not None:
                return Route(self.waypoint(pose, box, enemies, tick, "box", deadline), "box")
        if perf_counter() < deadline:
            flank = self.flank_target(pose, enemy, enemies, tick)
            if flank is not None:
                return Route(self.waypoint(pose, flank, enemies, tick, "flank", deadline), "flank")

        target = enemy.pose[:2]
        gap = distance(pose, target)
        if gap < 202 and self.maze.clear(*pose[:2], *target, 0):
            exposed = abs(angle_error(enemy.pose[2], bearing(enemy.pose, pose))) < 0.65
            low_ammo = not me["ammo"] and me["item"] is None
            shield_edge = enemy.shield > 16 and me["shield_ticks"] == 0
            spacing = 155 if low_ammo or shield_edge else 117 if exposed and not me["shield_ticks"] else 91
            if me["item"] == "laser":
                spacing = 139
            if gap < spacing + 28:
                scale = max(-1.3, (gap - spacing) / max(gap, 1))
                point = pose[0] + (target[0] - pose[0]) * scale, pose[1] + (target[1] - pose[1]) * scale
                if (self.maze.clear(*pose[:2], *point, p.radius)
                        and not self.minefield.risk_between(pose, point, p.radius + 5)):
                    return Route(point, "duel")
                if scale < -0.08:
                    cell = self.maze.cell(*pose[:2])
                    options = [self.maze.centers[node] for node in (cell, *self.maze.links[cell])]
                    exits = [option for option in options if self.maze.clear(*pose[:2], *option, p.radius)
                             and not self.minefield.risk_between(pose, option, p.radius + 5)]
                    if exits:
                        retreat = max(exits, key=lambda option: distance(option, target)
                                      - 2.5 * self.exposure(option, enemies)
                                      - 5.0 * self.minefield.risk_at(option, p.radius + 12))
                        if distance(pose, retreat) > 12:
                            return Route(retreat, "retreat")
        return Route(self.waypoint(pose, target, enemies, tick, "fight", deadline), "fight")


@dataclass(slots=True, frozen=True)
class GunLane:
    start: Point
    dx: float
    dy: float
    weight: float

    def penalty(self, point):
        x, y = point[:2]
        if (x - self.start[0]) * self.dx + (y - self.start[1]) * self.dy < 0:
            return 0.0
        gap = unit_clearance(*self.start, self.dx, self.dy, x, y) ** 0.5
        return self.weight * max(0.0, 33 - gap)


@dataclass(slots=True)
class Maneuver:
    control: Control
    path: list[Pose]
    exposure: Exposure
    value: float

    def rank(self, shield, benefit=0.0, exposure=None):
        risk = self.exposure if exposure is None else exposure
        death, spent = risk.outcome(shield)
        value = self.value + benefit - risk.margin - risk.soft - 20 * spent
        return death == 0, death, value


class Driving:
    def __init__(self, physics, defense):
        self.physics = physics
        self.defense = defense

    def lanes(self, pose, enemies):
        lanes = []
        for enemy in enemies:
            shooter = enemy.pose
            if distance(pose, shooter) > 242:
                continue
            start = self.physics.muzzle(shooter, self.physics.bullet_radius)
            if start is None:
                continue
            heading = shooter[2]
            dx, dy = 210 * cos(heading), 210 * sin(heading)
            wall = self.physics.maze.sweep(*start, dx, dy, self.physics.bullet_radius)
            reach = wall.fraction if wall is not None else 1.0
            if reach < 0.04:
                continue
            weight = 0.27 if len(enemies) == 1 else 0.34
            if enemy.track.tick - enemy.track.last_shot <= 25:
                weight += 0.08
            lanes.append(GunLane(start, dx * reach, dy * reach, weight))
        return lanes

    def plan(self, pose, route, aim, hazards, mines, lanes, tick, shield, previous, deadline):
        p = self.physics
        destination = route.waypoint
        gap = distance(pose, destination)
        heading = bearing(pose, destination) if gap > 7 else pose[2]
        horizon = DODGE_TICKS if hazards.threats_near or mines else 27
        candidates = {}
        reserves = {}

        def evaluate(control, path):
            exposure = self.defense.evaluate(path, hazards, mines, tick)
            early, middle, last = path[REACTION], path[12], path[-1]
            progress = (0.68 * (gap - distance(last, destination))
                        + 0.44 * (gap - distance(middle, destination)))
            traffic = sum(max(lane.penalty(middle), lane.penalty(last) * 0.86) for lane in lanes)
            tactical = route.purpose in ("duel", "fight")
            value = (0.72 if tactical and aim is not None else 0.94) * progress - traffic
            if gap > 9:
                value -= 8.5 * turn_to_drive(early[2], heading)
            if control == previous:
                value += 0.85
            if aim is not None:
                aim_weight = 24 if tactical else 4.0
                value -= aim_weight * (0.62 * abs(angle_error(early[2], aim))
                                       + 0.38 * abs(angle_error(middle[2], aim)))
            if control[0] and distance(pose, early) < 0.6:
                value -= 3
            return Maneuver(control, path, exposure, value)

        controls = tuple(dict.fromkeys((previous, *CONTROLS)))
        for index, control in enumerate(controls):
            if index >= 3 and perf_counter() >= deadline:
                break
            move, turn = control
            path = p.path(pose, control, horizon, p.radius, (REACTION, (move, 0)) if turn else None)
            candidates[control] = evaluate(control, path)

        promising = sorted(candidates.values(), key=lambda choice: choice.rank(shield), reverse=True)
        for plan in promising[:5]:
            move, turn = plan.control
            alternatives = tuple(dict.fromkeys(((8, (move, 0)), (REACTION, (1, 0)),
                                                (REACTION, (-1, 0)), (REACTION, (0, turn)))))
            for switch, after in alternatives:
                if perf_counter() >= deadline:
                    return list(candidates.values()) + list(reserves.values())
                if switch == 8 and not turn or switch == REACTION and after == (move, 0):
                    continue
                path = p.path(pose, plan.control, switch, p.radius)
                if switch == REACTION and after[1] and move == 0:
                    p.extend(path, after, min(10, horizon - switch), p.radius)
                    p.extend(path, (1, 0), horizon - len(path) + 1, p.radius)
                else:
                    p.extend(path, after, horizon - switch, p.radius)
                alternate = evaluate(plan.control, path)
                best = candidates[plan.control]
                if alternate.rank(shield) > best.rank(shield):
                    candidates[plan.control] = alternate
                    alternate, best = best, alternate
                saved = reserves.get(plan.control)
                if (alternate.exposure.contacts != best.exposure.contacts or
                        distance(alternate.path[16], best.path[16]) > 10):
                    if saved is None or alternate.rank(shield) > saved.rank(shield):
                        reserves[plan.control] = alternate
                elif saved is best:
                    del reserves[plan.control]
        return list(candidates.values()) + list(reserves.values())


@dataclass(slots=True, frozen=True)
class ShotRating:
    value: float = 0.0
    self_hit: int = 0
    self_chance: float = 0.0


class Gunnery:
    def __init__(self, physics, seat):
        self.physics = physics
        self.seat = seat
        self.aim = None
        self.aim_target = None
        self.aim_laser = False
        self.refresh_at = 0

    def hit_time(self, leg, path, radius, delay=0):
        """Use a conservative block filter, then the referee's per-tick hit check."""
        first = floor(leg.start + EPS) + 1
        last = min(ceil(leg.end - EPS), len(path) - delay - 1)
        for block in range(first, last + 1, 6):
            end = min(last, block + 5)
            x, y, dx, dy = leg.segment(max(block - 1, leg.start), min(end, leg.end))
            xx, yy = path[delay + block][:2]
            reach = radius + (end - block) * self.physics.speed[1]
            if unit_clearance(x, y, dx, dy, xx, yy) > reach * reach + EPS:
                continue
            for step in range(block, end + 1):
                t0, t1 = max(leg.start, step - 1), min(leg.end, step)
                x, y, dx, dy = leg.segment(t0, t1)
                xx, yy = path[delay + step][:2]
                fraction = sweep_circle(x, y, dx, dy, xx, yy, radius)
                if before_wall(fraction, leg.wall and t1 >= leg.end - EPS):
                    return t0 + fraction * (t1 - t0)
        return float("inf")

    def ray(self, pose, laser):
        p = self.physics
        radius = 0 if laser else p.bullet_radius
        muzzle = p.muzzle(pose, radius)
        if muzzle is None:
            return ()
        speed = 1.0 if laser else p.bullet_step
        velocity = speed * cos(pose[2]), speed * sin(pose[2])
        length = p.laser_length if laser else min(p.bullet_life, SHOT_TICKS)
        limit = p.laser_bounces if laser else p.bullet_bounces
        return tuple(p.legs(muzzle, velocity, length, radius, 0, limit))

    def first_hit(self, legs, path, radius, laser, delay, owner=False):
        if laser:
            xx, yy = path[min(len(path) - 1, delay + 1)][:2]
        for leg in legs:
            if owner and leg.bounces == 0:
                continue
            if not laser:
                time = self.hit_time(leg, path, radius, delay)
                if time != float("inf"):
                    return time
                continue
            dx, dy = leg.vx * (leg.end - leg.start), leg.vy * (leg.end - leg.start)
            fraction = sweep_circle(leg.x, leg.y, dx, dy, xx, yy, radius)
            if before_wall(fraction, leg.wall):
                return leg.start + fraction * (leg.end - leg.start)
        return float("inf")

    def score(self, pose, own_path, enemies, laser, coverage, delay=0, rays=None):
        radius = self.physics.radius + (0 if laser else self.physics.bullet_radius)
        prepared = rays.get(pose) if rays is not None else None
        if prepared is None:
            legs = self.ray(pose, laser)
            possibilities = []
            if legs:
                reach = (self.physics.bullet_step + self.physics.speed[1]) * SHOT_TICKS + 45
                for enemy in enemies:
                    if laser or distance(pose, enemy.pose) <= reach:
                        times = [self.first_hit(legs, branch.path, radius, laser, delay)
                                 for branch in enemy.branches]
                        if times:
                            possibilities.append((enemy, times))
            if rays is not None:
                rays[pose] = legs, possibilities
        else:
            legs, possibilities = prepared
        if not legs:
            return ShotRating()
        self_hit = self.first_hit(legs, own_path, radius, laser, 0, owner=True)
        if not possibilities:
            return ShotRating(self_hit=1 if laser and self_hit != float("inf") else
                              impact_tick(self_hit) if self_hit != float("inf") else 0,
                              self_chance=float(self_hit != float("inf")))

        focal = possibilities[0][0]
        value, danger = 0.0, 0.0
        for world, branch in enumerate(focal.branches):
            victims = []
            first = self_hit
            for enemy, times in possibilities:
                index = world if enemy.seat == focal.seat else (world + enemy.seat + 1) % len(times)
                index %= len(times)
                hit = times[index]
                if hit == float("inf") or hit > first + EPS:
                    continue
                if hit < first - EPS:
                    first, victims = hit, []
                victims.append((enemy, index))
            if self_hit != float("inf") and self_hit <= first + EPS:
                danger += branch.weight
            for enemy, index in victims:
                impact = 1 if laser else impact_tick(first)
                impact += delay
                old = coverage.get((enemy.seat, index), float("inf"))
                shielded = enemy.shield >= impact
                reward = (0.57 if shielded else 1.22) if laser else (0.52 if shielded else 1.18)
                if old <= impact + 6:
                    if shielded and old <= enemy.shield:
                        reward = max(reward, 0.95)
                    elif not shielded and old > enemy.shield:
                        reward *= 0.32
                if not laser:
                    reward *= max(0.34, 1 - 0.0074 * impact)
                value += branch.weight * reward
        step = 0
        if danger > 0:
            step = 1 if laser else impact_tick(self_hit)
        return ShotRating(value, step, danger)

    def existing_coverage(self, obs, origin, enemies, deadline):
        p = self.physics
        result = {}
        own = [shot for shot in obs["projectiles"]
               if shot["owner_id"] == self.seat and shot["kind"] == "bullet"]
        own.sort(key=lambda shot: min(hypot(shot["x"] - e.pose[0], shot["y"] - e.pose[1])
                                      for e in enemies[:2]))
        for shot in own[:5]:
            if perf_counter() >= deadline:
                break
            velocity = shot["vx"] / p.rate, shot["vy"] / p.rate
            legs = tuple(p.legs((shot["x"], shot["y"]), velocity, min(68, shot["life_ticks"]),
                                p.bullet_radius, shot["bounces"], p.bullet_bounces))
            if not legs:
                continue
            for enemy in enemies[:2]:
                if distance(origin, enemy.pose) > 335:
                    continue
                for index, branch in enumerate(enemy.branches):
                    hit = self.first_hit(legs, branch.path, p.radius + p.bullet_radius, False, 0)
                    key = enemy.seat, index
                    if hit != float("inf"):
                        result[key] = min(impact_tick(hit), result.get(key, float("inf")))
        return result

    def lead(self, origin, enemy, laser):
        p = self.physics
        path = enemy.branches[0].path
        step = 1
        if not laser:
            for _ in range(4):
                gap = distance(origin, path[step])
                step = min(len(path) - 1, max(1, round((gap - p.muzzle_offset) / p.bullet_step)))
        return path[step][:2]

    def bank_angles(self, pose, enemy, laser):
        p = self.physics
        x, y, heading = pose
        tx, ty = self.lead(pose, enemy, laser)
        radius = 0 if laser else p.bullet_radius
        reach = 390 if laser else SHOT_TICKS * p.bullet_step + p.muzzle_offset + 10
        options = []
        for horizontal, near, far, low, high in p.maze.faces:
            across, along = (y, x) if horizontal else (x, y)
            face = near - radius if across < near else far + radius
            offset = across - face
            if abs(offset) < 11 or abs(offset) > 0.54 * reach or along < low - reach or along > high + reach:
                continue
            eta = 1
            mirrored = tx, ty
            for _ in range(2):
                gx, gy = enemy.branches[0].path[eta][:2]
                if laser:
                    gx, gy = tx, ty
                mirrored = (gx, 2 * face - gy) if horizontal else (2 * face - gx, gy)
                eta = min(SHOT_TICKS, max(1, round((distance(pose, mirrored) - p.muzzle_offset) / p.bullet_step)))
            end, side = (mirrored[1], mirrored[0]) if horizontal else mirrored
            if (end - face) * offset >= 0:
                continue
            contact = along + offset / (across - end) * (side - along)
            length = distance(pose, mirrored)
            if low + 1 <= contact <= high - 1 and length <= reach:
                angle = bearing(pose, mirrored)
                options.append((length + 66 * abs(angle_error(heading, angle)), angle))
        return [angle for _, angle in sorted(options)[:7]]

    def guidance(self, pose, enemies, laser, tick, deadline):
        enemy = enemies[0]
        p = self.physics
        gap = distance(pose, enemy.pose)
        if gap > (800 if laser else 325) or not enemy.branches:
            self.aim = None
            return None
        direct = bearing(pose, self.lead(pose, enemy, laser))
        fallback = direct if p.maze.clear(*pose[:2], *enemy.pose[:2], p.bullet_radius) else None
        if tick < self.refresh_at and self.aim_target == enemy.seat and self.aim_laser == laser:
            return self.aim if self.aim is not None else fallback
        if perf_counter() >= deadline:
            return fallback
        self.aim_target, self.aim_laser, self.refresh_at = enemy.seat, laser, tick + 6

        angle = pose[2]
        options = [angle, direct, bearing(pose, enemy.pose)]
        if self.aim is not None:
            options.append(self.aim)
        options.extend(self.bank_angles(pose, enemy, laser))
        for offset in (0.10, 0.25, 0.48, 0.8, 1.15):
            options.extend((angle + offset, angle - offset))
        if laser:
            options.extend((angle + 1.7, angle - 1.7, angle + pi))
        offsets = dict.fromkeys(round(angle_error(angle, other) / p.turn_step) for other in options)
        best, best_value = fallback, 0.09
        standing = [pose] * (DODGE_TICKS + 1)
        for index, steps in enumerate(offsets):
            if index >= 15 or perf_counter() >= deadline:
                break
            heading = angle + steps * p.turn_step
            rating = self.score((*pose[:2], heading), standing, enemies, laser, {},
                                min(abs(steps), 8))
            value = rating.value - 0.16 * abs(steps) * p.turn_step - rating.self_chance * 1.1
            if value > best_value:
                best, best_value = heading, value
        self.aim = best
        return best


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


class Items:
    def __init__(self, physics, mines, seat, guided_autopilot=None):
        self.physics = physics
        self.mines = mines
        self.seat = seat
        self.guided_autopilot = guided_autopilot

    def collecting_box(self, start, end, boxes):
        radius = self.physics.radius + self.physics.box_radius
        dx, dy = end[0] - start[0], end[1] - start[1]
        return any(sweep_circle(*start[:2], dx, dy, box["x"], box["y"], radius) is not None
                   for box in boxes)

    def shield_value(self, exposure, shield, life):
        if shield:
            return 0.0
        soon = exposure.contacts[0][0] if exposure.contacts else 0
        if soon and soon <= REACTION:
            death, _ = exposure.outcome(0)
            protected, _ = exposure.outcome(life)
            if not protected or protected > death:
                return 12.0
        if exposure.first_likely and exposure.first_likely <= 2:
            return 14.0
        return 0.0

    def mine_value(self, plan, enemies, deadline):
        return 0.0

    def _guided_enemies(self, enemies):
        p = self.physics
        return [
            (
                e.pose[0],
                e.pose[1],
                cos(e.pose[2]) * p.speed[e.track.drive] * p.rate,
                sin(e.pose[2]) * p.speed[e.track.drive] * p.rate,
                e.shield,
            )
            for e in enemies
        ]

    def launch_value(self, plan, enemies):
        pose = plan.path[1]
        if self.guided_autopilot.can_launch(pose[0], pose[1], pose[2], self._guided_enemies(enemies)):
            return 20.0
        return 0.0

    def guided_control(self, shot, enemies, deadline):
        turn = self.guided_autopilot.choose_turn(shot, self._guided_enemies(enemies))
        return (1, turn), 1


@dataclass(slots=True, frozen=True)
class Trigger:
    tick: int
    kind: str
    ammo: int
    reload: int
    charges: int
    angle: float


def with_hit(exposure, step):
    if not step:
        return exposure
    contacts = dict(exposure.contacts)
    contacts[step] = contacts.get(step, 0) + 1
    return Exposure(sorted(contacts.items()), exposure.margin, exposure.soft, exposure.first_likely)


class Strategy:
    def __init__(self, init, rng):
        self.physics = Physics(init["arena"], init["rules"])
        self.seat = init["self_id"]
        self.opponents = Opponents(self.physics, self.seat)
        self.mines = Minefield(self.physics)
        self.defense = Defense(self.physics, self.seat, self.mines)
        self.driving = Driving(self.physics, self.defense)
        self.navigation = Navigation(self.physics, self.mines, rng.randrange(132, 185))
        self.gunnery = Gunnery(self.physics, self.seat)
        self.items = Items(self.physics, self.mines, self.seat,
                           _SharedGuidedAutopilot(init["arena"], init["rules"]))
        self.tie = {seat: rng.random() for seat in range(8)}
        self.target = None
        self.previous_control = (0, 0)
        self.pending = None
        self.last_fire = -1000
        self.last_angle = 0.0
        self.mine_retry = 0

    def observe_trigger(self, me, tick):
        attempt = self.pending
        self.pending = None
        if attempt is None:
            return
        if attempt.kind == "mine" and me["item"] == "mine" and me["item_charges"] >= attempt.charges:
            self.mine_retry = tick + 74
        if attempt.kind != "bullet":
            return
        elapsed = tick - attempt.tick
        if me["ammo"] < attempt.ammo or me["reload_ticks"] > max(0, attempt.reload - elapsed):
            self.last_fire, self.last_angle = attempt.tick, attempt.angle

    def aiming_value(self, me, rating, angle, step):
        since = step - self.last_fire
        ammo = me["ammo"]
        cost = 13.0
        if ammo <= 2:
            cost += 5.5 + min(7.0, me["regen_ticks"] * 0.11)
            if 0 < me["reload_ticks"] <= 27:
                cost += (28 - me["reload_ticks"]) * 0.52
        if since < 16:
            similarity = max(0.0, 1 - abs(angle_error(self.last_angle, angle)) / 0.15)
            cost += (16 - since) * 0.78 + 8.5 * similarity
        return 47 * rating.value - cost

    def fire_option(self, plan, obs, me, enemies, coverage, rays, incumbent, deadline):
        p = self.physics
        kind, live_shield = me["item"], me["shield_ticks"]
        if kind is None and self.items.collecting_box(plan.path[0], plan.path[1], obs["boxes"]):
            return incumbent
        exposure = plan.exposure
        if kind == "shield":
            benefit = self.items.shield_value(exposure, live_shield, p.shield_life)
            shield = p.shield_life
        elif kind == "burst":
            benefit = 0.0
            shield = live_shield
        elif kind == "guided":
            benefit = self.items.launch_value(plan, enemies)
            shield = live_shield
        else:
            if perf_counter() >= deadline:
                return incumbent
            rating = self.gunnery.score(plan.path[1], plan.path, enemies, kind == "laser", coverage, rays=rays)
            benefit = 57 * rating.value - 20 if kind == "laser" else self.aiming_value(
                me, rating, plan.path[1][2], obs["tick"])
            benefit -= 32 * rating.self_chance
            shield = live_shield
            if rating.self_hit and (rating.self_chance >= 0.23 or rating.self_hit <= 10 or kind == "laser"):
                exposure = with_hit(exposure, rating.self_hit)
        if benefit <= 0:
            return incumbent
        rank = plan.rank(shield, benefit, exposure)
        if rank > incumbent[0]:
            return rank, plan, True
        return incumbent

    def decide(self, obs):
        start = perf_counter()
        deadline = start + 0.035
        tick = obs["tick"]
        me = next(tank for tank in obs["tanks"] if tank["id"] == self.seat)
        pose = me["x"], me["y"], me["angle"]
        enemies = self.opponents.observe(obs)
        if not enemies:
            return self.action((0, 0), False, (0, 0), obs["time_left_ticks"])
        self.observe_trigger(me, tick)
        self.mines.observe(obs)
        mines = self.mines.near(pose, 111)
        hazards = self.defense.forecast(obs, pose, start + 0.008)
        target = self.navigation.target(pose, enemies, self.target, self.tie)
        self.target = target.seat
        enemies.sort(key=lambda enemy: (enemy.seat != self.target, distance(pose, enemy.pose)))
        self.opponents.predict(enemies, self.target, start + 0.0125)
        route = self.navigation.plan(pose, me, target, enemies, obs, start + 0.016)
        guided = obs["guided_projectile"]
        missile, missile_hold = (0, 0), REACTION
        if guided:
            missile, missile_hold = self.items.guided_control(guided, enemies, start + 0.020)

        kind = me["item"]
        aim = None
        if not guided and (kind == "laser" or kind is None and me["ammo"]):
            if route.purpose == "duel" or route.purpose == "fight":
                aim = self.gunnery.guidance(pose, enemies, kind == "laser", tick, start + 0.019)
        lanes = self.driving.lanes(pose, enemies)
        shield = me["shield_ticks"]
        driving_budget = start + (0.028 if hazards.short_range else 0.025)
        plans = self.driving.plan(pose, route, aim, hazards, mines, lanes, tick, shield,
                                  self.previous_control, driving_budget)
        ordered = sorted(plans, key=lambda plan: plan.rank(shield), reverse=True)
        best = ordered[0]
        choice = best.rank(shield), best, False

        ready = not me["fire_latched"] and not guided and (
            bool(me["ammo"]) if kind is None else me["item_cooldown_ticks"] == 0
        )
        if kind == "burst":
            ready = False
        if ready and perf_counter() < deadline - 0.0015:
            coverage, rays = {}, {}
            if kind is None and me["active_projectiles"]:
                coverage = self.gunnery.existing_coverage(obs, pose, enemies, min(deadline - 0.004, perf_counter() + 0.002))
            by_control = {}
            alternatives = []
            for plan in ordered:
                if plan.control in by_control:
                    alternatives.append(plan)
                else:
                    by_control[plan.control] = plan
            primary = list(by_control.values())
            preferred = primary[:3]
            if aim is not None:
                preferred = sorted(primary, key=lambda item: abs(angle_error(item.path[1][2], aim)))[:2]
            # Reuse the same ray for continuations that start with an identical movement and shot.
            pool = (primary[0], *preferred, *primary[:3], *alternatives[:2], *primary)
            candidates = {id(plan): plan for plan in pool}
            for plan in list(candidates.values())[:9]:
                if perf_counter() >= deadline - 0.0015:
                    break
                choice = self.fire_option(plan, obs, me, enemies, coverage, rays, choice, deadline - 0.001)

        _, best, fire = choice
        control = best.control
        self.previous_control = control
        if fire:
            self.pending = Trigger(tick, kind or "bullet", me["ammo"], me["reload_ticks"],
                                   me["item_charges"], best.path[1][2])
            if kind == "guided":
                p1 = best.path[1]
                missile = (1, self.items.guided_autopilot.launch_turn(
                    p1[0], p1[1], p1[2], self.items._guided_enemies(enemies)))
        hold = min(REACTION, missile_hold)
        if control[1] and aim is not None:
            error = angle_error(pose[2], aim)
            if error * control[1] > 0:
                hold = max(1, min(hold, round(abs(error) / self.physics.turn_step)))
        if hazards.short_range or hazards.incomplete or best.exposure.contacts or best.exposure.first_likely:
            hold = min(hold, 2)
        if distance(pose, target.pose) < 118 and self.physics.maze.clear(*pose[:2], *target.pose[:2], 0):
            hold = min(hold, 2)
        if fire or me["fire_latched"]:
            hold = 1
        return self.action(control, fire, missile, min(hold, obs["time_left_ticks"]))

    @staticmethod
    def action(control, fire, missile, hold):
        return {"move": control[0], "turn": control[1], "fire": fire, "hold_ticks": hold,
                "missile_move": missile[0], "missile_turn": missile[1]}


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


if __name__ == "__main__":
    serve(lambda init, rng: _SharedBufferEvader(init, Strategy(init, rng).decide))
