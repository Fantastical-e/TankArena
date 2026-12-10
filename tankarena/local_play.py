"""Local browser menu, manually started rounds and results."""

from collections import deque
from contextlib import ExitStack
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from json import dumps, loads
from math import hypot
from pathlib import Path
from secrets import randbits, token_urlsafe
from socket import IPPROTO_TCP, TCP_NODELAY
from threading import Event, Lock
from time import monotonic
from urllib.parse import parse_qs, urlsplit
from webbrowser import open as open_browser

from . import __version__
from .analytics import ArenaTopology, classify_cause, classify_terrain
from .engine import Game
from .local_history import LocalHistory, add_deaths, add_kills, roster_sha8
from .local_roster import discover, make_roster, strategy_path
from .map_preview import TANK_SCRIPT
from .match import plan_round, play_round
from .protocol import Action, IDLE
from .rules import COLORS, PROTOCOL, RULESET, BulletRules, Rules
from .runner import trusted_bot

UI = Path(__file__).with_name("web")
PROJECT_ROOT = UI.parent.parent
KEYS = frozenset({"KeyW", "KeyA", "KeyS", "KeyD", "KeyJ",
                  "ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight"})
ITEMS = {"laser": "反弹激光", "shield": "无敌护盾", "burst": "爆裂弹", "guided": "手控弹"}
NAMES = ("红车", "绿车", "蓝车", "紫车", "橘车", "黑车")
PAGES = {"/": "menu.html", "/battle": "battle.html", "/results": "results.html", "/database": "database.html"}
ASSETS = {"/tank_render.js": TANK_SCRIPT, "/style.css": UI / "style.css",
          "/menu.js": UI / "menu.js", "/battle.js": UI / "battle.js",
          "/results.js": UI / "results.js", "/arena.js": UI / "arena.js", "/database.js": UI / "database.js"}


def current_version(series):
    return series["engine"] == __version__ and series["ruleset"] == RULESET


def spectator_frame(game, player_seat=None):
    frame = game.snapshot(-1)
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


