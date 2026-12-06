from argparse import ArgumentParser
from pathlib import Path
from secrets import randbits
from subprocess import SubprocessError
from webbrowser import open as open_browser
import sys

from .match import load_recording, run_match, save_recording, verify_recording
from .rules import Rules
from .runner import Entry
from .viewer import export_view

PUBLIC_FIXTURE = Path(__file__).resolve().parent.parent / "examples"


def parse_entry(value):
    name, separator, source = value.partition("=")
    if not separator or not 1 <= len(name.strip()) <= 48 or not source:
        raise ValueError("entries use NAME=PATH or NAME=PATH@COMMIT")
    path, marker, commit = source.rpartition("@")
    if not marker:
        path, commit = source, None
    directory = Path(path).resolve()
    if not directory.is_dir():
        raise ValueError(f"strategy directory does not exist: {directory}")
    return Entry(name.strip(), directory, commit)


def setup_simulation(command):
    command.add_argument("--seed", type=int, help="match seed (recorded and printed)")
    command.add_argument("--no-powerups", action="store_true")
    command.add_argument("--out", type=Path, default=Path("out/match.json"))
    command.add_argument("--html", type=Path, help="optional self-contained spectator replay")
    command.add_argument("--open", action="store_true", help="open the spectator replay in a browser")


def play(args):
    demo = args.command == "demo"
    entries = ([Entry(name, PUBLIC_FIXTURE) for name in ("红队", "绿队", "蓝队", "金队")]
               if demo else [parse_entry(value) for value in args.bot])
    seed = args.seed if args.seed is not None else randbits(53)
    recording = run_match(entries, seed, Rules(powerups_enabled=not args.no_powerups),
                          1 if demo else args.groups, trusted=demo or args.trusted_local,
                          image=None if demo else args.image, single=demo)
    save_recording(args.out, recording)
    print(f"seed {seed} | {len(recording['rounds'])} rounds | {recording['status']}")
    for entry, (numerator, denominator) in zip(entries, recording["totals"]):
        amount = str(numerator) if denominator == 1 else f"{numerator}/{denominator}"
        print(f"  {entry.name}: {amount}")
    print(f"Recording: {args.out.resolve()}")
    if args.html or args.open:
        render(args.html or args.out.with_suffix(".html"), recording, 0, args.open)


def render(path, recording, selected, open_view):
    if not 0 <= selected < len(recording["rounds"]):
        raise ValueError(f"round must be between 1 and {len(recording['rounds'])}")
    export_view(path, recording, selected)
    print(f"Replay: {path.resolve()}")
    if open_view:
        open_browser(path.resolve().as_uri())


def main(argv=None):
    parser = ArgumentParser(prog="tankarena", description="Run or inspect an offline TankArena match.")
    commands = parser.add_subparsers(dest="command", required=True)
    demo = commands.add_parser("demo", help="run four built-in demonstration bots")
    setup_simulation(demo)
    match = commands.add_parser("match", help="run a complete spawn rotation")
    setup_simulation(match)
    match.add_argument("--bot", action="append", required=True, metavar="NAME=PATH[@COMMIT]")
    match.add_argument("--groups", type=int, default=1)
    match.add_argument("--trusted-local", action="store_true",
                       help="only run code you trust, directly on this computer")
    match.add_argument("--image", help="preloaded image reference with sha256 digest for gVisor")
    replay = commands.add_parser("replay", help="verify a recording and optionally export a viewer")
    replay.add_argument("recording", type=Path)
    replay.add_argument("--verify", action="store_true")
    replay.add_argument("--round", type=int, default=1)
    replay.add_argument("--html", type=Path)
    replay.add_argument("--open", action="store_true")
    args = parser.parse_args(argv)
    try:
        if args.command in ("demo", "match"):
            play(args)
        else:
            recording = load_recording(args.recording)
            if args.verify or not (args.html or args.open):
                verify_recording(recording)
                print(f"Verified {len(recording['rounds'])} rounds")
            if args.html or args.open:
                render(args.html or args.recording.with_suffix(".html"), recording, args.round - 1, args.open)
    except (ValueError, OSError, IndexError, KeyError, SubprocessError) as exc:
        print(f"tankarena: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
