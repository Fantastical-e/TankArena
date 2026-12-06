"""Public randomized interface fixture."""

from tankarena_sdk import serve


def build_strategy(initial, rng):
    turn = rng.choice((-1, 1))
    maneuver_at = 35

    def decide(observation):
        nonlocal turn, maneuver_at
        if observation["tick"] >= maneuver_at:
            turn = rng.choice((-1, 0, 0, 1))
            maneuver_at += rng.randrange(24, 92)
        return {
            "move": 1,
            "turn": turn,
            "fire": observation["tick"] % 45 == 0,
            "use_item": observation["tick"] % 24 == 0,
        }

    return decide


if __name__ == "__main__":
    serve(build_strategy)
