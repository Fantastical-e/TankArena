import unittest
from itertools import combinations
from math import cos, hypot, pi, sin
from unittest.mock import Mock

from tankarena.engine import Box, Game, Projectile
from tankarena.local_play import Keyboard
from tankarena.maps import PLAYER_COUNTS, ArenaMap, make_map, spawn_sector
from tankarena.match import play_round, schedule
from tankarena.protocol import Action, IDLE
from tankarena.rules import PROTOCOL, WALL_WIDTH, Rules, TankRules
from tankarena_sdk import Walls, reflect_velocity


def open_arena(columns=2, rows=1, spawns=((45, 40, 0), (115, 40, pi)), inner=()):
    width, height = 80 * columns, 80 * rows
    walls = ((0, 0, width, 0), (0, height, width, height),
             (0, 0, 0, height), (width, 0, width, height))
    return ArenaMap(columns, rows, walls + inner, spawns)


def new_game(arena=None, *, powerups=False, limit=10800, tank=TankRules(radius=12, muzzle_offset=17)):
    arena = arena or open_arena()
    return Game(arena, Rules(powerups_enabled=powerups, round_limit_ticks=limit, tank=tank),
                range(len(arena.spawns)), 10)


def give(tank, kind, charges=1):
    tank.item, tank.item_charges = kind, charges


