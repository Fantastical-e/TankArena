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
from tankarena_sdk import Walls, reflect_velocity, serve

def build_strategy(init, rng):
    assert init["protocol"] == 4
    assert init["rules"]["bullet"]["regen_ticks"] == 60
    assert init["rules"]["powerups"]["box_interval_ticks"] == 600
    root = Path(__file__).parent
    assert {p.name for p in root.iterdir()} == {f"bot_{EXPECTED}.py"}
    assert not (root / "own.txt").exists()
    assert not (root / "uncommitted.txt").exists()
    assert not (root / ".git").exists()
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
        return {"move": 0, "turn": 0, "fire": False,
                "hold_ticks": min(5, observation["time_left_ticks"])}
    return decide

serve(build_strategy)
'''


def entry(root, name):
    location = root / name
    location.mkdir()
    script = location / f"bot_{name}.py"
    script.write_text(f"EXPECTED = {name!r}\n" + PROBE, encoding="utf-8")
    (location / "own.txt").write_text(name, encoding="utf-8")
    run(["git", "init", "-q", str(location)], check=True)
    run(["git", "-C", str(location), "add", script.name, "own.txt"], check=True)
    run(["git", "-C", str(location), "-c", "user.email=verify@example.invalid", "-c",
         "user.name=TankArena verification", "commit", "-qm", "Public isolation fixture"], check=True)
    commit = check_output(["git", "-C", str(location), "rev-parse", "HEAD"], text=True).strip()
    (location / "uncommitted.txt").write_text("must remain outside the sandbox", encoding="utf-8")
    script.write_text("raise AssertionError('unpinned working copy')\n", encoding="utf-8")
    return Entry(name, script, commit)


def main(image):
    with TemporaryDirectory() as workspace:
        directory = Path(workspace)
        entries = [entry(directory, name) for name in ("alpha", "bravo")]
        with patch("tankarena.runner.DEVNULL", sys.stderr):
            summary = run_match(entries, 42, Rules(round_limit_ticks=24), 2, trusted=False, image=image)
        assert summary["status"] == "isolated_match"
        assert len(summary["rounds"]) == 2
        assert summary["totals"] == [[0, 1], [0, 1]]
        for battle in summary["rounds"]:
            assert not battle["forfeits"], battle["forfeits"]
            assert battle["result"]["reason"] == "timeout", battle["forfeits"]
            assert battle["result"]["states"] == ["alive", "alive"]
    print("Two isolated strategy checkouts and shared geometry verified across two fresh rounds.")


if __name__ == "__main__":
    main(sys.argv[1])
