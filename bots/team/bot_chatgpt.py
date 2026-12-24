"""TankArena v4 team controller. The shared guard filters allies and checks friendly fire.

Each observation starts a new search. Trace hazards, choose a route, score vehicle
paths, then compare firing options on the first pose of each path. The remaining
path is retained as a possible escape on the next observation. All times used by
the physics model are ticks, except laser rays whose parameter is distance.
"""

from collections import deque
from dataclasses import dataclass, field
from math import atan2, ceil, cos, floor, hypot, pi, sin, tau
from time import perf_counter

from tankarena_sdk import Walls, reflect_velocity, sweep_circle
from tankarena_sdk import serve
from _team_guard import wrap_team_strategy


EPS = 1e-8
CONTROLS = ((0, 0), (1, 0), (-1, 0), (1, -1), (1, 1),
            (-1, -1), (-1, 1), (0, -1), (0, 1))
REACTION = 3
DODGE_TICKS = 34
SHOT_TICKS = 65
BURST_MARGIN = 135

# Cumulative budgets from the observation, reserving time for protocol I/O and jitter.
FORECAST_TIME = 0.007
PREDICT_TIME = 0.010
AIM_TIME = 0.014
DRIVE_TIME = 0.022
DECISION_TIME = 0.030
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
        # Two conservative windows for short movements and longer ray prefixes.
        def windows(limit):
            reach = self.size * 0.5 + limit
            for x, y in self.centers:
                nearby = Walls((), width)
                nearby.rectangles = [r for r in self.walls.rectangles
                                     if r[0] <= x + reach and r[2] >= x - reach
                                     and r[1] <= y + reach and r[3] >= y - reach]
                yield nearby
        self.local = list(windows(48))
        self.medium = list(windows(136))
        self.faces = []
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
        col, row = int(x // self.size), int(y // self.size)
        if 0 <= row < self.rows and 0 <= col < self.cols:
            return row * self.cols + col
        col = max(0, min(self.cols - 1, col))
        row = max(0, min(self.rows - 1, row))
        return row * self.cols + col

    def sweep(self, x, y, dx, dy, radius):
        span = max(abs(dx), abs(dy))
        cell = self.cell(x, y)
        if span + radius < 48:
            return self.local[cell].sweep(x, y, dx, dy, radius)
        if span + radius < 136:
            return self.medium[cell].sweep(x, y, dx, dy, radius)
        # A nearby wall terminates most long rays. Scale the hit back to full length.
        ratio = 120 / span
        hit = self.medium[cell].sweep(x, y, dx * ratio, dy * ratio, radius)
        if hit and hit.fraction < 1 - EPS:
            return type(hit)(hit.fraction * ratio, hit.normals)
        return self.walls.sweep(x, y, dx, dy, radius)

    def clear(self, x, y, xx, yy, radius):
        # The endpoints only need nearby rectangles even for a long line of sight.
        if self.local[self.cell(x, y)].contains(x, y, radius):
            return False
        if self.local[self.cell(xx, yy)].contains(xx, yy, radius):
            return False
        return self.sweep(x, y, xx - x, yy - y, radius) is None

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
    """Use the same move-first update and continuous wall sweeps as the game."""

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
        self.missile_step = items["guided_speed"] / self.rate
        self.missile_turn = items["guided_turn_speed"] / self.rate
        self.burst_step = items["burst_speed"] / self.rate
        self.burst_life = items["burst_life_ticks"]
        self.frag_step = items["burst_frag_speed"] / self.rate
        self.frag_count = items["burst_frag_count"]
        self.frag_life = items["burst_frag_life_ticks"]
        self.magazine = bullet["magazine_size"]
        self.box_interval = items["box_interval_ticks"]
        self.box_latest = items["box_interval_max_ticks"]
        self.box_life = items["box_life_ticks"]
        self.regen = bullet["regen_ticks"]
        self.reload = bullet["reload_ticks"]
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
            if not turn:
                path.extend([path[-1]] * ticks)
                return
            delta = turn * self.turn_step
            path.extend((x, y, angle + step * delta) for step in range(1, ticks + 1))
            return
        dx, dy = self.speed[move] * cos(angle), self.speed[move] * sin(angle)
        wall = self.maze.sweep(x, y, dx * ticks, dy * ticks, radius)
        limit = ticks * wall.fraction if wall is not None else ticks
        for step in range(1, int(limit) + 1):
            path.append((x + dx * step, y + dy * step, angle))
        if limit < ticks:
            path.extend([(x + dx * limit, y + dy * limit, angle)] * (ticks - int(limit)))

    def path(self, pose, control, ticks, radius, switch=None):
        path = [pose]
        first = ticks if switch is None else min(ticks, switch[0])
        self.extend(path, control, first, radius)
        if switch is not None:
            self.extend(path, switch[1], ticks - first, radius)
        return path

    def muzzle(self, pose, radius):
        x, y, angle = pose
        offset = self.muzzle_offset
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
    item: str | None = None
    ammo: int = 8
    regen_at: int = 0
    guiding: bool = False
    picked_at: int = -1000
    anchor: Point | None = None
    anchored_at: int = 0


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
    """Build a short, weighted set of future paths from observed tank motion."""

    def __init__(self, physics, seat):
        self.p = physics
        self.seat = seat
        self.tracks = {}
        self.seen_shots = set()
        self.boxes = {}
        self.last_tick = 0

    def observe(self, obs):
        """Estimate equipment from public pickups and launches. Opponent slots are hidden."""
        tick = obs["tick"]
        p = self.p
        shots = obs["projectiles"]
        new = [s for s in shots if s["id"] not in self.seen_shots]
        self.seen_shots = {s["id"] for s in shots}
        owners = {s["owner_id"] for s in shots if s["kind"] == "guided"}
        boxes = {b["id"]: b for b in obs["boxes"]}
        pickups = {}
        for key, box in self.boxes.items():
            if key in boxes or box["life_ticks"] <= tick - self.last_tick:
                continue
            near = min(obs["tanks"], key=lambda t: hypot(t["x"] - box["x"], t["y"] - box["y"]))
            reach = p.radius + p.box_radius + (tick - self.last_tick) * p.speed[1]
            if hypot(near["x"] - box["x"], near["y"] - box["y"]) <= reach:
                pickups[near["id"]] = box["kind"]
        self.boxes, self.last_tick = boxes, tick
        seen = {}
        for tank in obs["tanks"]:
            seat = tank["id"]
            if seat == self.seat:
                continue
            pose = tank["x"], tank["y"], tank["angle"]
            drive = p.movement(tank["vx"], tank["vy"], pose[2])
            old = self.tracks.get(seat)
            track = Track(pose, tick, drive, shield=tank["shield_ticks"], ammo=p.magazine)
            track.anchor, track.anchored_at = pose[:2], tick
            if old is not None:
                if distance(old.anchor, pose) < 20:
                    track.anchor, track.anchored_at = old.anchor, old.anchored_at
                track.picked_at = old.picked_at
                change = angle_error(old.pose[2], pose[2]) / (max(1, tick - old.tick) * p.turn_step)
                track.turn = 1 if change > 0.30 else -1 if change < -0.30 else 0
                track.turn_bias = 0.78 * old.turn_bias + 0.22 * track.turn
                track.item, track.last_shot = old.item, old.last_shot
                track.ammo, track.regen_at = old.ammo, old.regen_at
                if tick - old.last_shot >= p.reload:
                    track.ammo = p.magazine
                elif track.ammo < p.magazine and tick >= old.regen_at:
                    track.ammo += 1
                    track.regen_at += p.regen
            # A missed instant beam or a pickup spent between observations may be invisible.
            if tick - track.picked_at > 320:
                track.item = None
            if seat in pickups:
                track.picked_at = tick
                track.item = pickups[seat]
            if track.shield and track.item == "shield":
                track.item = None
            for shot in new:
                if shot["owner_id"] != seat:
                    continue
                # A burst can detonate before its parent appears in an observation.
                if shot["kind"] == "frag" and track.item != "burst":
                    continue
                track.item = None
                if shot["kind"] == "bullet":
                    if track.ammo == p.magazine:
                        track.regen_at = tick + p.regen - 1
                    track.last_shot = tick - 1
                    track.ammo = max(0, track.ammo - 1)
            track.guiding = seat in owners
            seen[seat] = track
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
                if index >= 2 and ((enemy.seat != preferred and index >= 3) or perf_counter() >= deadline):
                    break
                path = self.p.path(enemy.pose, control, SHOT_TICKS + 8,
                                         self.p.radius, (duration, after))
                enemy.branches.append(Hypothesis(weight, path))
            total = sum(branch.weight for branch in enemy.branches)
            for branch in enemy.branches:
                branch.weight /= total


@dataclass(slots=True, frozen=True)
class Incoming:
    key: int
    x: float
    y: float
    dx: float
    dy: float
    wall: bool
    radius: float


@dataclass(slots=True)
class Hazards:
    bins: list[list[Incoming]]
    beams: list
    guided: list
    bursts: list
    incomplete: bool
    short_range: bool


@dataclass(slots=True)
class Exposure:
    contacts: list[tuple[int, int]]
    margin: float = 0.0
    soft: float = 0.0
    first_likely: int = 0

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
    """Bin exact swept contacts by tick. Score uncertain steering and beams separately."""

    def __init__(self, physics, seat):
        self.p = physics
        self.seat = seat
        self.turn_cache = {}

    def laser_lines(self, enemies, pose, deadline):
        """Moving along the firing axis keeps a beam on the same line. Test each turn."""
        p = self.p
        lines = []
        for enemy in enemies:
            if enemy.track.item != "laser":
                continue
            x, y, heading = enemy.pose
            for offset in (0, 1, -1, 2, -2, 3, -3, 4, -4):
                if perf_counter() >= deadline:
                    return lines
                angle = heading + offset * p.turn_step
                start = p.muzzle((x, y, angle), 0)
                if start is None:
                    continue
                for leg in p.legs(start, (cos(angle), sin(angle)), p.laser_length, 0, 0, p.laser_bounces):
                    length = leg.end - leg.start
                    dx, dy = length * leg.vx, length * leg.vy
                    own = sweep_circle(leg.x, leg.y, dx, dy, x, y, p.radius) if leg.bounces else None
                    if own is not None:
                        dx, dy = dx * own, dy * own
                    if unit_clearance(leg.x, leg.y, dx, dy, *pose[:2]) < (p.radius + 24) ** 2:
                        lines.append((max(1, abs(offset)), leg.x, leg.y, dx, dy))
                    if own is not None:
                        break
        return lines

    def forecast(self, obs, pose, enemies, deadline):
        p = self.p
        bins = [[] for _ in range(DODGE_TICKS + 1)]
        guided, bursts, ranked = [], [], []
        self.turn_cache = {}
        for shot in obs["projectiles"]:
            kind = shot["kind"]
            gap = hypot(shot["x"] - pose[0], shot["y"] - pose[1])
            if kind == "guided":
                if shot["owner_id"] != self.seat and gap < 290:
                    guided.append(shot)
                continue
            if kind == "burst" and gap < 260:
                bursts.append(shot)
            speed = p.frag_step if kind == "frag" else p.burst_step if kind == "burst" else p.bullet_step
            soon = (gap - p.radius - 16) / (speed + p.speed[1])
            # A parent can expire out of reach while its fragments can still hit us.
            if (soon <= min(DODGE_TICKS, shot["life_ticks"])
                    or kind == "burst" and shot["life_ticks"] < DODGE_TICKS):
                ranked.append((soon, shot["id"], shot))
        ranked.sort()
        incomplete = False
        for idx, (_, _, shot) in enumerate(ranked):
            if idx >= 6 and perf_counter() > deadline:
                incomplete = True
                break
            self.trace(shot, bins, pose)
        short = bool(guided or bursts or ranked and ranked[0][0] < 11)
        beams = self.laser_lines(enemies, pose, deadline)
        return Hazards(bins, beams, guided, bursts, incomplete, short or bool(beams))

    def trace(self, shot, bins, origin, delay=0):
        p = self.p
        kind = shot["kind"]
        radius, limit = p.bullet_radius, p.bullet_bounces
        if kind == "frag":
            radius, limit = p.frag_radius, p.frag_bounces
        elif kind == "burst":
            radius, limit = p.burst_radius, p.burst_bounces
        horizon = min(DODGE_TICKS - delay, shot["life_ticks"])
        velocity = shot["vx"] / p.rate, shot["vy"] / p.rate
        contact = p.radius + radius
        leg = None
        for leg in p.legs((shot["x"], shot["y"]), velocity, horizon, radius, shot["bounces"], limit):
            if not leg.bounces and shot["owner_id"] == self.seat and kind != "frag":
                continue
            for step in range(floor(leg.start + EPS) + 1, ceil(leg.end - EPS) + 1):
                start, end = max(leg.start, step - 1), min(leg.end, step)
                x, y, dx, dy = leg.segment(start, end)
                reach = contact + 18 + (step + delay) * p.speed[1]
                if abs(x - origin[0]) <= reach and abs(y - origin[1]) <= reach:
                    wall = leg.wall and end >= leg.end - EPS
                    bins[step + delay].append(Incoming(shot["id"], x, y, dx, dy, wall, contact))

        if kind == "burst" and leg is not None and (
                leg.end < horizon - EPS or shot["life_ticks"] <= horizon):
            # Automatic explosions add fragments after this step. Manual ones move immediately.
            when = impact_tick(leg.end)
            x = leg.x + (leg.end - leg.start) * leg.vx
            y = leg.y + (leg.end - leg.start) * leg.vy
            if when < DODGE_TICKS and hypot(x - origin[0], y - origin[1]) <= (
                    (DODGE_TICKS - when) * p.frag_step + DODGE_TICKS * p.speed[1] + contact):
                angle = atan2(leg.vy, leg.vx)
                for i in range(p.frag_count):
                    a = angle + tau * i / p.frag_count
                    self.trace(dict(kind="frag", id=-1 - shot["id"] * p.frag_count - i,
                                    x=x, y=y, vx=p.frag_step * p.rate * cos(a),
                                    vy=p.frag_step * p.rate * sin(a),
                                    owner_id=shot["owner_id"], bounces=0, life_ticks=p.frag_life),
                               bins, origin, when)

    def pursuit(self, path, shot, lead):
        """Simulate a turning pursuer against this particular escape, reusing shared prefixes."""
        p = self.p
        x, y, angle = shot["x"], shot["y"], shot["angle"]
        radius = p.radius + p.bullet_radius
        node = self.turn_cache.setdefault(shot["id"], {})
        nearest = 300
        for step in range(1, min(len(path) - 1, shot["life_ticks"], DODGE_TICKS) + 1):
            xx, yy, _ = path[step]
            tx, ty, _ = path[min(step + lead, len(path) - 1)]
            err = angle_error(angle, atan2(ty - y, tx - x))
            turn = 1 if err > p.missile_turn / 2 else -1 if err < -p.missile_turn / 2 else 0
            if turn not in node:
                a = angle + turn * p.missile_turn
                dx, dy = p.missile_step * cos(a), p.missile_step * sin(a)
                wall = p.maze.sweep(x, y, dx, dy, p.bullet_radius)
                node[turn] = a, dx, dy, wall.fraction if wall else 2.0, {}
            angle, dx, dy, limit, node = node[turn]
            gap = hypot(x - xx, y - yy)
            nearest = min(nearest, gap)
            if gap <= radius + p.missile_step:
                hit = sweep_circle(x, y, dx, dy, xx, yy, radius)
                if hit is not None and hit < limit - EPS:
                    return step, 420 - 10 * step
            if limit <= 1:
                return 0, 0
            x, y = x + dx, y + dy
        return 0, max(0, 88 - hypot(x - xx, y - yy)) + max(0, 38 - nearest) * 2

    def evaluate(self, path, hazards):
        contacts, removed = [], set()
        margin = soft = 0.0
        first_likely = 0
        for step in range(1, len(path)):
            pieces = hazards.bins[step]
            if not pieces:
                continue
            xx, yy, _ = path[step]
            hits = 0
            for piece in pieces:
                if abs(xx - piece.x) > 36 or abs(yy - piece.y) > 36 or piece.key in removed:
                    continue
                gap2 = unit_clearance(piece.x, piece.y, piece.dx, piece.dy, xx, yy)
                radius = piece.radius
                if gap2 > (radius + 9) ** 2:
                    continue
                margin = max(margin, (1 - 0.02 * step) * (radius + 9 - gap2 ** 0.5))
                if gap2 <= radius * radius + EPS:
                    contact = sweep_circle(piece.x, piece.y, piece.dx, piece.dy, xx, yy, radius)
                    if before_wall(contact, piece.wall):
                        hits += 1
                        removed.add(piece.key)
            if hits:
                contacts.append((step, hits))
        for step, x, y, dx, dy in hazards.beams:
            gap = unit_clearance(x, y, dx, dy, *path[step][:2]) ** 0.5
            if gap <= self.p.radius:
                soft += 220 if step == 1 else 55 / step
                first_likely = min(first_likely or step, step)
            soft += max(0, self.p.radius + 6 - gap) * 5 / step
        for shot in hazards.guided:
            # At range, run for cover. Up close, force a turn the missile cannot make.
            origin = shot["x"], shot["y"]
            escape = path[16]
            if distance(origin, path[0]) > 95:
                soft += max(0, 330 - distance(origin, escape)) * 0.55
                if self.p.maze.clear(*origin, *escape[:2], self.p.bullet_radius):
                    soft += 35
            for lead, weight in ((0, 0.55), (8, 0.45)):
                hit, risk = self.pursuit(path, shot, lead)
                soft += weight * risk
                if hit and (not first_likely or hit < first_likely):
                    first_likely = hit
        for shot in hazards.bursts:
            x, y = shot["x"], shot["y"]
            if shot["owner_id"] != self.seat or shot["life_ticks"] < 44:
                for step in (4, 10, 18):
                    gap = hypot(path[step][0] - x - step * shot["vx"] / self.p.rate,
                                path[step][1] - y - step * shot["vy"] / self.p.rate)
                    soft += 0.70 * max(0, BURST_MARGIN - gap)
        return Exposure(contacts, margin, soft, first_likely)


@dataclass(slots=True)
class Route:
    waypoint: Point
    purpose: str
    priority: float = 1.0


class Navigation:
    """Follow a shortest maze path, skipping visible bends and avoiding exposed exits."""

    def __init__(self, physics):
        self.p = physics
        self.maze = physics.maze
        self.anchor = None
        self.flank = None
        self.last_box = 0
        self.pick_position = None
        self.reconsider = 0

    def target(self, pose, enemies, previous):
        def cost(enemy):
            gap = distance(pose, enemy.pose)
            direct = gap < 325 and self.maze.clear(*pose[:2], *enemy.pose[:2], 0)
            cost = gap - 80 if direct else self.maze.route_length(pose, enemy.pose)
            if len(enemies) > 1 and direct:
                facing = abs(angle_error(enemy.pose[2], bearing(enemy.pose, pose)))
                if facing > 1.7:
                    cost -= 42
            if enemy.seat == previous:
                cost -= 45
            if enemy.shield > 18:
                cost += 82
            if enemy.track.guiding or enemy.track.ammo == 0:
                cost -= 42
            return cost
        return min(enemies, key=cost)

    def danger(self, point, enemies):
        total = 0.0
        for enemy in enemies:
            gap = distance(point, enemy.pose)
            if gap > 220 or not self.maze.clear(*enemy.pose[:2], *point[:2], 0):
                continue
            facing = abs(angle_error(enemy.pose[2], bearing(enemy.pose, point)))
            total += (220 - gap) / 9 + 25 * max(0.0, 1 - facing)
            if enemy.shield or enemy.track.item == "laser":
                total += 28
        return total

    def waypoint(self, pose, target, enemies, race=False):
        maze, radius = self.maze, self.p.radius
        if maze.clear(*pose[:2], *target[:2], radius):
            return target[:2]
        node, goal = maze.cell(*pose[:2]), maze.cell(*target[:2])
        steps = maze.distances[goal]
        best = maze.centers[node]
        for _ in range(min(steps[node], 5)):
            options = [n for n in maze.links[node] if steps[n] < steps[node]]
            if not options:
                break
            if len(options) > 1:
                def cost(n):
                    point = maze.centers[n]
                    return (distance(pose, point) + 0.35 * distance(point, target)
                            + 14 * turn_to_drive(pose[2], bearing(pose, point))
                            + self.danger(point, enemies))
                node = min(options, key=cost)
            else:
                node = options[0]
            point = maze.centers[node]
            if not maze.clear(*pose[:2], *point, radius):
                if race:
                    for u in (0.7, 0.45, 0.23):
                        bend = (best[0] + u * (point[0] - best[0]), best[1] + u * (point[1] - best[1]))
                        if maze.clear(*pose[:2], *bend, radius + 0.1):
                            return bend
                break
            best = point
        return best

    def arrival(self, pose, target):
        p = self.p
        first = self.maze.waypoint(pose, target, p.radius)
        # Charge for the directly reachable segment only once. Beyond the bend,
        # the vehicle can cut across cells and starts pickup before reaching the center.
        length = distance(pose, first) - p.radius - p.box_radius
        if first != target:
            cells = self.maze.distances[self.maze.cell(*target)][self.maze.cell(*first)]
            length += (0.76 * cells - 0.15) * self.maze.size
        turn = turn_to_drive(pose[2], bearing(pose, first))
        return max(0.0, length / p.speed[1] + 0.4 * turn / p.turn_step)

    def weapon_escape(self, pose, enemies, obs):
        sources = []
        for enemy in enemies:
            kind = enemy.track.item
            if kind not in ("guided", "burst") or obs["tick"] - enemy.track.picked_at > 150:
                continue
            # A burst carrier facing away still needs to turn before firing at us.
            if (kind == "burst" and distance(pose, enemy.pose) > 2 * self.maze.size
                    and abs(angle_error(enemy.pose[2], bearing(enemy.pose, pose))) > 0.92):
                continue
            sources.append((enemy.pose, kind, False))
        for shot in obs["projectiles"]:
            if shot["kind"] not in ("guided", "burst"):
                continue
            dx, dy = pose[0] - shot["x"], pose[1] - shot["y"]
            # At close range leave the actual dodge to the existing path search.
            if (86 < hypot(dx, dy) < 370 and dx * shot["vx"] + dy * shot["vy"] > 0
                    and any(e.seat == shot["owner_id"] for e in enemies)):
                if shot["kind"] == "burst":
                    # Use the same detonation margin as Defense.evaluate. Recheck
                    # the new direction after a bounce on the next observation.
                    time_left = shot["life_ticks"] / self.p.rate
                    if unit_clearance(shot["x"], shot["y"], shot["vx"] * time_left,
                                      shot["vy"] * time_left, *pose[:2]) > BURST_MARGIN ** 2:
                        continue
                sources.append(((shot["x"], shot["y"]), shot["kind"], True))
        if len(sources) > 1:
            sources.sort(key=lambda src: (not src[2], distance(pose, src[0])))
        for source, kind, incoming in sources:
            escape = self.cover(pose, source, enemies, kind, incoming=incoming)
            if escape:
                return escape
        return None

    def cover(self, pose, source, enemies, kind, *, incoming=False):
        """Break sight without trading the escape corridor for a dead end."""
        maze = self.maze
        here, origin = maze.cell(*pose[:2]), maze.cell(*source[:2])
        steps = maze.distances[origin]
        # Guided shots can follow us around bends. Give bursts a smaller range
        # based on maze distance so a wall can keep a distant fight safe.
        if steps[here] > (4 if kind == "burst" else 6):
            return None
        # Concede a lost box without abandoning a protected firing position.
        if kind == "burst" and not maze.clear(*source[:2], *pose[:2], self.p.burst_radius):
            return None
        self.flank = None
        best, score = pose[:2], -float("inf")
        for node in (here, *maze.links[here]):
            point = maze.centers[node]
            if not maze.clear(*pose[:2], *point, self.p.radius):
                continue
            exits = len(maze.links[node])
            # Also avoid backing down the neck of a two-cell cul-de-sac.
            if node != here and exits == 2 and all(
                    n == here or len(maze.links[n]) == 1 for n in maze.links[node]):
                exits = 1
            value = (distance(point, source) + 27 * steps[node]
                     + 9 * exits - 165 * (exits <= 1) - 2 * self.danger(point, enemies))
            if not maze.clear(*source[:2], *point, self.p.bullet_radius):
                value += 64
            if value > score:
                best, score = point, value
        if incoming:
            return Route(best, "evade", 1.65)
        # Keep the gun on a nearby target while opening the distance.
        return Route(best, "cover", 1.25 if kind == "guided" else 0.94)

    def box(self, pose, enemies, box, protected=False):
        target = box["x"], box["y"]
        arrival = self.arrival(pose, target)
        others = [self.arrival(enemy.pose, target) for enemy in enemies if not enemy.track.item]
        rival = min(others, default=arrival + 60)
        delay = arrival - rival
        # Races within a few moves remain worth contesting. A late arrival
        # otherwise takes us straight into the winner's launch corridor.
        if (not protected and box["kind"] in ("guided", "burst")
                and rival < min(42, box["life_ticks"]) and delay > 14):
            return self.cover(pose, target, enemies, box["kind"])
        if arrival >= box["life_ticks"] - 3:
            return None
        value = {"laser": 102, "shield": 110, "burst": 68, "guided": 95}[box["kind"]]
        if delay < 52 and (arrival < 18 or
                0.08 * arrival + 1.12 * max(0, delay + 5) + 0.74 * self.danger(target, enemies) < value):
            return Route(self.waypoint(pose, target, enemies, race=True), "box", 2.45)
        return None

    def sidestep(self, pose, enemy, enemies, tick, retreat):
        maze = self.maze
        if self.flank:
            point, until = self.flank
            if tick < until and distance(pose, point) > 14:
                return Route(point, "flank")
            self.flank = None
        if self.anchor is None or distance(pose, self.anchor[0]) > 32:
            self.anchor = pose, tick
        if not retreat and tick - self.anchor[1] < 62:
            return None
        self.anchor = pose, tick
        here = maze.cell(*pose[:2])
        options = {here, *maze.links[here]}
        for node in maze.links[here]:
            options.update(maze.links[node])
        best = None
        score = -float("inf")
        for idx in sorted(options):
            point = maze.centers[idx]
            gap = distance(point, enemy.pose)
            if distance(pose, point) < 34 or not maze.clear(*pose[:2], *point, self.p.radius):
                continue
            value = ((0.64 * gap if retreat else -0.44 * abs(gap - 125))
                     - self.danger(point, enemies) + 9 * len(maze.links[idx]))
            if value > score:
                best, score = point, value
        if best:
            self.flank = best, tick + (22 if retreat else 34)
            return Route(best, "flank")
        return None

    def prepare_box(self, pose, enemies, tick):
        """Choose an accessible exit using current positions. No knowledge of the drop."""
        p, maze = self.p, self.maze
        if self.pick_position is None or tick >= self.reconsider:
            cutoff = perf_counter() + 0.00255
            self.reconsider = tick + 21
            ours = maze.cell(*pose[:2])
            home = maze.distances[ours]
            reach = max(0, self.last_box + p.box_interval - tick)
            radius = max(1, min(5, round(reach / 29)))
            them = [(e.pose, maze.distances[maze.cell(*e.pose[:2])]) for e in enemies]
            sites = []
            size = maze.size
            for i, (x, y) in enumerate(maze.centers):
                if len(maze.links[i]) < 2:
                    continue
                if any((o[0] - x)**2 + (o[1] - y)**2 < size*size for o,d in them):
                    continue
                ranks = sorted(d[i] for _,d in them)
                sites.append((i, ranks[0], ranks[1] if len(ranks)>1 else 1000, ranks[-1]))
            # Adjacent cells can have very different proportions of tied shortest paths.
            candidates = [(n,i) for i,n in enumerate(home) if i==ours
                          or n<=radius and len(maze.links[i])>1 and all(d[i]>=2 for o,d in them)]
            candidates.sort()
            best, quality = pose[:2], -float("inf")
            for steps, cell in candidates:
                if perf_counter() >= cutoff or not maze.links[cell]:
                    break
                dist = maze.distances[cell]
                pool = []
                for i,a,b,c in sites:
                    d = dist[i]
                    if not d:
                        continue
                    low = min(d,a)
                    gap = a - d if d <= a else min(b, d) - a
                    cost = 60 * gap + 40 * (low <= 1) + 9 * (max(d,c)-low)
                    pool.append((cost,i,a-d))
                if not pool:
                    continue
                pool.sort()
                floor = pool[0][0] + 30
                span = min(len(pool),max(4,len(pool)//5))
                while span<len(pool) and pool[span][0]<=floor:
                    span+=1
                # For each exit, count paths it would shorten, discounting distant
                # sites where turns and enemy fire matter more than the first step.
                exits = maze.links[cell]
                scores = [0.0] * len(exits)
                value = 0.0
                for _,i,lead in pool[:span]:
                    d = dist[i]
                    strength = 1 / (1 + 0.065 * max(0, d-3))
                    if lead>=2:
                        value += 0.94 * strength
                        continue
                    if lead<-1:
                        continue
                    value += (0.72 if lead>0 else 0.26 if not lead else 0.06) * strength
                    edge = (0.45 if not lead else 0.15) * strength
                    for j,exit_cell in enumerate(exits):
                        if maze.distances[exit_cell][i] < d:
                            scores[j] += edge
                j = max(range(len(exits)),key=scores.__getitem__)
                x,y = maze.centers[cell]
                u,v = maze.centers[exits[j]]
                position = x+0.39*(u-x), y+0.39*(v-y)
                cost = 0.009*steps + 0.0026*self.danger(position,enemies)
                if self.pick_position and distance(position,self.pick_position)<8:
                    cost -= 0.035
                if any(distance(position,o)<156 for o,d in them):
                    cost += 0.16
                merit = (value + scores[j]) / span - cost
                if merit > quality:
                    best, quality = position, merit
            self.pick_position = best
        dest = self.waypoint(pose, self.pick_position, enemies, race=True)
        return Route(dest, "prepare", 1.22)

    def plan(self, pose, me, enemies, obs):
        enemy, tick = enemies[0], obs["tick"]
        target = enemy.pose
        gap = distance(pose, target)
        direct = gap < 300 and self.maze.clear(*pose[:2], *target[:2], 0)
        shield = me["shield_ticks"] > 16 or me["item"] == "shield"
        if obs["boxes"]:
            self.last_box = tick - self.p.box_life + obs["boxes"][0]["life_ticks"]
            self.pick_position = None
        elif (not direct and not shield and not me["item"] and not obs["guided_projectile"]
              and not obs["burst_projectile"] and self.p.box_interval-250 <= tick - self.last_box <= self.p.box_latest
              and all(e.track.item not in ("guided","laser","burst")
                      and distance(pose,e.pose)>170 for e in enemies)):
            return self.prepare_box(pose,enemies,tick)
        if not shield and me["item"] != "laser":
            escape = self.weapon_escape(pose, enemies, obs)
            if escape:
                return escape
        if me["item"] is None and obs["boxes"] and not (direct and gap < 65):
            box = self.box(pose, enemies, obs["boxes"][0], shield)
            if box:
                return box
        exposed = abs(angle_error(target[2], bearing(target, pose))) < 0.92
        vulnerable = (obs["guided_projectile"] is not None or obs["burst_projectile"] is not None
                      or (not me["ammo"] and not me["item"])
                      or (not shield and (enemy.shield > 18 or enemy.track.item == "laser")))
        if not shield and enemy.track.item == "laser" and gap < 420:
            # Leave a firing corridor if a pickup exposed a possible instant beam.
            cover = self.sidestep(pose, enemy, enemies, tick, True)
            if cover:
                return cover
        if (direct and gap < 170 and not shield and exposed and not enemy.track.guiding
                and abs(angle_error(pose[2], bearing(pose, target))) > 0.92):
            # Buy a turn before backing into a gun that already bears on us.
            away = (pose[0] - target[0]) / max(gap, 1), (pose[1] - target[1]) / max(gap, 1)
            point = pose[0] + away[0] * self.maze.size, pose[1] + away[1] * self.maze.size
            return Route(point, "duel", 1.38)
        if (not vulnerable and tick - enemy.track.anchored_at >= 76
                and tick - enemy.track.last_shot >= 70):
            # Do not keep retreating behind the same corner without getting a shot.
            if direct and self.maze.clear(*pose[:2], *target[:2], self.p.radius):
                return Route(pose[:2] if gap < 93 else target[:2], "press", 0.42)
            return Route(self.waypoint(pose, target, enemies), "advance", 1.12)
        if direct:
            spacing = 195 if vulnerable else 142 if exposed else 75
            if len(enemies) > 1 and not shield and not vulnerable:
                spacing = 215 if exposed else 148
            if enemy.track.ammo == 0 and enemy.track.regen_at - tick > 14 and not vulnerable:
                spacing = 64
            if enemy.track.item == "burst" and not shield:
                spacing = max(spacing, 158)
            if (shield and not enemy.shield) or (enemy.track.guiding and not vulnerable):
                spacing = 58
            if me["item"] in ("laser", "burst"):
                spacing = 148
            if gap < spacing + 46:
                scale = (gap - spacing) / max(1, gap)
                point = (pose[0] + (target[0] - pose[0]) * scale,
                         pose[1] + (target[1] - pose[1]) * scale)
                if self.maze.clear(*pose[:2], *point, self.p.radius):
                    flank = self.sidestep(pose, enemy, enemies, tick, False)
                    if flank is not None and not vulnerable:
                        return flank
                    return Route(point, "duel", 0.94 if vulnerable else 0.59)
                if scale < 0:
                    escape = self.sidestep(pose, enemy, enemies, tick, True)
                    if escape:
                        return escape
        flank = self.sidestep(pose, enemy, enemies, tick, False)
        if flank:
            return flank
        return Route(self.waypoint(pose, target, enemies), "fight")


@dataclass(slots=True)
class Maneuver:
    control: Control
    path: list[Pose]
    exposure: Exposure
    value: float
    max_hold: int = REACTION

    def rank(self, shield, benefit=0.0, exposure=None):
        risk = exposure or self.exposure
        death, spent = risk.outcome(shield)
        soft = risk.soft * (0.12 if not spent and shield > 20 else 1.0)
        value = self.value + benefit - risk.margin - soft - 22 * spent
        return death == 0, death, value


class Driving:
    """Keep survival lexicographically ahead of progress and offensive value."""

    def __init__(self, physics, defense):
        self.p = physics
        self.defense = defense
        self.last = (0, 0)
        self.escape = None

    def remember(self, plan, hold):
        self.last = plan.control
        self.escape = plan.path[hold:]

    def lanes(self, pose, enemies):
        lanes = []
        for enemy in enemies:
            shooter = enemy.pose
            if distance(pose, shooter) > 260 or enemy.track.guiding:
                continue
            start = self.p.muzzle(shooter, self.p.bullet_radius)
            if start is None:
                continue
            dx, dy = 230 * cos(shooter[2]), 230 * sin(shooter[2])
            wall = self.p.maze.sweep(*start, dx, dy, self.p.bullet_radius)
            span = wall.fraction if wall else 1.0
            weight = 1.65 if enemy.track.item == "laser" else 0.86 if enemy.track.ammo else 0.36
            if len(enemies) > 1:
                weight *= 1.55
            lanes.append((*start, dx * span, dy * span, weight))
        return lanes

    def plan(self, pose, route, aim, hazards, enemies, shield, deadline):
        p = self.p
        destination = route.waypoint
        gap = distance(pose, destination)
        heading = bearing(pose, destination) if gap > 5 else pose[2]
        lanes = self.lanes(pose, enemies)
        tactical = route.purpose == "duel"
        if route.purpose in ("cover", "evade") and aim is not None and enemies:
            target = enemies[0]
            tactical = (route.purpose == "cover" or target.track.guiding) and (
                distance(pose, target.pose) < 2 * p.maze.size)
        urgency = hazards.short_range
        horizon = DODGE_TICKS
        plans = []
        nearby = []
        if len(enemies) > 1 and shield <= 10:
            nearby = [e.pose for e in enemies if distance(e.pose, pose) < 208 and not e.track.guiding
                      and p.maze.clear(*pose[:2], *e.pose[:2], 0)]

        # Prefer paths that let us line up a shot before the other gun can turn.
        rival = None
        if shield < 12 and aim is not None and enemies:
            other = enemies[0]
            if (not other.track.guiding and other.track.ammo and distance(other.pose, pose) < 165
                    and p.maze.clear(*pose[:2], *other.pose[:2], p.bullet_radius)):
                rival = other.pose

        def evaluate(control, path, max_hold=REACTION):
            risk = self.defense.evaluate(path, hazards)
            early, middle, late = path[3], path[8], path[16]
            # Reward reaching a bend even if the remaining dodge horizon overshoots it.
            progress = (0.88 * (gap - distance(early, destination))
                        + 0.54 * (gap - distance(middle, destination))
                        + 0.36 * (gap - min(distance(late, destination), distance(middle, destination))))
            value = route.priority * progress
            # Avoid overshooting a turn and reversing repeatedly on the next observation.
            if route.purpose == "box" and control[0]:
                x, y, _ = early
                if p.maze.sweep(x, y, destination[0] - x, destination[1] - y, p.radius):
                    value -= 20
            if gap > 8:
                value -= (5 if tactical else 12) * turn_to_drive(early[2], heading)
            if route.purpose == "advance":
                error = angle_error(pose[2], heading)
                reverse = abs(error) > 1.72
                direction = heading + pi if reverse else heading
                value -= 20 * abs(angle_error(early[2], direction))
                if control[0] == (-1 if reverse else 1):
                    value += 1.3
            if rival:
                exposure = abs(angle_error(rival[2], bearing(rival, middle)))
                swing = abs(angle_error(middle[2], bearing(middle, rival)))
                value += 23 * (min(1.15, exposure) - min(1.7, swing))
            if risk.contacts:
                value -= min(28, 40 - risk.contacts[0][0])
            if control == self.last:
                value += 0.75
            if aim is not None:
                weight = 4 if route.purpose == "box" else 27 if tactical or gap < 145 else 12
                if route.purpose == "press":
                    weight = 48
                elif not tactical and distance(pose, enemies[0].pose) > 245:
                    weight = min(weight, 7)
                value -= weight * (0.7 * abs(angle_error(early[2], aim))
                                   + 0.3 * abs(angle_error(middle[2], aim)))
            if control[0] and distance(pose, early) < 0.7:
                value -= 6
            for x, y, dx, dy, weight in lanes:
                threat = 0
                for point in (early, middle, late):
                    px, py = point[:2]
                    if (px - x) * dx + (py - y) * dy < -1:
                        continue
                    lateral = unit_clearance(x, y, dx, dy, px, py) ** 0.5
                    if lateral < 36:
                        threat = max(threat, (36 - lateral) * max(0.25, 1.8 - hypot(px - x, py - y) / 115))
                value -= threat * weight * (0.18 if shield > 15 else 1)
            if len(nearby) > 1:
                for other in nearby:
                    value -= max(0, 171 - distance(other, middle)) * 0.55
                    value -= max(0, 156 - distance(other, late)) * 0.36
            plans.append(Maneuver(control, path, risk, value, max_hold))

        # Keep a previously verified exit even if it now requires a different turn duration.
        if urgency and self.escape and len(self.escape) > 1:
            prev, nxt = self.escape[:2]
            if distance(pose, prev) < 1e-5 and abs(angle_error(pose[2], prev[2])) < 1e-5:
                turn = round(angle_error(prev[2], nxt[2]) / p.turn_step)
                forward = (nxt[0] - prev[0]) * cos(nxt[2]) + (nxt[1] - prev[1]) * sin(nxt[2])
                drive = 1 if forward > EPS else -1 if forward < -EPS else 0
                path = self.escape + [self.escape[-1]] * (horizon + 1 - len(self.escape))
                evaluate((drive, turn), path, 1)

        for control in CONTROLS:
            move, turn = control
            path = p.path(pose, control, horizon, p.radius, (REACTION, (move, 0)) if turn else None)
            evaluate(control, path)
        best = max(plans, key=lambda v: v.rank(shield))
        if urgency or best.exposure.contacts or gap < 48 or distance(pose, best.path[3]) < 1:
            for control in CONTROLS:
                move, turn = control
                if perf_counter() >= deadline:
                    break
                if move:
                    evaluate(control, p.path(pose, control, horizon, p.radius, (5, (0, 0))))
                    if turn:
                        evaluate(control, p.path(pose, control, horizon, p.radius, (9, (move, 0))))
                    if urgency:
                        evaluate(control, p.path(pose, control, horizon, p.radius, (4, (-move, 0))))
                elif turn:
                    for drive in (1, -1):
                        evaluate(control, p.path(pose, control, horizon, p.radius, (5, (drive, 0))))
        best = max(plans, key=lambda v: v.rank(shield))
        if best.exposure.contacts or hazards.guided or best.exposure.margin > 6:
            for control in CONTROLS:
                if perf_counter() >= deadline:
                    break
                for sign in (-1, 1):
                    path = p.path(pose, control, 2, p.radius)
                    p.extend(path, (control[0] or sign, sign), 9, p.radius)
                    p.extend(path, (control[0] or sign, 0), horizon - 11, p.radius)
                    evaluate(control, path, 2)
        # If the usual moves all fail, branch again just before a predicted collision.
        best = max(plans, key=lambda v: v.rank(shield))
        if not best.rank(shield)[0]:
            for option in sorted(plans, key=lambda v: v.rank(shield), reverse=True)[:7]:
                step = option.exposure.outcome(shield)[0]
                for length in (max(1, step - 9), max(1, step // 3)):
                    for follow in CONTROLS:
                        if perf_counter() >= deadline:
                            break
                        path = option.path[:length + 1]
                        p.extend(path, follow, min(6, horizon - length), p.radius)
                        p.extend(path, (follow[0], 0), horizon + 1 - len(path), p.radius)
                        evaluate(option.control, path, 1)
                    if plans[-1].rank(shield)[0] or perf_counter() >= deadline:
                        break
                if any(v.rank(shield)[0] for v in plans) or perf_counter() >= deadline:
                    break
        return sorted(plans, key=lambda plan: plan.rank(shield), reverse=True)


@dataclass(slots=True, frozen=True)
class ShotRating:
    value: float = 0.0
    self_hit: int = 0
    self_chance: float = 0.0
    urgent: float = 0.0


class Gunnery:
    """Compare direct and banked paths, accounting for other tanks and shots in flight."""

    def __init__(self, physics, seat):
        self.p = physics
        self.seat = seat
        self.aim = None
        self.aim_target = None
        self.aim_laser = False
        self.refresh_at = 0

    def hit_time(self, leg, path, radius, delay=0):
        """Use a conservative block filter, then the referee's per-tick hit check."""
        first = floor(leg.start + EPS) + 1
        last = min(ceil(leg.end - EPS), len(path) - delay - 1)
        if last < first:
            return float("inf")
        speed = self.p.speed[1]
        # Around the midpoint, bound each axis of the ray and the reachable disk
        # of the target separately. Only resolve plausible blocks one tick at a time.
        mid = (first + last) // 2
        reach = radius + (last - mid) * speed + EPS
        half = (leg.end - leg.start) * 0.5
        xx, yy, _ = path[delay + mid]
        if (abs(xx - leg.x - half * leg.vx) > reach + half * abs(leg.vx)
                or abs(yy - leg.y - half * leg.vy) > reach + half * abs(leg.vy)):
            return float("inf")
        for block in range(first, last + 1, 5):
            end = min(last, block + 4)
            mid = (block + end) // 2
            xx, yy, _ = path[delay + mid]
            reach = radius + (end - mid) * speed + EPS
            offset = (block - 1 + end) * 0.5 - leg.start
            half = (end - block + 1) * 0.5
            if (abs(xx - leg.x - offset * leg.vx) > reach + half * abs(leg.vx)
                    or abs(yy - leg.y - offset * leg.vy) > reach + half * abs(leg.vy)):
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
        p = self.p
        radius = 0 if laser else p.bullet_radius
        muzzle = p.muzzle(pose, radius)
        if muzzle is None:
            return ()
        speed = 1.0 if laser else p.bullet_step
        velocity = speed * cos(pose[2]), speed * sin(pose[2])
        length = p.laser_length if laser else min(p.bullet_life, SHOT_TICKS)
        limit = p.laser_bounces if laser else p.bullet_bounces
        return tuple(p.legs(muzzle, velocity, length, radius, 0, limit))

    def reachable(self, legs, enemy, radius, delay=0):
        """Cull segments outside the reachable disk shared by every prediction."""
        x, y, _ = enemy.pose
        speed = self.p.speed[1]
        for leg in legs:
            dt = leg.end - leg.start
            reach = radius + speed * (ceil(leg.end) + delay)
            if unit_clearance(leg.x, leg.y, dt * leg.vx, dt * leg.vy, x, y) <= reach * reach + EPS:
                yield leg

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

    def score(self, pose, own_path, enemies, laser, coverage, delay=0):
        radius = self.p.radius + (0 if laser else self.p.bullet_radius)
        legs = self.ray(pose, laser)
        if not legs:
            return ShotRating()
        possibilities = []
        reach = (self.p.bullet_step + self.p.speed[1]) * SHOT_TICKS + 45
        for enemy in enemies:
            if laser or distance(pose, enemy.pose) <= reach:
                near = legs if laser else tuple(self.reachable(legs, enemy, radius, delay))
                if not near:
                    continue
                times = [self.first_hit(near, branch.path, radius, laser, delay)
                         for branch in enemy.branches]
                possibilities.append((enemy, times))
        if not possibilities:
            return ShotRating()
        self_hit = self.first_hit(legs, own_path, radius, laser, 0, owner=True)
        # Each opponent has its own distribution of future paths. A hit only counts
        # if no other tank intercepted that ray earlier. Exact ties hit both.
        value = urgent = 0.0
        danger = float(self_hit != float("inf"))
        for enemy, times in possibilities:
            if danger:
                danger *= sum(b.weight for b, hit in zip(enemy.branches, times)
                              if hit >= self_hit - EPS)
            for index, hit in enumerate(times):
                if hit == float("inf") or hit > self_hit + EPS:
                    continue
                chance = enemy.branches[index].weight
                for other, arrivals in possibilities:
                    if other is enemy:
                        continue
                    chance *= sum(b.weight for b, t in zip(other.branches, arrivals) if t >= hit - EPS)
                impact = delay + (1 if laser else impact_tick(hit))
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
                value += chance * reward
                if impact <= 10:
                    urgent += chance * reward
        step = 0
        if self_hit != float("inf") and (danger > 0 or not laser):
            step = 1 if laser else impact_tick(self_hit)
        return ShotRating(value, step, danger, urgent)

    def existing_coverage(self, obs, origin, enemies, deadline):
        p = self.p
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
                radius = p.radius + p.bullet_radius
                near = tuple(self.reachable(legs, enemy, radius))
                if not near:
                    continue
                for index, branch in enumerate(enemy.branches):
                    hit = self.first_hit(near, branch.path, radius, False, 0)
                    key = enemy.seat, index
                    if hit != float("inf"):
                        result[key] = min(impact_tick(hit), result.get(key, float("inf")))
        return result

    def lead(self, origin, enemy, laser):
        p = self.p
        path = enemy.branches[0].path
        step = 1
        if not laser:
            for _ in range(4):
                gap = distance(origin, path[step])
                step = min(len(path) - 1, max(1, round((gap - p.muzzle_offset) / p.bullet_step)))
        return path[step][:2]

    def bank_angles(self, pose, enemy, laser):
        p = self.p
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
                travel = (distance(pose, mirrored) - p.muzzle_offset) / p.bullet_step
                eta = min(SHOT_TICKS, max(1, round(travel)))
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
        p = self.p
        gap = distance(pose, enemy.pose)
        if gap > (800 if laser else 325) or not enemy.branches:
            self.aim = None
            return None
        direct = bearing(pose, self.lead(pose, enemy, laser))
        fallback = direct if p.maze.clear(*pose[:2], *enemy.pose[:2], p.bullet_radius) else None
        if not laser and fallback is not None and gap < 175:
            if abs(angle_error(pose[2], bearing(pose, enemy.pose))) > 0.80:
                return bearing(pose, enemy.pose)
            if gap < 100:
                return direct
        if tick < self.refresh_at and self.aim_target == enemy.seat and self.aim_laser == laser:
            return self.aim if self.aim is not None else fallback
        if perf_counter() >= deadline:
            return fallback
        self.aim_target, self.aim_laser, self.refresh_at = enemy.seat, laser, tick + (2 if laser else 6)

        angle = pose[2]
        if laser:
            offsets = [0] + [sign * i for i in range(1, 13) for sign in (1, -1)]
        else:
            options = [angle, direct, bearing(pose, enemy.pose)]
            if self.aim is not None:
                options.append(self.aim)
            options.extend(self.bank_angles(pose, enemy, laser))
            for offset in (0.10, 0.25, 0.48, 0.8, 1.15):
                options.extend((angle + offset, angle - offset))
            offsets = list(dict.fromkeys(round(angle_error(angle, a) / p.turn_step) for a in options))[:15]
        best, best_value = fallback, 0.09
        standing = [pose] * (DODGE_TICKS + 1)
        for steps in offsets:
            if perf_counter() >= deadline:
                break
            heading = angle + steps * p.turn_step
            rating = self.score((*pose[:2], heading), standing, enemies, laser, {},
                                min(abs(steps), 8))
            value = rating.value - 0.16 * abs(steps) * p.turn_step - rating.self_chance * 1.1
            if value > best_value:
                best, best_value = heading, value
        self.aim = best
        return best


def distinct_controls(plans):
    """The best continuation for each first action, in descending order of safety."""
    visited = set()
    for plan in plans:
        if plan.control not in visited:
            visited.add(plan.control)
            yield plan


class Pilot:
    """Steer at the projectile's own rate. A blocked route must turn before the next corner."""

    def __init__(self, p):
        self.p = p
        self.target = None

    def choose(self, point, enemies):
        maze = self.p.maze

        def cost(e):
            gap = distance(point, e.pose)
            length = gap if gap < 260 and maze.clear(*point[:2], *e.pose[:2], self.p.bullet_radius) else (
                maze.route_length(point, e.pose))
            return length + 0.3 * gap + 160 * (e.shield > 28) - 58 * (e.seat == self.target)
        return min(enemies, key=cost)

    def launch(self, plans, enemies, shield):
        p = self.p
        best = plans[0]
        enemy = self.choose(best.path[0], enemies)
        if p.maze.route_length(best.path[0], enemy.pose) > p.missile_step * p.missile_life * 0.86:
            return best, False
        for plan in distinct_controls(plans):
            if plan.rank(shield) < best.rank(shield, -10):
                break
            pose = plan.path[1]
            muzzle = p.muzzle(pose, p.bullet_radius)
            if not muzzle:
                continue
            heading = pose[2]
            point = p.maze.waypoint(muzzle, enemy.pose, p.bullet_radius + 3)
            if abs(angle_error(heading, bearing(muzzle, point))) > 1.38:
                continue
            for turn in (0, -1, 1):
                x, y = muzzle
                a = heading
                for _ in range(10):
                    a += turn * p.missile_turn
                    dx, dy = p.missile_step * cos(a), p.missile_step * sin(a)
                    if p.maze.sweep(x, y, dx, dy, p.bullet_radius):
                        break
                    x, y = x + dx, y + dy
                else:
                    self.target = enemy.seat
                    return plan, True
        return best, False

    def steer(self, pose, life, enemies):
        p = self.p
        enemy = self.choose(pose, enemies)
        self.target = enemy.seat
        maze = p.maze
        waypoint = maze.waypoint(pose, enemy.pose, p.bullet_radius + 4)
        direct = waypoint == enemy.pose[:2]
        horizon = min(20, life)
        predicted = enemy.branches[0].path
        if direct:
            # A distant terminal heading rewards circling past a near interception.
            travel = distance(pose, waypoint) / p.missile_step
            horizon = min(horizon, max(6, ceil(travel)))
            lead = min(16, round(travel))
            point = predicted[lead]
            if maze.clear(*pose[:2], *point[:2], p.bullet_radius + 1):
                waypoint = point
        gap = distance(pose, waypoint)
        radius = p.radius + p.bullet_radius
        best, choice = -float("inf"), 0
        # Receding horizon. Include counter-steering through narrow S bends.
        options = [(0, horizon, 0)]
        for turn in (-1, 1):
            options.extend((turn, duration, 0) for duration in (1, 3, 5, 8, 12, 16, horizon))
            options.extend(((turn, 5, -turn), (turn, 9, -turn)))
        for first, duration, after in options:
            x, y, a = pose
            for step in range(1, horizon + 1):
                a += (first if step <= duration else after) * p.missile_turn
                dx, dy = p.missile_step * cos(a), p.missile_step * sin(a)
                wall = maze.sweep(x, y, dx, dy, p.bullet_radius)
                tx, ty, _ = predicted[step]
                if abs(tx - x) < radius + p.missile_step and abs(ty - y) < radius + p.missile_step:
                    hit = sweep_circle(x, y, dx, dy, tx, ty, radius)
                    if hit is not None and (wall is None or hit < wall.fraction - EPS):
                        score = 1000 - 15 * step - hypot(tx - x - dx, ty - y - dy)
                        break
                if wall:
                    score = -1300 + 28 * step
                    break
                x, y = x + dx, y + dy
            else:
                end = x, y
                aim = waypoint
                if not direct and distance(end, waypoint) < 44:
                    aim = maze.waypoint(end, enemy.pose, p.bullet_radius + 2)
                error = abs(angle_error(a, bearing(end, aim)))
                score = gap - distance(end, waypoint) - 20 * error
                if not direct:
                    score -= 0.5 * maze.route_length(end, enemy.pose)
                if maze.sweep(x, y, cos(a) * 17, sin(a) * 17, p.bullet_radius):
                    score -= 49
            if score > best:
                best, choice = score, first
        return choice


class Burst:
    """Time manual explosions using predicted contacts of all fragments, including rebounds."""

    def __init__(self, p, gun):
        self.p, self.gun = p, gun

    def launch(self, plans, enemies, shield, deadline):
        p = self.p
        best = plans[0]
        choice = best.rank(shield), best, False
        for plan in distinct_controls(plans):
            if perf_counter() >= deadline:
                break
            pose = plan.path[1]
            muzzle = p.muzzle(pose, p.burst_radius)
            if not muzzle:
                continue
            v = p.burst_step * cos(pose[2]), p.burst_step * sin(pose[2])
            reward = 0
            for leg in p.legs(muzzle, v, min(58, p.burst_life), p.burst_radius, 0, p.burst_bounces):
                if leg.bounces and self.gun.hit_time(leg, plan.path, p.radius + p.burst_radius) < 23:
                    break
                for enemy in enemies[:2]:
                    path = enemy.branches[0].path
                    for step in range(int(leg.start) + 1, int(leg.end) + 1, 4):
                        x = leg.x + (step - leg.start) * leg.vx
                        y = leg.y + (step - leg.start) * leg.vy
                        gap = hypot(x - path[step][0], y - path[step][1])
                        if gap > 60:
                            continue
                        # A distant prediction alone can turn a change of course into a miss.
                        gap = 0.6 * gap + 0.4 * hypot(x - enemy.pose[0], y - enemy.pose[1])
                        if gap > 43:
                            continue
                        space = distance((x, y), plan.path[min(step, DODGE_TICKS)])
                        if space < 98 and shield <= step:
                            continue
                        if 68 - gap * 0.70 - step * 0.44 > reward and p.maze.clear(
                                x, y, *path[step][:2], p.frag_radius):
                            reward = 68 - gap * 0.70 - step * 0.44
            if reward > 14 and plan.rank(shield, reward) > choice[0]:
                choice = plan.rank(shield, reward), plan, True
        return choice[1:]

    def detonate(self, shot, plans, enemies, shield, deadline):
        p = self.p
        point = shot["x"], shot["y"]
        target = min(enemies, key=lambda e: distance(point, e.pose))
        nearest = distance(point, target.pose)
        best = plans[0]
        # Let the parent close the gap while it still has a clear approach.
        if 55 < nearest < 300 and shot["life_ticks"] > 3:
            dx, dy = target.pose[0] - point[0], target.pose[1] - point[1]
            if (dx * shot["vx"] + dy * shot["vy"] > 0.45 * nearest * p.burst_step * p.rate
                    and p.maze.clear(*point, *target.pose[:2], p.burst_radius)):
                return best, False
        own = distance(point, best.path[0])
        # Allow one more approach on a distant miss unless we need the gun back.
        if (nearest > 84 and own > 100 and shot["life_ticks"] > 38
                and all(distance(e.pose, best.path[0]) > 145 for e in enemies)):
            return best, False
        # Free the trigger before a stray parent comes back into our own corridor.
        discard = own > 155 and shot["life_ticks"] < p.burst_life - 32
        if (nearest > 156 and not discard) or (own < 48 and not shield):
            return best, False
        angle = atan2(shot["vy"], shot["vx"])
        radius = p.radius + p.frag_radius
        frags = []
        for i in range(p.frag_count):
            a = angle + tau * i / p.frag_count
            v = p.frag_step * cos(a), p.frag_step * sin(a)
            frags.append(tuple(p.legs(point, v, min(DODGE_TICKS, p.frag_life),
                                      p.frag_radius, 0, p.frag_bounces)))
        reward = 0.0
        for enemy in sorted(enemies, key=lambda e: distance(point, e.pose))[:2]:
            if perf_counter() >= deadline:
                break
            for branch in enemy.branches:
                hits = [self.gun.first_hit(legs, branch.path, radius, False, 0) for legs in frags]
                hits = sorted(t for t in hits if t < 26)
                if hits:
                    hit = hits[0]
                    if enemy.shield >= impact_tick(hit) and len(hits) > 1:
                        hit = hits[1]
                    reward += branch.weight * (1 - hit / 34)
        if not discard and reward < (0.14 if shot["life_ticks"] <= 10 else 0.30):
            return best, False
        for plan in plans[:18]:
            if perf_counter() >= deadline:
                break
            if plan.rank(shield) < best.rank(shield, -26):
                break
            if all(self.gun.first_hit(legs, plan.path, radius, False, 0) == float("inf")
                   for legs in frags):
                return plan, True
        return best, False


def with_hit(exposure, step):
    contacts = dict(exposure.contacts)
    contacts[step] = contacts.get(step, 0) + 1
    return Exposure(sorted(contacts.items()), exposure.margin, exposure.soft, exposure.first_likely)


class Strategy:
    """One controller per round. Input and output are the SDK's v4 dictionaries."""

    def __init__(self, init):
        p = self.p = Physics(init["arena"], init["rules"])
        self.seat = init["self_id"]
        self.opponents = Opponents(p, self.seat)
        self.defense = Defense(p, self.seat)
        self.driving = Driving(p, self.defense)
        self.navigation = Navigation(p)
        self.gunnery = Gunnery(p, self.seat)
        self.pilot = Pilot(p)
        self.burst = Burst(p, self.gunnery)
        self.target = None
        self.last_fire = -1000
        self.last_angle = 0.0

    def shot_value(self, me, rating, angle, tick):
        since = tick - self.last_fire
        ammo = me["ammo"]
        # Protect the final two shots unless the hit is close or very likely.
        cost = 11 if ammo >= 5 else 14 if ammo >= 3 else 28 if ammo == 2 else 40
        if ammo <= 3 and 0 < me["reload_ticks"] <= 115:
            cost += min(17, (116 - me["reload_ticks"]) * 0.22)
        if me["active_projectiles"] >= 5:
            cost += 4
        if since < 15:
            similarity = max(0.0, 1 - abs(angle_error(self.last_angle, angle)) / 0.18)
            cost += (15 - since) * 0.47 + 11 * similarity
        if rating.urgent > 0.64:
            cost = min(12, cost)
        return 52 * rating.value + 22 * rating.urgent - cost

    def attack(self, plans, obs, me, enemies, deadline):
        p = self.p
        shield = me["shield_ticks"]
        kind = me["item"]
        best = plans[0]
        choice = best.rank(shield), best, False
        laser = kind == "laser"
        gap = min(distance(best.path[0], e.pose) for e in enemies)
        if kind == "shield":
            # A held shield occupies the trigger. Activate on approach to unlock normal shots.
            danger = (best.exposure.contacts or best.exposure.first_likely or
                      any(e.track.item == "laser" and distance(e.pose, best.path[0]) < 440 for e in enemies))
            return best, bool(not shield and (gap < 265 or obs["boxes"] or danger))
        if kind == "guided":
            return self.pilot.launch(plans, enemies, shield)
        if kind == "burst":
            return self.burst.launch(plans, enemies, shield, deadline)
        if not laser and (not me["ammo"] or gap > 495):
            return best, False
        coverage = {}
        if not laser and me["active_projectiles"]:
            coverage = self.gunnery.existing_coverage(obs, best.path[0], enemies,
                                                      min(deadline - 0.004, perf_counter() + 0.0016))
        for plan in distinct_controls(plans):
            if perf_counter() >= deadline:
                break
            pose = plan.path[1]
            # Pickup occurs before the trigger is processed, so avoid spending a new item.
            if not kind and any(hypot(pose[0] - b["x"], pose[1] - b["y"]) < p.radius + p.box_radius + 4
                                for b in obs["boxes"]):
                continue
            rating = self.gunnery.score(pose, plan.path, enemies, laser, coverage)
            if not rating.value:
                continue
            benefit = 98 * rating.value - 29 if laser else self.shot_value(me, rating, pose[2], obs["tick"])
            # In a duel, let the magazine refill instead of feeding a distant dodge.
            if (not laser and len(enemies) == 1 and me["ammo"] <= 3 and gap > 122
                    and not shield and rating.urgent < 0.26):
                benefit -= 38
            if not laser and len(enemies) > 1 and rating.urgent < 0.45:
                benefit -= 12 if me["ammo"] < 5 else 4
            if benefit <= 0:
                continue
            risk = plan.exposure
            if rating.self_hit:
                risk = with_hit(risk, rating.self_hit)
                benefit -= 44 * rating.self_chance
            rank = plan.rank(shield, benefit, risk)
            if rank > choice[0]:
                choice = rank, plan, True
        return choice[1:]

    def decide(self, obs):
        start = perf_counter()
        deadline = start + DECISION_TIME
        tick = obs["tick"]
        me = next(t for t in obs["tanks"] if t["id"] == self.seat)
        pose = me["x"], me["y"], me["angle"]
        enemies = self.opponents.observe(obs)
        hazards = self.defense.forecast(obs, pose, enemies, start + FORECAST_TIME)
        aim = None
        guided, burst = obs["guided_projectile"], obs["burst_projectile"]
        kind = me["item"]
        if enemies:
            target = self.navigation.target(pose, enemies, self.target)
            self.target = target.seat
            enemies.sort(key=lambda e: (e.seat != self.target, distance(pose, e.pose)))
            self.opponents.predict(enemies, self.target, start + PREDICT_TIME)
            route = self.navigation.plan(pose, me, enemies, obs)
            if route.purpose == "press" and kind not in ("guided", "laser"):
                aim = bearing(pose, target.pose)
            elif route.purpose == "box" or (route.purpose == "advance" and kind not in ("guided", "laser")):
                aim = None
            elif (kind == "burst" and not guided and not burst
                  and self.p.maze.clear(*pose[:2], *target.pose[:2], self.p.burst_radius)):
                aim = bearing(pose, target.pose)
            elif kind == "guided" and not guided and not burst:
                point = self.p.maze.waypoint(pose, target.pose, self.p.bullet_radius + 5)
                aim = bearing(pose, point)
            elif not guided and not burst and (kind or me["ammo"] or me["regen_ticks"] < 18):
                aim = self.gunnery.guidance(pose, enemies, kind == "laser", tick, start + AIM_TIME)
        else:
            route = Route(pose[:2], "buffer", 0.05)
        plans = self.driving.plan(pose, route, aim, hazards, enemies, me["shield_ticks"], start + DRIVE_TIME)
        best, fire, steer = plans[0], False, 0
        if guided and enemies:
            steer = self.pilot.steer((guided["x"], guided["y"], guided["angle"]),
                                     guided["life_ticks"], enemies)
        elif not me["fire_latched"] and not guided:
            if burst and enemies:
                best, fire = self.burst.detonate(burst, plans, enemies, me["shield_ticks"], deadline)
            elif not burst and (not kind or not me["item_cooldown_ticks"]):
                if enemies:
                    best, fire = self.attack(plans, obs, me, enemies, deadline)
                elif kind == "shield" and not me["shield_ticks"]:
                    fire = True
        if fire and not burst:
            if kind == "guided":
                pose1 = best.path[1]
                muzzle = self.p.muzzle(pose1, self.p.bullet_radius)
                steer = self.pilot.steer((*muzzle, pose1[2]), self.p.missile_life, enemies)
            elif kind is None:
                self.last_fire, self.last_angle = tick, best.path[1][2]

        hold = best.max_hold
        if hazards.incomplete or hazards.short_range or best.exposure.contacts:
            hold = min(hold, 2)
        if (fire or me["fire_latched"] or guided or burst
                or hazards.guided or hazards.bursts or hazards.beams
                or enemies and distance(pose, enemies[0].pose) < 152
                or aim is not None and best.control[1] and abs(angle_error(pose[2], aim)) < 0.36):
            hold = 1
        hold = min(hold, obs["time_left_ticks"])
        self.driving.remember(best, hold)
        return {"move": best.control[0], "turn": best.control[1], "fire": fire,
                "hold_ticks": hold, "missile_move": 0, "missile_turn": steer}


def build(init, rng):
    controller = Strategy(init)
    guarded = wrap_team_strategy(lambda _init, _rng: controller.decide)(init, rng)
    team = init.get("self_team")
    if not team:
        return guarded

    def decide(obs):
        action = guarded(obs)
        if (not action["fire"] or obs["guided_projectile"] or obs["burst_projectile"]):
            return action
        me = next(t for t in obs["tanks"] if t["id"] == controller.seat)
        if me["item"] not in (None, "guided"):
            return action
        return guard_launch(controller.p, team, obs, me, action)

    return decide


def guard_launch(p, team, obs, me, action):
    """Check the first projectile step before the in-flight team guard takes over."""
    pose = me["x"], me["y"], me["angle"]
    post = p.step(pose, (action["move"], action["turn"]), p.radius)
    start = p.muzzle(post, p.bullet_radius)
    if start is not None:
        angle, step = post[2], p.bullet_step
        if me["item"] == "guided":
            angle += action["missile_turn"] * p.missile_turn
            step = p.missile_step
        dx, dy = step * cos(angle), step * sin(angle)
        # An ally can change drive direction before the projectile is advanced.
        margin = p.radius + p.bullet_radius + max(p.speed[1], -p.speed[-1])
        for ally in obs["tanks"]:
            if ally["id"] == me["id"] or ally.get("team") != team:
                continue
            if unit_clearance(*start, dx, dy, ally["x"], ally["y"]) <= margin ** 2:
                break
        else:
            return action
    return dict(action, fire=False, missile_turn=0, hold_ticks=1)


if __name__ == "__main__":
    serve(build)
