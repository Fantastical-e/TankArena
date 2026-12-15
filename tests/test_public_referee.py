"""Regression checks using only public maps, synthetic seats and temporary data."""
from pathlib import Path
from random import Random
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from tankarena import __version__
from tankarena.engine import Box, Game, Projectile
from tankarena.local_history import LocalHistory, add_kills
from tankarena.local_play import LocalRound, Stationary
from tankarena.maps import make_map
from tankarena.match import RoundPlan, plan_round, play_round
from tankarena.protocol import Action, IDLE
from tankarena.replay import compute_final_hash, reconstruct_round
from tankarena.rules import RULESET, Rules
from tankarena.runner import trusted_bot
from tankarena_geometry import Walls, sweep_circle
from tests.test_arena import open_arena


def scene(teams=None):
    arena = open_arena(4, 2, ((40, 40, 0), (260, 120, 0), (160, 40, 0)))
    return Game(arena, Rules(powerups_enabled=True), range(3), 4399, teams=teams)


class SlowSeat(Stationary):
    def receive(self, request, timeout, tick=None):
        if tick is not None:
            return None, "timeout"
        return super().receive(request, timeout, tick)

    def close(self):
        pass


def sample_round(history):
    plan = plan_round(4399, 2, 1, set())
    roster = [dict(name=name, kind="ai", controller="strategy") for name in ("A", "B")]
    rules = Rules(powerups_enabled=True, round_limit_ticks=10)
    history.create("sample", "ai", 4399, __version__, RULESET, rules.public(), roster)
    live = LocalRound("sample", None, plan, rules=rules, roster=roster, scripts={0: Path("dummy")})

    def save(_, *args):
        history.save_round("sample", plan, *args)
        return history.summary("sample")

    with patch("tankarena.local_play.trusted_bot", return_value=SlowSeat()), patch.object(live.stopped, "wait"):
        live.run(lambda *a, **kw: None, save)
    history.settle("sample")


