"""Exercise the formal runner using only generated public test strategies."""

from pathlib import Path
from subprocess import check_output, run
from tempfile import TemporaryDirectory
from unittest.mock import patch
import sys

from tankarena.match import run_match
from tankarena.rules import Rules
from tankarena.runner import Entry

PROBE = '''
from pathlib import Path
from socket import if_nameindex
import os
import sys
from tankarena_sdk import Walls, reflect_velocity, serve

def build_strategy(init, rng):
    assert init["protocol"] == 4
    assert init["rules"]["bullet"]["regen_ticks"] == 60
    assert init["rules"]["powerups"]["box_interval_ticks"] == 1800
    assert (init["arena"]["width"], init["arena"]["height"]) == (1120, 640)
    assert sys.implementation.name == "cpython" and sys.version_info[:2] == (3, 12)
    root = Path(__file__).parent
    assert Path(__file__).name == EXPECTED
    assert {p.name for p in root.iterdir()} == {EXPECTED}
    assert not Path("/var/run/docker.sock").exists()
    assert "GITHUB_TOKEN" not in os.environ and "GH_TOKEN" not in os.environ
    assert os.getuid() != 0
    assert {name for index, name in if_nameindex()} <= {"lo"}
    wall = Walls([(3, -5, 3, 5)], 2).sweep(0, 0, 5, 1)
    assert reflect_velocity(5, 1, wall.normals) == (-5, 1)
    try:
        (root / "write-check.txt").touch()
    except OSError:
        pass
    else:
        raise AssertionError("strategy directory must be read-only")

    def decide(observation):
        own = next(tank for tank in observation["tanks"] if tank["id"] == init["self_id"])
        assert (own["ammo"], own["regen_ticks"], own["reload_ticks"], own["item_cooldown_ticks"]) == (8, 0, 0, 0)
        assert own["fire_latched"] is False
        assert bool(observation["boxes"]) == (init["rules"]["powerups_enabled"] and observation["tick"] == 1801)
        return {"move": 0, "turn": 0, "fire": False,
                "hold_ticks": min(1801, observation["time_left_ticks"])}
    return decide

serve(build_strategy)
'''


def entry(root, name):
    location = root / name
    location.mkdir()
    script = location / f"bot_{name}.py"
    script.write_text(f"EXPECTED = {script.name!r}\n" + PROBE, encoding="utf-8")
    (location / "bot_decoy.py").write_text("raise AssertionError('wrong entry')\n", encoding="utf-8")
    run(["git", "init", "-q", str(location)], check=True)
    run(["git", "-C", str(location), "add", script.name, "bot_decoy.py"], check=True)
    run(["git", "-C", str(location), "-c", "user.email=verify@example.invalid", "-c",
         "user.name=TankArena verification", "commit", "-qm", "Public isolation fixture"], check=True)
    commit = check_output(["git", "-C", str(location), "rev-parse", "HEAD"], text=True).strip()
    script.write_text("raise AssertionError('uncommitted worktree')\n", encoding="utf-8")
    return Entry(name, script, commit)


def main(image):
    with TemporaryDirectory() as workspace:
        directory = Path(workspace)
        entries = [entry(directory, name) for name in ("alpha", "bravo", "charlie", "delta")]
        with patch("tankarena.runner.DEVNULL", sys.stderr):
            for size in (2, 3, 4):
                for powerups in (False, True):
                    rules = Rules(round_limit_ticks=1802, powerups_enabled=powerups)
                    rounds = 2 if size == 2 and not powerups else 1
                    summary = run_match(entries[:size], 42, rules, rounds, trusted=False, image=image)
                    assert summary["status"] == "isolated_match"
                    assert len(summary["rounds"]) == rounds
                    assert summary["entries"] == [
                        {"name": row.name, "script": row.script.name, "commit": row.commit}
                        for row in entries[:size]
                    ]
                    assert summary["totals"] == [[0, 1]] * size
                    assert len({battle["map_seed"] for battle in summary["rounds"]}) == rounds
                    for battle in summary["rounds"]:
                        assert len(battle["spawns"]) == size
                        assert battle["forfeits"] == {}, battle["forfeits"]
                        assert battle["result"]["reason"] == "timeout"
                        assert battle["result"]["states"] == ["alive"] * size
    print("2, 3 and 4 pinned single-file strategies verified with and without powerups.")


if __name__ == "__main__":
    main(sys.argv[1])
