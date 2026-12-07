"""Loopback browser play using the same referee as command-line matches."""

from collections import deque
from contextlib import ExitStack
from dataclasses import asdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from json import dumps, loads
from pathlib import Path
from secrets import randbits, token_urlsafe
from socket import IPPROTO_TCP, TCP_NODELAY
from threading import Event, Lock
from time import monotonic
from urllib.parse import parse_qs, urlsplit
from webbrowser import open as open_browser

from .engine import Game
from .map_preview import TANK_SCRIPT
from .match import play_round, schedule
from .protocol import Action
from .rules import COLORS, PROTOCOL, Rules
from .runner import trusted_bot

PAGE = Path(__file__).with_name("local_play.html")
EXAMPLES = Path(__file__).resolve().parent.parent / "examples"
KEYS = frozenset({"KeyW", "KeyA", "KeyS", "KeyD", "KeyJ"})
NAMES = ("红车", "绿车", "蓝车", "紫车")


class Keyboard:
    """A local seat that submits the same actions as an AI strategy."""

    disconnected = False

    def __init__(self):
        self.lock = Lock()
        self.fire_changes = deque()
        self.begin(0)

    def begin(self, number):
        with self.lock:
            self.number = number
            self.keys = frozenset()
            self.fire = False
            self.fire_changes.clear()

    def update(self, number, keys):
        with self.lock:
            if number != self.number:
                return
            if ("KeyJ" in self.keys) != ("KeyJ" in keys):
                self.fire_changes.append("KeyJ" in keys)
            self.keys = keys

    def send(self, message):
        return None if message["type"] == "end" else message

    def receive(self, request, timeout, tick=None):
        if tick is None:
            return {"type": "ready", "protocol": PROTOCOL}, None
        with self.lock:
            if self.fire_changes:
                self.fire = self.fire_changes.popleft()
            action = Action(
                move=int("KeyW" in self.keys) - int("KeyS" in self.keys),
                turn=int("KeyD" in self.keys) - int("KeyA" in self.keys),
                fire=self.fire,
            )
        return action.message(tick), None


class LocalMatch:
    def __init__(self, mode, seed, rounds):
        self.keyboard = Keyboard() if mode == "human" else None
        self.token = token_urlsafe(18)
        self.stopped = Event()
        self.rounds = rounds
        self.seed = seed

    def run(self, send):
        rules = Rules()
        names = ("玩家", *NAMES[1:]) if self.keyboard is not None else NAMES
        scores = [0] * len(names)
        send("start", token=self.token, names=names, player=0 if self.keyboard is not None else None,
             rounds=self.rounds)
        for plan in schedule(self.seed, len(names), self.rounds):
            deadline = monotonic()
            traces = []

            def observe(game):
                nonlocal deadline
                if self.stopped.is_set():
                    raise MatchStopped
                if game.tick == 0:
                    send("round", round=plan.number, arena=game.arena.public(), frame=game.snapshot(-1))
                    deadline = monotonic()
                    return
                traces.extend(e for e in game.events if e["kind"] in ("bounce", "shot", "projectile_end"))
                if game.tick % 2 == 0 or game.reason is not None:
                    send("frame", frame=game.snapshot(-1), events=traces)
                    traces.clear()
                step_time = 1 / rules.ticks_per_second
                deadline += step_time
                now = monotonic()
                if deadline < now - 2 * step_time:
                    deadline = now
                self.stopped.wait(max(0, deadline - now))

            with ExitStack() as stack:
                bots = []
                if self.keyboard is not None:
                    self.keyboard.begin(plan.number)
                    bots.append(self.keyboard)
                while len(bots) < len(names):
                    bot = trusted_bot(EXAMPLES)
                    stack.callback(bot.close)
                    bots.append(bot)
                record = play_round(plan, rules, bots, observe=observe)
            if self.stopped.is_set():
                return
            winner = None
            for seat, (points, _) in enumerate(record["result"]["scores"]):
                scores[seat] += points
                if points:
                    winner = seat
            send("round_end", scores=scores, winner=winner)
            if plan.number < self.rounds and self.stopped.wait(1.3):
                return
        send("done")