class LocalRound:
    def __init__(self, series_id, player_seat, plan, *, rules, roster, scripts):
        self.series_id = series_id
        self.player_seat = player_seat
        self.keyboard = Keyboard() if player_seat is not None else None
        self.token = token_urlsafe(18)
        self.stopped = Event()
        self.plan = plan
        self.rules = rules
        self.roster = roster
        self.scripts = scripts

    def run(self, send, save):
        plan = self.plan
        deadline = monotonic()
        traces = []
        events = []
        n_seats = len(self.roster)
        kills = [0] * n_seats
        deaths = [0] * n_seats
        eliminations = []
        topo = ArenaTopology(plan.arena)
        names = [entry["name"] for entry in self.roster]
        shas = [roster_sha8(entry) for entry in self.roster]
        tank_r = float(self.rules.tank.radius)
        stats = [
            {
                "seat": seat, "bot_name": names[seat], "bot_sha": shas[seat],
                "placement": 1, "survival_ticks": 0, "shots_fired": 0, "self_kills": 0,
                "boxes_picked": 0, "items_used": 0, "shield_blocks": 0,
                "zero_ammo_ticks": 0, "ammo_sum": 0, "dead_end_ticks": 0,
            }
            for seat in range(n_seats)
        ]
        elim_tick = [None] * n_seats
        prev_box_cells = []
        final_frame = None

        def observe(game):
            nonlocal deadline, final_frame, prev_box_cells
            if self.stopped.is_set():
                raise RoundStopped
            if game.tick == 0:
                prev_box_cells = [topo.cell_of(b.x, b.y) for b in game.boxes]
                send("round", token=self.token, number=plan.number, arena=game.arena.public(),
                     frame=spectator_frame(game, self.player_seat), kills=kills, deaths=deaths,
                     player_seat=self.player_seat)
                deadline = monotonic()
                return
            events.extend(game.events)
            add_kills(kills, game.events)
            add_deaths(deaths, game.events)

            same_tick_dead = {
                ev["seat"] for ev in game.events if ev["kind"] in ("eliminated", "forfeit")
            }
            cur_box_cells = [topo.cell_of(b.x, b.y) for b in game.boxes]
            active_box_cells = set(cur_box_cells) | set(prev_box_cells)

            # Accumulate per-tick telemetry for tanks alive during this tick
            for tank in game.tanks:
                if tank.state == "alive" or tank.id in same_tick_dead:
                    st = stats[tank.id]
                    st["survival_ticks"] += 1
                    st["ammo_sum"] += tank.ammo
                    if tank.ammo == 0:
                        st["zero_ammo_ticks"] += 1
                    if topo.dead_depth[topo.cell_of(tank.x, tank.y)] > 0:
                        st["dead_end_ticks"] += 1

            for event in game.events:
                kind = event["kind"]
                if kind == "shot":
                    if event.get("projectile") == "bullet":
                        stats[event["seat"]]["shots_fired"] += 1
                    traces.append(event)
                elif kind == "pickup":
                    stats[event["seat"]]["boxes_picked"] += 1
                    tank = game.tanks[event["seat"]]
                    traces.append({**event, "x": tank.x, "y": tank.y})
                elif kind == "used":
                    stats[event["seat"]]["items_used"] += 1
                    tank = game.tanks[event["seat"]]
                    traces.append({**event, "x": tank.x, "y": tank.y})
                elif kind == "shield_blocked":
                    stats[event["seat"]]["shield_blocks"] += 1
                    tank = game.tanks[event["seat"]]
                    traces.append({**event, "x": tank.x, "y": tank.y})
                elif kind in ("bounce", "projectile_end", "laser", "burst_exploded"):
                    traces.append(event)
                elif kind in ("eliminated", "forfeit"):
                    if kind == "eliminated":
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
                        if ot.id != v_seat and (ot.state == "alive" or ot.id in same_tick_dead)
                        and topo.dist[v_cell][topo.cell_of(ot.x, ot.y)] <= 3
                    )
                    near_box = any(topo.dist[v_cell][bc] <= 2 for bc in active_box_cells)

                    if kind == "forfeit":
                        k_seat = None
                        k_name = None
                        k_sha = None
                        is_self = False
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
                            if is_self:
                                stats[v_seat]["self_kills"] += 1
                            ktank = game.tanks[k_seat]
                            s_dist = round(hypot(ktank.x - dx, ktank.y - dy), 1)
                            s_cdist = topo.dist[topo.cell_of(ktank.x, ktank.y)][v_cell]
                            weapon = hits[0].get("projectile", "bullet")
                            bounces = int(hits[0].get("bounces", 0))
                        else:
                            k_seat = None
                            k_name = None
                            k_sha = None
                            is_self = False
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
                        shield_pierced=sh_pierced, victim_item=v_item,
                        victim_controlling=v_ctrl, dead_end_depth=dd,
                        victim_ammo=v_ammo, near_box=near_box, nearby_enemies=nearby_e,
                    )
                    eliminations.append({
                        "tick": event["tick"],
                        "victim_seat": v_seat, "victim_name": names[v_seat], "victim_sha": shas[v_seat],
                        "killer_seat": k_seat, "killer_name": k_name, "killer_sha": k_sha,
                        "is_self_kill": is_self, "weapon": weapon, "bounces": bounces,
                        "shield_pierced": sh_pierced, "shooter_dist": s_dist, "shooter_cell_dist": s_cdist,
                        "death_x": round(dx, 2), "death_y": round(dy, 2),
                        "cell_degree": c_deg, "dead_end_depth": dd, "terrain_tag": t_tag,
                        "nearby_enemies": nearby_e, "victim_ammo": v_ammo, "victim_item": v_item,
                        "victim_controlling": v_ctrl, "victim_speed": v_spd, "cause_tag": c_tag,
                    })

            prev_box_cells = cur_box_cells
            if game.reason is not None:
                final_frame = spectator_frame(game, self.player_seat)
                return
            if game.tick % 2 == 0:
                send("frame", frame=spectator_frame(game, self.player_seat), events=traces,
                     kills=kills, deaths=deaths)
                traces.clear()
            step_time = 1 / self.rules.ticks_per_second
            deadline += step_time
            current = monotonic()
            if deadline < current - 2 * step_time:
                deadline = current
            self.stopped.wait(max(0, deadline - current))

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
            record = play_round(plan, self.rules, bots, observe=observe)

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

        summary = save(self, record, events, kills, deaths, eliminations, stats)
        send("round_end", frame=final_frame, summary=summary, events=traces)


class LocalServer(ThreadingHTTPServer):
    def __init__(self, address, *, seed, db_path, trusted_local=False, strategy_root=PROJECT_ROOT):
        self.seed = seed
        self.history = LocalHistory(db_path)
        self.active = None
        self.match_lock = Lock()
        self.trusted_local = trusted_local
        self.strategy_root = strategy_root
        super().__init__(address, LocalHandler)

    def available_strategies(self):
        return discover(self.strategy_root) if self.trusted_local else []

    def menu(self):
        try:
            paths = self.available_strategies()
        except ValueError as error:
            paths, notice = [], str(error)
        else:
            notice = ""
        return {"names": NAMES[:5], "colors": COLORS, "ai_count": len(paths),
                "has_ai": bool(paths), "notice": notice}

    def create_series(self, mode, player_seat=None):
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
            rules = Rules(powerups_enabled=series["rules"]["powerups_enabled"])
            self.active = LocalRound(series_id, player_seat, plan, rules=rules, roster=roster, scripts=scripts)
            return self.active

    def release_round(self, live):
        with self.match_lock:
            if self.active is live:
                self.active = None

    def save_round(self, live, record, events, kills, deaths=None, eliminations=None, round_stats=None):
        with self.match_lock:
            if live.stopped.is_set():
                raise RoundStopped
            self.history.save_round(
                live.series_id, live.plan, record, events, kills, deaths,
                eliminations=eliminations, round_stats=round_stats,
            )
            if self.active is live:
                self.active = None
            return self.history.summary(live.series_id)

    def settle(self, series_id):
        with self.match_lock:
            if self.history.lookup(series_id) is None:
                return False
            if self.active is not None and self.active.series_id == series_id:
                self.active.stopped.set()
            self.history.settle(series_id)
            return True


