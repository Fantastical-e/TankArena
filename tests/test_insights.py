"""Analytics invariants using public fixtures and synthetic records only."""
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from tankarena.insights import AXES, Insights, styles
from tankarena.local_history import LocalHistory, pack
from tankarena.telemetry import Telemetry, runtime_label
from tests.test_public_referee import SlowSeat, sample_round, scene


def entry(seat, shots=8, state="eliminated"):
    return dict(seat=seat, key=str(seat), shots=shots, state=state, score=int(state == "alive"))


def elimination(tick, victim, owner, weapon="bullet"):
    hit = dict(tick=tick, victim_seat=victim, killer_seat=owner, weapon=weapon, bounces=2,
               is_self_kill=victim == owner, victim_ammo=3, victim_item=None,
               shooter_dist=130, shield_pierced=False)
    return hit, str(victim), str(owner) if owner != victim and owner is not None else None


class InsightsTests(TestCase):
    def setUp(self):
        self.i = Insights()
        self.rr = dict(series_id="s", number=1, duration_ticks=100)

    def add(self, entries, events):
        self.i.add_round(self.rr, entries, events, 60, True, False)

    def test_ordinary_shots_exclude_other_weapons_and_incomplete_rounds(self):
        self.add([entry(0, state="alive"), entry(1), entry(2)],
                 [elimination(2, 1, 0, "laser"), elimination(5, 2, 0)])
        self.add([entry(0, 4, "alive"), entry(1, state="alive")], [])
        self.add([entry(0, 90, "alive"), entry(1)], [])
        self.add([entry(0, None, "alive"), entry(1)], [elimination(5, 1, 0)])
        row = self.i.metrics("0", Counter())
        self.assertEqual((row["matched_rounds"], row["shots_per_kill"], row["bullet_kills"]), (2, 12, 1))
        self.assertEqual(row["bank_pct"], 100)
        self.assertEqual(self.i.clips["单局多杀"][0][2], 5)
        self.assertIsNone(row["hit_pct"])

    def test_simultaneous_exits_and_delayed_buffer_hit(self):
        self.add([entry(0), entry(1), entry(2)],
                 [elimination(40, 0, 1), elimination(40, 1, 0), elimination(99, 2, 0)])
        self.assertNotIn(2, self.i.stages["2"])
        self.assertEqual(self.i.stages["2"][1]["deaths"], 1)
        self.assertEqual(self.i.counts["0"]["posthumous"], 1)
        self.assertNotIn(1, self.i.stages["0"])
        self.assertEqual(self.i.counts["2"]["buffers"], 1)
        self.assertEqual(self.i.counts["2"]["buffer_hit"], 1)
        self.assertEqual(self.i.metrics("2", Counter())["buffer_rate"], 0)

    def test_last_tick_and_administrative_exit(self):
        self.add([entry(0, state="alive"), entry(1, state="forfeit")], [elimination(99, 1, None, "forfeit")])
        self.assertNotIn(1, self.i.stages["0"])
        self.assertFalse(self.i.counts["0"]["buffers"])
        self.assertFalse(self.i.counts["1"]["lost"])
        self.assertFalse(self.i.clips)

    def test_style_ties_and_missing_values(self):
        rows = [dict.fromkeys(AXES, None) | dict(key=str(i), rpm=x, stat_rounds=6)
                for i, x in enumerate((0, 1, 1, 3, None))]
        radar = styles(rows)
        self.assertEqual([radar[str(i)]["rpm"] for i in range(5)], [0, 50, 50, 100, None])
        self.assertEqual(rows[3]["tags"], [AXES["rpm"]])
        self.assertIsNone(styles(rows[:2])["0"]["rpm"])

    def test_timeout_recovery_filters_and_legacy_coverage(self):
        original = SlowSeat.receive

        def answer(bot, request, timeout, tick=None):
            if tick in (1, 2, 3):
                return original(bot, request, timeout, tick)
            return super(SlowSeat, bot).receive(request, timeout, tick)

        with TemporaryDirectory() as tmp, LocalHistory(Path(tmp) / "arena.db") as h:
            with patch.object(SlowSeat, "receive", answer):
                sample_round(h)
            full = h.analytics(items="on", environment=runtime_label())
            self.assertEqual(full["leaderboard"], h.analytics(compact=True)["leaderboard"])
            row = next(r for r in full["leaderboard"] if r["key"] == "A")
            self.assertEqual((row["episodes"], row["resumes"], row["requests"]), (1, 1, 10))
            self.assertEqual((row["timeout_rate"], row["recovery_avg"]), (3000, .05))
            self.assertEqual(full["insights"]["engine"]["steps"], 10)
            self.assertAlmostEqual(sum(full["insights"]["cells"]["A"].values()), 10 / 60)
            self.assertAlmostEqual(sum(v["seconds"] for v in full["insights"]["regions"]["A"].values()), 10 / 60)
            for filters in [dict(items="off"), dict(environment="未记录"), dict(date_from="2999-01-01"),
                            dict(date_to="1999-12-31")]:
                self.assertFalse(h.analytics(**filters)["leaderboard"])
            with h.connection() as db:
                db.execute("UPDATE round_stats SET powerup_json='{}'")
            old = h.analytics()["leaderboard"][0]
            self.assertIsNone(old["full_pct"])
            self.assertIsNone(old["restarts"])
            self.assertIsNone(old["timeout_rate"])

    def test_single_activation_multiple_targets_and_legacy_yield(self):
        game = scene()
        items = [{"burst": dict(p=1, u=1, k=2)}]
        metrics = Telemetry(items, None)
        metrics.event(dict(kind="pickup", id=2, tick=5, seat=0), game)
        metrics.event(dict(kind="used", item="burst", tick=35, seat=0), game)
        metrics.event(dict(kind="burst_exploded", id=4, seat=0, cause="manual"), game)
        for seat in (1, 2):
            metrics.event(dict(kind="shot", id=seat + 4, projectile="frag", seat=0), game)
            game.mark_hits([seat], 0, "frag", shot_id=seat + 4)
            metrics.kill(game, seat, 0, "burst", "frag", 0, [game.hits[seat][0][1]])
        with TemporaryDirectory() as tmp, LocalHistory(Path(tmp) / "arena.db") as h:
            sample_round(h)
            with h.connection() as db:
                db.execute("UPDATE round_stats SET powerup_json=? WHERE seat=0", (pack(items[0]),))
                db.execute("UPDATE round_stats SET powerup_json=? WHERE seat=1",
                           (pack({"burst": dict(p=2, u=1, k=0)}),))
            roi = h.analytics()["powerup_roi"]
            slot = roi["A"]["items"]["burst"]
            self.assertEqual((slot["effective"], slot["multi"], slot["yield"]), (1, 1, 2))
            self.assertEqual((slot["delay"], slot["manual"]), (.5, 1))
            total = roi["__ALL__"]["items"]["burst"]
            self.assertEqual((total["tracked"], total["effective"], total["used"]), (1, 1, 2))

    def test_unique_enemy_hits_ignore_self_and_team(self):
        game = scene()
        metrics = Telemetry([{}, {}, {}], ["red", "red", "blue"])
        metrics.before(game)
        game.mark_hits([0, 1], 0, "bullet", shot_id=1)
        game.mark_hits([0, 1], 2, "bullet", shot_id=2)
        game.mark_hits([2], 0, "laser")
        metrics.after(game)
        self.assertEqual([m["hit"] for m in metrics.extra], [0, 0, 1])

    def test_live_shield_and_guided_contacts(self):
        from tankarena.engine import Box, Projectile
        from tankarena.protocol import Action

        game = scene()
        items = [{"shield": {}}, {}, {}]
        metrics = Telemetry(items, None)
        game.boxes = [Box(20, "shield", 40, 40, 100)]
        game.projectiles = [Projectile(21, 2, "bullet", 58, 40, -360, 0, 30)]
        metrics.before(game)
        game.step({0: Action(fire=True)})
        metrics.after(game)
        for event in game.events:
            metrics.event(event, game)
        self.assertEqual(items[0]["shield"]["effective"], 1)
        self.assertEqual(metrics.extra[2]["hit"], 1)
        self.assertEqual(game.tanks[0].state, "alive")
        items[0]["guided"] = {}
        game.boxes = [Box(22, "guided", 40, 40, 100)]
        for _ in range(150):
            for event in game.step({0: Action(fire=game.tick == 10)}):
                metrics.event(event, game)
            if game.reason:
                break
        self.assertEqual(items[0]["guided"]["delay"], .15)
        self.assertFalse(metrics.guided)

    def test_bounded_windows_and_highlights(self):
        for i in range(60):
            self.rr["number"] = i + 1
            self.add([entry(0), entry(1, state="alive")], [elimination(4, 0, 0)])
            self.i.add_stats("0", Counter(survival_ticks=60, shots_fired=1, self_kills=int(i >= 40)), {}, 60)
        data = self.i.export()
        self.assertEqual(len(data["clips"]["自伤出局"]), 12)
        self.assertEqual(data["clips"]["自伤出局"][0][1], 60)
        self.assertEqual([v[-1] for v in data["trends"]["0"].values()], [10, 20, 20])
