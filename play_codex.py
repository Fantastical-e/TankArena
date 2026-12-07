"""Open the local practice page with Codex on the green seat."""

from argparse import ArgumentParser
from pathlib import Path
import sys


ROOT = Path(__file__).resolve().parent
if not (ROOT / "tankarena").is_dir():
    sys.path.insert(0, str(ROOT.with_name("TankArena-DevKit")))

from tankarena.local_play import LocalServer


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8767)
    args = parser.parse_args()
    if not 0 <= args.port <= 65535:
        parser.error("port must be between 0 and 65535")
    if not (ROOT / "bot_codex.py").is_file():
        parser.error("bot_codex.py must be next to this launcher")
    with LocalServer(("127.0.0.1", args.port), seed=None,
                     db_path=ROOT / "out" / "codex-practice.sqlite3", trusted_local=True,
                     strategy_root=ROOT) as server:
        series = server.create_series("human", 0)
        print(f"http://127.0.0.1:{server.server_port}/battle?id={series}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
