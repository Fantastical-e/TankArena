"""Launch local keyboard practice with Codex driving the green tank."""

from argparse import ArgumentParser
from contextlib import closing
from pathlib import Path
from secrets import randbits, token_urlsafe
import sys
from urllib.parse import urlsplit


TEAM = Path(__file__).resolve().parent
if not (TEAM / "tankarena").is_dir():
    sys.path.insert(0, str(TEAM.with_name("TankArena-DevKit")))

from tankarena import __version__
from tankarena import local_play
from tankarena.match import DECISION_TIMEOUT, play_round
from tankarena.rules import RULESET, Rules
from tankarena.runner import BotProcess, LAUNCH, SDK


GREEN = 1
BOT = TEAM / "bot_codex.py"
HISTORY = TEAM / "local-play" / "practice.sqlite3"


def play_with_codex(plan, rules, controllers, timeout=DECISION_TIMEOUT, *, observe=None):
    # Both distributions use this subprocess protocol for bundled or single-file bots.
    command = [sys.executable, "-I", "-B", "-u", "-c", LAUNCH, str(SDK.parent), str(TEAM), str(BOT)]
    with closing(BotProcess(command)) as bot:
        seats = list(controllers)
        seats[GREEN] = bot
        return play_round(plan, rules, seats, timeout, observe=observe)


class PracticeHandler(local_play.LocalHandler):
    def do_GET(self):
        route = urlsplit(self.path).path
        if route == "/menu.js":
            script = local_play.ASSETS[route].read_text(encoding="utf-8")
            script = script.replace("let creating = false;",
                                    'practice.firstChild.textContent = "玩家对战 AI ";\nlet creating = false;')
            script = script.replace("radio.value = seat;", f"radio.value = seat;\n  radio.disabled = seat === {GREEN};")
            script = script.replace("label.textContent = name;",
                                    f'label.textContent = seat === {GREEN} ? "绿车 · Codex AI" : name;')
            self.send_data(script.encode("utf-8"), "text/javascript")
        elif route == "/battle.js":
            script = local_play.ASSETS[route].read_text(encoding="utf-8")
            script = script.replace('practice && seat !== player.seat ? "暂停"',
                                    'practice && roster[seat].controller === "stationary" ? "暂停"')
            self.send_data(script.encode("utf-8"), "text/javascript")
        else:
            super().do_GET()


class PracticeServer(local_play.LocalServer):
    def __init__(self, port):
        super().__init__(("127.0.0.1", port), seed=None, db_path=HISTORY)
        self.RequestHandlerClass = PracticeHandler

    def create_series(self, mode, player_seat=None):
        if (mode != "human" or type(player_seat) is not int or not 0 <= player_seat < len(local_play.NAMES)
                or player_seat == GREEN):
            raise ValueError("绿车由 Codex AI 驾驶，请选择红车、蓝车或紫车。")
        roster = [{"name": name, "kind": "ai", "source": "stationary", "controller": "stationary"}
                  for name in local_play.NAMES]
        roster[GREEN] = {"name": "绿车 · Codex AI", "kind": "ai", "source": BOT.name, "controller": "bot"}
        roster[player_seat] = {"name": local_play.NAMES[player_seat], "kind": "human", "source": "keyboard",
                               "replaces": roster[player_seat]}
        series = token_urlsafe(18)
        rules = Rules(powerups_enabled=True)
        self.history.create(series, mode, randbits(53), __version__, RULESET, rules.public(), roster)
        return series


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8767)
    args = parser.parse_args()
    # Only this local browser process substitutes a bot for the default stationary seat.
    local_play.play_round = play_with_codex
    with PracticeServer(args.port) as server:
        series = server.create_series("human", 0)
        print(f"http://127.0.0.1:{server.server_port}/battle?id={series}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
