"""Export the participant materials from one committed referee version."""

from argparse import ArgumentParser
from pathlib import Path
from subprocess import check_output
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
FILES = (
    "AGENTS.md", "BOT_INTERFACE.md", "RULES.md",
    "tankarena_sdk.py", "tankarena_geometry.py",
    "tankarena/__init__.py", "tankarena/__main__.py", "tankarena/engine.py",
    "tankarena/local_history.py", "tankarena/local_play.py", "tankarena/map_preview.py",
    "tankarena/maps.py", "tankarena/match.py", "tankarena/protocol.py",
    "tankarena/rules.py", "tankarena/runner.py", "tankarena/tank_render.js",
    "tankarena/web/arena.js", "tankarena/web/battle.html", "tankarena/web/battle.js",
    "tankarena/web/database.html", "tankarena/web/database.js",
    "tankarena/web/menu.html", "tankarena/web/menu.js", "tankarena/web/results.html",
    "tankarena/web/results.js", "tankarena/web/style.css",
)


def git(*args):
    return check_output(["git", "--no-replace-objects", "-C", str(ROOT), *args])


def export(ref, destination):
    commit = git("rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}").decode().strip()
    destination.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=destination.parent) as temporary:
        source = Path(temporary) / "devkit"
        for relative in FILES:
            target = source / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(git("cat-file", "blob", f"{commit}:{relative}"))
        (source / "README.md").write_text(
            "# TankArena 参赛开发资料\n\n"
            "从 [参赛任务书](AGENTS.md) 开始，查阅 [比赛规则](RULES.md) 和 [策略接口](BOT_INTERFACE.md)。\n\n"
            f"裁判来源提交 `{commit}`。\n",
            encoding="utf-8",
        )
        if destination.exists() or destination.is_symlink():
            raise FileExistsError(destination)
        source.rename(destination)
    return commit


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("ref", help="committed referee version to distribute")
    parser.add_argument("destination", type=Path, help="new directory for the DevKit snapshot")
    args = parser.parse_args()
    print(f"Exported {export(args.ref, args.destination)} to {args.destination}")
