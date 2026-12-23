"""Local browser menu, manually started rounds, replay theater, and multi-page analytics."""

from collections import deque
from contextlib import ExitStack
import gzip
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from json import dumps, loads
from math import hypot
from pathlib import Path
from secrets import randbits, token_urlsafe
from socket import IPPROTO_TCP, TCP_NODELAY
import struct
from threading import Event, Lock
from sys import platform
from time import perf_counter, sleep
from urllib.parse import parse_qs, urlsplit
from webbrowser import open as open_browser
import zlib

from . import __version__
from .analytics import ArenaTopology, CAUSE_LABELS, TERRAIN_LABELS, WEAPON_LABELS, classify_cause, classify_terrain
from .comparison import comparison
from .engine import Game
from .telemetry import Telemetry, runtime_label
from .record_sync import sync_records
from .local_history import (
    ITEM_LABELS,
    LAB_FILTERS,
    LAB_KINDS,
    PERSISTED_EVENT_KINDS,
    POWERUP_KINDS,
    LocalHistory,
    add_deaths,
    add_friendly_kills,
    add_kills,
    roster_sha8,
)
from .local_roster import (
    discover,
    discover_team_strategies,
    make_roster,
    make_team_roster,
    model_name_for_path,
    strategy_path,
    strategy_stats,
)
from .map_preview import TANK_SCRIPT
from .match import plan_round, play_round
from .protocol import Action, IDLE
from .replay import encode_action, pack_replay, reconstruct_round, rules_from_dict
from .review import ReviewCache, highlights
from .rules import COLORS, PROTOCOL, RULESET, BulletRules, Rules
from .runner import trusted_bot

UI = Path(__file__).with_name("web")
PROJECT_ROOT = UI.parent.parent
KEYS = frozenset({"KeyW", "KeyA", "KeyS", "KeyD", "KeyJ",
                  "ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight"})
ITEMS = dict(ITEM_LABELS)
NAMES = ("红车", "绿车", "蓝车", "紫车", "橘车", "Player")
PAGES = {
    "/": "menu.html",
    "/battle": "battle.html",
    "/results": "results.html",
    "/analytics": "analytics.html",
    "/profile": "profile.html",
    "/diagnostics": "diagnostics.html",
    "/archive": "archive.html",
    "/replay": "replay.html",
    "/compare": "compare.html",
}
SITE_NAV = (
    ("/analytics", "总览排行", "analytics", " data-keep-filters"),
    ("/diagnostics", "战术诊断", "diagnostics", " data-keep-filters"),
    ("/profile", "选手档案", "profile", " data-keep-filters"),
    ("/archive", "对局档案", "archive", " data-keep-archive"),
)


def render_site_header(route, lab=False):
    active_parent = "archive" if route in ("/results", "/replay") else None
    destination = "/archive" if active_parent else route
    if route == "/compare":
        active_parent, destination = "analytics", "/analytics"
    db_switch = "".join(
        f'<a href="{destination}{suffix}"' + (' aria-current="true"' if active else "") + f'>{label}</a>'
        for suffix, label, active in (("", "正式库", not lab), ("?db=lab", "实验库", lab))
    )
    tabs = []
    for href, label, key, attrs in SITE_NAV:
        is_current = route == href
        if is_current:
            cls = "nav-tab active"
            current_attr = ' aria-current="page"'
        elif active_parent == key:
            cls = "nav-tab is-parent"
            current_attr = ""
        else:
            cls = "nav-tab"
            current_attr = ""
        tabs.append(f'<a class="{cls}"{current_attr} href="{href}{"?db=lab" if lab else ""}"{attrs}>{label}</a>')
    return (
        '<header class="site-header"><div class="wrap">'
        '<a class="brand" href="/"><span class="brand-mark" aria-hidden="true">T</span>'
        '<span class="brand-text">TankArena</span></a>'
        '<nav class="site-nav" aria-label="数据中心导航">'
        + "".join(tabs)
        + "</nav>"
        '<div class="header-right">'
        f'<nav class="db-switch" aria-label="切换数据库">{db_switch}</nav>'
        '<a class="nav-link" href="/">← 主菜单</a></div>'
        "</div></header>"
    )
ASSETS = {
    "/tank_render.js": TANK_SCRIPT,
    "/style.css": UI / "style.css",
    "/highlights.css": UI / "highlights.css",
    "/highlights.js": UI / "highlights.js",
    "/compare.css": UI / "compare.css",
    "/compare.js": UI / "compare.js",
    "/shared.js": UI / "shared.js",
    "/audio.js": UI / "audio.js",
    "/menu.js": UI / "menu.js",
    "/battle.js": UI / "battle.js",
    "/results.js": UI / "results.js",
    "/arena.js": UI / "arena.js",
    "/analytics.js": UI / "analytics.js",
    "/standings.css": UI / "standings.css",
    "/rating_chart.js": UI / "rating_chart.js",
    "/rank_metrics.js": UI / "rank_metrics.js",
    "/profile.js": UI / "profile.js",
    "/insight_views.js": UI / "insight_views.js",
    "/diagnostics.js": UI / "diagnostics.js",
    "/archive.js": UI / "archive.js",
    "/replay.js": UI / "replay.js",
}
_WEAPON_TO_POWERUP = {"laser": "laser", "burst": "burst", "frag": "burst", "guided": "guided"}
_WEAPON_PRIORITY = {"laser": 0, "guided": 1, "burst": 2, "frag": 3, "bullet": 4}


def _select_primary_hit(hits):
    if not hits:
        return "bullet", 0
    best = min(
        hits,
        key=lambda h: (
            _WEAPON_PRIORITY.get(h.get("projectile", "bullet"), 9),
            int(h.get("bounces", 0)),
        ),
    )
    return best.get("projectile", "bullet"), int(best.get("bounces", 0))


def current_version(series):
    return series["engine"] == __version__ and series["ruleset"] == RULESET


