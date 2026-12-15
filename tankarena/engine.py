from collections import deque
from dataclasses import dataclass
from fractions import Fraction
from itertools import count
from math import atan2, cos, hypot, sin, tau
from random import Random

from tankarena_geometry import EPS, Walls, reflect_velocity, sweep_circle

from .maps import derive_seed
from .protocol import IDLE
from .rules import CELL_SIZE, WALL_WIDTH


@dataclass
class Tank:
    id: int
    x: float
    y: float
    angle: float
    vx: float = 0.0
    vy: float = 0.0
    state: str = "alive"
    item_ready_at: int = 0
    item: str | None = None
    fire_latched: bool = False
    item_charges: int = 0
    ammo: int = 0
    regen_at: int | None = None
    reload_at: int | None = None
    shield_until: int = 0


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
    angle: float | None = None


@dataclass
class Box:
    id: int
    kind: str
    x: float
    y: float
    expire_at: int


@dataclass(frozen=True)
class Path:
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
    contact_time: float = 0.0


class Game:
    def __init__(self, arena, rules, spawns, item_seed, *, teams=None):
        self.arena = arena
        self.rules = rules
        self.walls = Walls(arena.walls, WALL_WIDTH)
        self.teams = tuple(teams) if teams is not None else None
        if rules.powerups_enabled:
            passages = arena.passages()
            self.box_cells = [(cell, arena.center(cell)) for cell, exits in enumerate(passages) if len(exits) >= 2]
            self.box_sites = [pt for _, pt in self.box_cells]
            n_cells = len(passages)
            dists = []
            for src in range(n_cells):
                row = [n_cells] * n_cells
                row[src] = 0
                q = deque([src])
                while q:
                    u = q.popleft()
                    du = row[u] + 1
                    for v in passages[u]:
                        if row[v] == n_cells:
                            row[v] = du
                            q.append(v)
                dists.append(tuple(row))
            self.cell_dist = tuple(dists)
        else:
            self.box_cells = []
            self.box_sites = []
            self.cell_dist = ()
        self.tanks = [Tank(i, *arena.spawns[spawn], ammo=rules.bullet.magazine_size)
                      for i, spawn in enumerate(spawns)]
        self.projectiles = []
        self.boxes = []
        self.tick = 0
        self.events = []
        self.hits = {}
        self.ids = count()
        self.forfeits = {}
        self.standby = {}
        self.outcomes = []
        self.reason = None
        self.buffer_until = None
        self.scores = {tank.id: Fraction(0) for tank in self.tanks}
        self.box_contents = Random(derive_seed(item_seed, "contents"))
        self.box_locations = Random(derive_seed(item_seed, "sites"))
        self.box_schedule = Random(derive_seed(item_seed, "schedule"))
        self.next_box = rules.powerups.box_interval_ticks

    def emit(self, kind, **data):
        event = {"tick": self.tick, "kind": kind, **data}
        self.events.append(event)
        if kind in ("eliminated", "forfeit", "shield_blocked"):
            self.outcomes.append(event)

    def alive(self):
        return [tank for tank in self.tanks if tank.state == "alive"]

    def active_for(self, owner):
        return sum(shot.owner_id == owner and shot.kind == "bullet" for shot in self.projectiles)

    def snapshot(self, self_id):
        tanks = []
        for tank in self.tanks:
            if tank.state != "alive":
                continue
            data = {key: getattr(tank, key) for key in ("id", "x", "y", "angle", "vx", "vy")}
            data["shield_ticks"] = max(0, tank.shield_until - self.tick)
            if self.teams is not None:
                data["team"] = self.teams[tank.id]
            if tank.id == self_id:
                reload_ticks = (tank.reload_at - self.tick) if tank.reload_at is not None else 0
                regen_ticks = min(tank.regen_at - self.tick, reload_ticks) if tank.regen_at is not None else 0
                data.update(item_cooldown_ticks=max(0, tank.item_ready_at - self.tick),
                            active_projectiles=self.active_for(tank.id), item=tank.item,
                            item_charges=tank.item_charges, ammo=tank.ammo,
                            regen_ticks=regen_ticks, reload_ticks=reload_ticks,
                            fire_latched=tank.fire_latched)
            tanks.append(data)
        # Projectile fields are scalar. Each observation still owns its dictionaries.
        projectiles = [vars(shot).copy() for shot in self.projectiles]
        return {
            "type": "observation", "tick": self.tick,
            "time_left_ticks": max(0, self.rules.round_limit_ticks - self.tick),
            "tanks": tanks,
            "projectiles": projectiles,
            "guided_projectile": next((shot for shot in projectiles
                                      if shot["kind"] == "guided" and shot["owner_id"] == self_id), None),
            "burst_projectile": next((shot for shot in projectiles
                                     if shot["kind"] == "burst" and shot["owner_id"] == self_id), None),
            "boxes": [{"id": box.id, "kind": box.kind, "x": box.x, "y": box.y,
                       "life_ticks": box.expire_at - self.tick} for box in self.boxes
                      if box.expire_at > self.tick],
        }

    def step(self, actions, forfeits=None):
        if self.reason is not None:
            raise RuntimeError("match is already finished")
        self.events = []
        self.hits = {}
        for seat, reason in sorted((forfeits or {}).items()):
            tank = self.tanks[seat]
            if tank.state == "alive":
                self.remove_tank(tank, "forfeit")
                self.forfeits[seat] = reason
                self.emit("forfeit", seat=seat, reason=reason)
        self.clear_inactive()
        tanks = self.alive()

        if tanks:
            paths = self.move(tanks, actions)
            if self.rules.powerups_enabled:
                self.expire_boxes()
                can_spawn = (
                    len({self.teams[t.id] for t in tanks}) > 1
                    if self.teams is not None else len(tanks) > 1
                )
                if can_spawn:
                    self.spawn_box(tanks)
                self.pickup(tanks, paths)
            guided_owners = {shot.owner_id for shot in self.projectiles if shot.kind == "guided"}
            burst_by_owner = {shot.owner_id: shot for shot in self.projectiles if shot.kind == "burst"}
            for tank in tanks:
                self.weapon(tank, actions.get(tank.id, IDLE), tanks,
                            tank.id in guided_owners, burst_by_owner.get(tank.id))
            self.advance_projectiles(tanks, actions)
        eliminated = []
        active_guided = {shot.owner_id for shot in self.projectiles if shot.kind == "guided"}
        active_burst = {shot.owner_id for shot in self.projectiles if shot.kind == "burst"}
        for tank in tanks:
            hits = self.hits.get(tank.id, [])
            # Resolve a shield by actual time of contact, even across bounces.
            # Exact ties use projectile ID, then owner for instantaneous lasers.
            if hits:
                hits.sort(key=lambda pair: pair[0])
                hits = [hit for _, hit in hits]
            shield_pierced = False
            if hits and tank.shield_until > self.tick:
                tank.shield_until = 0
                self.emit("shield_blocked", seat=tank.id, hit=hits[0])
                hits = hits[1:]
                shield_pierced = bool(hits)
            if hits:
                pre_ammo = tank.ammo
                pre_item = tank.item
                pre_speed = round(hypot(tank.vx, tank.vy), 2)
                controlling = (
                    "guided" if tank.id in active_guided
                    else ("burst" if tank.id in active_burst else None)
                )
                self.remove_tank(tank, "eliminated")
                eliminated.append(tank.id)
                self.emit(
                    "eliminated", seat=tank.id, hits=hits, x=tank.x, y=tank.y,
                    ammo=pre_ammo, item=pre_item, speed=pre_speed,
                    shield_pierced=shield_pierced, controlling=controlling,
                )
        self.clear_inactive()
        self.tick += 1
        for tank in self.alive():
            self.refill_ammo(tank)
        remaining = [tank.id for tank in self.alive()]
        if not remaining:
            reason = (
                "mutual_elimination"
                if (eliminated or any(tank.state == "eliminated" for tank in self.tanks))
                else "all_forfeit"
            )
            self.finish(reason, [])
        elif self.teams is not None:
            alive_teams = {self.teams[seat] for seat in remaining}
            if len(alive_teams) == 1:
                win_team = next(iter(alive_teams))
                scoring = [seat for seat, tm in enumerate(self.teams)
                           if tm == win_team and seat not in self.forfeits]
                if self.buffer_until is None:
                    if self.rules.finish_buffer_ticks <= 0 or self.tick >= self.rules.round_limit_ticks:
                        self.finish("team_victory", scoring)
                    else:
                        self.buffer_until = min(
                            self.tick + self.rules.finish_buffer_ticks,
                            self.rules.round_limit_ticks,
                        )
                elif self.tick >= self.buffer_until:
                    self.finish("team_victory", scoring)
            elif self.tick >= self.rules.round_limit_ticks:
                self.finish("timeout", [])
        elif len(remaining) == 1:
            if self.buffer_until is None:
                if self.rules.finish_buffer_ticks <= 0 or self.tick >= self.rules.round_limit_ticks:
                    self.finish("last_survivor", remaining)
                else:
                    self.buffer_until = min(
                        self.tick + self.rules.finish_buffer_ticks,
                        self.rules.round_limit_ticks,
                    )
            elif self.tick >= self.buffer_until:
                self.finish("last_survivor", remaining)
        elif self.tick >= self.rules.round_limit_ticks:
            self.finish("timeout", [])
        return self.events

    @staticmethod
    def remove_tank(tank, state):
        tank.state = state
        tank.item = None
        tank.item_charges = tank.shield_until = 0
        tank.vx = tank.vy = 0.0

    def finish(self, reason, scoring):
        self.reason = reason
        for seat in scoring:
            self.scores[seat] = Fraction(1)
        self.emit("finished", reason=reason, scoring=scoring)

    def clear_inactive(self):
        self.projectiles = [
            p for p in self.projectiles
            if p.kind != "guided" or self.tanks[p.owner_id].state == "alive"
        ]

    def refill_ammo(self, tank):
        if tank.regen_at is None:
            return
        rules = self.rules.bullet
        if self.tick >= tank.reload_at:
            tank.ammo = rules.magazine_size
        elif self.tick >= tank.regen_at:
            tank.ammo += 1
            tank.regen_at += rules.regen_ticks
        if tank.ammo == rules.magazine_size:
            tank.regen_at = tank.reload_at = None
            self.emit("reloaded", seat=tank.id)

    def move(self, tanks, actions):
        rules = self.rules.tank
        rate = self.rules.ticks_per_second
        paths = {}
        for tank in tanks:
            action = actions.get(tank.id, IDLE)
            tank.angle, vx, vy = self.steer(tank.angle, action.move, action.turn)
            wall = self.walls.sweep(tank.x, tank.y, vx / rate, vy / rate, rules.radius)
            span = wall.fraction if wall is not None else 1.0
            dx, dy = vx * span / rate, vy * span / rate
            paths[tank.id] = Path(span, tank.x, tank.y, dx, dy)
            tank.x += dx
            tank.y += dy
            tank.vx, tank.vy = dx * rate, dy * rate
        return paths

    def steer(self, angle, move, turn):
        rules = self.rules.tank
        angle = (angle + turn * rules.turn_speed / self.rules.ticks_per_second) % tau
        speed = move * (rules.forward_speed if move >= 0 else rules.reverse_speed)
        return angle, cos(angle) * speed, sin(angle) * speed

    def steer_guided(self, angle, turn):
        rules = self.rules.powerups
        angle = (angle + turn * rules.guided_turn_speed / self.rules.ticks_per_second) % tau
        speed = rules.guided_speed
        return angle, cos(angle) * speed, sin(angle) * speed

    def expire_boxes(self):
        if not self.boxes:
            return
        retained = []
        for box in self.boxes:
            if box.expire_at <= self.tick:
                self.emit("box_expired", id=box.id)
            else:
                retained.append(box)
        self.boxes = retained

    def spawn_box(self, tanks):
        if self.tick < self.next_box:
            return
        rules = self.rules.powerups
        lo = rules.box_interval_ticks
        hi = max(lo, rules.box_interval_max_ticks)
        self.next_box += self.box_schedule.randint(lo, hi) if hi > lo else lo
        if len(self.boxes) >= rules.max_boxes:
            return
        available = [(cell, point) for cell, point in self.box_cells if self.crate_clear(*point, tanks)]
        if available:
            kinds, weights = zip(*rules.weights)
            kind = self.box_contents.choices(kinds, weights, k=1)[0]
            x, y = self._pick_fair_box_site(available, tanks)
            box = Box(next(self.ids), kind, x, y, self.tick + rules.box_life_ticks)
            self.boxes.append(box)
            self.emit("box_spawned", id=box.id, item=kind, x=x, y=y)

    def _cell_of(self, x, y):
        c = max(0, min(self.arena.columns - 1, int(x // CELL_SIZE)))
        r = max(0, min(self.arena.rows - 1, int(y // CELL_SIZE)))
        return r * self.arena.columns + c

    def _pick_fair_box_site(self, available, tanks):
        if len(available) == 1 or len(tanks) < 2 or not self.cell_dist:
            return self.box_locations.choice(available)[1]
        tank_cells = [self._cell_of(t.x, t.y) for t in tanks]
        scored = []
        for cell, point in available:
            ds = sorted(self.cell_dist[tc][cell] for tc in tank_cells)
            gap = ds[1] - ds[0]
            spread = ds[-1] - ds[0]
            cost = gap * 3.0 + (2.0 if ds[0] <= 1 else 0.0) + spread * 0.45
            scored.append((cost, point))
        scored.sort(key=lambda item: item[0])
        min_cost = scored[0][0]
        top_k = max(4, len(scored) // 5)
        fair_pool = [
            pt for idx, (cost, pt) in enumerate(scored)
            if cost <= min_cost + 1.5 or idx < top_k
        ]
        return self.box_locations.choice(fair_pool)

    def crate_clear(self, x, y, tanks):
        rules = self.rules.powerups
        return (all(hypot(t.x - x, t.y - y) >= rules.spawn_clearance for t in tanks)
                and all(hypot(box.x - x, box.y - y) >= 2 * rules.box_radius for box in self.boxes)
                and not self.walls.contains(x, y, rules.box_radius))

    @staticmethod
    def contact(path, x, y, radius):
        return sweep_circle(path.x, path.y, path.dx, path.dy, x, y, radius)

    def pickup(self, tanks, paths):
        radius = self.rules.tank.radius + self.rules.powerups.box_radius
        contacts = []
        for box in self.boxes:
            for tank in tanks:
                if tank.item is None:
                    time = self.contact(paths[tank.id], box.x, box.y, radius)
                    if time is not None:
                        contacts.append((time * paths[tank.id].span, box.id, tank.id))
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
                    self.equip_item(tank, boxes.pop(box_id).kind)
                    self.emit("pickup", seat=tank.id, id=box_id, item=tank.item)
        self.boxes = list(boxes.values())

    def equip_item(self, tank, kind):
        tank.item = kind
        tank.item_charges = 1

    def weapon(self, tank, action, tanks, guided_in_flight, own_burst=None):
        if not action.fire:
            tank.fire_latched = False
            return
        if tank.fire_latched:
            return
        if guided_in_flight:
            tank.fire_latched = True
            return
        if own_burst is not None:
            tank.fire_latched = True
            if own_burst in self.projectiles:
                self.projectiles.remove(own_burst)
                self.emit("projectile_end", id=own_burst.id, x=own_burst.x, y=own_burst.y, cause="detonated")
                self.projectiles.extend(self.detonate_burst(own_burst, own_burst.x, own_burst.y, "manual"))
            return
        if not self.rules.powerups_enabled or tank.item is None:
            tank.fire_latched = self.fire(tank)
            return
        tank.fire_latched = True
        if self.tick < tank.item_ready_at or not self.use_item(tank, tanks):
            return
        self.emit("used", seat=tank.id, item=tank.item)
        tank.item_charges -= 1
        if tank.item_charges == 0:
            tank.item = None
        tank.item_ready_at = self.tick + self.rules.powerups.cooldown_ticks

    def muzzle(self, tank, radius):
        offset = self.rules.tank.muzzle_offset
        x = tank.x + cos(tank.angle) * offset
        y = tank.y + sin(tank.angle) * offset
        return (x, y) if self.walls.clear(tank.x, tank.y, x, y, radius) else None

    def fire(self, tank):
        rules = self.rules.bullet
        if tank.ammo == 0:
            return False
        start = self.muzzle(tank, rules.radius)
        if start is None:
            return False
        self.add_projectile(tank, "bullet", start, rules.speed, rules.life_ticks)
        tank.ammo -= 1
        if tank.regen_at is None:
            tank.regen_at = self.tick + rules.regen_ticks
        tank.reload_at = self.tick + rules.reload_ticks
        return True

    def add_projectile(self, tank, kind, start, speed, life):
        projectile = Projectile(next(self.ids), tank.id, kind, *start, cos(tank.angle) * speed,
                                sin(tank.angle) * speed, life, angle=tank.angle if kind == "guided" else None)
        self.projectiles.append(projectile)
        heading = {"angle": projectile.angle} if kind == "guided" else {}
        self.emit("shot", id=projectile.id, seat=tank.id, projectile=kind, x=start[0], y=start[1], **heading)

    def use_item(self, tank, tanks):
        rules = self.rules.powerups
        if tank.item == "shield":
            if tank.shield_until > self.tick:
                return False
            tank.shield_until = self.tick + rules.shield_life_ticks
            return True
        if tank.item == "guided":
            start = self.muzzle(tank, self.rules.bullet.radius)
            if start is None:
                return False
            self.add_projectile(tank, "guided", start, rules.guided_speed, rules.guided_life_ticks)
            return True
        if tank.item == "burst":
            start = self.muzzle(tank, rules.burst_radius)
            if start is None:
                return False
            self.add_projectile(tank, "burst", start, rules.burst_speed, rules.burst_life_ticks)
            return True
        return tank.item == "laser" and self.fire_laser(tank, tanks)

    def detonate_burst(self, shot, x, y, cause):
        rules = self.rules.powerups
        count = rules.burst_frag_count
        speed = rules.burst_frag_speed
        life = rules.burst_frag_life_ticks
        base_angle = atan2(shot.vy, shot.vx) if (shot.vx or shot.vy) else 0.0
        self.emit("burst_exploded", id=shot.id, seat=shot.owner_id, x=x, y=y, cause=cause)
        frags = []
        for idx in range(count):
            ang = (base_angle + idx * tau / count) % tau
            frag = Projectile(
                next(self.ids), shot.owner_id, "frag", x, y,
                cos(ang) * speed, sin(ang) * speed, life,
            )
            frags.append(frag)
            self.emit("shot", id=frag.id, seat=shot.owner_id, projectile="frag", x=x, y=y)
        return frags

    def fire_laser(self, tank, tanks):
        rules = self.rules.powerups
        start = self.muzzle(tank, 0)
        if start is None:
            return False
        corners = [start]

        def bounce(x, y):
            corners.append((x, y))

        # Every straight leg inside the enclosed arena is at most one arena diagonal.
        budget = (rules.laser_max_bounces + 1) * hypot(self.arena.width, self.arena.height)
        result = self.trace(*start, cos(tank.angle), sin(tank.angle), budget,
                            0, 0, rules.laser_max_bounces, tank.id, tanks, bounce)
        corners.append((result.x, result.y))
        self.mark_hits(result.hits, tank.id, "laser", result.bounces)
        self.emit("laser", seat=tank.id, points=corners)
        return True

    def mark_hits(self, targets, owner, kind, bounces=0, contact_time=0.0, shot_id=-1):
        for seat in targets:
            self.hits.setdefault(seat, []).append(
                ((contact_time, shot_id, owner), {"owner_id": owner, "projectile": kind, "bounces": bounces})
            )

    def trace(self, x, y, vx, vy, time, radius, bounces, max_bounces, owner, tanks, on_bounce,
              *, owner_safe=False, hit_owner_direct=False):
        hits = []
        expired = False
        duration = time
        contact_time = 0.0
        while time > EPS:
            dx, dy = vx * time, vy * time
            wall = self.walls.sweep(x, y, dx, dy, radius)
            wall_time = wall.fraction if wall is not None else float("inf")
            hit_time = float("inf")
            for tank in tanks:
                if tank.id == owner and (owner_safe or (bounces == 0 and not hit_owner_direct)):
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
                contact_time = duration - time + time * hit_time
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
                break
            bounces += 1
            on_bounce(x, y)
            vx, vy = reflect_velocity(vx, vy, wall.normals)
            time *= 1 - wall_time
        return Trace(x, y, vx, vy, bounces, hits, expired, contact_time)

    def advance_projectiles(self, tanks, actions):
        rules = self.rules.bullet
        power = self.rules.powerups
        active = []
        spawned_frags = []
        duration = 1 / self.rules.ticks_per_second
        for shot in self.projectiles:
            def bounce(x, y):
                self.emit("bounce", id=shot.id, seat=shot.owner_id, x=x, y=y)

            guided = shot.kind == "guided"
            is_burst = shot.kind == "burst"
            is_frag = shot.kind == "frag"
            if guided:
                action = actions.get(shot.owner_id, IDLE)
                shot.angle, shot.vx, shot.vy = self.steer_guided(shot.angle, action.missile_turn)
            if is_burst:
                shot_radius, shot_max_b = power.burst_radius, power.burst_max_bounces
            elif is_frag:
                shot_radius, shot_max_b = power.burst_frag_radius, power.burst_frag_max_bounces
            elif guided:
                shot_radius, shot_max_b = rules.radius, 0
            else:
                shot_radius, shot_max_b = rules.radius, rules.max_bounces
            result = self.trace(shot.x, shot.y, shot.vx, shot.vy, duration, shot_radius,
                                shot.bounces, shot_max_b,
                                shot.owner_id, tanks, bounce,
                                owner_safe=guided, hit_owner_direct=is_frag)
            if result.hits or result.expired or shot.life_ticks == 1:
                self.mark_hits(result.hits, shot.owner_id, shot.kind, result.bounces,
                               result.contact_time, shot.id)
                cause = (
                    "hit" if result.hits
                    else "wall" if guided and result.expired
                    else "bounces" if result.expired
                    else "lifetime"
                )
                self.emit("projectile_end", id=shot.id, x=result.x, y=result.y, cause=cause)
                if is_burst:
                    shot.vx, shot.vy = result.vx, result.vy
                    spawned_frags.extend(self.detonate_burst(shot, result.x, result.y, cause))
            else:
                shot.x, shot.y, shot.vx, shot.vy = result.x, result.y, result.vx, result.vy
                shot.bounces = result.bounces
                shot.life_ticks -= 1
                active.append(shot)
        active.extend(spawned_frags)
        self.projectiles = active