class MatchStopped(Exception):
    """The browser returned to the menu while a round was running."""


class LocalServer(ThreadingHTTPServer):
    def __init__(self, address, *, seed, rounds):
        self.seed = seed
        self.rounds = rounds
        self.active = None
        self.match_lock = Lock()
        super().__init__(address, LocalHandler)

    def start_match(self, mode):
        with self.match_lock:
            if self.active is not None and not self.active.stopped.is_set():
                return None
            seed = randbits(53) if self.seed is None else self.seed
            self.active = LocalMatch(mode, seed, self.rounds)
            return self.active

    def release_match(self, match):
        with self.match_lock:
            if self.active is match:
                self.active = None


class LocalHandler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        pass

    def do_GET(self):
        url = urlsplit(self.path)
        if url.path == "/":
            self.show_menu()
        elif url.path == "/tank_render.js":
            self.send_page(TANK_SCRIPT.read_bytes(), "text/javascript; charset=utf-8")
        elif url.path == "/match":
            mode = parse_qs(url.query).get("mode", [""])[0]
            if mode in ("ai", "human"):
                self.stream_match(mode)
            else:
                self.send_error(400)
        else:
            self.send_error(404)

    def show_menu(self):
        rules = Rules()
        seed = 4399 if self.server.seed is None else self.server.seed
        plan = next(schedule(seed, len(NAMES), 1))
        game = Game(plan.arena, rules, range(len(NAMES)), plan.item_seed)
        data = dumps({"arena": plan.arena.public(), "frame": game.snapshot(-1),
                      "tank": asdict(rules.tank), "colors": COLORS, "names": NAMES},
                     separators=(",", ":"), ensure_ascii=False)
        page = PAGE.read_text(encoding="utf-8").replace("__INITIAL_STATE__", data)
        self.send_page(page.encode("utf-8"), "text/html; charset=utf-8")

    def send_page(self, body, kind):
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def send_event(self, kind, **payload):
        packet = dumps({"type": kind, **payload}, separators=(",", ":"), ensure_ascii=False)
        self.wfile.write(("data: " + packet + "\n\n").encode("utf-8"))
        self.wfile.flush()

    def stream_match(self, mode):
        self.connection.setsockopt(IPPROTO_TCP, TCP_NODELAY, 1)
        self.connection.settimeout(5)
        match = self.server.start_match(mode)
        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            if match is None:
                self.send_event("failed", message="已有一场比赛在运行。")
            else:
                match.run(self.send_event)
        except (OSError, MatchStopped):
            pass
        finally:
            if match is not None:
                self.server.release_match(match)

    def do_POST(self):
        if self.path not in ("/input", "/stop"):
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
        match = self.server.active
        if match is None or message.get("token") != match.token or match.stopped.is_set():
            self.send_error(404)
            return
        if self.path == "/stop":
            match.stopped.set()
        else:
            keys = message.get("keys")
            number = message.get("round")
            if (match.keyboard is None or not isinstance(keys, list) or type(number) is not int
                    or any(not isinstance(key, str) or key not in KEYS for key in keys)):
                self.send_error(400)
                return
            match.keyboard.update(number, frozenset(keys))
        self.send_response(204)
        self.end_headers()


def serve(port, *, seed=None, rounds=4, show_browser=False):
    if rounds < 1:
        raise ValueError("rounds must be positive")
    if not 0 <= port <= 65535:
        raise ValueError("port must be between 0 and 65535")
    with LocalServer(("127.0.0.1", port), seed=seed, rounds=rounds) as server:
        url = f"http://127.0.0.1:{server.server_port}/"
        print(f"TankArena: {url}", flush=True)
        if show_browser:
            open_browser(url)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
