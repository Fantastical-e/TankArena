import unittest
from fractions import Fraction
from math import pi
from unittest.mock import Mock

from tankarena.engine import Box, Game, Projectile
from tankarena.geometry import Walls
from tankarena.maps import ArenaMap, make_map, spawn_order
from tankarena.match import play_round, replay_round, schedule
from tankarena.protocol import Action, IDLE
from tankarena.rules import Rules


class ArenaTests(unittest.TestCase):
    def empty_arena(self, left=(45, 40, 0), right=(115, 40, pi)):
        return ArenaMap(2, 1, ((0, 0, 160, 0), (0, 80, 160, 80),
                              (0, 0, 0, 80), (160, 0, 160, 80)), (left, right))

    def test_seeded_maps_and_spawn_rotations(self):
        for seats in (2, 4, 8, 12):
            with self.subTest(seats=seats):
                arena = make_map(61, seats)
                self.assertEqual(arena, make_map(61, seats))
                self.assertEqual(len(set(arena.spawns)), seats)
                walls = Walls(arena.walls, 6)
                for index, (x, y, _) in enumerate(arena.spawns):
                    self.assertFalse(walls.contains(x, y, 12))
                    for bx, by, _ in arena.spawns[index + 1:]:
                        self.assertFalse(walls.clear(x, y, bx, by))
                rotations = [spawn_order(91, seats, i) for i in range(seats)]
                self.assertTrue(all(len(set(row)) == seats for row in rotations))
                self.assertTrue(all(len(set(col)) == seats for col in zip(*rotations)))

    def test_corner_reflects_both_components_and_consumes_one_bounce(self):
        g = Game(self.empty_arena(), Rules(), (0, 1), 10)
        bounces = []
        result = g.trace(9, 9, -200, -200, 0.03, 2.5, 0, 12, None, [],
                         lambda x, y: bounces.append((x, y)))
        self.assertEqual(result.bounces, 1)
        self.assertEqual((result.vx, result.vy), (200, 200))
        self.assertEqual(len(bounces), 1)
        result = g.trace(9, 9, -200, -200, 0.03, 2.5, 12, 12, None, [], lambda x, y: None)
        self.assertTrue(result.expired)
        self.assertEqual(result.bounces, 12)

    def test_reflected_projectile_can_hit_owner(self):
        g = Game(self.empty_arena(), Rules(), (0, 1), 10)
        direct = g.trace(66, 40, -200, 0, 0.3, 2.5, 0, 12, 0, g.alive(), lambda x, y: None)
        reflected = g.trace(66, 40, -200, 0, 0.5, 2.5, 0, 12, 0, g.alive(), lambda x, y: None)
        self.assertEqual(direct.hits, [])
        self.assertEqual(reflected.hits, [0])
        self.assertEqual(reflected.bounces, 1)

    def test_cap_and_lifetime(self):
        g = Game(self.empty_arena(), Rules(), (0, 1), 10)
        for _ in range(5):
            self.assertTrue(g.fire(g.tanks[0], "bullet"))
        self.assertFalse(g.fire(g.tanks[0], "bullet"))
        for ball in g.projectiles:
            ball.life_ticks = 1
        g.step({})
        self.assertEqual(g.projectiles, [])
        self.assertTrue(g.fire(g.tanks[0], "bullet"))

    def test_mutual_elimination_does_not_depend_on_tank_order(self):
        g = Game(self.empty_arena(), Rules(), (0, 1), 10)
        g.projectiles = [
            Projectile(1, 0, "bullet", 98, 40, 200, 0, 20),
            Projectile(2, 1, "bullet", 62, 40, -200, 0, 20),
        ]
        g.step({})
        self.assertEqual(g.reason, "mutual_elimination")
        self.assertEqual(g.scores, {0: Fraction(1, 2), 1: Fraction(1, 2)})

    def test_recognizes_simultaneous_box_pickup_as_no_pickup(self):
        g = Game(self.empty_arena((60, 40, 0), (100, 40, pi)), Rules(), (0, 1), 10)
        g.boxes = [Box(3, "frag", 80, 40, 100)]
        g.step({0: Action(move=1), 1: Action(move=1)})
        self.assertEqual(len(g.boxes), 1)
        self.assertTrue(all(t.item is None for t in g.tanks))

    def test_powerup_timing_and_round_timeout(self):
        g = Game(self.empty_arena(), Rules(round_limit_ticks=2), (0, 1), 10)
        g.tanks[0].item = "mine"
        g.step({0: Action(use_item=True)})
        self.assertIsNone(g.tanks[0].item)
        self.assertEqual(g.mines[0].arm_at, 60)
        g.step({})
        self.assertEqual(g.reason, "timeout")
        self.assertEqual(g.scores, {0: Fraction(1, 2), 1: Fraction(1, 2)})

    def test_pickup_and_laser_use_the_shared_cooldown(self):
        g = Game(self.empty_arena(), Rules(), (0, 1), 10)
        g.boxes = [Box(3, "laser", 45, 40, 100)]
        events = g.step({0: Action(fire=True, use_item=True)})
        self.assertEqual(g.tanks[0].ready_at, g.rules.tank.cooldown_ticks)
        self.assertIsNone(g.tanks[0].item)
        self.assertEqual(g.tanks[1].state, "eliminated")
        self.assertIn("pickup", {event["kind"] for event in events})
        self.assertIn("laser", {event["kind"] for event in events})
        self.assertNotIn("shot", {event["kind"] for event in events})

    def test_frag_fuse_bursts_and_hits_outside_the_shell_line(self):
        g = Game(self.empty_arena((45, 40, 0), (103, 59, pi)), Rules(), (0, 1), 10)
        g.projectiles = [Projectile(1, 0, "frag", 90, 40, 200, 0, 1)]
        events = g.step({})
        burst = next(event for event in events if event["kind"] == "frag")
        self.assertEqual(len(burst["ends"]), 8)
        self.assertEqual(g.tanks[1].state, "eliminated")
        self.assertEqual(g.projectiles, [])

    def test_invalid_bot_forfeits_and_recording_replays(self):
        bots = [Mock(), Mock()]

        def bad(request, timeout, tick=None):
            if tick is None:
                return {"type": "ready", "protocol": 1}, None
            return {**IDLE.message(tick), "move": 2}, None

        def good(request, timeout, tick=None):
            return ({"type": "ready", "protocol": 1} if tick is None
                    else IDLE.message(tick)), None

        for bot, reply in zip(bots, (bad, good)):
            bot.send.return_value = None
            bot.receive.side_effect = reply
        rules = Rules()
        plan = next(schedule(41, 2, 1))
        battle = play_round(plan, rules, bots)
        self.assertEqual(battle["result"]["scores"], [[0, 1], [1, 1]])
        self.assertEqual(battle["result"]["states"], ["forfeit", "alive"])
        recording = {"rules": rules.public(), "rounds": [battle]}
        replay_round(recording, 0)
        battle["events"][0]["kind"] = "rewritten"
        with self.assertRaises(ValueError):
            replay_round(recording, 0)


if __name__ == "__main__":
    unittest.main()
