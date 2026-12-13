"""Tests for standings, sample isolation and drill-downs using disposable databases."""

from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from tankarena.local_history import LocalHistory
from tankarena.local_roster import strategy_stats
from tankarena.match import plan_round
from tankarena.rules import Rules
from tankarena.standings import challenge_summary, personal_summary, score_history, solo_challenges, team_series


def lineup(version="aaaa1111"):
    return [
        {"kind": "ai", "controller": "strategy", "name": name, "sha8": sha}
        for name, sha in [("Alpha", version), ("Beta", "bbbb2222"), ("Gamma", "cccc3333")]
    ]


class StandingsTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.history = LocalHistory(self.root / "history.db")
        self.addCleanup(self.history.close)
        self.plan = plan_round(4399, 3, 1, set())

    def series(self, sid, roster, winners, ruleset="0.17"):
        self.history.create(sid, "ai", 1, "local", ruleset, Rules().public(), roster)
        for number, winner in enumerate(winners, 1):
            order = [winner] + [seat for seat in range(3) if seat != winner]
            stats = [{
                "seat": i, "bot_name": entry["name"], "bot_sha": entry.get("sha8"),
                "placement": order.index(i) + 1, "survival_ticks": 60 - order.index(i),
                "boxes_picked": int(winner == i), "decisions": 2, "latency_avg_ms": 2.2,
            } for i, entry in enumerate(roster)]
            record = {
                "result": {"tick": 60, "reason": "last_survivor",
                           "scores": [[int(i == winner), 1] for i in range(3)],
                           "states": ["alive" if i == winner else "eliminated" for i in range(3)]},
                "forfeits": {},
            }
            elims = [{
                "tick": 60 - order.index(i), "victim_seat": i, "victim_name": roster[i]["name"],
                "killer_seat": winner, "killer_name": roster[winner]["name"], "weapon": "bullet",
                "death_x": 40, "death_y": 40, "cell_degree": 2, "terrain_tag": "corridor",
                "cause_tag": "direct_duel",
            } for i in order[:0:-1]]
            self.history.save_round(
                sid, replace(self.plan, number=number), record, [], [2 * int(i == winner) for i in range(3)],
                eliminations=elims, round_stats=stats,
            )

    def test_lineup_matches_rule_and_every_version_across_seat_changes(self):
        self.series("old-rule", lineup(), [1], ruleset="0.16")
        self.series("first", lineup(), [0])
        self.series("old-version", lineup("old00000"), [1])
        self.series("swapped", lineup()[::-1], [2])
        self.series("unplayed", lineup("other000"), [])
        stationary = lineup()
        stationary[1]["controller"] = "stationary"
        self.series("practice", stationary, [1])
        an = self.history.analytics(mode="ai", scope="lineup")
        self.assertEqual(an["overview"]["round_count"], 2)
        self.assertEqual([s["id"] for s in an["recent_series"]], ["swapped", "first"])
        self.assertEqual(an["leaderboard"][0]["wins"], 2)
        self.assertEqual(an["standings"]["best_streak"]["Alpha"], 2)
        self.assertEqual(an["elo_history"]["points"]["Alpha"], [1, 2])
        self.assertEqual(an["standings"]["pairs"]["Alpha"]["Beta"]["ahead"], 2)
        self.assertEqual(an["overview"]["elimination_count"], 4)
        all_versions = self.history.analytics(group_by="version")
        self.assertEqual(all_versions["overview"]["round_count"], 4)
        self.assertEqual(all_versions["matrix"]["Beta@bbbb2222"]["Alpha@old00000"]["total"], 1)

    def test_unknown_version_and_empty_results(self):
        self.assertEqual(self.history.analytics(scope="lineup")["standings"]["recent"], [])
        roster = lineup()
        del roster[0]["sha8"]
        self.series("a", roster, [0])
        self.series("b", roster, [1])
        result = self.history.analytics(mode="ai", scope="lineup")
        self.assertTrue(result["overview"]["unverified_lineup"])
        self.assertEqual(result["overview"]["round_count"], 1)
        self.assertEqual(result["leaderboard"][0]["name"], "Beta")

    def test_last_twenty_cuts_through_series_without_leaking_stats(self):
        self.series("one", lineup(), [0, 0] + [1] * 20)
        an = self.history.analytics(mode="ai", scope="20")
        self.assertEqual(an["overview"]["stat_rounds"], 20)
        self.assertEqual(an["overview"]["elimination_count"], 40)
        self.assertEqual(an["standings"]["recent"][0]["number"], 3)
        self.assertEqual(an["standings"]["pairs"]["Beta"]["Alpha"]["final_wins"], 20)
        self.assertEqual(an["powerup_roi"]["Alpha"]["with_box_rounds"], 0)
        self.assertNotIn("Alpha", an["matrix"])
        self.assertEqual(an["leaderboard"][0]["decisions"], 40)
        self.assertEqual(an["elo_history"]["points"]["Alpha"][-1], 0)
        self.assertEqual(an["elo_history"]["form"]["Beta"][-1], 100)
        self.assertEqual(an["recent_series"][0]["included"], 20)

    def test_ties_no_rank_and_non_overlapping_version_histories(self):
        def game(a, b, ranks):
            return {"entries": [{"key": k, "rank": rank, "score": 0} for k, rank in zip([a, b], ranks)],
                    "tracked": False, "final": False}

        an = personal_summary([game("a", "b", [1, 1]), game("a", "b", [None, None]), game("a2", "b", [2, 1])])
        self.assertNotIn("a2", an["pairs"]["a"])
        pair = an["pairs"]["a"]["b"]
        self.assertEqual((pair["rounds"], pair["ranked"], pair["ties"], pair["ahead"]), (2, 1, 1, 0))
        self.assertEqual(an["placements"]["a"], {1: 1})
        self.assertEqual(an["best_streak"]["a"], 0)

    def test_form_counts_appearances_before_downsampling(self):
        games = [{"entries": [{"key": "a", "score": int(i == 1)}]} for i in range(1, 12)]
        games.insert(1, {"entries": [{"key": "b", "score": 1}]})
        sampled = score_history(games, ["#1", "#2", "#11", "#12"])
        self.assertEqual(sampled["points"]["b"], [None, 1, 1, 1])
        self.assertEqual(sampled["form"]["a"], [100, 100, 10, 0])

    def test_challenges_merge_colors_distinguish_opponents_and_ignore_mirror_duels(self):
        a = [{"key": "a", "friendly_kills": 0}]
        b = [{"key": "b", "friendly_kills": 1}]
        c = [{"key": "c", "friendly_kills": 0}]
        games = [
            (a, b * 5, "red"), (b * 5, a, "blue"), (b * 5, a, None), (a, c * 5, "blue"),
            (a, b * 3, "blue"), (a, b, "red"), (a, a, "blue"), (a * 2, b * 2, "red"),
        ]
        attempts = [x for red, blue, win in games for x in solo_challenges(red, blue, win, {})]
        groups = {(r["model"], r["opponent"], r["count"]): r for r in challenge_summary(attempts)}
        self.assertEqual(len(groups), 5)
        row = groups["a", "b", 5]
        self.assertEqual((row["win"], row["draw"], row["loss"], row["opponent_friendly_kills"]), (2, 1, 0, 15))
        self.assertEqual(groups["b", "a", 1]["loss"], 1)

    def test_equal_size_teams_keep_separate_lineups_and_recent_rounds(self):
        game = {"red": "Alpha", "red_count": 3, "blue": "Beta", "blue_count": 3, "winner": "blue"}
        games = [dict(game, number=i) for i in range(1, 12)]
        games.extend([dict(game, number=12, winner=None), dict(game, blue="Gamma", winner="red")])
        first, second = team_series(games)
        self.assertEqual((first["blue_wins"], first["draws"], first["rounds"]), (11, 1, 12))
        self.assertEqual([r["number"] for r in first["recent"]], list(range(3, 13)))
        self.assertEqual((second["blue"], second["red_wins"]), ("Gamma", 1))

    def test_source_counts_never_execute_the_strategy(self):
        test_file = self.root / "bot_sample.py"
        test_file.write_text("raise RuntimeError()\nclass A:\n def fn(self):\n  if True: pass\n", encoding="utf-8")
        row, = strategy_stats([test_file])
        self.assertEqual((row["lines"], row["branches"], row["classes"], row["functions"]), (4, 1, 1, 1))
        test_file.write_text("def bad(", encoding="utf-8")
        self.assertNotIn("functions", strategy_stats([test_file])[0])
