"""Local spectator counters. Never mutate simulation events or bot observations."""
from collections import Counter
from functools import cache
from hashlib import sha256
from pathlib import Path
from sys import platform, version_info
from time import perf_counter

from .analytics import classify_terrain_detail


@cache
def runtime_label():
    digest = sha256()
    root = Path(__file__).parent
    for name in ("engine.py", "../tankarena_geometry.py", "match.py", "rules.py"):
        try:
            source = (root / name).read_bytes()
        except OSError:
            return f"{platform} / Python {version_info.major}.{version_info.minor}"
        digest.update(source.replace(b"\r\n", b"\n"))
    return f"{platform} / Python {'.'.join(map(str, version_info[:3]))} / {digest.hexdigest()[:8]}"


class Telemetry:
    def __init__(self, powerups, teams):
        self.items = powerups
        self.teams = teams
        self.extra = [Counter() for _ in powerups]
        self.cells = [Counter() for _ in powerups]
        self.waiting = {}
        self.first = None
        self.picked = {}
        self.parents = {}
        self.guided = {}
        self.results = Counter()
        self.peak = 0
        self.physics = 0
        self.start = None

    def before(self, game):
        for seat in game.standby:
            if seat not in self.waiting:
                self.waiting[seat] = game.tick
                self.extra[seat]["episodes"] += 1
            self.extra[seat]["idle"] += 1
        for seat in tuple(self.waiting):
            if seat not in game.standby:
                start = self.waiting.pop(seat)
                if game.tanks[seat].state == "alive":
                    self.extra[seat]["resumes"] += 1
                    self.extra[seat]["resume_ticks"] += game.tick - start
        self.step_start = perf_counter()
        if self.start is None:
            self.start = self.step_start

    def after(self, game):
        self.end = perf_counter()
        self.physics += self.end - self.step_start
        self.peak = max(self.peak, len(game.projectiles))
        if game.hits:
            seen = set()
            for victim, hits in game.hits.items():
                for (_, shot, owner), hit in hits:
                    if hit["projectile"] != "bullet" or shot in seen or owner == victim:
                        continue
                    if self.teams is None or self.teams[owner] != self.teams[victim]:
                        self.extra[owner]["hit"] += 1
                        seen.add(shot)

    def event(self, event, game):
        kind = event["kind"]
        seat = event.get("seat")
        if kind == "box_spawned" and self.first is None:
            self.first = event["id"]
            for tank in game.tanks:
                if tank.state == "alive" or tank.id in game.hits:
                    self.extra[tank.id]["eligible"] = 1
        elif kind == "pickup":
            self.picked[seat] = event["tick"]
            if event["id"] == self.first:
                self.extra[seat]["first_box"] = 1
        elif kind == "used":
            item = self.items[seat][event["item"]]
            item.setdefault("effective", 0)
            elapsed = (event["tick"] - self.picked[seat]) / game.rules.ticks_per_second
            item["delay"] = round(item.get("delay", 0) + elapsed, 3)
        elif kind == "shield_blocked":
            self.items[seat]["shield"]["effective"] += 1
        elif kind == "burst_exploded":
            self.parent = event["id"]
            if event["cause"] == "manual":
                item = self.items[seat]["burst"]
                item["manual"] = item.get("manual", 0) + 1
        elif kind == "shot":
            if event["projectile"] == "frag":
                self.parents[event["id"]] = self.parent
            elif event["projectile"] == "guided":
                self.guided[event["id"]] = seat
        elif kind == "projectile_end" and event["id"] in self.guided:
            item = self.items[self.guided.pop(event["id"])]["guided"]
            field = {"wall": "wall", "lifetime": "expired"}.get(event["cause"])
            if field:
                item[field] = item.get(field, 0) + 1

    def kill(self, game, victim, owner, kind, weapon, bounces, hits):
        # Fragments and their parent share a single activation. Laser hits share a tick.
        activation = game.tick
        if kind != "laser":
            # A shield consumes the earliest contact, absent from the elimination event.
            contacts = game.hits[victim][-len(hits):]
            shot = next(order[1] for order, hit in contacts
                        if hit["projectile"] == weapon and hit["bounces"] == bounces)
            activation = self.parents.get(shot, shot)
        key = owner, kind, activation
        self.results[key] += 1
        item = self.items[owner][kind]
        if self.results[key] == 1:
            item["effective"] += 1
        elif self.results[key] == 2:
            item["multi"] = item.get("multi", 0) + 1

    def finish(self, game, topo, seat, latencies):
        row = self.extra[seat]
        row["restarts"] = game.restart_attempts.get(seat, 0)
        if latencies:
            row["p99"] = round(latencies[(99 * len(latencies) - 1) // 100], 2)
        cells = self.cells[seat]
        row["cells"] = dict(cells)
        terrain = Counter()
        for cell, ticks in cells.items():
            zone = classify_terrain_detail(topo, *game.arena.center(cell))
            terrain[zone] += ticks
            if row.get("death_cell") == cell:
                row["death_zone"] = zone
        row["terrain"] = dict(terrain)
        if seat == 0:
            row["engine"] = dict(steps=game.tick, physics_ms=round(self.physics * 1000, 3),
                                 duration=round(self.end - self.start, 4), peak=self.peak)
        return dict(row)
