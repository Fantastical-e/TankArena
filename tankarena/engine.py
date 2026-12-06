from dataclasses import asdict, dataclass
from fractions import Fraction
from itertools import combinations, count
from math import atan2, cos, hypot, sin, tau
from random import Random

from .geometry import EPS, NUDGE, Walls, sweep_circle
from .maps import derive_seed, distances
from .protocol import IDLE
from .rules import WALL_WIDTH


@dataclass
class Tank:
    id: int
    x: float
    y: float
    angle: float
    vx: float = 0.0
    vy: float = 0.0
    state: str = "alive"
    ready_at: int = 0
    item: str | None = None
    item_pressed: bool = False
    laser_at: int | None = None


@dataclass
class Projectile:
    id: int
    owner_id: int
    kind: str
    x: float
    y: float
    vx: float
    vy: float
    life_ticks: int
    bounces: int = 0


@dataclass
class Mine:
    id: int
    owner_id: int
    x: float
    y: float
    arm_at: int
    expire_at: int


@dataclass
class Box:
    id: int
    kind: str
    x: float
    y: float
    expire_at: int


@dataclass(frozen=True)
class Path:
    start: float
    span: float
    x: float
    y: float
    dx: float
    dy: float


@dataclass
class Trace:
    x: float
    y: float
    vx: float
    vy: float
    bounces: int
    hits: list
    expired: bool