class RefereeTests(TestCase):
    def test_grazing_and_near_misses(self):
        for i in range(1, 600):
            x = 100 + i / 100
            self.assertAlmostEqual(sweep_circle(100, 40, 6, 0, x, 56, 16), i / 600)
            self.assertIsNone(sweep_circle(100, 40, 6, 0, x, 56.0000001, 16))
            self.assertIsNotNone(sweep_circle(100, 40, 6, 0, x, 55.9999999, 16))

    def test_index_matches_full_scan(self):
        rng = Random(4399)
        for seed in range(5):
            arena = make_map(seed, 5)
            indexed = Walls(arena.walls, 6)
            reference = Walls(arena.walls, 6)
            reference._tiles.clear()
            for _ in range(2000):
                q = (rng.uniform(0,1120), rng.uniform(0,640), rng.uniform(-20,20),
                     rng.uniform(-20,20), rng.choice((0,1.5,2,4,14)))
                self.assertEqual(indexed.sweep(*q), reference.sweep(*q))

    def test_expired_shield_cannot_save_last_survivor(self):
        g = scene()
        g.tick = 1319
        g.tanks[0].x = 96
        g.boxes = [Box(90, "shield", 120, 40, 1320)]
        g.projectiles = [Projectile(91, 1, "bullet", 125, 40, -360, 0, 100)]
        g.step({0: Action(move=1)}, {1: "timeout", 2: "timeout"})
        self.assertEqual(g.snapshot(0)["boxes"], [])
        events = g.step({0: Action(move=1, fire=True)})
        self.assertIn("box_expired", [e["kind"] for e in events])
        self.assertEqual(g.reason, "mutual_elimination")
        self.assertEqual(sum(g.scores.values()), 0)

    def test_shield_uses_arrival_time(self):
        for reverse in (True, False):
            g = scene()
            g.tanks[2].shield_until = 100
            g.projectiles = [Projectile(1, 0, "bullet", 139, 40, 360, 0, 30),
                             Projectile(2, 1, "bullet", 177, 40, -360, 0, 30)]
            if reverse:
                g.projectiles.reverse()
            kills = [0]*3
            add_kills(kills, g.step({}))
            self.assertEqual(kills, [1, 0, 0])

    def test_snapshot_does_not_alias_projectiles(self):
        g = scene()
        g.step({0: Action(fire=True)})
        obs = g.snapshot(0)
        obs["projectiles"][0]["x"] = -999
        self.assertGreater(g.snapshot(1)["projectiles"][0]["x"], 0)

    def test_team_forfeit(self):
        g = scene(("red", "red", "blue"))
        g.step({}, {0: "timeout", 2: "process_exit"})
        while not g.reason:
            g.step({})
        self.assertEqual(list(g.scores.values()), [0, 1, 0])

    def test_timeout_live_history_replay_and_legacy_deaths(self):
        with TemporaryDirectory() as tmp, LocalHistory(Path(tmp)/"test.sqlite3") as history:
            sample_round(history)
            summary = history.summary("sample")
            a = next(row for row in summary["ranking"] if row["seat"] == 0)
            self.assertEqual((a["deaths"], a["forfeits"]), (0, 0))
            analytics = history.analytics()
            self.assertEqual(len(analytics["leaderboard"]), 2)
            self.assertEqual(sum(r["timeouts"] for r in analytics["latency"]), 10)
            self.assertEqual(sum(r["forfeits"] for r in analytics["leaderboard"]), 0)
            self.assertEqual(analytics["overview"]["elimination_count"], 0)
            self.assertEqual(sum(r["deaths"] for r in analytics["leaderboard"]), 0)
            bundle = history.get_replay_bundle("sample", 1)
            def rebuild():
                return reconstruct_round(bundle["round"]["arena"], bundle["series"]["rules"],
                                         bundle["round"]["item_seed"], bundle["replay"])
            rebuilt = rebuild()
            self.assertTrue(rebuilt["verified"])
            self.assertEqual(rebuilt["frames"][-1]["deaths"], [0, 0])
            self.assertEqual(rebuilt["frames"][-1]["frame"]["forfeits"], {})
            self.assertEqual(rebuilt["frames"][-1]["frame"]["standby"], {0: "timeout"})
            # A previous referee stored technical forfeits as deaths.
            with history.connection() as db:
                db.execute("UPDATE entrants SET state='forfeit', forfeit='timeout', deaths=1 WHERE seat=0")
            a = next(r for r in history.summary("sample")["ranking"] if r["seat"] == 0)
            self.assertEqual((a["deaths"], a["forfeits"]), (0, 1))
            bundle["replay"]["forfeits_json"] = '{"2":{"0":"process_exit"}}'
            self.assertFalse(rebuild()["verified"])

    def test_idle_tank_remains_vulnerable_and_attacker_gets_credit(self):
        class Shooter(Stationary):
            def receive(self, request, timeout, tick=None):
                if tick is None:
                    return super().receive(request, timeout, tick)
                return Action(fire=tick == 0).message(tick), None

        plan = RoundPlan(1, open_arena(), 1, 2, (3, 4))
        kills = [0, 0]
        record = play_round(plan, Rules(), [SlowSeat(), Shooter()],
                            observe=lambda g: add_kills(kills, g.events))
        self.assertEqual(record["forfeits"], {})
        self.assertEqual(record["result"]["states"], ["eliminated", "alive"])
        self.assertEqual(kills, [0, 1])

    def run_process(self, first_step):
        source = f"""
from tankarena_sdk import serve
from time import sleep
def build(init, rng):
    assert init['self_id'] == 0 and init['bot_seed'] == 3
    assert init['self_team'] == 'red'
    def decide(obs):
        if obs['tick'] == 0:
            {first_step}
        assert obs['tick'] > 0 and obs['tanks'][0]['ammo'] == 8
        return dict(move=1, turn=0, fire=False)
    return decide
serve(build)
"""
        plan = RoundPlan(1, open_arena(), 1, 2, (3, 4))
        frames = []
        with TemporaryDirectory() as tmp:
            script = Path(tmp) / "bot_sample.py"
            script.write_text(source)
            bot = trusted_bot(script)
            try:
                record = play_round(plan, Rules(round_limit_ticks=90), [bot, Stationary()],
                                    teams=("red", "blue"),
                                    on_step=lambda g, held, _: frames.append(
                                        (g.tick, held[0], g.standby.get(0), g.tanks[0].ammo)))
            finally:
                bot.close()
        self.assertEqual(record["forfeits"], {})
        self.assertEqual(record["result"]["states"], ["alive", "alive"])
        self.assertTrue(all(ammo == 8 for _, _, _, ammo in frames))
        self.assertTrue(all(act == IDLE for _, act, state, _ in frames if state))
        self.assertEqual(frames[-1][1:3], (Action(move=1), None))
        return frames

    def test_crashed_process_restarts_at_live_tick(self):
        frames = self.run_process("raise SystemExit(1)")
        self.assertTrue(any(state == "restarting" for _, _, state, _ in frames))

    def test_late_action_is_discarded_and_control_resumes(self):
        frames = self.run_process("sleep(0.22); return dict(move=-1, turn=1, fire=True)")
        self.assertGreaterEqual(sum(state == "timeout" for _, _, state, _ in frames), 3)
        self.assertFalse(any(state == "restarting" for _, _, state, _ in frames))

    def test_valid_response_resets_timeout_and_invalid_counter(self):
        class Intermittent(Stationary):
            def receive(self, request, timeout, tick=None):
                if tick in (0, 1, 3, 4):
                    return None, "invalid_action"
                if tick == 2:
                    return None, "timeout"
                return super().receive(request, timeout, tick)

        plan = RoundPlan(1, open_arena(), 1, 2, (3, 4))
        frames = []
        record = play_round(plan, Rules(round_limit_ticks=6), [Intermittent(), Stationary()],
                            observe=lambda g: frames.append(dict(g.standby)))
        self.assertEqual(record["forfeits"], {})
        self.assertEqual(frames[3], {0: "timeout"})
        self.assertEqual(frames[-1], {})

    def test_score_in_hash_and_legacy_compatibility(self):
        g = scene()
        old = compute_final_hash(g, legacy=True)
        new = compute_final_hash(g)
        g.scores[0] = 1
        self.assertEqual(old, compute_final_hash(g, legacy=True))
        self.assertNotEqual(new, compute_final_hash(g))
