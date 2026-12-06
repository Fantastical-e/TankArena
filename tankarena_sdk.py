"""Public protocol helper. Copy this single file next to your bot for development."""

import json
import sys
from random import Random

PROTOCOL = 1


def serve(build_strategy):
    """build_strategy(init, rng) returns a callable taking an observation."""
    initial = json.loads(sys.stdin.readline())
    if initial.get("type") != "init" or initial.get("protocol") != PROTOCOL:
        raise ValueError("unsupported TankArena protocol")
    decide = build_strategy(initial, Random(initial["bot_seed"]))
    print(json.dumps({"type": "ready", "protocol": PROTOCOL}), flush=True)
    for line in sys.stdin:
        observation = json.loads(line)
        if observation["type"] == "end":
            break
        if observation["type"] != "observation":
            raise ValueError("unexpected message from referee")
        action = decide(observation)
        print(json.dumps({**action, "type": "action", "tick": observation["tick"]},
                         separators=(",", ":"), allow_nan=False), flush=True)