class Game:
    def __init__(self, arena, rules, spawns, item_seed):
        self.arena = arena
        self.rules = rules
        self.walls = Walls(arena.walls, WALL_WIDTH)
        self.passages = arena.passages()
        self.tanks = [Tank(i, *arena.spawns[spawn]) for i, spawn in enumerate(spawns)]
        self.projectiles = []
        self.boxes = []
        self.mines = []
        self.tick = 0
        self.events = []
        self.hits = {}
        self.ids = count()
        self.reason = None
        self.scores = {tank.id: Fraction(0) for tank in self.tanks}
        self.box_clock = Random(derive_seed(item_seed, "schedule"))
        self.box_contents = Random(derive_seed(item_seed, "contents"))
        self.box_locations = Random(derive_seed(item_seed, "sites"))
        self.next_box = rules.powerups.first_box_ticks

    def emit(self, kind, **data):
        self.events.append({"tick": self.tick, "kind": kind, **data})

    def alive(self):
        return [tank for tank in self.tanks if tank.state == "alive"]

    def active_for(self, owner):
        return sum(shot.owner_id == owner for shot in self.projectiles)

    def snapshot(self, self_id):
        tanks = []
        for tank in self.tanks:
            if tank.state != "alive":
                continue
            data = {key: getattr(tank, key) for key in ("id", "x", "y", "angle", "vx", "vy")}
            data["laser_charge_ticks"] = max(0, (tank.laser_at or 0) - self.tick)
            if tank.id == self_id:
                ready_at = (tank.ready_at if tank.laser_at is None
                            else tank.laser_at + self.rules.tank.cooldown_ticks)
                data.update(cooldown_ticks=max(0, ready_at - self.tick),
                            active_projectiles=self.active_for(tank.id), item=tank.item)
            tanks.append(data)
        return {
            "type": "observation", "tick": self.tick,
            "time_left_ticks": max(0, self.rules.round_limit_ticks - self.tick),
            "tanks": tanks,
            "projectiles": [asdict(shot) for shot in self.projectiles],
            "boxes": [{"id": box.id, "kind": box.kind, "x": box.x, "y": box.y,
                       "life_ticks": box.expire_at - self.tick} for box in self.boxes
                      if box.expire_at > self.tick],
            "mines": [{"id": mine.id, "owner_id": mine.owner_id, "x": mine.x, "y": mine.y,
                       "arm_ticks": max(0, mine.arm_at - self.tick),
                       "life_ticks": mine.expire_at - self.tick} for mine in self.mines
                      if mine.expire_at > self.tick],
        }

    def step(self, actions, forfeits=None):
        if self.reason is not None:
            raise RuntimeError("match is already finished")
        self.events = []
        self.hits = {}
        for seat, reason in sorted((forfeits or {}).items()):
            tank = self.tanks[seat]
            if tank.state == "alive":
                tank.state = "forfeit"
                tank.item = None
                self.emit("forfeit", seat=seat, reason=reason)
        self.clear_inactive()
        tanks = self.alive()

        if len(tanks) > 1:
            paths = self.move(tanks, actions)
            if self.rules.powerups_enabled:
                self.spawn_box(tanks)
                self.pickup(tanks, paths)
            for tank in tanks:
                self.weapon(tank, actions.get(tank.id, IDLE), tanks)
            self.advance_projectiles(tanks)
            self.advance_mines(tanks, paths)
        eliminated = []
        for tank in tanks:
            if tank.id in self.hits:
                tank.state = "eliminated"
                tank.item = None
                tank.vx = tank.vy = 0.0
                eliminated.append(tank.id)
                self.emit("eliminated", seat=tank.id, hits=self.hits[tank.id], x=tank.x, y=tank.y)
        self.clear_inactive()
        self.tick += 1
        remaining = [tank.id for tank in self.alive()]
        if len(remaining) <= 1:
            reason = "last_survivor" if remaining else (
                "mutual_elimination" if eliminated else "all_forfeit"
            )
            self.finish(reason, remaining or eliminated)
        elif self.tick >= self.rules.round_limit_ticks:
            self.finish("timeout", remaining)
        return self.events

    def finish(self, reason, scoring):
        self.reason = reason
        for seat in scoring:
            self.scores[seat] = Fraction(1, len(scoring))
        self.emit("finished", reason=reason, scoring=scoring)

    def clear_inactive(self):
        self.projectiles = [p for p in self.projectiles if self.tanks[p.owner_id].state == "alive"]
        self.mines = [m for m in self.mines if self.tanks[m.owner_id].state == "alive"]

    def move(self, tanks, actions):
        rules = self.rules.tank
        rate = self.rules.ticks_per_second
        paths = {tank.id: [] for tank in tanks}
        origins = {tank.id: (tank.x, tank.y) for tank in tanks}
        velocity = {}
        for tank in tanks:
            action = actions.get(tank.id, IDLE)
            tank.angle = (tank.angle + action.turn * rules.turn_speed / rate) % tau
            speed = action.move * (rules.forward_speed if action.move >= 0 else rules.reverse_speed)
            velocity[tank.id] = (cos(tank.angle) * speed / rate, sin(tank.angle) * speed / rate)
        elapsed = 0.0
        pairs = list(combinations(tanks, 2))
        while elapsed < 1 - EPS:
            remaining = 1 - elapsed
            collisions = []
            for tank in tanks:
                vx, vy = velocity[tank.id]
                wall = self.walls.sweep(tank.x, tank.y, vx * remaining, vy * remaining, rules.radius)
                if wall is not None:
                    collisions.append((wall[0], (tank.id,)))
            for a, b in pairs:
                va, vb = velocity[a.id], velocity[b.id]
                touch = sweep_circle(a.x, a.y, (va[0] - vb[0]) * remaining,
                                     (va[1] - vb[1]) * remaining, b.x, b.y,
                                     2 * rules.radius, overlap=False)
                if touch is not None:
                    collisions.append((touch, (a.id, b.id)))
            first = min((time for time, _ in collisions), default=1.0)
            duration = remaining * first
            if duration > 0:
                for tank in tanks:
                    vx, vy = velocity[tank.id]
                    dx, dy = vx * duration, vy * duration
                    paths[tank.id].append(Path(elapsed, duration, tank.x, tank.y, dx, dy))
                    tank.x += dx
                    tank.y += dy
            elapsed += duration
            if not collisions:
                break
            for time, seats in collisions:
                if abs(time - first) <= EPS:
                    for seat in seats:
                        velocity[seat] = (0.0, 0.0)
        for tank in tanks:
            x, y = origins[tank.id]
            tank.vx, tank.vy = (tank.x - x) * rate, (tank.y - y) * rate
        return paths

    def spawn_box(self, tanks):
        retained = []
        for box in self.boxes:
            if box.expire_at <= self.tick:
                self.emit("box_expired", id=box.id)
            else:
                retained.append(box)
        self.boxes = retained
        if self.tick < self.next_box:
            return
        rules = self.rules.powerups
        self.next_box += self.box_clock.randint(rules.spawn_min_ticks, rules.spawn_max_ticks)
        kind = self.box_contents.choices([item for item, _ in rules.weights],
                                         [weight for _, weight in rules.weights], k=1)[0]
        cells = list(range(self.arena.columns * self.arena.rows))
        self.box_locations.shuffle(cells)
        if len(self.boxes) >= rules.max_boxes:
            return
        distances_from_tanks = [
            distances(self.passages, self.arena.cell_at(tank.x, tank.y)) for tank in tanks
        ]
        available = [(self.arena.center(cell), min(route[cell] for route in distances_from_tanks))
                     for cell in cells if len(self.passages[cell]) >= 2]
        available = [(point, near) for point, near in available if self.crate_clear(*point, tanks)]
        for limit in (rules.spawn_path_cells, rules.spawn_relaxed_path_cells):
            selected = next((point for point, near in available if near >= limit), None)
            if selected is not None:
                box = Box(next(self.ids), kind, *selected, self.tick + rules.box_life_ticks)
                self.boxes.append(box)
                self.emit("box_spawned", id=box.id, item=kind, x=box.x, y=box.y)
                break

    def crate_clear(self, x, y, tanks):
        rules = self.rules.powerups
        return (all(hypot(t.x - x, t.y - y) >= rules.spawn_clearance for t in tanks)
                and all(hypot(box.x - x, box.y - y) >= 2 * rules.box_radius for box in self.boxes)
                and all(hypot(mine.x - x, mine.y - y) > rules.mine_blast_radius
                        or not self.walls.clear(x, y, mine.x, mine.y) for mine in self.mines)
                and not self.walls.contains(x, y, rules.box_radius))

    @staticmethod
    def contact(path, x, y, radius):
        for part in path:
            hit = sweep_circle(part.x, part.y, part.dx, part.dy, x, y, radius)
            if hit is not None:
                return part.start + hit * part.span
        return None

    def pickup(self, tanks, paths):
        radius = self.rules.tank.radius + self.rules.powerups.box_radius
        contacts = []
        for box in self.boxes:
            for tank in tanks:
                if tank.item is None:
                    time = self.contact(paths[tank.id], box.x, box.y, radius)
                    if time is not None:
                        contacts.append((time, box.id, tank.id))
        contacts.sort()
        boxes = {box.id: box for box in self.boxes}
        tied = set()
        while contacts:
            time = contacts[0][0]
            simultaneous = {}
            end = 0
            for when, box_id, seat in contacts:
                if when > time + EPS:
                    break
                end += 1
                if box_id in boxes and box_id not in tied and self.tanks[seat].item is None:
                    simultaneous.setdefault(box_id, []).append(seat)
            contacts = contacts[end:]
            for box_id, seats in sorted(simultaneous.items()):
                if len(seats) > 1:
                    tied.add(box_id)
                elif self.tanks[seats[0]].item is None:
                    tank = self.tanks[seats[0]]
                    tank.item = boxes.pop(box_id).kind
                    self.emit("pickup", seat=tank.id, id=box_id, item=tank.item)
        self.boxes = list(boxes.values())

    def weapon(self, tank, action, tanks):
        pressed = action.use_item and not tank.item_pressed
        tank.item_pressed = action.use_item
        if tank.laser_at is not None:
            if self.tick >= tank.laser_at:
                tank.laser_at = None
                self.fire_laser(tank, tanks)
                tank.ready_at = self.tick + self.rules.tank.cooldown_ticks
            return
        if pressed and self.detonate_frag(tank.id, tanks):
            return
        if self.tick < tank.ready_at:
            return
        if pressed and tank.item is not None and self.use_item(tank):
            self.emit("used", seat=tank.id, item=tank.item)
            tank.item = None
        elif not action.fire or not self.fire(tank, "bullet"):
            return
        tank.ready_at = self.tick + self.rules.tank.cooldown_ticks

    def muzzle(self, tank, radius):
        offset = self.rules.tank.muzzle_offset
        x = tank.x + cos(tank.angle) * offset
        y = tank.y + sin(tank.angle) * offset
        return (x, y) if self.walls.clear(tank.x, tank.y, x, y, radius) else None

    def fire(self, tank, kind):
        rules = self.rules.bullet
        if self.active_for(tank.id) >= rules.max_active_per_tank:
            return False
        start = self.muzzle(tank, rules.radius)
        if start is None:
            return False
        life = self.projectile_lifetime(kind)
        projectile = Projectile(next(self.ids), tank.id, kind, *start,
                                cos(tank.angle) * rules.speed, sin(tank.angle) * rules.speed, life)
        self.projectiles.append(projectile)
        self.emit("shot", id=projectile.id, seat=tank.id, projectile=kind, x=start[0], y=start[1])
        return True

    def projectile_lifetime(self, kind):
        powerups = self.rules.powerups
        if kind == "homing":
            return powerups.homing_straight_ticks + powerups.homing_chase_ticks
        return powerups.frag_life_ticks if kind == "frag" else self.rules.bullet.life_ticks

    def use_item(self, tank):
        rules = self.rules.powerups
        if tank.item in ("frag", "homing"):
            return self.fire(tank, tank.item)
        if tank.item == "mine":
            if any(m.owner_id == tank.id for m in self.mines):
                return False
            offset = self.rules.tank.muzzle_offset
            x, y = tank.x - cos(tank.angle) * offset, tank.y - sin(tank.angle) * offset
            if not self.walls.clear(tank.x, tank.y, x, y):
                return False
            mine = Mine(next(self.ids), tank.id, x, y,
                        self.tick + rules.mine_arm_ticks, self.tick + rules.mine_life_ticks)
            self.mines.append(mine)
            self.emit("mine_placed", id=mine.id, seat=tank.id, x=x, y=y)
            return True
        if tank.item != "laser" or self.muzzle(tank, 0) is None:
            return False
        tank.laser_at = self.tick + rules.laser_charge_ticks
        self.emit("laser_charging", seat=tank.id, until=tank.laser_at)
        return True

    def fire_laser(self, tank, tanks):
        rules = self.rules.powerups
        start = self.muzzle(tank, 0)
        if start is None:
            self.emit("laser_blocked", seat=tank.id)
            return
        corners = [start]

        def bounce(x, y):
            corners.append((x, y))

        result = self.trace(*start, cos(tank.angle), sin(tank.angle), rules.laser_range,
                            0, 0, rules.laser_max_bounces, tank.id, tanks, bounce)
        corners.append((result.x, result.y))
        self.mark_hits(result.hits, tank.id, "laser", result.bounces)
        self.emit("laser", seat=tank.id, points=corners)

    def detonate_frag(self, owner, tanks):
        for shot in self.projectiles:
            if shot.owner_id == owner and shot.kind == "frag":
                self.projectiles.remove(shot)
                self.fragment(owner, shot, tanks)
                self.emit("projectile_end", id=shot.id, x=shot.x, y=shot.y, cause="detonated")
                return True
        return False

    def mark_hits(self, targets, owner, kind, bounces=0):
        for seat in targets:
            self.hits.setdefault(seat, []).append(
                {"owner_id": owner, "projectile": kind, "bounces": bounces}
            )

    def trace(self, x, y, vx, vy, time, radius, bounces, max_bounces, owner, tanks, on_bounce,
              *, owner_safe=False):
        hits = []
        expired = False
        while time > EPS:
            dx, dy = vx * time, vy * time
            wall = self.walls.sweep(x, y, dx, dy, radius)
            wall_time = wall[0] if wall is not None else float("inf")
            hit_time = float("inf")
            for tank in tanks:
                if tank.id == owner and (owner_safe or bounces == 0):
                    continue
                hit = sweep_circle(x, y, dx, dy, tank.x, tank.y,
                                   radius + self.rules.tank.radius)
                if hit is None or hit >= wall_time - EPS:
                    continue
                if hit < hit_time - EPS:
                    hit_time, hits = hit, [tank.id]
                elif abs(hit_time - hit) <= EPS:
                    hits.append(tank.id)
            if hits:
                x += dx * hit_time
                y += dy * hit_time
                break
            if wall is None:
                x += dx
                y += dy
                break
            x += dx * wall_time
            y += dy * wall_time
            if bounces >= max_bounces:
                expired = True
                speed = hypot(vx, vy)
                x -= vx / speed * NUDGE
                y -= vy / speed * NUDGE
                break
            bounces += 1
            on_bounce(x, y)
            if wall[1]:
                vx = -vx
            if wall[2]:
                vy = -vy
            speed = hypot(vx, vy)
            x += vx / speed * NUDGE
            y += vy / speed * NUDGE
            time *= 1 - wall_time
        return Trace(x, y, vx, vy, bounces, hits, expired)

    def advance_projectiles(self, tanks):
        rules = self.rules.bullet
        active = []
        target_routes = {}
        for shot in self.projectiles:
            def bounce(x, y):
                self.emit("bounce", id=shot.id, seat=shot.owner_id, x=x, y=y)

            duration = 1 / self.rules.ticks_per_second
            max_bounces = rules.max_bounces
            if shot.kind == "homing" and shot.life_ticks <= self.rules.powerups.homing_chase_ticks:
                duration = self.aim_homing(shot, tanks, target_routes, duration)
                max_bounces = shot.bounces
            result = self.trace(shot.x, shot.y, shot.vx, shot.vy, duration, rules.radius,
                                shot.bounces, max_bounces, shot.owner_id, tanks, bounce,
                                owner_safe=shot.kind == "homing")
            if result.hits or result.expired or shot.life_ticks == 1:
                self.mark_hits(result.hits, shot.owner_id, shot.kind, result.bounces)
                if shot.kind == "frag":
                    self.fragment(shot.owner_id, result, tanks)
                self.emit("projectile_end", id=shot.id, x=result.x, y=result.y,
                          cause="hit" if result.hits else "bounces" if result.expired else "lifetime")
            else:
                shot.x, shot.y, shot.vx, shot.vy = result.x, result.y, result.vx, result.vy
                shot.bounces = result.bounces
                shot.life_ticks -= 1
                active.append(shot)
        self.projectiles = active

    def aim_homing(self, shot, tanks, cached_routes, duration):
        here = self.arena.cell_at(shot.x, shot.y)
        options = []
        for tank in tanks:
            if tank.id == shot.owner_id:
                continue
            destination = self.arena.cell_at(tank.x, tank.y)
            if destination not in cached_routes:
                cached_routes[destination] = distances(self.passages, destination)
            route = cached_routes[destination]
            if route[here] >= 0:
                options.append((route[here], hypot(tank.x - shot.x, tank.y - shot.y), tank, route))
        if not options:
            return duration
        steps, _, target, route = min(options, key=lambda choice: choice[:2])
        if steps:
            next_cell = next(cell for cell in self.passages[here] if route[cell] == steps - 1)
            waypoint = self.arena.center(next_cell)
        else:
            waypoint = (target.x, target.y)
        if not self.walls.clear(shot.x, shot.y, *waypoint, self.rules.bullet.radius):
            waypoint = self.arena.center(here)
        dx, dy = waypoint[0] - shot.x, waypoint[1] - shot.y
        distance = hypot(dx, dy)
        if distance <= EPS:
            return duration
        speed = self.rules.bullet.speed
        shot.vx, shot.vy = dx / distance * speed, dy / distance * speed
        return min(duration, distance / speed)

    def fragment(self, owner, impact, tanks):
        rules = self.rules.powerups
        angle = atan2(impact.vy, impact.vx)
        ends = []
        for index in range(rules.frag_rays):
            bearing = angle + tau * index / rules.frag_rays
            trace = self.trace(impact.x, impact.y, cos(bearing), sin(bearing), rules.frag_range,
                               0, 0, 0, None, tanks, lambda x, y: None)
            self.mark_hits(trace.hits, owner, "frag")
            ends.append((trace.x, trace.y))
        self.emit("frag", seat=owner, x=impact.x, y=impact.y, ends=ends)

    def advance_mines(self, tanks, paths):
        active = []
        rules = self.rules.powerups
        for mine in self.mines:
            if mine.expire_at <= self.tick:
                self.emit("mine_expired", id=mine.id)
            elif self.tick >= mine.arm_at and any(
                self.contact(paths[t.id], mine.x, mine.y, rules.mine_trigger_radius) is not None
                for t in tanks
            ):
                targets = [t.id for t in tanks
                           if hypot(t.x - mine.x, t.y - mine.y) <= rules.mine_blast_radius
                           and self.walls.clear(mine.x, mine.y, t.x, t.y)]
                self.mark_hits(targets, mine.owner_id, "mine")
                self.emit("mine_exploded", id=mine.id, seat=mine.owner_id, x=mine.x, y=mine.y)
            else:
                active.append(mine)
        self.mines = active