def spectator_frame(game, player_seat=None):
    frame = game.snapshot(-1)
    frame["forfeits"] = dict(game.forfeits)
    frame["standby"] = dict(game.standby)
    frame["ammo"] = [tank.ammo if tank.state == "alive" else None for tank in game.tanks]
    frame["items"] = [
        {"kind": tank.item, "charges": tank.item_charges} if tank.state == "alive" and tank.item else None
        for tank in game.tanks
    ]
    frame["shield_max_ticks"] = game.rules.powerups.shield_life_ticks
    frame["box_max_ticks"] = game.rules.powerups.box_life_ticks
    frame["burst_max_ticks"] = game.rules.powerups.burst_life_ticks
    frame["laser_max_bounces"] = game.rules.powerups.laser_max_bounces
    frame["buffer_ticks"] = max(0, game.buffer_until - game.tick) if game.buffer_until is not None else 0
    if player_seat is not None:
        tank = game.tanks[player_seat]
        frame["player_item"] = {"kind": tank.item, "charges": tank.item_charges}
    return frame


class Stationary:
    """A practice target using the same interface as an active strategy."""
    disconnected = False
    last_latency_ms = None

    def send(self, message):
        return None

    def receive(self, request, timeout, tick=None):
        if tick is None:
            return {"type": "ready", "protocol": PROTOCOL}, None
        return IDLE.message(tick), None


class Keyboard(Stationary):
    """A local seat that submits the same actions as an AI strategy."""

    def __init__(self):
        self.lock = Lock()
        self.trigger_changes = deque()
        self.begin(0)

    def begin(self, number):
        with self.lock:
            self.number = number
            self.keys = frozenset()
            self.firing = False
            self.trigger_changes.clear()

    def update(self, number, keys):
        with self.lock:
            if number != self.number:
                return
            firing = "KeyJ" in keys
            if firing != ("KeyJ" in self.keys):
                self.trigger_changes.append(firing)
            self.keys = keys

    def receive(self, request, timeout, tick=None):
        if tick is None:
            return super().receive(request, timeout, tick)
        with self.lock:
            if self.trigger_changes:
                self.firing = self.trigger_changes.popleft()
            action = Action(
                move=int("KeyW" in self.keys) - int("KeyS" in self.keys),
                turn=int("KeyD" in self.keys) - int("KeyA" in self.keys),
                fire=self.firing,
                missile_move=int("ArrowUp" in self.keys) - int("ArrowDown" in self.keys),
                missile_turn=int("ArrowRight" in self.keys) - int("ArrowLeft" in self.keys),
            )
        return action.message(tick), None


class RoundStopped(Exception):
    """The current round was interrupted before its result was saved."""


def _roster_colors(roster):
    return [
        entry.get("color") or COLORS[seat % len(COLORS)]
        for seat, entry in enumerate(roster)
    ]


def _roster_teams(roster):
    if roster and all(entry.get("team") in ("red", "blue") for entry in roster):
        return tuple(entry["team"] for entry in roster)
    return None


