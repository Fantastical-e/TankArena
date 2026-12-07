"""Local browser menu, manually started rounds and results."""

from collections import deque
from contextlib import ExitStack
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from json import dumps, loads
from pathlib import Path
from secrets import randbits, token_urlsafe
from socket import IPPROTO_TCP, TCP_NODELAY
from threading import Event, Lock
from time import monotonic
from urllib.parse import parse_qs, urlsplit
from webbrowser import open as open_browser

from . import __version__
from .engine import Game
from .local_history import LocalHistory, add_kills, is_practice
from .map_preview import TANK_SCRIPT
from .match import plan_round, play_round
from .protocol import Action, IDLE
from .rules import COLORS, PROTOCOL, RULESET, BulletRules, Rules
from .runner import trusted_bot

UI = Path(__file__).with_name("web")
EXAMPLES = Path(__file__).resolve().parent.parent / "examples"
KEYS = frozenset({"KeyW", "KeyA", "KeyS", "KeyD", "KeyJ", "KeyK",
                  "ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight"})
ITEMS = {"laser": "反弹激光", "shield": "无敌护盾", "mine": "地雷", "guided": "手控弹"}
NAMES = ("红车", "绿车", "蓝车", "紫车")
PAGES = {"/": "menu.html", "/battle": "battle.html", "/results": "results.html", "/database": "database.html"}
ASSETS = {"/tank_render.js": TANK_SCRIPT, "/style.css": UI / "style.css",
          "/menu.js": UI / "menu.js", "/battle.js": UI / "battle.js",
          "/results.js": UI / "results.js", "/arena.js": UI / "arena.js", "/database.js": UI / "database.js"}


def current_version(series):
    return series["engine"] == __version__ and series["ruleset"] == RULESET


def spectator_frame(game, player_seat=None):
    frame = game.snapshot(-1)
    frame["ammo"] = [tank.ammo if tank.state == "alive" else None for tank in game.tanks]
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
        self.trigger_changes = {key: deque() for key in ("KeyJ", "KeyK")}
        self.begin(0)

    def begin(self, number):
        with self.lock:
            self.number = number
            self.keys = frozenset()
            self.triggers = dict.fromkeys(self.trigger_changes, False)
            for changes in self.trigger_changes.values():
                changes.clear()

    def update(self, number, keys):
        with self.lock:
            if number != self.number:
                return
            for key, changes in self.trigger_changes.items():
                if (key in self.keys) != (key in keys):
                    changes.append(key in keys)
            self.keys = keys

    def receive(self, request, timeout, tick=None):
        if tick is None:
            return super().receive(request, timeout, tick)
        with self.lock:
            for key, changes in self.trigger_changes.items():
                if changes:
                    self.triggers[key] = changes.popleft()
            action = Action(
                move=int("KeyW" in self.keys) - int("KeyS" in self.keys),
                turn=int("KeyD" in self.keys) - int("KeyA" in self.keys),
                fire=self.triggers["KeyJ"], use_item=self.triggers["KeyK"],
                missile_move=int("ArrowUp" in self.keys) - int("ArrowDown" in self.keys),
                missile_turn=int("ArrowRight" in self.keys) - int("ArrowLeft" in self.keys),
            )
        return action.message(tick), None


class RoundStopped(Exception):
    """The current round was interrupted before its result was saved."""


class LocalRound:
    def __init__(self, series_id, player_seat, plan, *, rules, practice):
        self.series_id = series_id
        self.player_seat = player_seat
        self.keyboard = Keyboard() if player_seat is not None else None
        self.token = token_urlsafe(18)
        self.stopped = Event()
        self.plan = plan
        self.rules = rules
        self.practice = practice

    def run(self, send, save):
        plan = self.plan
        deadline = monotonic()
        traces = []
        events = []
        kills = [0] * len(NAMES)
        final_frame = None

        def observe(game):
            nonlocal deadline, final_frame
            if self.stopped.is_set():
                raise RoundStopped
            if (self.practice and game.reason is None
                    and game.tanks[self.player_seat].state != "alive"):
                game.finish("practice_eliminated", [])
            if game.tick == 0:
                send("round", token=self.token, number=plan.number, arena=game.arena.public(),
                     frame=spectator_frame(game, self.player_seat), kills=kills, player_seat=self.player_seat)
                deadline = monotonic()
                return
            events.extend(game.events)
            add_kills(kills, game.events)
            traces.extend(event for event in game.events
                          if event["kind"] in ("bounce", "shot", "projectile_end", "laser", "mine_exploded"))
            if game.reason is not None:
                final_frame = spectator_frame(game, self.player_seat)
                return
            if game.tick % 2 == 0:
                send("frame", frame=spectator_frame(game, self.player_seat), events=traces, kills=kills)
                traces.clear()
            step_time = 1 / self.rules.ticks_per_second
            deadline += step_time
            current = monotonic()
            if deadline < current - 2 * step_time:
                deadline = current
            self.stopped.wait(max(0, deadline - current))

        with ExitStack() as stack:
            bots = []
            if self.keyboard is not None:
                self.keyboard.begin(plan.number)
            for seat in range(len(NAMES)):
                if seat == self.player_seat:
                    bot = self.keyboard
                elif self.practice:
                    bot = Stationary()
                else:
                    bot = trusted_bot(EXAMPLES)
                    stack.callback(bot.close)
                bots.append(bot)
            record = play_round(plan, self.rules, bots, observe=observe)
        summary = save(self, record, events, kills)
        send("round_end", frame=final_frame, summary=summary, events=traces)


