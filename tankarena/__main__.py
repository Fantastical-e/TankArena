from argparse import ArgumentParser
from pathlib import Path
from secrets import randbits
from subprocess import SubprocessError
from webbrowser import open as open_browser
import sys

from .map_preview import export_map
from .maps import PLAYER_COUNTS, make_map
from .match import run_match, save_result
from .rules import Rules
from .runner import Entry


def parse_entry(value):
    name, separator, source = value.partition("=")
    if not separator or not 1 <= len(name.strip()) <= 48 or not source:
        raise ValueError("entries use NAME=PATH/bot_MODEL.py[@COMMIT]")
    path, marker, commit = source.rpartition("@")
    if not marker:
        path, commit = source, None
    script = Path(path).absolute()
    if not script.parent.is_dir():
        raise ValueError(f"strategy checkout does not exist: {script.parent}")
    return Entry(name.strip(), script, commit)


def play(args):
    entries = [parse_entry(value) for value in args.bot]
    seed = args.seed if args.seed is not None else randbits(53)
    summary = run_match(entries, seed, Rules(powerups_enabled=args.powerups),
                        args.rounds, trusted=args.trusted_local, image=args.image)
    save_result(args.out, summary)
    print(f"seed {seed} | {len(summary['rounds'])} rounds | {summary['status']}")
    for entry, (numerator, denominator) in zip(entries, summary["totals"]):
        amount = str(numerator) if denominator == 1 else f"{numerator}/{denominator}"
        print(f"  {entry.name}: {amount}")
    print(f"Results: {args.out.resolve()}")


def preview(args):
    seed = args.seed if args.seed is not None else randbits(53)
    arena = make_map(seed, args.players)
    export_map(args.out, arena, seed)
    print(f"seed {seed} | {arena.width}x{arena.height} | {args.players} tanks")
    print(f"Map: {args.out.resolve()}")
    if args.open:
        open_browser(args.out.resolve().as_uri())


def local_play(args):
    from .local_play import serve

    serve(args.port, seed=args.seed, db_path=args.db, lab_db_path=args.lab_db,
          show_browser=args.open, trusted_local=args.trusted_local)


def main(argv=None):
    parser = ArgumentParser(prog="tankarena", description="Play, watch or run a TankArena match.")
    commands = parser.add_subparsers(dest="command", required=True)
    map_command = commands.add_parser("map", help="draw a static map and its spawn locations")
    map_command.add_argument("--players", type=int, choices=PLAYER_COUNTS, default=4)
    map_command.add_argument("--seed", type=int)
    map_command.add_argument("--out", type=Path, default=Path("out/map.html"))
    map_command.add_argument("--open", action="store_true", help="open the map in a browser")
    map_command.set_defaults(run=preview)

    ui = commands.add_parser("ui", help="start the local browser menu for player and AI matches")
    ui.add_argument("--port", type=int, default=8766)
    ui.add_argument("--db", type=Path, default=Path("out/tankarena.sqlite3"))
    ui.add_argument("--lab-db", type=Path, help="separate experiments database (default: lab.sqlite3 beside --db)")
    ui.add_argument("--seed", type=int)
    ui.add_argument("--open", action="store_true", help="open the menu in a browser")
    ui.add_argument("--trusted-local", action="store_true",
                    help="enable root-level bot_*.py files you trust on this computer")
    ui.set_defaults(run=local_play)

    match = commands.add_parser("match", help="run a match on fresh random mazes")
    match.add_argument("--seed", type=int)
    match.add_argument("--powerups", action="store_true", help="enable delayed power-up boxes")
    match.add_argument("--out", type=Path, default=Path("out/result.json"))
    match.add_argument("--bot", action="append", required=True, metavar="NAME=PATH/bot_MODEL.py[@COMMIT]")
    match.add_argument("--rounds", type=int, default=4)
    match.add_argument("--trusted-local", action="store_true",
                       help="only run code you trust, directly on this computer")
    match.add_argument("--image", help="preloaded image reference with sha256 digest for gVisor")
    match.set_defaults(run=play)
    args = parser.parse_args(argv)
    try:
        args.run(args)
    except (ValueError, OSError, SubprocessError) as exc:
        print(f"tankarena: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