class ArenaTests(unittest.TestCase):
    def test_default_tank_muzzle_and_wall_clearance_match_new_size(self):
        tank = TankRules()
        self.assertEqual((tank.radius, tank.muzzle_offset, tank.forward_speed, tank.turn_speed), (14, 19, 205, 6.2))
        game = new_game(open_arena(spawns=((20, 40, pi), (115, 40, pi))), tank=tank)
        game.step({0: Action(move=1)})
        game.step({0: Action(move=1)})
        self.assertAlmostEqual(game.tanks[0].x, WALL_WIDTH / 2 + tank.radius)
        self.assertIsNone(game.muzzle(game.tanks[0], game.rules.bullet.radius))
        game.tanks[0].angle = 0
        self.assertAlmostEqual(game.muzzle(game.tanks[0], game.rules.bullet.radius)[0], WALL_WIDTH / 2 + tank.radius + tank.muzzle_offset)

    def test_player_keys_submit_ordinary_actions_and_preserve_quick_fire_taps(self):
        driver = Keyboard()
        driver.begin(1)
        driver.update(1, {"KeyW", "KeyD", "KeyJ"})
        driver.update(1, {"KeyW", "KeyD"})
        first, _ = driver.receive(None, 0, 0)
        second, _ = driver.receive(None, 0, 1)
        self.assertEqual(Action.parse(first, 0, 10), Action(move=1, turn=1, fire=True))
        self.assertEqual(Action.parse(second, 1, 9), Action(move=1, turn=1))
        driver.begin(2)
        driver.update(1, {"KeyS", "KeyA"})
        third, _ = driver.receive(None, 0, 0)
        self.assertEqual(Action.parse(third, 0, 10), IDLE)
        driver.update(2, {"KeyS", "KeyA"})
        fourth, _ = driver.receive(None, 0, 1)
        self.assertEqual(Action.parse(fourth, 1, 9), Action(move=-1, turn=-1))

    def test_seeded_maximum_map_for_every_roster(self):
        for seed in (6, 61, 129, 4399):
            arenas = [make_map(seed, seats) for seats in PLAYER_COUNTS]
            self.assertEqual(len({arena.walls for arena in arenas}), 1)
            for size, arena in zip(PLAYER_COUNTS, arenas):
                self.assertEqual(arena, make_map(seed, size))
                self.assertEqual((arena.width, arena.height), (1120, 640))
                self.assertEqual(len(arena.spawns), size)
                sectors = {spawn_sector(x, y, arena.width, arena.height) for x, y, _ in arena.spawns}
                self.assertEqual(len(sectors), min(size, 4))
                graph = arena.passages()
                seen, pending = {0}, [0]
                while pending:
                    for cell in graph[pending.pop()]:
                        if cell not in seen:
                            seen.add(cell)
                            pending.append(cell)
                self.assertEqual(len(seen), len(graph))
                walls = Walls(arena.walls, WALL_WIDTH)
                for x, y, _ in arena.spawns:
                    self.assertGreaterEqual(len(graph[int(y // 80) * 14 + int(x // 80)]), 2)
                    self.assertFalse(walls.contains(x, y, TankRules().radius))
                for (x, y, _), (a, b, _) in combinations(arena.spawns, 2):
                    self.assertGreaterEqual(hypot(x - a, y - b), 160)
                    self.assertFalse(walls.clear(x, y, a, b))

    def test_rounds_use_fresh_layouts_and_seeded_random_regions(self):
        for size in PLAYER_COUNTS:
            plans = list(schedule(4399, size, 8))
            self.assertEqual(plans, list(schedule(4399, size, 8)))
            self.assertEqual([plan.number for plan in plans], list(range(1, 9)))
            self.assertEqual(len({plan.arena.walls for plan in plans}), 8)
            self.assertEqual(len({plan.item_seed for plan in plans}), 8)
            self.assertTrue(all(plan.arena == make_map(plan.map_seed, size) for plan in plans))
            sectors = [spawn_sector(*p.arena.spawns[0][:2], 1120, 640) for p in plans]
            self.assertGreater(len(set(sectors)), 1)
            self.assertTrue(any(a != b for a, b in zip(sectors, sectors[4:])))

    def test_flat_wall_oblique_reflection_preserves_tangential_speed(self):
        wall = Walls([(80, 0, 80, 80)], 6)
        hit = wall.sweep(40, 20, 100, 30, 2.5)
        self.assertAlmostEqual(hit.fraction, 0.345)
        self.assertEqual(hit.normals, ((-1, 0),))
        self.assertEqual(reflect_velocity(100, 30, hit.normals), (-100, 30))

    def test_wall_end_hit_uses_rounded_disk_contact_normal(self):
        wall = Walls([(80, 40, 80, 80)], 6)
        self.assertIsNone(wall.sweep(70, 34.51, 2, 0, 2.5))
        hit = wall.sweep(70, 35.5, 20, 0, 2.5)
        self.assertAlmostEqual(70 + 20 * hit.fraction, 75)
        self.assertAlmostEqual(hit.normals[0][0], -0.8)
        self.assertAlmostEqual(hit.normals[0][1], -0.6)
        vx, vy = reflect_velocity(200, 0, hit.normals)
        self.assertAlmostEqual(vx, -56)
        self.assertAlmostEqual(vy, -192)
        self.assertAlmostEqual(hypot(vx, vy), 200)
        self.assertIsNone(wall.sweep(75, 35.5, vx, vy, 2.5))

    def test_right_angle_reflects_both_components_as_one_contact(self):
        game = new_game()
        result = game.trace(9, 9, -200, -200, 0.03, 2.5, 0, 12, None, [], lambda x, y: None)
        self.assertEqual((result.bounces, result.vx, result.vy), (1, 200, 200))
        self.assertAlmostEqual(result.x, 8)
        self.assertAlmostEqual(result.y, 8)

    def test_multiple_reflections_and_thirteenth_wall_terminate_high_speed_shot(self):
        game = new_game(open_arena(inner=((80, 0, 80, 80),)))
        contacts = []
        result = game.trace(40, 40, 10000, 0, 1, 2.5, 0, 12, 0, [game.tanks[1]],
                            lambda x, y: contacts.append((x, y)))
        self.assertTrue(result.expired)
        self.assertEqual(result.hits, [])
        self.assertEqual(len(contacts), 12)
        for (x, _), expected in zip(contacts, (74.5, 5.5) * 6):
            self.assertAlmostEqual(x, expected)
        self.assertAlmostEqual(result.x, 74.5)

    def test_wall_takes_priority_over_simultaneous_target_contact(self):
        game = new_game(open_arena(inner=((80, 0, 80, 80),)))
        game.tanks[1].x = 89
        result = game.trace(70, 40, 200, 0, 0.1, 2.5, 0, 12, 0, [game.tanks[1]], lambda x, y: None)
        self.assertEqual(result.hits, [])
        self.assertEqual(result.bounces, 1)

    def test_reflected_projectile_can_hit_owner(self):
        game = new_game()
        direct = game.trace(66, 40, -200, 0, 0.3, 2.5, 0, 12, 0, game.alive(), lambda x, y: None)
        reflected = game.trace(66, 40, -200, 0, 0.5, 2.5, 0, 12, 0, game.alive(), lambda x, y: None)
        self.assertEqual(direct.hits, [])
        self.assertEqual(reflected.hits, [0])
        self.assertEqual(reflected.bounces, 1)

    def test_held_trigger_fires_one_projectile_in_the_barrel_direction_while_turning(self):
        game = new_game(open_arena(14, 2, ((45, 40, 0), (1000, 120, pi))))
        aim = game.rules.tank.turn_speed / game.rules.ticks_per_second
        shots = []
        for _ in range(8):
            shots.extend(e for e in game.step({0: Action(turn=1, fire=True)}) if e["kind"] == "shot")
        self.assertEqual(len(shots), 1)
        self.assertEqual(game.tanks[0].ammo, 7)
        self.assertTrue(game.snapshot(0)["tanks"][0]["fire_latched"])
        self.assertAlmostEqual(shots[0]["x"], 45 + 17 * cos(aim))
        self.assertAlmostEqual(shots[0]["y"], 40 + 17 * sin(aim))
        shot, = game.projectiles
        self.assertAlmostEqual(shot.vx, 360 * cos(aim))
        self.assertAlmostEqual(shot.vy, 360 * sin(aim))
        self.assertEqual(shot.life_ticks, 352)
        game.step({0: Action(turn=1)})
        self.assertFalse(game.snapshot(0)["tanks"][0]["fire_latched"])
        events = game.step({0: Action(turn=1, fire=True)})
        self.assertEqual([e["tick"] for e in events if e["kind"] == "shot"], [9])

    def test_magazine_taps_and_regenerates_while_firing_without_active_limit(self):
        game = new_game(open_arena(14, 2, ((45, 40, 0), (1000, 120, pi))))
        shooter = game.tanks[0]
        shots = []
        for tick in range(181):
            action = Action(fire=tick % 2 == 0)
            shots.extend(e["tick"] for e in game.step({0: action}) if e["kind"] == "shot")
        self.assertEqual(shots, [0, 2, 4, 6, 8, 10, 12, 14, 60, 120, 180])
        self.assertEqual(game.active_for(0), 11)
        self.assertEqual(shooter.ammo, 0)
        own = game.snapshot(0)["tanks"][0]
        self.assertEqual((own["regen_ticks"], own["reload_ticks"]), (59, 179))

    def test_blocked_fire_does_not_consume_ammo_or_delay_full_idle_refill(self):
        game = new_game(open_arena(14, 2, ((15, 40, 0), (1000, 120, pi))))
        shooter = game.tanks[0]
        firing = {0: Action(fire=True)}
        for tick in range(10):
            game.step({0: Action(fire=tick % 2 == 0)})
        shooter.angle = pi
        for _ in range(177):
            self.assertNotIn("shot", {e["kind"] for e in game.step(firing)})
        self.assertEqual(game.tick, 187)
        own = game.snapshot(0)["tanks"][0]
        self.assertEqual((own["ammo"], own["regen_ticks"], own["reload_ticks"]), (6, 1, 1))
        game.step(firing)
        self.assertEqual(game.tick, 188)
        own = game.snapshot(0)["tanks"][0]
        self.assertEqual((own["ammo"], own["regen_ticks"], own["reload_ticks"]), (8, 0, 0))
        shooter.angle = 0
        self.assertIn("shot", {e["kind"] for e in game.step(firing)})
        self.assertEqual(game.active_for(0), 6)

    def test_empty_held_trigger_can_fire_once_after_regeneration(self):
        game = new_game(open_arena(14, 2, ((45, 40, 0), (1000, 120, pi))))
        for tick in range(16):
            game.step({0: Action(fire=tick % 2 == 0)})
        shots = []
        for _ in range(121):
            shots.extend(e["tick"] for e in game.step({0: Action(fire=True)}) if e["kind"] == "shot")
        self.assertEqual(shots, [60])
        self.assertEqual(game.tanks[0].ammo, 1)

    def test_item_and_normal_fire_share_trigger_and_preserve_ammo_timers(self):
        game = new_game(open_arena(14, 2, ((45, 40, 0), (1000, 120, pi))), powerups=True)
        shooter = game.tanks[0]
        game.step({0: Action(fire=True)})
        self.assertEqual(shooter.ammo, 7)
        deadlines = (shooter.regen_at, shooter.reload_at)
        game.step({})
        give(shooter, "shield")
        events = game.step({0: Action(fire=True)})
        self.assertIn("used", {e["kind"] for e in events})
        self.assertNotIn("shot", {e["kind"] for e in events})
        self.assertIsNone(shooter.item)
        self.assertEqual(shooter.ammo, 7)
        self.assertEqual((shooter.regen_at, shooter.reload_at), deadlines)
        self.assertEqual(game.snapshot(0)["tanks"][0]["item_cooldown_ticks"], 6)
        self.assertNotIn("shot", {e["kind"] for e in game.step({0: Action(fire=True)})})
        game.step({})
        events = game.step({0: Action(fire=True)})
        self.assertIn("shot", {e["kind"] for e in events})
        self.assertEqual(shooter.ammo, 6)

    def test_blocked_item_keeps_its_charge_and_requires_a_fresh_press(self):
        arena = open_arena(4, 2, ((15, 40, pi), (280, 120, pi)))
        game = new_game(arena, powerups=True)
        shooter = game.tanks[0]
        give(shooter, "guided")
        shooter.ammo = 0
        firing = {0: Action(fire=True)}
        self.assertEqual(game.step(firing), [])
        self.assertEqual(shooter.item_charges, 1)
        shooter.angle = 0
        self.assertEqual(game.step(firing), [])
        self.assertEqual(shooter.item_charges, 1)
        game.step({})
        events = game.step(firing)
        self.assertIn("used", {e["kind"] for e in events})
        self.assertEqual([shot.kind for shot in game.projectiles], ["guided"])
        self.assertEqual(shooter.ammo, 0)

    def test_tanks_pass_through_each_other_but_stop_at_walls(self):
        game = new_game(open_arena(spawns=((78, 40, 0), (82, 40, pi))))
        for _ in range(3):
            game.step({0: Action(move=1), 1: Action(move=1)})
        self.assertGreater(game.tanks[0].x, game.tanks[1].x)
        for _ in range(55):
            game.step({0: Action(move=1), 1: Action(move=1)})
        self.assertAlmostEqual(game.tanks[0].x, 145)
        self.assertAlmostEqual(game.tanks[1].x, 15)
        self.assertTrue(all(t.state == "alive" for t in game.tanks))

    def test_timeout_after_three_minutes_scores_zero(self):
        game = new_game()
        for _ in range(10799):
            game.step({})
        self.assertIsNone(game.reason)
        game.step({})
        self.assertEqual(game.reason, "timeout")
        self.assertEqual(game.scores, {0: 0, 1: 0})

    def test_mutual_elimination_and_all_forfeit_score_zero(self):
        game = new_game()
        game.projectiles = [
            Projectile(1, 0, "bullet", 98, 40, 200, 0, 20),
            Projectile(2, 1, "bullet", 62, 40, -200, 0, 20),
        ]
        game.step({})
        self.assertEqual(game.reason, "mutual_elimination")
        self.assertEqual(game.scores, {0: 0, 1: 0})
        game = new_game()
        game.step({}, {0: "timeout", 1: "timeout"})
        self.assertEqual(game.reason, "all_forfeit")
        self.assertEqual(game.scores, {0: 0, 1: 0})

    def test_last_step_kill_awards_only_survivor(self):
        game = new_game(limit=1)
        game.projectiles = [Projectile(1, 0, "bullet", 98, 40, 200, 0, 20)]
        game.step({})
        self.assertEqual(game.reason, "last_survivor")
        self.assertEqual(game.scores, {0: 1, 1: 0})

    def test_crates_delayed_and_disabled_by_default(self):
        arena = open_arena(3, 1, ((40, 40, 0), (200, 40, pi)))
        game = new_game(arena)
        game.tick = game.next_box
        game.step({})
        self.assertEqual(game.boxes, [])
        game = new_game(arena, powerups=True)
        first = game.next_box
        self.assertEqual(first, 600)
        game.tick = first - 1
        game.step({})
        self.assertEqual(game.boxes, [])
        game.step({})
        self.assertEqual([(box.x, box.y) for box in game.boxes], [(120, 40)])
        second = game.next_box
        self.assertTrue(first + 600 <= second <= first + 840)
        self.assertEqual(game.boxes[0].expire_at, first + 720)
        if second < first + 720:
            game.tick = second
            game.step({})
            self.assertEqual(len(game.boxes), 1)
        game.tick = first + 720
        self.assertIn("box_expired", {event["kind"] for event in game.step({})})
        self.assertEqual(game.boxes, [])

    def test_box_pickup_tie_and_instant_laser_priority(self):
        game = new_game(open_arena(spawns=((60, 40, 0), (100, 40, pi))), powerups=True)
        game.boxes = [Box(3, "laser", 80, 40, 100)]
        game.step({0: Action(move=1), 1: Action(move=1)})
        self.assertEqual(len(game.boxes), 1)
        game.boxes[0].x = game.tanks[0].x
        events = game.step({0: Action(fire=True)})
        self.assertIn("laser", {e["kind"] for e in events})
        self.assertNotIn("shot", {e["kind"] for e in events})
        self.assertEqual(game.tanks[0].ammo, 8)
        self.assertEqual(game.tanks[0].item_ready_at, 8)
        self.assertIsNone(game.reason)
        self.assertEqual(game.scores, {0: 0, 1: 0})
        for _ in range(game.rules.finish_buffer_ticks):
            game.step({})
        self.assertEqual(game.reason, "last_survivor")
        self.assertEqual(game.scores, {0: 1, 1: 0})

    def test_laser_travels_past_old_range_and_completes_twelve_reflections(self):
        game = new_game(open_arena(14, 8), powerups=True)
        self.assertTrue(game.fire_laser(game.tanks[0], []))
        ray = game.events[-1]["points"]
        self.assertEqual(len(ray), 14)
        self.assertAlmostEqual(ray[1][0], 1117)
        self.assertAlmostEqual(ray[-1][0], 1117)
        self.assertGreater(abs(ray[1][0] - ray[0][0]), 480)

    def test_shield_blocks_one_hit_and_second_same_step_is_lethal(self):
        for count in (1, 2):
            game = new_game(powerups=True)
            give(game.tanks[1], "shield")
            game.projectiles = [Projectile(i, 0, "bullet", 98, 40, 200, 0, 20) for i in range(count)]
            events = game.step({1: Action(fire=True)})
            self.assertEqual(sum(e["kind"] == "shield_blocked" for e in events), 1)
            self.assertEqual(game.tanks[1].state, "alive" if count == 1 else "eliminated")
            self.assertEqual(game.tanks[1].shield_until, 0)

    def test_shield_expires_after_eight_seconds(self):
        game = new_game(powerups=True)
        give(game.tanks[1], "shield")
        game.step({1: Action(fire=True)})
        life = game.rules.powerups.shield_life_ticks
        self.assertEqual(game.snapshot(0)["tanks"][1]["shield_ticks"], life - 1)
        game.tick = life
        game.projectiles = [Projectile(1, 0, "bullet", 98, 40, 200, 0, 20)]
        game.step({})
        self.assertEqual(game.tanks[1].state, "eliminated")

    def test_burst_crate_launch_manual_detonation_and_friendly_fire_frags(self):
        arena = open_arena(6, 2, ((80, 80, 0), (420, 80, pi)))
        game = new_game(arena, powerups=True, tank=TankRules())
        game.boxes = [Box(99, "burst", 80, 80, 100)]
        events = game.step({0: Action(fire=True)})
        self.assertIn("pickup", {e["kind"] for e in events})
        self.assertIsNone(game.tanks[0].item)
        burst = game.snapshot(0)["burst_projectile"]
        self.assertIsNotNone(burst)
        self.assertEqual(burst["kind"], "burst")
        self.assertAlmostEqual(burst["vx"], game.rules.powerups.burst_speed)
        self.assertIsNone(game.snapshot(1)["burst_projectile"])
        # Release trigger, then press again to detonate manually right in front of self!
        game.step({0: Action(fire=False)})
        det_events = game.step({0: Action(fire=True)})
        self.assertIn("burst_exploded", {e["kind"] for e in det_events})
        frags = [p for p in game.projectiles if p.kind == "frag"]
        self.assertEqual(len(frags), game.rules.powerups.burst_frag_count)
        self.assertIsNone(game.snapshot(0)["burst_projectile"])
        # Because burst detonated close to tank 0, friendly-fire 0-bounce frag hits owner!
        for _ in range(15):
            if game.tanks[0].state != "alive":
                break
            game.step({})
        self.assertEqual(game.tanks[0].state, "eliminated")

    def test_burst_auto_detonates_on_lifetime_and_survives_owner_death(self):
        arena = open_arena(8, 2, ((80, 40, 0), (560, 120, pi), (600, 120, pi)))
        game = new_game(arena, powerups=True, tank=TankRules())
        give(game.tanks[0], "burst")
        game.step({0: Action(fire=True)})
        # Eliminate owner while burst is in flight
        game.step({}, {0: "timeout"})
        self.assertEqual(len([p for p in game.projectiles if p.kind == "burst"]), 1)
        exploded = False
        for _ in range(game.rules.powerups.burst_life_ticks + 2):
            evs = game.step({})
            if any(e["kind"] == "burst_exploded" and e["cause"] == "lifetime" for e in evs):
                exploded = True
                break
        self.assertTrue(exploded)
        self.assertEqual(len([p for p in game.projectiles if p.kind == "frag"]),
                         game.rules.powerups.burst_frag_count)

    def test_burst_direct_hit_eliminates_target_and_spawns_frags(self):
        arena = open_arena(4, 1, ((60, 40, 0), (120, 40, pi)))
        game = new_game(arena, powerups=True, tank=TankRules())
        give(game.tanks[0], "burst")
        game.step({0: Action(fire=True)})
        exploded = False
        for _ in range(30):
            evs = game.step({})
            if any(e["kind"] == "burst_exploded" and e["cause"] == "hit" for e in evs):
                exploded = True
                break
        self.assertTrue(exploded)
        self.assertEqual(game.tanks[1].state, "eliminated")
        self.assertEqual(len([p for p in game.projectiles if p.kind == "frag"]),
                         game.rules.powerups.burst_frag_count)

    def test_burst_bounces_then_auto_detonates_on_bounce_limit(self):
        arena = open_arena(2, 2, ((40, 120, 0), (140, 120, pi)), ((80, 0, 80, 80),))
        game = new_game(arena, powerups=True, tank=TankRules())
        game.projectiles = [Projectile(1, 0, "burst", 40, 40, 60000, 0, 150)]
        evs = game.step({})
        self.assertTrue(any(e["kind"] == "burst_exploded" and e["cause"] == "bounces" for e in evs))
        self.assertEqual(len([p for p in game.projectiles if p.kind == "frag"]),
                         game.rules.powerups.burst_frag_count)

    def test_guided_locks_forward_speed_steers_only_and_explodes_on_wall(self):
        arena = open_arena(4, 2, ((45, 40, 0), (280, 120, pi)), ((80, 0, 80, 80),))
        game = new_game(arena, powerups=True)
        give(game.tanks[0], "guided")
        game.step({0: Action(move=-1, fire=True, missile_move=-1)})
        shot = game.projectiles[0]
        self.assertEqual(shot.life_ticks, 269)
        self.assertEqual(game.snapshot(0)["guided_projectile"]["id"], shot.id)
        self.assertIsNone(game.snapshot(1)["guided_projectile"])
        self.assertLess(game.tanks[0].x, 45)
        # Spawned forward and locked at guided_speed=240 even with missile_move=-1
        self.assertAlmostEqual(shot.vx, 240)
        self.assertAlmostEqual(shot.vy, 0)
        prev_x = shot.x
        game.step({0: Action(missile_move=0, missile_turn=1)})
        self.assertAlmostEqual(shot.angle, game.rules.powerups.guided_turn_speed / game.rules.ticks_per_second)
        self.assertGreater(shot.x, prev_x)
        wall_end = None
        for _ in range(15):
            events = game.step({0: Action(fire=True, missile_move=-1)})
            wall_end = next((e for e in events if e["kind"] == "projectile_end"), None)
            if wall_end is not None:
                break
        self.assertIsNotNone(wall_end)
        self.assertEqual(wall_end["cause"], "wall")
        self.assertFalse(game.projectiles)
        self.assertEqual(game.tanks[0].state, "alive")
        firing = {0: Action(fire=True)}
        self.assertNotIn("shot", {event["kind"] for event in game.step(firing)})
        self.assertEqual(game.tanks[0].ammo, 8)
        game.step({})
        self.assertIn("shot", {event["kind"] for event in game.step(firing)})
        self.assertEqual(game.tanks[0].ammo, 7)

    def test_guided_expires_after_lifetime_while_circling_in_open_space(self):
        arena = open_arena(6, 4, ((240, 160, 0), (420, 260, pi)))
        game = new_game(arena, powerups=True)
        give(game.tanks[0], "guided")
        game.step({0: Action(fire=True, missile_turn=1)})
        self.assertEqual(len(game.projectiles), 1)
        cause = None
        for _ in range(270):
            events = game.step({0: Action(fire=True, missile_turn=1)})
            self.assertNotIn("shot", {event["kind"] for event in events})
            end = next((e for e in events if e["kind"] == "projectile_end"), None)
            if end is not None:
                cause = end["cause"]
                break
        self.assertEqual(cause, "lifetime")
        self.assertFalse(game.projectiles)

    def test_guided_hit_unlocks_only_the_owner_after_trigger_is_released(self):
        arena = open_arena(4, 2, ((40, 40, 0), (115, 40, pi), (280, 120, pi)))
        game = new_game(arena, powerups=True)
        game.projectiles = [Projectile(10, 0, "guided", 110, 40, 0, 0, 5, angle=0)]
        give(game.tanks[0], "shield")
        firing = {0: Action(fire=True)}
        events = game.step({**firing, 2: Action(fire=True)})
        self.assertEqual([e["seat"] for e in events if e["kind"] == "shot"], [2])
        self.assertIn("hit", {e["cause"] for e in events if e["kind"] == "projectile_end"})
        self.assertIsNone(game.snapshot(0)["guided_projectile"])
        self.assertEqual(game.tanks[0].item_charges, 1)
        self.assertNotIn("used", {event["kind"] for event in game.step(firing)})
        game.step({})
        self.assertIn("used", {event["kind"] for event in game.step(firing)})

    def test_guided_can_hit_an_opponent_even_when_no_turn_input_given(self):
        game = new_game(powerups=True)
        game.projectiles = [Projectile(3, 0, "guided", 110, 40, 180, 0, 5, angle=0)]
        game.step({})
        self.assertEqual(game.tanks[1].state, "eliminated")
        self.assertIsNone(game.reason)
        self.assertEqual(game.scores, {0: 0, 1: 0})
        for _ in range(game.rules.finish_buffer_ticks):
            game.step({})
        self.assertEqual(game.reason, "last_survivor")
        self.assertEqual(game.scores, {0: 1, 1: 0})

    def test_last_survivor_buffer_cancels_score_if_survivor_dies_within_one_second(self):
        # Post-mortem opponent bullet kills the last survivor 0.5s after final elimination.
        game = new_game(open_arena(6, 1, ((45, 40, 0), (200, 40, pi))))
        game.projectiles = [
            Projectile(1, 0, "bullet", 188, 40, 270, 0, 100),
            Projectile(2, 1, "bullet", 180, 40, -270, 0, 100),
        ]
        game.step({})
        self.assertEqual(game.tanks[1].state, "eliminated")
        self.assertEqual(game.tanks[0].state, "alive")
        self.assertIsNone(game.reason)
        self.assertEqual(game.buffer_until, 61)
        # Dead tank's regular bullet remains in flight during the 1s buffer
        self.assertEqual([p.id for p in game.projectiles], [2])
        for _ in range(60):
            if game.reason is not None:
                break
            game.step({})
        self.assertEqual(game.reason, "mutual_elimination")
        self.assertEqual(game.tanks[0].state, "eliminated")
        self.assertEqual(game.scores, {0: 0, 1: 0})

    def test_owner_death_clears_guided_but_keeps_regular_bullets(self):
        game = new_game(open_arena(6, 2, ((45, 40, 0), (200, 40, pi), (400, 120, pi))), powerups=True)
        game.projectiles = [
            Projectile(1, 0, "bullet", 188, 40, 270, 0, 100),
            Projectile(2, 1, "bullet", 260, 40, 270, 0, 100),
            Projectile(3, 1, "guided", 260, 120, 180, 0, 100, angle=0),
        ]
        game.step({})
        self.assertEqual(game.tanks[1].state, "eliminated")
        self.assertEqual([p.id for p in game.projectiles], [2])

    def test_shared_guided_and_buffer_evader_and_gemini_v3_guided_safety(self):
        import ast
        from pathlib import Path
        from tankarena.rules import Rules as DefaultRules

        root = Path(__file__).resolve().parent.parent
        guided_sources = {}
        evader_sources = {}
        bots_dir = root / "bots"
        for name in ("bot_chatgpt.py", "bot_deepseek.py", "bot_minimax.py"):
            text = (bots_dir / name).read_text(encoding="utf-8")
            tree = ast.parse(text)
            g_cls = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "_SharedGuidedAutopilot")
            e_cls = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "_SharedBufferEvader")
            guided_sources[name] = ast.get_source_segment(text, g_cls)
            evader_sources[name] = ast.get_source_segment(text, e_cls)
        self.assertEqual(len(set(guided_sources.values())), 1)
        self.assertEqual(len(set(evader_sources.values())), 1)

        # Verify shared 1s-buffer evader actively dodges incoming bullet and pops shield when 0 enemies remain
        ev_ns = {}
        exec(evader_sources["bot_chatgpt.py"], ev_ns)
        Evader = ev_ns["_SharedBufferEvader"]
        arena = open_arena(4, 2, ((120, 40, 0), (260, 120, pi)))
        rules = DefaultRules(powerups_enabled=True)
        evader = Evader({"self_id": 0, "arena": arena.public(), "rules": rules.public()}, lambda obs: {"move": 0, "turn": 0, "fire": False, "hold_ticks": 1, "missile_move": 0, "missile_turn": 0})
        obs = {
            "type": "observation", "tick": 100, "time_left_ticks": 500,
            "tanks": [{"id": 0, "x": 120.0, "y": 40.0, "angle": 0.0, "vx": 0.0, "vy": 0.0,
                       "shield_ticks": 0, "item": "shield", "item_charges": 1, "item_cooldown_ticks": 0,
                       "fire_latched": False, "ammo": 8}],
            "projectiles": [{"id": 9, "owner_id": 1, "kind": "bullet", "x": 180.0, "y": 40.0,
                             "vx": -240.0, "vy": 0.0, "life_ticks": 80, "bounces": 0, "angle": None}],
            "guided_projectile": None, "burst_projectile": None, "boxes": [],
        }
        act = evader(obs)
        self.assertTrue(act["fire"])  # Pops held shield for 1s buffer survival!
        self.assertEqual(act["hold_ticks"], 1)

        # Verify Gemini guided autopilot safely launches & steers around a corner to hit target
        import importlib.util, sys
        spec = importlib.util.spec_from_file_location("bot_gemini", bots_dir / "bot_gemini.py")
        bot_gemini = importlib.util.module_from_spec(spec)
        sys.modules["bot_gemini"] = bot_gemini
        spec.loader.exec_module(bot_gemini)
        arena_g = open_arena(3, 2, ((40, 40, 0), (200, 120, pi)), ((80, 80, 160, 80),))
        walls_g = bot_gemini.FastWalls(arena_g.walls, WALL_WIDTH, arena_g.width, arena_g.height, 80.0)
        maze_g = bot_gemini.MazeGraph(walls_g)
        pilot = bot_gemini._GeminiGuidedAutopilot(rules.public(), walls_g, maze_g)
        enemy = bot_gemini.EnemyTrack(id=1, x=200.0, y=120.0, angle=pi, vx=0.0, vy=0.0, shield_ticks=0)
        self.assertFalse(pilot.can_launch(23.0, 40.0, pi, [enemy]))
        self.assertTrue(pilot.can_launch(40.0, 40.0, 0.0, [enemy]))
        game = Game(arena_g, rules, (0, 1), 10)
        give(game.tanks[0], "guided")
        game.step({0: Action(fire=True)})
        hit_enemy = False
        for _ in range(180):
            if not game.projectiles:
                break
            shot = game.snapshot(0)["guided_projectile"]
            if shot is None:
                break
            e = game.tanks[1]
            turn = pilot.choose_turn(shot, [bot_gemini.EnemyTrack(1, e.x, e.y, e.angle, e.vx, e.vy, 0)])
            events = game.step({0: Action(missile_turn=turn)})
            if any(ev["kind"] == "eliminated" and ev["seat"] == 1 for ev in events):
                hit_enemy = True
                break
        self.assertTrue(hit_enemy)

    def test_decision_intervals_are_independent_and_actions_remain_held(self):
        bots = [self.mock_bot(3, move=1), self.mock_bot(2)]
        record = play_round(next(schedule(41, 2, 1)), Rules(round_limit_ticks=7), bots)
        sent = [[call.args[0] for call in bot.send.call_args_list if call.args[0]["type"] == "observation"]
                for bot in bots]
        self.assertEqual([[o["tick"] for o in observations] for observations in sent], [[0, 3, 6], [0, 2, 4, 6]])
        start = sent[0][0]["tanks"][0]
        after_two_ticks = sent[1][1]["tanks"][0]
        self.assertAlmostEqual(hypot(after_two_ticks["x"] - start["x"], after_two_ticks["y"] - start["y"]), 205 * 2 / 60)
        self.assertEqual(record["result"]["reason"], "timeout")
        self.assertEqual(record["result"]["scores"], [[0, 1], [0, 1]])

    def test_invalid_bot_forfeits_and_results_are_compact(self):
        bots = [self.mock_bot(1, move=2), self.mock_bot(7)]
        battle = play_round(next(schedule(41, 2, 1)), Rules(round_limit_ticks=7), bots)
        self.assertEqual(battle["result"]["scores"], [[0, 1], [1, 1]])
        self.assertEqual(battle["result"]["states"], ["forfeit", "alive"])
        self.assertEqual(battle["forfeits"], {0: "invalid_action"})
        self.assertNotIn("actions", battle)
        self.assertNotIn("events", battle)

    def test_action_rejects_boolean_and_excessive_hold(self):
        for hold in (True, 0, 8):
            with self.assertRaisesRegex(ValueError, "hold_ticks"):
                Action.parse({**IDLE.message(5), "hold_ticks": hold}, 5, 7)

    def test_protocol_four_rejects_legacy_ready_and_action(self):
        legacy = Mock(disconnected=False)
        legacy.send.return_value = None
        legacy.receive.return_value = ({"type": "ready", "protocol": 3}, None)
        battle = play_round(next(schedule(41, 2, 1)), Rules(round_limit_ticks=7), [legacy, self.mock_bot(1)])
        self.assertEqual(legacy.send.call_args_list[0].args[0]["protocol"], 4)
        self.assertEqual(battle["forfeits"], {0: "invalid_ready"})
        with self.assertRaisesRegex(ValueError, "unexpected action fields"):
            Action.parse({**IDLE.message(0), "use_item": False}, 0, 7)

    @staticmethod
    def mock_bot(hold, move=0):
        bot = Mock(disconnected=False)
        bot.send.return_value = None

        def reply(request, timeout, tick=None):
            if tick is None:
                return {"type": "ready", "protocol": PROTOCOL}, None
            return Action(move=move, hold_ticks=min(hold, 7 - tick)).message(tick), None

        bot.receive.side_effect = reply
        return bot


if __name__ == "__main__":
    unittest.main()