class LocalHandler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        pass

    def do_GET(self):
        url = urlsplit(self.path)
        query = parse_qs(url.query)
        series_id = query.get("id", [""])[0]
        if url.path in PAGES:
            self.show_page(url.path, series_id)
        elif url.path in ASSETS:
            file = ASSETS[url.path]
            mime = "text/css" if file.suffix == ".css" else "text/javascript"
            self.send_data(file.read_bytes(), mime)
        elif url.path == "/api/summary":
            summary = self.server.history.summary(series_id)
            if summary is None:
                self.send_error(404)
            else:
                self.send_json(summary)
        elif url.path == "/api/analytics":
            ruleset = query.get("ruleset", [""])[0] or None
            mode = query.get("mode", [""])[0] or None
            group_by = query.get("group_by", ["model"])[0]
            self.send_json(self.server.history.analytics(ruleset=ruleset, mode=mode, group_by=group_by))
        elif url.path == "/api/live":
            self.stream_round(series_id)
        elif url.path == "/api/database":
            self.send_data(self.server.history.export(), "application/vnd.sqlite3",
                           filename="tankarena.sqlite3")
        else:
            self.send_error(404)

    def show_page(self, route, series_id):
        page = (UI / PAGES[route]).read_text(encoding="utf-8")
        if route == "/":
            data = self.server.menu()
        elif route == "/database":
            data = {
                "series": self.server.history.list_series(),
                "analytics": self.server.history.analytics(group_by="model"),
            }
        else:
            series = self.server.history.lookup(series_id)
            if series is None:
                self.send_error(404)
                return
            if route == "/battle" and series["settled_at"] is not None:
                self.send_response(303)
                self.send_header("Location", f"/results?id={series_id}")
                self.end_headers()
                return
            data = {"summary": self.server.history.summary(series_id), "ruleset": series["ruleset"]}
            if route == "/battle":
                settings = series["rules"]
                ammo_capacity = settings["bullet"]["magazine_size"]
                seats = len(series["roster"])
                plan = plan_round(int(series["seed"]), seats, 1, set())
                preview_rules = Rules(bullet=BulletRules(magazine_size=ammo_capacity))
                game = Game(plan.arena, preview_rules, range(seats), plan.item_seed)
                data.update(arena=plan.arena.public(), frame=spectator_frame(game), tank=settings["tank"],
                            ammo_capacity=ammo_capacity, colors=COLORS, items=ITEMS,
                            can_start=self.server.can_start(series))
        page = page.replace("__INITIAL_STATE__", dumps(data, ensure_ascii=False).replace("<", "\\u003c"))
        self.send_data(page.encode("utf-8"), "text/html")

    def send_data(self, body, mime, status=200, *, filename=None):
        self.send_response(status)
        self.send_header("Content-Type", mime if filename else mime + "; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        if filename:
            self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
        self.end_headers()
        self.wfile.write(body)

    def send_json(self, value, status=200):
        self.send_data(dumps(value, ensure_ascii=False).encode(), "application/json", status)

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

    def do_POST(self):
        if self.path not in ("/api/series", "/api/input", "/api/settle"):
            self.send_error(404)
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
                series_id = self.server.create_series(message.get("mode"), message.get("player_seat"))
            except ValueError as error:
                self.send_json({"error": str(error)}, 400)
                return
            self.send_json({"id": series_id}, 201)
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


def serve(port, *, seed=None, db_path=Path("out/tankarena.sqlite3"), show_browser=False, trusted_local=False):
    if not 0 <= port <= 65535:
        raise ValueError("port must be between 0 and 65535")
    with LocalServer(("127.0.0.1", port), seed=seed, db_path=db_path, trusted_local=trusted_local) as server:
        url = f"http://127.0.0.1:{server.server_port}/"
        print(f"TankArena: {url}", flush=True)
        if show_browser:
            open_browser(url)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
