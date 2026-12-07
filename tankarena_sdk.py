"""Public strategy interface and the referee's continuous wall queries."""

import json
import sys
from random import Random

from tankarena_geometry import WallHit, Walls, reflect_velocity, sweep_circle

PROTOCOL = 4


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
        print(json.dumps({"hold_ticks": 1, "missile_move": 0, "missile_turn": 0,
                          **action, "type": "action", "tick": observation["tick"]},
                         separators=(",", ":"), allow_nan=False), flush=True)