class LocalServer(ThreadingHTTPServer):
    def __init__(self, address, *, seed, db_path):
        self.seed = seed
        self.history = LocalHistory(db_path)
        self.active = None
        self.match_lock = Lock()
        super().__init__(address, LocalHandler)

    def create_series(self, mode, player_seat=None):
        if mode == "human":
            if type(player_seat) is not int or not 0 <= player_seat < len(NAMES):
                raise ValueError("请选择要接管的坦克。")
        elif mode != "ai" or player_seat is not None:
            raise ValueError("参赛方式或玩家座位无效。")
        seed = randbits(53) if self.seed is None else self.seed
        series_id = token_urlsafe(18)
        digest = sha256((EXAMPLES / "bot.py").read_bytes()).hexdigest()
        roster = [{"name": name, "kind": "ai", "source": "examples/bot.py", "sha256": digest}
                  for name in NAMES]
        if mode == "human":
            replaced = roster[player_seat]
            roster[player_seat] = {"name": replaced["name"], "kind": "human",
                                   "source": "keyboard", "replaces": replaced}
            for seat, entrant in enumerate(roster):
                if seat != player_seat:
                    entrant["controller"] = "stationary"
        rules = Rules(powerups_enabled=True)
        self.history.create(series_id, mode, seed, __version__, RULESET, rules.public(), roster)
        return series_id

    def start_round(self, series_id):
        with self.match_lock:
            series = self.history.lookup(series_id)
            if series is None or series["settled_at"] is not None:
                raise ValueError("这场比赛已经结算或不存在。")
            if not current_version(series):
                raise ValueError("此记录使用其他版本的裁判，请先结算再开始新赛。")
            if self.active is not None and not self.active.stopped.is_set():
                raise ValueError("已有一局正在进行。")
            played = self.history.arenas(series_id)
            plan = plan_round(int(series["seed"]), len(NAMES), len(played) + 1, played)
            player_seat = next((seat for seat, entry in enumerate(series["roster"])
                                if entry["kind"] == "human"), None)
            rules = Rules(powerups_enabled=series["rules"]["powerups_enabled"])
            practice = is_practice(series["roster"])
            self.active = LocalRound(series_id, player_seat, plan, rules=rules, practice=practice)
            return self.active

    def release_round(self, live):
        with self.match_lock:
            if self.active is live:
                self.active = None

    def save_round(self, live, record, events, kills):
        with self.match_lock:
            if live.stopped.is_set():
                raise RoundStopped
            self.history.save_round(live.series_id, live.plan, record, events, kills)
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
            data = {"names": NAMES, "colors": COLORS}
        elif route == "/database":
            data = {"series": self.server.history.list_series()}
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
                plan = plan_round(int(series["seed"]), len(NAMES), 1, set())
                preview_rules = Rules(bullet=BulletRules(magazine_size=ammo_capacity))
                game = Game(plan.arena, preview_rules, range(len(NAMES)), plan.item_seed)
                data.update(arena=plan.arena.public(), frame=spectator_frame(game), tank=settings["tank"],
                            ammo_capacity=ammo_capacity, colors=COLORS, items=ITEMS,
                            can_start=current_version(series))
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
            if live is None or message.get("token") != live.token or live.stopped.is_set():
                self.send_error(404)
                return
            number = message.get("round")
            keys = message.get("keys")
            if (live.keyboard is None or type(number) is not int or message.keys() != {"token", "round", "keys"}
                    or not isinstance(keys, list) or any(not isinstance(key, str) or key not in KEYS for key in keys)):
                self.send_error(400)
                return
            live.keyboard.update(number, frozenset(keys))
        self.send_response(204)
        self.end_headers()


def serve(port, *, seed=None, db_path=Path("out/tankarena.sqlite3"), show_browser=False):
    if not 0 <= port <= 65535:
        raise ValueError("port must be between 0 and 65535")
    with LocalServer(("127.0.0.1", port), seed=seed, db_path=db_path) as server:
        url = f"http://127.0.0.1:{server.server_port}/"
        print(f"TankArena: {url}", flush=True)
        if show_browser:
            open_browser(url)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
