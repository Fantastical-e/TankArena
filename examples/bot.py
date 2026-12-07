"""Public protocol-v3 fixture with continuous normal fire."""

from tankarena_sdk import serve


def build_strategy(initial, rng):
    turn = rng.choice((-1, 1))
    hold = rng.randrange(4, 9)
    maneuver_at = 35

    def decide(observation):
        nonlocal turn, maneuver_at
        if observation["tick"] >= maneuver_at:
            turn = rng.choice((-1, 0, 0, 1))
            maneuver_at += rng.randrange(24, 92)
        return {
            "move": 1,
            "turn": turn,
            "fire": True,
            "use_item": (observation["tick"] // hold) % 2 == 0,
            "hold_ticks": min(hold, observation["time_left_ticks"]),
            "missile_move": 1,
            "missile_turn": turn,
        }

    return decide


if __name__ == "__main__":
    serve(build_strategy)