class LocalRound:
    def __init__(self, series_id, player_seat, plan, *, rules, roster, scripts,
                 throttle=True, emit_frames=True):
        self.series_id = series_id
        self.player_seat = player_seat
        self.keyboard = Keyboard() if player_seat is not None else None
        self.token = token_urlsafe(18)
        self.stopped = Event()
        self.plan = plan
        self.rules = rules
        self.roster = roster
        self.teams = _roster_teams(roster)
        self.scripts = scripts
        self.throttle = throttle
        self.emit_frames = emit_frames

    def run(self, send, save):
        plan = self.plan
        deadline = perf_counter()
        sample_time, sample_tick, rate = deadline, 0, None
        traces = []
        events = []
        n_seats = len(self.roster)
        kills = [0] * n_seats
        deaths = [0] * n_seats
        friendly_kills = [0] * n_seats
        eliminations = []
        topo = ArenaTopology(plan.arena)
        names = [entry["name"] for entry in self.roster]
        shas = [roster_sha8(entry) for entry in self.roster]
        tank_r = float(self.rules.tank.radius)
        inv_tps = 1.0 / max(1, self.rules.ticks_per_second)
        stats = [
            {
                "seat": seat, "bot_name": names[seat], "bot_sha": shas[seat],
                "placement": 1, "survival_ticks": 0, "shots_fired": 0, "self_kills": 0,
                "friendly_kills": 0,
                "boxes_picked": 0, "items_used": 0, "shield_blocks": 0,
                "zero_ammo_ticks": 0, "ammo_sum": 0, "dead_end_ticks": 0,
                "death_order": 0, "elim_tick": None, "distance_moved": 0.0,
                "move_fwd_ticks": 0, "move_rev_ticks": 0, "turn_ticks": 0,
                "item_hold_ticks": 0, "shield_active_ticks": 0,
                "powerups": {}, "decisions": 0,
                "latency_avg_ms": None, "latency_p95_ms": None, "latency_max_ms": None,
                "timeouts": 0,
            }
            for seat in range(n_seats)
        ]
        powerups = [
            {kind: {"p": 0, "u": 0, "k": 0, "b": 0} for kind in POWERUP_KINDS}
            for _ in range(n_seats)
        ]
        metrics = Telemetry(powerups, self.teams)
        latencies = [[] for _ in range(n_seats)]
        action_bufs = [bytearray() for _ in range(n_seats)]
        forfeits_by_tick = {}
        standby_changes = []
        previous_standby = {}
        elim_tick = [None] * n_seats
        prev_box_cells = []
        final_frame = None
        last_game = None

        def on_decision(seat, _tick, latency_ms, error):
            metrics.extra[seat]["requests"] += 1
            if error == "timeout":
                stats[seat]["timeouts"] += 1
            if latency_ms is not None:
                latencies[seat].append(latency_ms)

        def on_step(game, held, forfeits):
            nonlocal previous_standby
            if game.standby != previous_standby:
                previous_standby = dict(game.standby)
                standby_changes.append((game.tick, previous_standby))
            if forfeits:
                forfeits_by_tick[game.tick] = dict(forfeits)
            for tank in game.tanks:
                if tank.state == "alive" and tank.id not in forfeits:
                    act = held.get(tank.id, IDLE)
                    action_bufs[tank.id].append(encode_action(act))
                    st = stats[tank.id]
                    if act.move > 0:
                        st["move_fwd_ticks"] += 1
                    elif act.move < 0:
                        st["move_rev_ticks"] += 1
                    if act.turn != 0:
                        st["turn_ticks"] += 1

            metrics.before(game)

        def observe(game):
            nonlocal sample_time, sample_tick, rate
            nonlocal deadline, final_frame, prev_box_cells, last_game
            last_game = game
            if self.stopped.is_set():
                raise RoundStopped
            if game.tick == 0:
                prev_box_cells = [topo.cell_of(b.x, b.y) for b in game.boxes]
                if self.emit_frames:
                    send("round", token=self.token, number=plan.number, arena=game.arena.public(),
                         frame=spectator_frame(game, self.player_seat), kills=kills, deaths=deaths,
                         friendly_kills=friendly_kills, player_seat=self.player_seat)
                sample_time = deadline = perf_counter()
                return

            metrics.after(game)
            # Keep only high-value semantic events for DB persistence (~10 rows/round)
            for ev in game.events:
                if ev["kind"] in PERSISTED_EVENT_KINDS:
                    events.append(ev)

            add_kills(kills, game.events, teams=self.teams)
            add_friendly_kills(friendly_kills, game.events, teams=self.teams)
            add_deaths(deaths, game.events)

            same_tick_elim = {
                ev["seat"]: ev for ev in game.events if ev["kind"] == "eliminated"
            }
            same_tick_dead = {
                ev["seat"] for ev in game.events if ev["kind"] in ("eliminated", "forfeit")
            }
            cur_box_cells = [topo.cell_of(b.x, b.y) for b in game.boxes]
            active_box_cells = set(cur_box_cells) | set(prev_box_cells)

            # Accumulate O(N_tanks) per-tick scalar telemetry for tanks alive during this tick
            for tank in game.tanks:
                if tank.state == "alive" or tank.id in same_tick_dead:
                    st = stats[tank.id]
                    st["survival_ticks"] += 1
                    st["ammo_sum"] += tank.ammo
                    if tank.ammo == 0:
                        st["zero_ammo_ticks"] += 1
                    cell = topo.cell_of(tank.x, tank.y)
                    metrics.cells[tank.id][cell] += 1
                    if tank.ammo == self.rules.bullet.magazine_size:
                        metrics.extra[tank.id]["full"] += 1
                    if tank.id in same_tick_elim:
                        metrics.extra[tank.id]["death_cell"] = cell
                        if tank.id in metrics.waiting:
                            metrics.extra[tank.id]["idle_deaths"] = 1
                    if topo.dead_depth[cell] > 0:
                        st["dead_end_ticks"] += 1
                    if tank.vx or tank.vy:
                        st["distance_moved"] += hypot(tank.vx, tank.vy) * inv_tps
                    elif tank.id in same_tick_elim:
                        ev_spd = float(same_tick_elim[tank.id].get("speed", 0.0))
                        if ev_spd > 0.0:
                            st["distance_moved"] += ev_spd * inv_tps
                    if tank.item is not None or (tank.id in same_tick_elim and same_tick_elim[tank.id].get("item")):
                        st["item_hold_ticks"] += 1
                    if tank.shield_until >= game.tick:
                        st["shield_active_ticks"] += 1

            for event in game.events:
                kind = event["kind"]
                metrics.event(event, game)
                if kind == "shot":
                    if event.get("projectile") == "bullet":
                        stats[event["seat"]]["shots_fired"] += 1
                    if self.emit_frames:
                        traces.append(event)
                elif kind == "pickup":
                    seat = event["seat"]
                    stats[seat]["boxes_picked"] += 1
                    item_k = event.get("item")
                    if item_k in powerups[seat]:
                        powerups[seat][item_k]["p"] += 1
                    if self.emit_frames:
                        tank = game.tanks[seat]
                        traces.append({**event, "x": tank.x, "y": tank.y})
                elif kind == "used":
                    seat = event["seat"]
                    stats[seat]["items_used"] += 1
                    item_k = event.get("item")
                    if item_k in powerups[seat]:
                        powerups[seat][item_k]["u"] += 1
                    if self.emit_frames:
                        tank = game.tanks[seat]
                        traces.append({**event, "x": tank.x, "y": tank.y})
                elif kind == "shield_blocked":
                    seat = event["seat"]
                    stats[seat]["shield_active_ticks"] += 1
                    stats[seat]["shield_blocks"] += 1
                    powerups[seat]["shield"]["b"] += 1
                    if self.emit_frames:
                        tank = game.tanks[seat]
                        traces.append({**event, "x": tank.x, "y": tank.y})
                elif kind in ("bounce", "projectile_end", "laser", "burst_exploded"):
                    if self.emit_frames:
                        traces.append(event)
                elif kind in ("eliminated", "forfeit"):
                    if kind == "eliminated" and self.emit_frames:
                        traces.append(event)
                    v_seat = event["seat"]
                    elim_tick[v_seat] = event["tick"]
                    vtank = game.tanks[v_seat]
                    dx = float(event.get("x", vtank.x))
                    dy = float(event.get("y", vtank.y))
                    v_cell = topo.cell_of(dx, dy)
                    c_deg = topo.degree[v_cell]
                    dd = topo.dead_depth[v_cell]
                    t_tag = classify_terrain(topo, dx, dy, tank_r)
                    nearby_e = sum(
                        1 for ot in game.tanks
                        if ot.id != v_seat
                        and (self.teams is None or self.teams[ot.id] != self.teams[v_seat])
                        and (ot.state == "alive" or ot.id in same_tick_dead)
                        and topo.dist[v_cell][topo.cell_of(ot.x, ot.y)] <= 3
                    )
                    near_box = any(topo.dist[v_cell][bc] <= 2 for bc in active_box_cells)

                    if kind == "forfeit":
                        k_seat = None
                        k_name = None
                        k_sha = None
                        is_self = False
                        is_ff = False
                        weapon = "forfeit"
                        bounces = 0
                        sh_pierced = False
                        s_dist = None
                        s_cdist = None
                        v_ammo = vtank.ammo
                        v_item = vtank.item
                        v_ctrl = None
                        v_spd = round(hypot(vtank.vx, vtank.vy), 2)
                    else:
                        hits = event.get("hits", [])
                        attackers = {h["owner_id"] for h in hits if h.get("owner_id") is not None}
                        if len(attackers) == 1:
                            k_seat = next(iter(attackers))
                            k_name = names[k_seat]
                            k_sha = shas[k_seat]
                            is_self = (k_seat == v_seat)
                            is_ff = (
                                self.teams is not None and not is_self
                                and self.teams[k_seat] == self.teams[v_seat]
                            )
                            if is_self:
                                stats[v_seat]["self_kills"] += 1
                            elif is_ff:
                                stats[k_seat]["friendly_kills"] += 1
                            ktank = game.tanks[k_seat]
                            s_dist = round(hypot(ktank.x - dx, ktank.y - dy), 1)
                            s_cdist = topo.dist[topo.cell_of(ktank.x, ktank.y)][v_cell]
                            weapon, bounces = _select_primary_hit(hits)
                            if not is_self and not is_ff:
                                pw_k = _WEAPON_TO_POWERUP.get(weapon)
                                if pw_k is not None:
                                    powerups[k_seat][pw_k]["k"] += 1
                                    metrics.kill(game, v_seat, k_seat, pw_k, weapon, bounces, hits)
                        else:
                            k_seat = None
                            k_name = None
                            k_sha = None
                            is_self = False
                            is_ff = False
                            s_dist = None
                            s_cdist = None
                            weapon = "multi" if len(attackers) > 1 else (hits[0].get("projectile", "bullet") if hits else "bullet")
                            bounces = int(hits[0].get("bounces", 0)) if hits else 0
                        sh_pierced = bool(event.get("shield_pierced", False))
                        v_ammo = int(event.get("ammo", vtank.ammo))
                        v_item = event.get("item")
                        v_ctrl = event.get("controlling")
                        v_spd = float(event.get("speed", 0.0))

                    c_tag = classify_cause(
                        weapon=weapon, bounces=bounces, is_self_kill=is_self,
                        is_friendly_fire=is_ff,
                        shield_pierced=sh_pierced, victim_item=v_item,
                        victim_controlling=v_ctrl, dead_end_depth=dd,
                        victim_ammo=v_ammo, near_box=near_box, nearby_enemies=nearby_e,
                    )
                    eliminations.append({
                        "tick": event["tick"],
                        "victim_seat": v_seat, "victim_name": names[v_seat], "victim_sha": shas[v_seat],
                        "killer_seat": k_seat, "killer_name": k_name, "killer_sha": k_sha,
                        "is_self_kill": is_self, "is_friendly_fire": is_ff,
                        "weapon": weapon, "bounces": bounces,
                        "shield_pierced": sh_pierced, "shooter_dist": s_dist, "shooter_cell_dist": s_cdist,
                        "death_x": round(dx, 2), "death_y": round(dy, 2),
                        "cell_degree": c_deg, "dead_end_depth": dd, "terrain_tag": t_tag,
                        "nearby_enemies": nearby_e, "victim_ammo": v_ammo, "victim_item": v_item,
                        "victim_controlling": v_ctrl, "victim_speed": v_spd, "cause_tag": c_tag,
                    })

            prev_box_cells = cur_box_cells
            if game.reason is not None:
                if self.emit_frames:
                    final_frame = spectator_frame(game, self.player_seat)
                return
            if self.emit_frames and game.tick % 2 == 0:
                current = perf_counter()
                if current - sample_time >= 1:
                    rate = round((game.tick - sample_tick) / (current - sample_time), 1)
                    sample_time, sample_tick = current, game.tick
                send("frame", frame={**spectator_frame(game, self.player_seat), "server_tps": rate},
                     events=traces,
                     kills=kills, deaths=deaths, friendly_kills=friendly_kills)
                traces.clear()
            if self.throttle:
                step_time = 1 / self.rules.ticks_per_second
                deadline += step_time
                current = perf_counter()
                if deadline < current - 2 * step_time:
                    deadline = current
                delay = deadline - current
                if delay > 0:
                    # A Windows event timeout can overshoot a short frame deadline.
                    if platform == "win32":
                        sleep(delay)
                    else:
                        self.stopped.wait(delay)

        if self.keyboard is not None:
            self.keyboard.begin(plan.number)
        with ExitStack() as stack:
            bots = []
            for seat in range(len(self.roster)):
                if seat == self.player_seat:
                    bots.append(self.keyboard)
                elif seat in self.scripts:
                    bot = trusted_bot(self.scripts[seat])
                    stack.callback(bot.close)
                    bots.append(bot)
                else:
                    bots.append(Stationary())
            record = play_round(
                plan, self.rules, bots,
                observe=observe, on_step=on_step, on_decision=on_decision,
                teams=self.teams,
            )

        # Compute round placement (1 = survived to end; dead ranked descending by elimination tick)
        states = record["result"]["states"]
        rank_keys = [
            (0 if states[s] == "alive" else 1, -(elim_tick[s] if elim_tick[s] is not None else -1), s)
            for s in range(n_seats)
        ]
        ordered = sorted(rank_keys)
        place = 1
        for idx, (alive_flag, neg_tick, seat) in enumerate(ordered):
            if idx > 0 and (alive_flag, neg_tick) != (ordered[idx - 1][0], ordered[idx - 1][1]):
                place = idx + 1
            stats[seat]["placement"] = place

        # Compute explicit death order (1 = first eliminated, 2 = second, ..., 0 = survived)
        dead_ordered = sorted(
            ((elim_tick[s], s) for s in range(n_seats) if elim_tick[s] is not None)
        )
        d_order = 1
        for idx, (tick_val, seat) in enumerate(dead_ordered):
            if idx > 0 and tick_val != dead_ordered[idx - 1][0]:
                d_order = idx + 1
            stats[seat]["death_order"] = d_order
            stats[seat]["elim_tick"] = tick_val

        # Summarize per-seat latency and powerup counters
        for seat in range(n_seats):
            lats = latencies[seat]
            if lats:
                lats.sort()
                n_lat = len(lats)
                stats[seat]["decisions"] = n_lat
                stats[seat]["latency_avg_ms"] = round(sum(lats) / n_lat, 2)
                stats[seat]["latency_p95_ms"] = round(lats[min(n_lat - 1, int(n_lat * 0.95))], 2)
                stats[seat]["latency_max_ms"] = round(lats[-1], 2)
            stats[seat]["powerups"] = {
                k: v for k, v in powerups[seat].items()
                if v["p"] or v["u"] or v["k"] or v["b"]
            }

            if last_game is not None:
                stats[seat]["powerups"]["_metrics"] = metrics.finish(last_game, topo, seat, lats)

        if last_game is not None:
            record["runtime"] = runtime_label()
            record["replay"] = pack_replay(action_bufs, forfeits_by_tick, last_game, standby_changes)

        summary = save(self, record, events, kills, deaths, eliminations, stats)
        if self.emit_frames:
            send("round_end", frame=final_frame, summary=summary, events=traces)


