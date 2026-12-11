"""Tests for v0.17 fair box spawning, lower laser weight, death attribution, and analytics."""

import json
import sqlite3
import unittest
from math import pi
from pathlib import Path
from random import Random
from tempfile import TemporaryDirectory

from tankarena.analytics import ArenaTopology, classify_cause, classify_terrain
from tankarena.engine import Box, Game, Projectile
from tankarena.local_history import LocalHistory, add_deaths, add_kills
from tankarena.local_play import LocalRound
from tankarena.local_roster import entrant
from tankarena.maps import ArenaMap, make_map
from tankarena.match import plan_round
from tankarena.protocol import Action, IDLE
from tankarena.rules import PROTOCOL, RULESET, PowerupRules, Rules, TankRules


def _open_arena(cols=4, rows=2, spawns=((40, 40, 0), (280, 120, pi)), inner=()):
    w, h = 80 * cols, 80 * rows
    walls = ((0, 0, w, 0), (0, h, w, h), (0, 0, 0, h), (w, 0, w, h))
    return ArenaMap(cols, rows, walls + inner, spawns)


class AnalyticsAndFairnessTests(unittest.TestCase):
    def test_ruleset_and_reduced_laser_weight(self):
        self.assertEqual(RULESET, "0.17")
        weights = PowerupRules().weights
        self.assertEqual(weights, (("laser", 5), ("shield", 8), ("burst", 9), ("guided", 8)))
        kinds, ws = zip(*weights)
        rng = Random(2026)
        samples = rng.choices(kinds, ws, k=3000)
        laser_rate = samples.count("laser") / len(samples)
        self.assertTrue(0.14 <= laser_rate <= 0.195, f"unexpected laser rate {laser_rate:.3f}")

    def test_fair_box_spawning_prefers_balanced_neutral_sites_and_is_deterministic(self):
        rules = Rules(powerups_enabled=True)
        fair_gaps = []
        uniform_gaps = []
        chosen_points = set()
        for seed in range(500, 520):
            arena = make_map(seed, 5)
            g1 = Game(arena, rules, range(5), seed * 17)
            g2 = Game(arena, rules, range(5), seed * 17)
            tanks = g1.alive()
            g1.tick = g1.next_box
            g2.tick = g2.next_box
            g1.spawn_box(tanks)
            g2.spawn_box(g2.alive())
            self.assertEqual(len(g1.boxes), 1)
            # Determinism
            self.assertEqual((g1.boxes[0].x, g1.boxes[0].y, g1.boxes[0].kind),
                             (g2.boxes[0].x, g2.boxes[0].y, g2.boxes[0].kind))
            bx, by = g1.boxes[0].x, g1.boxes[0].y
            chosen_points.add((bx, by))
            t_cells = [g1._cell_of(t.x, t.y) for t in tanks]
            b_cell = g1._cell_of(bx, by)
            ds = sorted(g1.cell_dist[tc][b_cell] for tc in t_cells)
            fair_gaps.append(ds[1] - ds[0])

            # Compare against pure uniform random over all clear box_cells
            avail = [cell for cell, pt in g1.box_cells if g1.crate_clear(*pt, tanks)]
            rng_u = Random(seed * 31)
            for _ in range(10):
                uc = rng_u.choice(avail)
                uds = sorted(g1.cell_dist[tc][uc] for tc in t_cells)
                uniform_gaps.append(uds[1] - uds[0])

        avg_fair = sum(fair_gaps) / len(fair_gaps)
        avg_unif = sum(uniform_gaps) / len(uniform_gaps)
        self.assertLess(avg_fair, avg_unif * 0.45, f"fair={avg_fair:.2f} vs unif={avg_unif:.2f}")
        self.assertLessEqual(avg_fair, 0.85)
        self.assertGreater(len(chosen_points), 6)

    def test_topology_and_death_cause_classifiers(self):
        # 4x2 arena: wall (0,80)-(80,80) isolates cell 0 as dead_end; wall (160,80)-(240,80) leaves cycle {1,2,3,5,6,7}
        # so cell 1 is a 3-way hub, cell 2 is a straight corridor, cell 3 is an L-corner!
        arena = _open_arena(
            4, 2,
            spawns=((40, 40, 0), (280, 120, pi)),
            inner=((0, 80, 80, 80), (160, 80, 240, 80)),
        )
        topo = ArenaTopology(arena)
        self.assertEqual(topo.degree[0], 1)
        self.assertGreater(topo.dead_depth[0], 0)
        self.assertEqual(classify_terrain(topo, 40, 40), "dead_end")
        self.assertEqual(classify_terrain(topo, 120, 40), "hub")
        self.assertEqual(classify_terrain(topo, 200, 40), "corridor")
        self.assertEqual(classify_terrain(topo, 280, 40), "corner")
        self.assertEqual(classify_terrain(topo, 200, 18), "wall_pinned")

        self.assertEqual(
            classify_cause(
                weapon="laser", bounces=2, is_self_kill=True, shield_pierced=False,
                victim_item=None, victim_controlling=None, dead_end_depth=0,
                victim_ammo=8, near_box=False, nearby_enemies=1,
            ),
            "self_kill",
        )
        self.assertEqual(
            classify_cause(
                weapon="frag", bounces=0, is_self_kill=False, shield_pierced=True,
                victim_item=None, victim_controlling=None, dead_end_depth=0,
                victim_ammo=6, near_box=False, nearby_enemies=1,
            ),
            "shield_pierced",
        )
        self.assertEqual(
            classify_cause(
                weapon="bullet", bounces=0, is_self_kill=False, shield_pierced=False,
                victim_item="shield", victim_controlling=None, dead_end_depth=0,
                victim_ammo=5, near_box=False, nearby_enemies=1,
            ),
            "unused_shield",
        )
        self.assertEqual(
            classify_cause(
                weapon="bullet", bounces=0, is_self_kill=False, shield_pierced=False,
                victim_item=None, victim_controlling="guided", dead_end_depth=0,
                victim_ammo=8, near_box=False, nearby_enemies=1,
            ),
            "guided_distracted",
        )
        self.assertEqual(
            classify_cause(
                weapon="bullet", bounces=0, is_self_kill=False, shield_pierced=False,
                victim_item=None, victim_controlling=None, dead_end_depth=2,
                victim_ammo=4, near_box=False, nearby_enemies=1,
            ),
            "dead_end_trapped",
        )
        self.assertEqual(
            classify_cause(
                weapon="bullet", bounces=0, is_self_kill=False, shield_pierced=False,
                victim_item=None, victim_controlling=None, dead_end_depth=0,
                victim_ammo=0, near_box=False, nearby_enemies=1,
            ),
            "zero_ammo_caught",
        )
        self.assertEqual(
            classify_cause(
                weapon="bullet", bounces=0, is_self_kill=False, shield_pierced=False,
                victim_item=None, victim_controlling=None, dead_end_depth=0,
                victim_ammo=5, near_box=True, nearby_enemies=1,
            ),
            "box_contest_death",
        )
        self.assertEqual(
            classify_cause(
                weapon="bullet", bounces=0, is_self_kill=False, shield_pierced=False,
                victim_item=None, victim_controlling=None, dead_end_depth=0,
                victim_ammo=5, near_box=False, nearby_enemies=2,
            ),
            "crossfire_pinch",
        )
        self.assertEqual(
            classify_cause(
                weapon="bullet", bounces=1, is_self_kill=False, shield_pierced=False,
                victim_item=None, victim_controlling=None, dead_end_depth=0,
                victim_ammo=5, near_box=False, nearby_enemies=1,
            ),
            "bank_shot",
        )

    def test_engine_eliminated_event_captures_exact_pre_death_state(self):
        arena = _open_arena(3, 1, spawns=((40, 40, 0), (110, 40, pi)))
        game = Game(arena, Rules(powerups_enabled=True, tank=TankRules()), range(2), 77)
        game.tanks[1].ammo = 0
        game.tanks[1].item = "shield"
        game.tanks[1].item_charges = 1
        game.projectiles = [Projectile(1, 0, "bullet", 92, 40, 360, 0, 20)]
        events = game.step({})
        elim = next(ev for ev in events if ev["kind"] == "eliminated")
        self.assertEqual(elim["seat"], 1)
        self.assertEqual(elim["ammo"], 0)
        self.assertEqual(elim["item"], "shield")
        self.assertFalse(elim["shield_pierced"])
        self.assertIsNone(elim["controlling"])

        # Test same-tick shield_pierced capture
        game2 = Game(arena, Rules(powerups_enabled=True, tank=TankRules()), range(2), 78)
        game2.tanks[1].shield_until = 100
        game2.projectiles = [
            Projectile(1, 0, "frag", 92, 40, 460, 0, 20),
            Projectile(2, 0, "frag", 92, 40, 460, 0, 20),
        ]
        events2 = game2.step({})
        elim2 = next(ev for ev in events2 if ev["kind"] == "eliminated")
        self.assertTrue(elim2["shield_pierced"])

    def test_local_round_saves_eliminations_round_stats_and_analytics(self):
        with TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "arena.sqlite3"
            # 1. Start with a legacy v0.16 DB lacking deaths/eliminations/round_stats
            con = sqlite3.connect(db_path)
            con.executescript("""
            CREATE TABLE series (id TEXT PRIMARY KEY, mode TEXT NOT NULL, seed TEXT NOT NULL, started_at TEXT NOT NULL, settled_at TEXT, engine TEXT NOT NULL, ruleset TEXT NOT NULL, rules_json TEXT NOT NULL, roster_json TEXT NOT NULL);
            CREATE TABLE rounds (series_id TEXT NOT NULL, number INTEGER NOT NULL, map_seed TEXT NOT NULL, item_seed TEXT NOT NULL, arena_json TEXT NOT NULL, bot_seeds_json TEXT NOT NULL, duration_ticks INTEGER NOT NULL, reason TEXT NOT NULL, completed_at TEXT NOT NULL, PRIMARY KEY (series_id, number));
            CREATE TABLE entrants (series_id TEXT NOT NULL, round_number INTEGER NOT NULL, seat INTEGER NOT NULL, score INTEGER NOT NULL, kills INTEGER NOT NULL, state TEXT NOT NULL, forfeit TEXT, PRIMARY KEY (series_id, round_number, seat));
            CREATE TABLE events (series_id TEXT NOT NULL, round_number INTEGER NOT NULL, sequence INTEGER NOT NULL, tick INTEGER NOT NULL, kind TEXT NOT NULL, detail_json TEXT NOT NULL, PRIMARY KEY (series_id, round_number, sequence));
            """)
            old_roster = [
                {"name": "Alpha", "kind": "ai", "controller": "strategy", "sha256": "11111111aaaaaaaa"},
                {"name": "Beta", "kind": "ai", "controller": "strategy", "sha256": "22222222bbbbbbbb"},
            ]
            con.execute(
                "INSERT INTO series VALUES (?,?,?,?,?,?,?,?,?)",
                ("s_old", "ai", "1", "2026-01-01T00:00:00+00:00", None, "1", "0.16",
                 json.dumps(Rules(powerups_enabled=True).public()), json.dumps(old_roster)),
            )
            con.execute(
                "INSERT INTO rounds VALUES (?,?,?,?,?,?,?,?,?)",
                ("s_old", 1, "1", "1", "{}", "[]", 120, "last_survivor", "2026-01-01T00:00:00+00:00"),
            )
            con.execute("INSERT INTO entrants VALUES (?,?,?,?,?,?,?)", ("s_old", 1, 0, 1, 1, "alive", None))
            con.execute("INSERT INTO entrants VALUES (?,?,?,?,?,?,?)", ("s_old", 1, 1, 0, 0, "eliminated", None))
            con.commit()
            con.close()

            # 2. Initialize LocalHistory -> migrates & creates new tables
            history = LocalHistory(db_path)
            rules = Rules(powerups_enabled=True, finish_buffer_ticks=2)
            new_roster = [
                {"name": "Alpha", "kind": "ai", "controller": "strategy", "sha256": "99999999cccccccc", "sha8": "99999999"},
                {"name": "Beta", "kind": "ai", "controller": "strategy", "sha256": "22222222bbbbbbbb", "sha8": "22222222"},
            ]
            history.create("s_new", "ai", 4399, "1", RULESET, rules.public(), new_roster)
            plan = plan_round(4399, 2, 1, set())
            # Place Beta in a 1-exit dead-end cell directly ahead of Alpha so Alpha kills Beta immediately
            arena = _open_arena(
                3, 1,
                spawns=((120, 40, pi), (40, 40, 0)),
                inner=(),
            )
            plan = type(plan)(1, arena, plan.map_seed, plan.item_seed, plan.bot_seeds)
            live = LocalRound("s_new", None, plan, rules=rules, roster=new_roster, scripts={})
            live.player_seat = 0
            from tankarena.local_play import Keyboard
            live.keyboard = Keyboard()
            live.stopped.wait = lambda *_a, **_kw: False

            def send(kind, **pkt):
                if kind == "round":
                    live.keyboard.update(1, {"KeyJ"})

            saved = {}

            def save(lv, record, events, kills, deaths, eliminations, round_stats):
                history.save_round(
                    lv.series_id, lv.plan, record, events, kills, deaths,
                    eliminations=eliminations, round_stats=round_stats,
                )
                saved["elims"] = eliminations
                saved["stats"] = round_stats
                return history.summary(lv.series_id)

            live.run(send, save)
            self.assertEqual(len(saved["elims"]), 1)
            el = saved["elims"][0]
            self.assertEqual((el["victim_name"], el["killer_name"], el["weapon"]), ("Beta", "Alpha", "bullet"))
            self.assertEqual(el["terrain_tag"], "dead_end")
            self.assertEqual(el["cause_tag"], "dead_end_trapped")
            self.assertEqual(saved["stats"][0]["placement"], 1)
            self.assertEqual(saved["stats"][1]["placement"], 2)
            self.assertGreaterEqual(saved["stats"][0]["shots_fired"], 1)

            # 3. Verify analytics aggregation across rulesets and group_by="version"
            an_all = history.analytics(group_by="model")
            self.assertEqual(an_all["overview"]["round_count"], 2)
            self.assertEqual(an_all["overview"]["elimination_count"], 1)
            lb_all = {r["name"]: r for r in an_all["leaderboard"]}
            self.assertEqual((lb_all["Alpha"]["rounds"], lb_all["Alpha"]["wins"]), (2, 2))
            self.assertEqual((lb_all["Beta"]["rounds"], lb_all["Beta"]["deaths"]), (2, 2))

            an_ver = history.analytics(group_by="version")
            ver_keys = {r["key"] for r in an_ver["leaderboard"]}
            self.assertIn("Alpha@11111111", ver_keys)
            self.assertIn("Alpha@99999999", ver_keys)

            an_017 = history.analytics(ruleset=RULESET, group_by="model")
            self.assertEqual(an_017["overview"]["round_count"], 1)
            self.assertEqual(an_017["causes"]["Beta"]["dead_end_trapped"], 1)
            self.assertEqual(an_017["matrix"]["Alpha"]["Beta"]["bullet"], 1)
            self.assertEqual(an_017["weapons"]["Alpha"]["bullet"], 1)

            # 4. Verify entrant() version metadata
            bot_file = Path(tmp) / "bot_demo.py"
            bot_file.write_text("# demo\n", encoding="utf-8")
            ent = entrant(bot_file)
            self.assertEqual(len(ent["sha8"]), 8)
            self.assertTrue(ent["sha256"].startswith(ent["sha8"]))
            self.assertIn("T", ent["updated_at"])

    def test_audit_bugfixes_first_blood_timeout_clutch_codex_migration_and_primary_hit(self):
        from tankarena.local_play import _select_primary_hit

        # 1. Deterministic primary hit selection for same-attacker multi-hits
        self.assertEqual(
            _select_primary_hit([{"projectile": "bullet", "bounces": 3}, {"projectile": "bullet", "bounces": 0}]),
            ("bullet", 0),
        )
        self.assertEqual(
            _select_primary_hit([{"projectile": "bullet", "bounces": 0}, {"projectile": "laser", "bounces": 2}]),
            ("laser", 2),
        )

        with TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "audit.sqlite3"
            h = LocalHistory(db_path)
            roster = [
                {"name": "Codex", "kind": "ai", "controller": "strategy", "sha8": "11111111"},
                {"name": "Gemini", "kind": "ai", "controller": "strategy", "sha8": "22222222"},
                {"name": "MiniMax", "kind": "ai", "controller": "strategy", "sha8": "33333333"},
            ]
            rules = Rules(powerups_enabled=True)
            h.create("s_audit", "ai", 77, "0.9.0", RULESET, rules.public(), roster)
            # Round 1: MiniMax self-kills at tick 50, then Gemini kills Codex at tick 150 -> Gemini must get First Blood!
            p1 = plan_round(77, 3, 1, set())
            rec1 = {
                "result": {"tick": 210, "reason": "last_survivor", "scores": [[0, 1], [1, 1], [0, 1]],
                           "states": ["eliminated", "alive", "eliminated"]},
                "forfeits": {},
            }
            elims1 = [
                {
                    "tick": 50, "victim_seat": 2, "victim_name": "MiniMax", "victim_sha": "33333333",
                    "killer_seat": 2, "killer_name": "MiniMax", "killer_sha": "33333333",
                    "is_self_kill": True, "weapon": "bullet", "bounces": 1, "shield_pierced": False,
                    "shooter_dist": 0.0, "shooter_cell_dist": 0, "death_x": 120.0, "death_y": 120.0,
                    "cell_degree": 2, "dead_end_depth": 0, "terrain_tag": "corridor",
                    "nearby_enemies": 0, "victim_ammo": 7, "victim_item": None,
                    "victim_controlling": None, "victim_speed": 100.0, "cause_tag": "self_kill",
                },
                {
                    "tick": 150, "victim_seat": 0, "victim_name": "Codex", "victim_sha": "11111111",
                    "killer_seat": 1, "killer_name": "Gemini", "killer_sha": "22222222",
                    "is_self_kill": False, "weapon": "bullet", "bounces": 0, "shield_pierced": False,
                    "shooter_dist": 160.0, "shooter_cell_dist": 2, "death_x": 280.0, "death_y": 200.0,
                    "cell_degree": 3, "dead_end_depth": 0, "terrain_tag": "hub",
                    "nearby_enemies": 1, "victim_ammo": 6, "victim_item": None,
                    "victim_controlling": None, "victim_speed": 120.0, "cause_tag": "direct_duel",
                },
            ]
            rstats1 = [
                {"seat": 0, "bot_name": "Codex", "bot_sha": "11111111", "placement": 2, "survival_ticks": 150, "death_order": 2, "elim_tick": 150},
                {"seat": 1, "bot_name": "Gemini", "bot_sha": "22222222", "placement": 1, "survival_ticks": 210, "death_order": 0},
                {"seat": 2, "bot_name": "MiniMax", "bot_sha": "33333333", "placement": 3, "survival_ticks": 50, "death_order": 1, "elim_tick": 50, "self_kills": 1},
            ]
            h.save_round("s_audit", p1, rec1, [], [0, 1, 0], [1, 0, 1], eliminations=elims1, round_stats=rstats1)

            # Round 2: Timeout with 2 alive (Codex & Gemini tie #1, MiniMax dies earlier) -> must NOT count as clutch loss!
            p2 = plan_round(77, 3, 2, {p1.arena.walls})
            rec2 = {
                "result": {"tick": 600, "reason": "timeout", "scores": [[0, 1], [0, 1], [0, 1]],
                           "states": ["alive", "alive", "eliminated"]},
                "forfeits": {},
            }
            elims2 = [
                {
                    "tick": 200, "victim_seat": 2, "victim_name": "MiniMax", "victim_sha": "33333333",
                    "killer_seat": 0, "killer_name": "Codex", "killer_sha": "11111111",
                    "is_self_kill": False, "weapon": "laser", "bounces": 0, "shield_pierced": False,
                    "shooter_dist": 240.0, "shooter_cell_dist": 3, "death_x": 300.0, "death_y": 300.0,
                    "cell_degree": 2, "dead_end_depth": 0, "terrain_tag": "corridor",
                    "nearby_enemies": 1, "victim_ammo": 8, "victim_item": None,
                    "victim_controlling": None, "victim_speed": 100.0, "cause_tag": "laser_sniped",
                },
            ]
            rstats2 = [
                {"seat": 0, "bot_name": "Codex", "bot_sha": "11111111", "placement": 1, "survival_ticks": 600, "death_order": 0},
                {"seat": 1, "bot_name": "Gemini", "bot_sha": "22222222", "placement": 1, "survival_ticks": 600, "death_order": 0},
                {"seat": 2, "bot_name": "MiniMax", "bot_sha": "33333333", "placement": 3, "survival_ticks": 200, "death_order": 1, "elim_tick": 200},
            ]
            h.save_round("s_audit", p2, rec2, [], [1, 0, 0], [0, 0, 1], eliminations=elims2, round_stats=rstats2)
            h.close()

            # Re-open LocalHistory -> triggers idempotent Codex -> ChatGPT migration!
            h2 = LocalHistory(db_path)
            an = h2.analytics(group_by="model")
            lb = {r["name"]: r for r in an["leaderboard"]}
            self.assertNotIn("Codex", lb)
            self.assertIn("ChatGPT", lb)
            self.assertEqual(lb["ChatGPT"]["color"], "#2baa65")
            # Round 1: Gemini got First Blood despite MiniMax self-killing earlier -> 50% across 2 rounds
            self.assertEqual(lb["Gemini"]["first_blood_rate"], 50.0)
            self.assertEqual(lb["ChatGPT"]["first_blood_rate"], 50.0)
            # Round 2 timeout must NOT add clutch_1v1_n! Only Round 1 counts -> Gemini 1/1 = 100%, ChatGPT 0/1 = 0%
            self.assertEqual(lb["Gemini"]["clutch_1v1_n"], 1)
            self.assertEqual(lb["Gemini"]["clutch_1v1_rate"], 100.0)
            self.assertEqual(lb["ChatGPT"]["clutch_1v1_n"], 1)
            self.assertEqual(lb["ChatGPT"]["clutch_1v1_rate"], 0.0)
            h2.close()


if __name__ == "__main__":
    unittest.main()
