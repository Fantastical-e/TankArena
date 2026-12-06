"""Exercise the formal runner using only generated public test strategies."""

from pathlib import Path
from subprocess import check_output, run
from tempfile import TemporaryDirectory
from unittest.mock import patch
import sys

from tankarena.match import replay_round, run_match
from tankarena.rules import Rules
from tankarena.runner import Entry

PROBE = '''
from pathlib import Path
from socket import if_nameindex
import os
from tankarena_sdk import serve

def build_strategy(init, rng):
    root = Path(__file__).parent
    assert {p.name for p in root.iterdir()} == {"bot.py", "own.txt"}
    assert (root / "own.txt").read_text() == EXPECTED
    assert not (root / "uncommitted.txt").exists()
    assert not (root / ".git").exists()
    assert not Path("/var/run/docker.sock").exists()
    assert "GITHUB_TOKEN" not in os.environ and "GH_TOKEN" not in os.environ
    assert os.getuid() != 0
    assert {name for index, name in if_nameindex()} <= {"lo"}
    try:
        (root / "write-check.txt").touch()
    except OSError:
        pass
    else:
        raise AssertionError("strategy directory must be read-only")

    def decide(observation):
        return {"move": 0, "turn": 0, "fire": False, "use_item": False}
    return decide

serve(build_strategy)
'''


def entry(root, name):
    location = root / name
    location.mkdir()
    (location / "bot.py").write_text(f"EXPECTED = {name!r}\n" + PROBE, encoding="utf-8")
    (location / "own.txt").write_text(name, encoding="utf-8")
    run(["git", "init", "-q", str(location)], check=True)
    run(["git", "-C", str(location), "add", "bot.py", "own.txt"], check=True)
    run(["git", "-C", str(location), "-c", "user.email=verify@example.invalid", "-c",
         "user.name=TankArena verification", "commit", "-qm", "Public isolation fixture"], check=True)
    commit = check_output(["git", "-C", str(location), "rev-parse", "HEAD"], text=True).strip()
    (location / "uncommitted.txt").write_text("must remain outside the sandbox", encoding="utf-8")
    return Entry(name, location, commit)


def main(image):
    with TemporaryDirectory() as workspace:
        directory = Path(workspace)
        entries = [entry(directory, name) for name in ("alpha", "bravo")]
        with patch("tankarena.runner.DEVNULL", sys.stderr):
            recording = run_match(entries, 42, Rules(round_limit_ticks=24), 1, trusted=False, image=image)
        assert recording["status"] == "isolated_match"
        assert len(recording["rounds"]) == 2
        for index, battle in enumerate(recording["rounds"]):
            assert battle["result"]["reason"] == "timeout", battle["events"]
            assert battle["result"]["states"] == ["alive", "alive"]
            replay_round(recording, index)
    print("Two isolated strategy checkouts verified across a complete spawn rotation.")


if __name__ == "__main__":
    main(sys.argv[1])