class LocalServer(ThreadingHTTPServer):
    def __init__(self, address, *, seed, db_path, lab_db_path=None, trusted_local=False,
                 strategy_root=PROJECT_ROOT / "bots"):
        self.seed = seed
        main = Path(db_path).resolve()
        lab = Path(lab_db_path or main.with_name("lab.sqlite3")).resolve()
        if main == lab or (main.exists() and lab.exists() and main.samefile(lab)):
            raise ValueError("正式库与实验库不能共用同一文件。")
        self.history = LocalHistory(main, keep_open=True)
        self.lab_history = LocalHistory(lab, keep_open=True, lab=True)
        self.active = None
        self.match_lock = Lock()
        self.sync_lock = Lock()
        self.review_cache = ReviewCache()
        self.trusted_local = trusted_local
        self.strategy_root = strategy_root
        super().__init__(address, LocalHandler)

    def server_close(self):
        try:
            self.review_cache.close()
            self.history.close()
            self.lab_history.close()
        finally:
            super().server_close()

    def available_strategies(self):
        return discover(self.strategy_root) if self.trusted_local else []

    def available_team_strategies(self):
        return discover_team_strategies(self.strategy_root) if self.trusted_local else []

    def menu(self):
        try:
            paths = self.available_strategies()
        except ValueError as error:
            paths, notice = [], str(error)
        else:
            notice = ""
        try:
            team_paths = self.available_team_strategies()
        except ValueError:
            team_paths = []
        team_models = [
            {"name": model_name_for_path(p), "source": f"team/{p.name}"}
            for p in team_paths
        ]
        return {
            "names": NAMES[:5], "colors": COLORS, "ai_count": len(paths),
            "has_ai": bool(paths), "notice": notice,
            "team_models": team_models,
            "team_max_total": 6,
        }

    def create_series(self, mode, player_seat=None, team_config=None):
        if mode == "team":
            cfg = team_config if isinstance(team_config, dict) else {}
            roster = make_team_roster(
                self.available_team_strategies(),
                cfg.get("red_model"),
                cfg.get("red_count"),
                cfg.get("blue_model"),
                cfg.get("blue_count"),
            )
        else:
            roster = make_roster(self.available_strategies(), NAMES, mode, player_seat)
        seed = randbits(53) if self.seed is None else self.seed
        series_id = token_urlsafe(18)
        rules = Rules(powerups_enabled=True)
        self.history.create(series_id, mode, seed, __version__, RULESET, rules.public(), roster)
        return series_id

    def can_start(self, series):
        return (
            current_version(series)
            and all(
                entrant["kind"] == "human" or entrant.get("controller") == "stationary"
                or self.trusted_local and entrant.get("controller") == "strategy"
                for entrant in series["roster"]
            )
        )

    def start_round(self, series_id):
        with self.match_lock:
            if self.sync_lock.locked():
                raise ValueError("正在同步战绩，请稍后再开局。")
            series = self.history.lookup(series_id)
            if series is None or series["settled_at"] is not None:
                raise ValueError("这场比赛已经结算或不存在。")
            if not current_version(series):
                raise ValueError("此记录使用其他版本的裁判，请先结算再开始新赛。")
            if not self.can_start(series):
                raise ValueError("当前服务无法运行这份阵容。可重新开赛，或使用可信本地模式启动服务。")
            if self.active is not None and not self.active.stopped.is_set():
                raise ValueError("已有一局正在进行。")
            played = self.history.arenas(series_id)
            roster = series["roster"]
            scripts = {}
            for seat, entrant in enumerate(roster):
                if entrant.get("controller") != "strategy":
                    continue
                script = strategy_path(self.strategy_root, entrant["source"])
                if sha256(script.read_bytes()).hexdigest() != entrant["sha256"]:
                    raise ValueError(f"{script.name} 已更新，请从主菜单创建新赛。")
                scripts[seat] = script
            plan = plan_round(int(series["seed"]), len(roster), len(played) + 1, played)
            player_seat = next((seat for seat, entry in enumerate(roster)
                                if entry["kind"] == "human"), None)
            rules = rules_from_dict(series["rules"])
            self.active = LocalRound(series_id, player_seat, plan, rules=rules, roster=roster, scripts=scripts)
            return self.active

    def release_round(self, live):
        with self.match_lock:
            if self.active is live:
                self.active = None

    def save_round(self, live, record, events, kills, deaths=None,
                   eliminations=None, round_stats=None, replay=None):
        with self.match_lock:
            if live.stopped.is_set():
                raise RoundStopped
            self.history.save_round(
                live.series_id, live.plan, record, events, kills, deaths,
                eliminations=eliminations, round_stats=round_stats, replay=replay,
            )
            if self.active is live:
                self.active = None
            return self.history.summary(live.series_id)

    def compact_database(self):
        with self.match_lock:
            if self.active is not None and not self.active.stopped.is_set():
                raise RuntimeError("当前有对局正在进行，请待本局结束后再执行压缩。")
            return self.history.compact_noise_events()

    def delete_series(self, series_id):
        with self.match_lock:
            if self.sync_lock.locked():
                raise RuntimeError("正在同步，请稍后再删除。")
            if self.active is not None and self.active.series_id == series_id and not self.active.stopped.is_set():
                raise RuntimeError("该场比赛正在进行中，请先停止或结算后再删除。")
            return self.history.delete_series(series_id)

    def settle(self, series_id):
        with self.match_lock:
            if self.history.lookup(series_id) is None:
                return False
            if self.active is not None and self.active.series_id == series_id:
                self.active.stopped.set()
            self.history.settle(series_id)
            return True


