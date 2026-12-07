"""Public protocol-v3 fixture with separate trigger presses."""

from tankarena_sdk import serve


def build_strategy(initial, rng):
    turn = rng.choice((-1, 1))
    hold = rng.randrange(4, 9)
    maneuver_at = 35
    shoot_at = rng.randrange(4, 20)
    seat = initial["self_id"]

    def decide(observation):
        nonlocal turn, maneuver_at, shoot_at
        tick = observation["tick"]
        if tick >= maneuver_at:
            turn = rng.choice((-1, 0, 0, 1))
            maneuver_at += rng.randrange(24, 92)
        own = next(tank for tank in observation["tanks"] if tank["id"] == seat)
        fire = tick >= shoot_at and own["ammo"] > 0
        if fire:
            shoot_at = tick + rng.randrange(20, 39)
        return {
            "move": 1,
            "turn": turn,
            "fire": fire,
            "use_item": (tick // hold) % 2 == 0,
            "hold_ticks": min(hold, observation["time_left_ticks"]),
            "missile_move": 1,
            "missile_turn": turn,
        }

    return decide


if __name__ == "__main__":
    serve(build_strategy)
