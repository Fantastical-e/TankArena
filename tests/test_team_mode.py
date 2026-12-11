from dataclasses import replace
from math import pi
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from tankarena.engine import Game
from tankarena.local_history import LocalHistory, add_friendly_kills, add_kills
from tankarena.local_play import LocalServer, Stationary
from tankarena.local_roster import discover_team_strategies, make_team_roster
from tankarena.maps import ArenaMap
from tankarena.protocol import Action, IDLE
from tankarena.replay import reconstruct_round
from tankarena.rules import PROTOCOL, Rules


class TeamModeTests(unittest.TestCase):
    def test_team_roster_validation_mirror_and_max_six(self):
        root = Path(__file__).resolve().parent.parent / "bots"
        paths = discover_team_strategies(root)
        self.assertEqual(len(paths), 5)

        roster = make_team_roster(paths, "Gemini", 4, "Gemini", 2)
        self.assertEqual(len(roster), 6)
        self.assertEqual(
            [(e["name"], e["model"], e["team"], e["color"]) for e in roster],
            [
                ("Gemini-1号", "Gemini", "red", "#e34849"),
                ("Gemini-2号", "Gemini", "red", "#e34849"),
                ("Gemini-3号", "Gemini", "red", "#e34849"),
                ("Gemini-4号", "Gemini", "red", "#e34849"),
                ("Gemini-1号", "Gemini", "blue", "#387de0"),
                ("Gemini-2号", "Gemini", "blue", "#387de0"),
            ],
        )

        for bad in (
            ("Gemini", 0, "ChatGPT", 2),
            ("Gemini", 3, "ChatGPT", 4),
            ("Gemini", 6, "ChatGPT", 0),
            ("Gemini", True, "ChatGPT", 1),
            ("UnknownBot", 2, "ChatGPT", 2),
        ):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    make_team_roster(paths, *bad)

    def test_engine_team_victory_buffer_and_friendly_fire_physics(self):
        walls = ((0, 0, 320, 0), (320, 0, 320, 160), (320, 160, 0, 160), (0, 160, 0, 0))
        # Red-0 aims right at Blue-2 & Blue-3; Red-1 is safe below
        arena = ArenaMap(4, 2, walls, ((40, 40, 0.0), (40, 120, 0.0), (110, 40, pi), (150, 40, pi)))
        rules = Rules(finish_buffer_ticks=10, round_limit_ticks=300)
        teams = ("red", "red", "blue", "blue")
        game = Game(arena, rules, range(4), 11, teams=teams)

        snap0 = game.snapshot(0)
        self.assertEqual([t["team"] for t in snap0["tanks"]], ["red", "red", "blue", "blue"])

        # Red-0 fires two shots to eliminate both Blue tanks while both Red tanks survive
        for tick in range(60):
            acts = {0: Action(fire=(tick in (0, 2)))}
            game.step(acts)
            if game.reason is not None:
                break
        self.assertEqual(game.reason, "team_victory")
        self.assertEqual([game.scores[i].numerator for i in range(4)], [1, 1, 0, 0])
        self.assertEqual(game.tanks[0].state, "alive")
        self.assertEqual(game.tanks[1].state, "alive")

        # Friendly fire physics: Red-0 shooting Red-1 directly still eliminates Red-1
        arena_ff = ArenaMap(4, 2, walls, ((40, 40, 0.0), (100, 40, 0.0), (260, 120, pi)))
        game_ff = Game(arena_ff, rules, range(3), 12, teams=("red", "red", "blue"))
        events_all = []
        for tick in range(25):
            events_all.extend(game_ff.step({0: Action(fire=(tick == 0))}))
        self.assertEqual(game_ff.tanks[1].state, "eliminated")
        kills = [0, 0, 0]
        ff = [0, 0, 0]
        add_kills(kills, events_all, teams=("red", "red", "blue"))
        add_friendly_kills(ff, events_all, teams=("red", "red", "blue"))
        self.assertEqual(kills, [0, 0, 0])
        self.assertEqual(ff, [1, 0, 0])

    def test_local_round_friendly_fire_attribution_replay_and_db_isolation(self):
        walls = ((0, 0, 320, 0), (320, 0, 320, 160), (320, 160, 0, 160), (0, 160, 0, 0))
        with TemporaryDirectory() as temporary, LocalServer(
            ("127.0.0.1", 0), seed=4399, db_path=Path(temporary) / "arena.sqlite3", trusted_local=True
        ) as server:
            # 1. Create & run 1 normal AI FFA round so we can verify strict DB isolation
            ai_sid = server.create_series("ai")
            ai_live = server.start_round(ai_sid)
            ai_live.rules = replace(ai_live.rules, round_limit_ticks=15)
            idle = Stationary()
            with (
                patch("tankarena.local_play.trusted_bot", return_value=Mock(
                    disconnected=False, send=idle.send, receive=idle.receive, last_latency_ms=0.2
                )),
                patch.object(ai_live.stopped, "wait"),
            ):
                ai_live.run(lambda *_a, **_k: None, server.save_round)

            # 2. Create a 2v2 Red (Gemini) vs Blue (ChatGPT) team series
            team_sid = server.create_series("team", team_config={
                "red_model": "Gemini", "red_count": 2,
                "blue_model": "ChatGPT", "blue_count": 2,
            })
            live = server.start_round(team_sid)
            # Seat 0 (Red-1) shoots Seat 1 (Red-2, friendly fire!) at tick 0, then shoots Seat 2 & 3 (Blue) at ticks 4 & 8
            arena = ArenaMap(4, 2, walls, (
                (40, 40, 0.0), (95, 40, 0.0), (150, 40, pi), (205, 40, pi),
            ))
            live.plan = replace(live.plan, arena=arena)

            seat_idx = {"n": 0}

            def scripted_bot(_path):
                idx = seat_idx["n"]
                seat_idx["n"] += 1
                bot = Mock(disconnected=False, last_latency_ms=0.5)
                bot.send.return_value = None
                if idx == 0:
                    bot.receive.side_effect = lambda req, timeout, tick=None: (
                        {"type": "ready", "protocol": PROTOCOL} if tick is None
                        else {**IDLE.message(tick), "fire": tick in (0, 6, 14)}, None
                    )
                else:
                    bot.receive.side_effect = lambda req, timeout, tick=None: (
                        {"type": "ready", "protocol": PROTOCOL} if tick is None
                        else IDLE.message(tick), None
                    )
                return bot

            with (
                patch("tankarena.local_play.trusted_bot", side_effect=scripted_bot),
                patch.object(live.stopped, "wait"),
            ):
                live.run(lambda *_a, **_k: None, server.save_round)

            # Verify team summary: Red wins strictly +1 point (NOT +2!), Seat 0 gets 2 enemy kills & 1 friendly kill
            tsum = server.history.summary(team_sid)
            self.assertEqual(tsum["mode"], "team")
            self.assertEqual(tsum["team_summary"]["red"]["score"], 1)
            self.assertEqual(tsum["team_summary"]["blue"]["score"], 0)
            self.assertEqual(tsum["team_summary"]["red"]["kills"], 2)
            self.assertEqual(tsum["team_summary"]["red"]["friendly_kills"], 1)
            self.assertEqual(tsum["rounds"][0]["winner_team"], "red")

            elims = tsum["rounds"][0]["eliminations"]
            ff_elims = [e for e in elims if e["is_friendly_fire"]]
            self.assertEqual(len(ff_elims), 1)
            self.assertEqual(ff_elims[0]["cause_tag"], "friendly_fire")
            self.assertEqual(ff_elims[0]["victim_seat"], 1)
            self.assertEqual(ff_elims[0]["killer_seat"], 0)

            # Verify 60fps Replay exact reconstruction & hash verification for team round
            bundle = server.history.get_replay_bundle(team_sid, 1)
            self.assertIsNotNone(bundle)
            teams = tuple(e["team"] for e in bundle["series"]["roster"])
            rebuilt = reconstruct_round(
                bundle["round"]["arena"], bundle["series"]["rules"],
                bundle["round"]["item_seed"], bundle["replay"], teams=teams,
            )
            self.assertTrue(rebuilt["verified"])
            self.assertEqual(rebuilt["reason"], "team_victory")

            # Verify STRICT Leaderboard & Analytics Isolation
            an_ai = server.history.analytics(mode="ai")
            self.assertEqual(an_ai["overview"]["series_count"], 1)
            self.assertEqual(an_ai["overview"]["round_count"], 1)
            self.assertIsNone(an_ai["team_analytics"])

            an_personal_all = server.history.analytics(mode=None)
            self.assertEqual(an_personal_all["overview"]["series_count"], 1)
            self.assertEqual(an_personal_all["overview"]["round_count"], 1)
            self.assertIsNone(an_personal_all["team_analytics"])

            an_team = server.history.analytics(mode="team")
            self.assertEqual(an_team["overview"]["series_count"], 1)
            self.assertEqual(an_team["overview"]["round_count"], 1)
            ta = an_team["team_analytics"]
            self.assertIsNotNone(ta)
            self.assertEqual(ta["overview"]["red_wins"], 1)
            self.assertEqual(ta["overview"]["friendly_kills"], 1)
            self.assertEqual(ta["overview"]["enemy_kills"], 2)
            self.assertEqual(len(ta["recent_ff_cases"]), 1)
            by_model = {m["model"]: m for m in ta["models"]}
            self.assertEqual(by_model["Gemini"]["team_wins"], 1)
            self.assertEqual(by_model["Gemini"]["friendly_kills"], 1)
            self.assertEqual(by_model["Gemini"]["enemy_kills"], 2)
            self.assertEqual(by_model["ChatGPT"]["team_wins"], 0)
            self.assertEqual(by_model["ChatGPT"]["deaths"], 2)

            # Verify archive formatting & synchronized deletion
            page = server.history.list_series_page(mode="team")
            self.assertEqual(page["total"], 1)
            self.assertEqual(page["items"][0]["team_matchup"], "红 2×Gemini vs 蓝 2×ChatGPT")
            self.assertTrue(server.delete_series(team_sid))
            self.assertEqual(server.history.analytics(mode="team")["overview"]["round_count"], 0)
            self.assertEqual(server.history.analytics(mode="ai")["overview"]["round_count"], 1)

    def test_live_team_match_smoke_all_five_bots_zero_forfeits(self):
        with TemporaryDirectory() as temporary, LocalServer(
            ("127.0.0.1", 0), seed=4399, db_path=Path(temporary) / "arena.sqlite3", trusted_local=True
        ) as server:
            matchups = (
                {"red_model": "Gemini", "red_count": 2, "blue_model": "ChatGPT", "blue_count": 2},
                {"red_model": "Claude", "red_count": 2, "blue_model": "DeepSeek", "blue_count": 2},
                {"red_model": "MiniMax", "red_count": 2, "blue_model": "Gemini", "blue_count": 1},
            )
            for cfg in matchups:
                sid = server.create_series("team", team_config=cfg)
                live = server.start_round(sid)
                live.rules = replace(live.rules, round_limit_ticks=90)
                with patch.object(live.stopped, "wait"):
                    live.run(lambda *_a, **_k: None, server.save_round)
                summary = server.history.summary(sid)
                self.assertEqual(len(summary["rounds"]), 1)
                for ent in summary["rounds"][0]["entrants"]:
                    self.assertIsNone(ent["forfeit"], (cfg, ent))


if __name__ == "__main__":
    unittest.main()