def _parse_int(value, default):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _accepts_gzip(header):
    """An explicit gzip preference overrides the wildcard, including q=0."""
    weights = {}
    for entry in header.lower().split(","):
        name, *params = (part.strip() for part in entry.split(";"))
        if name not in ("gzip", "identity", "*"):
            continue
        weight = 1.0
        for param in params:
            key, _, value = param.partition("=")
            if key.strip() == "q":
                try:
                    weight = float(value)
                except ValueError:
                    weight = 0.0
                break
        weights[name] = weight if 0 < weight <= 1 else 0.0
    gzip_weight = weights.get("gzip", weights.get("*", 0))
    return gzip_weight > 0 and gzip_weight >= weights.get("identity", 0)


class LocalHandler(BaseHTTPRequestHandler):
    def finish(self):
        try:
            super().finish()
        finally:
            # ThreadingHTTPServer creates a short-lived worker per connection.
            # Closing its SQLite handles later from the server thread is invalid.
            self.server.history.close_thread()
            self.server.lab_history.close_thread()

    def log_message(self, format, *args):
        pass

    def select_history(self, query):
        # Bind the source to this request only. A different tab may be playing a live round.
        source = query.get("db", ["main"])
        if source not in (["main"], ["lab"]):
            self.send_json({"error": "未知数据库"}, 400)
            return False
        self.in_lab = source == ["lab"]
        self.history = self.server.lab_history if self.in_lab else self.server.history
        self.experiment = {k: query.get("lab_" + k, [""])[0] for k in LAB_FILTERS} if self.in_lab else {}
        if self.experiment.get("kind"):
            query["mode"] = ["team" if self.experiment["kind"] == "team" else "ai"]
        return True

    def archive_options(self, query):
        return {**{k: query.get(k, [""])[0] or None for k in ("ruleset", "mode", "status")},
                "experiment": self.experiment}

    def archive_data(self, query, page_size):
        data = self.history.list_series_page(
            page=_parse_int(query.get("page", ["1"])[0], 1), page_size=page_size,
            **self.archive_options(query),
        )
        data["sync_enabled"] = self.server.trusted_local
        data["sync"] = self.history.sync_status()
        return data

    def do_GET(self):
        url = urlsplit(self.path)
        query = parse_qs(url.query, keep_blank_values=True)
        if not self.select_history(query):
            return
        if self.in_lab and url.path in ("/", "/battle", "/api/live", "/api/strategy-stats"):
            self.send_error(404)
            return
        if url.path == "/compare" and not self.in_lab:
            self.send_error(404)
            return
        series_id = query.get("id", [""])[0]
        self.review_key = None
        cache = getattr(self.server, "review_cache", None)
        self.review_response = url.path in ("/analytics", "/profile", "/diagnostics", "/compare", "/api/highlights",
                                            "/api/analytics", "/api/replay")
        self.gzip_allowed = self.review_response and _accepts_gzip(
            ",".join(self.headers.get_all("Accept-Encoding", [])))
        if cache and self.review_response:
            with cache.request(self.history.path, self.path, self.gzip_allowed) as (key, hit):
                if hit is not None:
                    body, mime, encoding = hit
                    self.send_data(body, mime, encoding=encoding)
                    return
                self.review_key = key
                return self._serve_get(url, query, series_id)
        self._serve_get(url, query, series_id)

    def _serve_get(self, url, query, series_id):
        if url.path == "/database":
            self.send_response(302)
            self.send_header("Location", "/analytics?db=lab" if self.in_lab else "/analytics")
            self.end_headers()
            return
        if url.path in PAGES:
            self.show_page(url.path, series_id, query)
        elif url.path in ASSETS:
            file = ASSETS[url.path]
            mime = "text/css" if file.suffix == ".css" else "text/javascript"
            self.send_data(file.read_bytes(), mime)
        elif url.path == "/api/highlights":
            clips = highlights(self.history, query.get("kind", ["recent"])[0], **self.archive_options(query))
            self.send_json(clips, compress=True)
        elif url.path == "/api/summary":
            summary = self.history.summary(series_id)
            if summary is None:
                self.send_error(404)
            else:
                self.send_json(summary)
        elif url.path == "/api/analytics":
            self.send_json(self.analytics_data(query), compress=True)
        elif url.path == "/api/strategy-stats":
            if not self.server.trusted_local:
                self.send_error(404)
                return
            try:
                paths = (self.server.available_team_strategies() if query.get("mode") == ["team"]
                         else self.server.available_strategies())
            except (OSError, ValueError):
                self.send_error(503)
                return
            self.send_json(strategy_stats(paths))
        elif url.path == "/api/archive":
            page_size = _parse_int(query.get("page_size", ["15"])[0], 15)
            self.send_json(self.archive_data(query, page_size))
        elif url.path == "/api/replay":
            round_num = _parse_int(query.get("round", ["0"])[0], 0)
            if not series_id or round_num < 1:
                self.send_error(400)
                return
            bundle = self.history.get_replay_bundle(series_id, round_num)
            if bundle is None:
                self.send_error(404)
                return
            roster = bundle["series"]["roster"]
            teams = _roster_teams(roster)
            try:
                rebuilt = reconstruct_round(
                    bundle["round"]["arena"],
                    bundle["series"]["rules"],
                    bundle["round"]["item_seed"],
                    bundle["replay"],
                    teams=teams,
                )
            except (IndexError, KeyError, ValueError, TypeError, struct.error, zlib.error):
                self.send_json({"error": "回放记录损坏或格式不兼容，无法重建。"}, 422)
                return
            payload = {
                "series_id": series_id,
                "round_number": round_num,
                "ruleset": bundle["series"]["ruleset"],
                "mode": bundle["series"]["mode"],
                "map_seed": bundle["round"]["map_seed"],
                "roster": roster,
                "teams": list(teams) if teams is not None else None,
                "colors": _roster_colors(roster),
                "items": ITEMS,
                "eliminations": bundle["eliminations"],
                "round_stats": bundle["round_stats"],
                "replay_rounds": bundle["replay_rounds"],
                "labels": {
                    "weapon": WEAPON_LABELS,
                    "terrain": TERRAIN_LABELS,
                    "cause": CAUSE_LABELS,
                    "item": ITEM_LABELS,
                },
                **rebuilt,
            }
            self.send_json(payload, compress=True)
        elif url.path == "/api/live":
            self.stream_round(series_id)
        elif url.path == "/api/database":
            self.send_data(self.history.export(), "application/vnd.sqlite3",
                           filename="lab.sqlite3" if self.in_lab else "tankarena.sqlite3")
        else:
            self.send_error(404)

    def analytics_data(self, query, *, page=False, compact=False):
        mode = query.get("mode", ["ai" if page else "all"])[0]
        if mode not in ("team", "ai", "human"):
            mode = None
        default_scope = ("lineup" if page and not self.in_lab and mode in ("ai", "human")
                         and "group_by" not in query else "all")
        args = {
            "ruleset": query.get("ruleset", [""])[0] or None,
            "group_by": query.get("group_by", ["model"])[0],
            "compact": compact,
            "experiment": self.experiment,
            **{k: query.get(k, [""])[0] for k in ("environment", "items", "date_from", "date_to")},
            "scope": query.get("scope", [default_scope])[0],
        }
        result = self.history.analytics(mode=mode, **args)
        if page and "mode" not in query and "ai" not in result["filters"]["modes"]:
            modes = result["filters"]["modes"]
            if modes == ["team"]:
                return self.history.analytics(mode="team", **{**args, "scope": "all"})
            if "human" in modes:
                return self.history.analytics(mode="human", **args)
        return result

    def show_page(self, route, series_id, query=None):
        query = query or {}
        page = (UI / PAGES[route]).read_text(encoding="utf-8")
        if route == "/":
            data = self.server.menu()
        elif route == "/compare":
            data = comparison(self.history, self.experiment["owner"], self.experiment["batch"])
        elif route in ("/analytics", "/diagnostics", "/profile"):
            an = self.analytics_data(query, page=True, compact=route != "/diagnostics")
            if route != "/diagnostics":
                # Keep large spatial and elimination datasets on the diagnostic page.
                fields = ("filters", "leaderboard", "standings", "colors", "matrix",
                          "powerup_roi", "labels", "causes")
                if route == "/analytics":
                    fields += ("overview", "team_analytics", "elo_history", "recent_series")
                else:
                    fields += ("radar", "insights")
                data = {"analytics": {k: an[k] for k in fields}}
                if route == "/analytics":
                    # The API keeps its legacy "series" alias. The chart reads "rating".
                    data["analytics"]["elo_history"] = {
                        k: v for k, v in an["elo_history"].items() if k != "series"
                    }
                    data.update(db_stats=self.history.db_stats(), local_sources=self.server.trusted_local and not self.in_lab)
            else:
                diagnostics = {k: v for k, v in an.items() if k != "elo_history"}
                data = {"analytics": diagnostics, "target": query.get("target", ["__ALL__"])[0]}
        elif route == "/archive":
            data = self.archive_data(query, 15)
        elif route == "/replay":
            series = self.history.lookup(series_id)
            if series is None:
                self.send_error(404)
                return
            summary = self.history.summary(series_id)
            replay_rounds = [r["number"] for r in summary["rounds"] if r["has_replay"]]
            req_round = _parse_int(query.get("round", ["0"])[0], 0)
            if req_round < 1 and replay_rounds:
                req_round = replay_rounds[0]
            start_tick = max(0, _parse_int(query.get("t", ["0"])[0], 0))
            data = {
                "series_id": series_id,
                "round_number": req_round,
                "start_tick": start_tick,
                "ruleset": series["ruleset"],
                "mode": series["mode"],
                "roster": series["roster"],
                "teams": list(_roster_teams(series["roster"])) if _roster_teams(series["roster"]) is not None else None,
                "replay_rounds": replay_rounds,
                "has_replay": req_round in replay_rounds,
                "colors": _roster_colors(series["roster"]),
                "items": ITEMS,
                "labels": summary["labels"],
            }
        else:
            series = self.history.lookup(series_id)
            if series is None:
                self.send_error(404)
                return
            if route == "/battle" and series["settled_at"] is not None:
                self.send_response(303)
                self.send_header("Location", f"/results?id={series_id}")
                self.end_headers()
                return
            teams = _roster_teams(series["roster"])
            data = {
                "summary": self.history.summary(series_id),
                "ruleset": series["ruleset"],
                "colors": _roster_colors(series["roster"]),
                "teams": list(teams) if teams is not None else None,
                "items": ITEMS,
            }
            if route == "/battle":
                settings = series["rules"]
                ammo_capacity = settings["bullet"]["magazine_size"]
                seats = len(series["roster"])
                plan = plan_round(int(series["seed"]), seats, 1, set())
                preview_rules = Rules(bullet=BulletRules(magazine_size=ammo_capacity))
                game = Game(plan.arena, preview_rules, range(seats), plan.item_seed, teams=teams)
                data.update(arena=plan.arena.public(), frame=spectator_frame(game), tank=settings["tank"],
                            ammo_capacity=ammo_capacity, can_start=self.server.can_start(series))
                if platform == "win32" and series["mode"] in ("ai", "team"):
                    data["adaptive_playout"] = True
        if "__SITE_HEADER__" in page:
            page = page.replace("__SITE_HEADER__", render_site_header(route, self.in_lab))
            if self.in_lab and route not in ("/results", "/replay", "/compare"):
                data["lab"] = {"groups": self.history.experiments(), "kinds": LAB_KINDS,
                               "sync_enabled": self.server.trusted_local}
        page = page.replace("__INITIAL_STATE__", dumps(data, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c"))
        self.send_data(page.encode("utf-8"), "text/html")

    def send_data(self, body, mime, status=200, *, filename=None, encoding=None, compress=False):
        key = getattr(self, "review_key", None)
        self.review_key = None
        if not encoding and getattr(self, "gzip_allowed", False) and (compress or len(body) > 4096):
            body, encoding = gzip.compress(body, compresslevel=3), "gzip"
        if key and status == 200 and mime in ("text/html", "application/json"):
            self.server.review_cache.save(key, body, mime, encoding)
        self.send_response(status)
        self.send_header("Content-Type", mime if filename else mime + "; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        if getattr(self, "review_response", False):
            self.send_header("Vary", "Accept-Encoding")
        if encoding:
            self.send_header("Content-Encoding", encoding)
        self.send_header("Content-Length", str(len(body)))
        if filename:
            self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
        try:
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError):
            # A new filter selection cancels the previous browser request.
            self.close_connection = True

    def send_json(self, value, status=200, *, compress=False):
        raw = dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self.send_data(raw, "application/json", status, compress=compress)

    def send_event(self, kind, **payload):
        packet = dumps({"type": kind, **payload}, separators=(",", ":"), ensure_ascii=False)
        self.wfile.write(("data: " + packet + "\n\n").encode())
        self.wfile.flush()

    def stream_round(self, series_id):
        self.connection.setsockopt(IPPROTO_TCP, TCP_NODELAY, 1)
        self.connection.settimeout(5)
        live = None
        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            try:
                live = self.server.start_round(series_id)
            except ValueError as error:
                self.send_event("failed", message=str(error))
                return
            live.run(self.send_event, self.server.save_round)
        except (OSError, RoundStopped):
            pass
        finally:
            if live is not None:
                self.server.release_round(live)

    def sync_archive(self, *, pull_only=False):
        server = self.server
        origins = {f"http://{host}:{server.server_port}" for host in ("127.0.0.1", "localhost")}
        if (not server.trusted_local or self.headers.get("Origin") not in origins
                or self.headers.get("X-TankArena-Sync") != "1"):
            self.send_json({"error": "请从可信本地服务的对局档案页面发起同步。"}, 403)
            return
        if not server.sync_lock.acquire(blocking=False):
            self.send_json({"error": "正在同步，请稍后再试。"}, 409)
            return
        try:
            with server.match_lock:
                if server.active is not None:
                    raise RuntimeError("请先结束当前对局。")
            result = sync_records(self.history, pull_only=pull_only)
        except (ValueError, RuntimeError) as error:
            self.send_json({"error": str(error)}, 409)
        except Exception:
            self.send_json({"error": "同步失败，请检查数据库、磁盘空间和战绩格式。"}, 500)
        else:
            self.send_json(result, 200)
        finally:
            server.sync_lock.release()

    def do_POST(self):
        url = urlsplit(self.path)
        if not self.select_history(parse_qs(url.query, keep_blank_values=True)):
            return
        if self.path == "/api/db/sync" or (self.in_lab and url.path in ("/api/db/sync", "/api/db/pull")):
            return self.sync_archive(pull_only=url.path == "/api/db/pull")
        if self.in_lab:
            self.send_json({"error": "实验库不接受正式对局或管理操作。"}, 403)
            return
        if self.path not in ("/api/series", "/api/series/delete", "/api/input", "/api/settle", "/api/db/compact"):
            self.send_error(404)
            return
        if self.path == "/api/db/compact":
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if length > 512:
                    raise ValueError
                if length > 0:
                    self.connection.settimeout(2)
                    self.rfile.read(length)
            except (ValueError, OSError):
                self.send_error(400)
                return
            try:
                result = self.server.compact_database()
            except RuntimeError as error:
                self.send_json({"error": str(error)}, 409)
                return
            self.send_json(result, 200)
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 512 or self.headers.get_content_type() != "application/json":
                raise ValueError
            self.connection.settimeout(2)
            message = loads(self.rfile.read(length))
            if not isinstance(message, dict):
                raise ValueError
        except (ValueError, OSError, RecursionError):
            self.send_error(400)
            return
        if self.path == "/api/series":
            try:
                mode = message.get("mode")
                series_id = self.server.create_series(
                    mode, message.get("player_seat"),
                    team_config=message if mode == "team" else None,
                )
            except ValueError as error:
                self.send_json({"error": str(error)}, 400)
                return
            self.send_json({"id": series_id}, 201)
            return
        if self.path == "/api/series/delete":
            series_id = message.get("id")
            if not isinstance(series_id, str) or not series_id:
                self.send_error(400)
                return
            try:
                deleted = self.server.delete_series(series_id)
            except RuntimeError as error:
                self.send_json({"error": str(error)}, 409)
                return
            if not deleted:
                self.send_error(404)
                return
            self.send_json({"deleted": True, "db_stats": self.server.history.db_stats()}, 200)
            return
        if self.path == "/api/settle":
            series_id = message.get("id")
            if not isinstance(series_id, str) or not self.server.settle(series_id):
                self.send_error(404)
                return
        else:
            live = self.server.active
            if live is None or live.keyboard is None or message.get("token") != live.token or live.stopped.is_set():
                self.send_error(404)
                return
            number = message.get("round")
            keys = message.get("keys")
            if (type(number) is not int or message.keys() != {"token", "round", "keys"}
                    or not isinstance(keys, list) or any(not isinstance(key, str) or key not in KEYS for key in keys)):
                self.send_error(400)
                return
            live.keyboard.update(number, frozenset(keys))
        self.send_response(204)
        self.end_headers()


def serve(port, *, seed=None, db_path=Path("out/tankarena.sqlite3"), lab_db_path=None,
          show_browser=False, trusted_local=False):
    if not 0 <= port <= 65535:
        raise ValueError("port must be between 0 and 65535")
    with LocalServer(("127.0.0.1", port), seed=seed, db_path=db_path, lab_db_path=lab_db_path,
                     trusted_local=trusted_local) as server:
        url = f"http://127.0.0.1:{server.server_port}/"
        print(f"TankArena: {url}", flush=True)
        if show_browser:
            open_browser(url)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
