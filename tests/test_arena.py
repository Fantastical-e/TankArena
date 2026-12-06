import unittest
from fractions import Fraction
from math import pi
from unittest.mock import Mock

from tankarena.engine import Box, Game, Mine, Projectile
from tankarena.geometry import Walls
from tankarena.maps import MAP_SIZES, ArenaMap, distances, make_map, spawn_order, spawn_sector
from tankarena.match import play_round, schedule
from tankarena.protocol import Action, IDLE
from tankarena.rules import CELL_SIZE, WALL_WIDTH, Rules


class ArenaTests(unittest.TestCase):
    def empty_arena(self, left=(45, 40, 0), right=(115, 40, pi)):
        return ArenaMap(2, 1, ((0, 0, 160, 0), (0, 80, 160, 80),
                              (0, 0, 0, 80), (160, 0, 160, 80)), (left, right))

    def test_seeded_maps_and_spawn_rotations(self):
        for seats, (columns, rows) in MAP_SIZES.items():
            for seed in (6, 61, 129, 4399):
                with self.subTest(seats=seats, seed=seed):
                    arena = make_map(seed, seats)
                    self.assertEqual(arena, make_map(seed, seats))
                    self.assertEqual((arena.columns, arena.rows), (columns, rows))
                    self.assertEqual(len(set(arena.spawns)), seats)
                    self.assertEqual([spawn_sector(x, y, arena.width, arena.height, seats)
                                      for x, y, _ in arena.spawns], list(range(seats)))
                    walls = Walls(arena.walls, WALL_WIDTH)
                    centers = [((slot % columns + .5) * CELL_SIZE, (slot // columns + .5) * CELL_SIZE)
                               for slot in range(columns * rows)]
                    neighbors = [[] for _ in centers]
                    for slot, (x, y) in enumerate(centers):
                        if slot % columns + 1 < columns and walls.clear(x, y, *centers[slot + 1], 12):
                            neighbors[slot].append(slot + 1)
                            neighbors[slot + 1].append(slot)
                        if slot + columns < len(centers) and walls.clear(x, y, *centers[slot + columns], 12):
                            neighbors[slot].append(slot + columns)
                            neighbors[slot + columns].append(slot)
                    self.assertNotIn(-1, distances(neighbors, 0))
                    for index, (x, y, _) in enumerate(arena.spawns):
                        self.assertFalse(walls.contains(x, y, 12))
                        slot = int(y / CELL_SIZE) * columns + int(x / CELL_SIZE)
                        routes = distances(neighbors, slot)
                        self.assertGreaterEqual(len(neighbors[slot]), 2)
                        for bx, by, _ in arena.spawns[index + 1:]:
                            self.assertGreaterEqual((x - bx) ** 2 + (y - by) ** 2, (2 * CELL_SIZE) ** 2)
                            self.assertFalse(walls.clear(x, y, bx, by))
                            distance = routes[int(by / CELL_SIZE) * columns + int(bx / CELL_SIZE)]
                            self.assertIn(distance, range(3, columns + rows - 1))
                    rotations = [spawn_order(seed, seats, i) for i in range(seats)]
                    self.assertTrue(all(len(set(row)) == seats for row in rotations))
                    self.assertTrue(all(len(set(col)) == seats for col in zip(*rotations)))
        self.assertNotEqual(make_map(61, 4).walls, make_map(129, 4).walls)
        for seats in (1, 5):
            with self.assertRaisesRegex(ValueError, "2 to 4"):
                make_map(61, seats)

    def test_each_round_gets_a_distinct_map_and_rotates_spawn_sectors(self):
        for seats in MAP_SIZES:
            plans = list(schedule(4399, seats, 2))
            self.assertEqual(plans, list(schedule(4399, seats, 2)))
            self.assertEqual(len({plan.arena.walls for plan in plans}), 2 * seats)
            self.assertEqual(len({plan.map_seed for plan in plans}), 2 * seats)
            for plan in plans:
                self.assertEqual(plan.arena, make_map(plan.map_seed, seats))
            for offset in (0, seats):
                assignments = (plan.seats for plan in plans[offset:offset + seats])
                self.assertTrue(all(len(set(sectors)) == seats for sectors in zip(*assignments)))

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
        self.assertEqual(g.tanks[0].laser_at, g.rules.powerups.laser_charge_ticks)
        self.assertIsNone(g.tanks[0].item)
        self.assertEqual(g.tanks[1].state, "alive")
        self.assertIn("pickup", {event["kind"] for event in events})
        self.assertIn("laser_charging", {event["kind"] for event in events})
        self.assertEqual(g.snapshot(1)["tanks"][0]["laser_charge_ticks"], 59)
        for _ in range(60):
            events = g.step({0: Action(fire=True)})
            self.assertNotIn("shot", {event["kind"] for event in events})
        self.assertEqual(g.tanks[1].state, "eliminated")
        self.assertIn("laser", {event["kind"] for event in events})
        self.assertEqual(g.tanks[0].ready_at, 72)

    def test_frag_fuse_bursts_and_hits_outside_the_shell_line(self):
        g = Game(self.empty_arena((45, 40, 0), (103, 59, pi)), Rules(), (0, 1), 10)
        g.projectiles = [Projectile(1, 0, "frag", 90, 40, 200, 0, 1)]
        events = g.step({})
        burst = next(event for event in events if event["kind"] == "frag")
        self.assertEqual(len(burst["ends"]), 12)
        self.assertEqual(g.tanks[1].state, "eliminated")
        self.assertEqual(g.projectiles, [])

    def test_second_item_press_detonates_a_flying_frag_shell(self):
        g = Game(self.empty_arena(), Rules(), (0, 1), 10)
        g.tanks[0].item = "frag"
        g.step({0: Action(use_item=True)})
        self.assertEqual(len(g.projectiles), 1)
        g.step({})
        events = g.step({0: Action(use_item=True)})
        self.assertEqual(g.projectiles, [])
        self.assertIn("detonated", {event.get("cause") for event in events})

    def test_homing_turns_around_a_wall_without_targeting_owner(self):
        arena = ArenaMap(3, 2, ((0, 0, 240, 0), (0, 160, 240, 160),
                                 (0, 0, 0, 160), (240, 0, 240, 160),
                                 (80, 0, 80, 80)),
                         ((40, 40, 0), (200, 40, pi)))
        g = Game(arena, Rules(), (0, 1), 10)
        g.projectiles = [Projectile(3, 0, "homing", 40, 43, 0, 200, 300)]
        saw_lower_corridor = False
        for _ in range(180):
            g.step({})
            if g.projectiles:
                shell = g.projectiles[0]
                saw_lower_corridor |= shell.y > 85
                self.assertFalse(g.walls.contains(shell.x, shell.y, 2.5))
            if g.reason is not None:
                break
        self.assertTrue(saw_lower_corridor)
        self.assertEqual(g.tanks[0].state, "alive")
        self.assertEqual(g.tanks[1].state, "eliminated")

    def test_crate_uses_path_distance_with_bounded_fallback(self):
        for columns, expected in ((10, {3, 4, 5, 6}), (6, {2, 3}), (4, set())):
            with self.subTest(columns=columns):
                width = columns * CELL_SIZE
                arena = ArenaMap(columns, 1, ((0, 0, width, 0), (0, 80, width, 80),
                                               (0, 0, 0, 80), (width, 0, width, 80)),
                                 ((40, 40, 0), (width - 40, 40, pi)))
                chosen = set()
                for seed in range(12):
                    g = Game(arena, Rules(), (0, 1), seed)
                    g.tick = 119
                    g.spawn_box(g.alive())
                    self.assertEqual(g.boxes, [])
                    g.tick = 120
                    g.spawn_box(g.alive())
                    chosen.update(arena.cell_at(box.x, box.y) for box in g.boxes)
                self.assertEqual(chosen, expected)

    def test_crate_does_not_spawn_in_a_mine_blast(self):
        arena = ArenaMap(5, 1, ((0, 0, 400, 0), (0, 80, 400, 80),
                                (0, 0, 0, 80), (400, 0, 400, 80)),
                         ((40, 40, 0), (360, 40, pi)))
        g = Game(arena, Rules(), (0, 1), 10)
        g.tick = 120
        g.mines = [Mine(9, 0, 200, 40, 60, 900)]
        g.spawn_box(g.alive())
        self.assertEqual(g.boxes, [])

    def test_invalid_bot_forfeits_and_results_are_compact(self):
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
        self.assertEqual(battle["forfeits"], {0: "invalid_action"})
        self.assertNotIn("actions", battle)
        self.assertNotIn("events", battle)


if __name__ == "__main__":
    unittest.main()
