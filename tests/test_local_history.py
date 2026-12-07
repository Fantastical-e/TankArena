import unittest
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from sqlite3 import connect
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from tankarena import __version__
from tankarena.local_history import LocalHistory, add_kills
from tankarena.local_play import NAMES, Keyboard, LocalServer, Stationary, spectator_frame
from tankarena.engine import Game
from tankarena.maps import ArenaMap
from tankarena.match import schedule
from tankarena.protocol import IDLE
from tankarena.rules import PROTOCOL, RULESET, Rules


class LocalHistoryTests(unittest.TestCase):
    def test_practice_turn_controls_grant_and_inactive_controllers(self):
        keyboard = Keyboard()
        keyboard.begin(2)
        keyboard.grant(1, "mine")
        self.assertIsNone(keyboard.take_grant())
        keyboard.grant(2, "guided")
        self.assertEqual(keyboard.take_grant(), "guided")
        self.assertIsNone(keyboard.take_grant())
        keyboard.update(2, {"KeyK", "ArrowUp", "ArrowLeft"})
        keyboard.update(2, {"ArrowUp", "ArrowLeft"})
        action, _ = keyboard.receive(None, 0, 10)
        self.assertEqual((action["use_item"], action["missile_move"], action["missile_turn"]), (True, 1, -1))
        action, _ = keyboard.receive(None, 0, 11)
        self.assertFalse(action["use_item"])
        self.assertEqual(Stationary().receive(None, 0, 11), (IDLE.message(11), None))

    def test_selected_keyboard_shot_scores_and_persists_kills_in_that_seat(self):
        with TemporaryDirectory() as temporary, LocalServer(
            ("127.0.0.1", 0), seed=4399, db_path=Path(temporary) / "arena.sqlite3"
        ) as server:
            series_id = server.create_series("human", 2)
            live = server.start_round(series_id)
            walls = ((0, 0, 160, 0), (160, 0, 160, 80), (160, 80, 0, 80), (0, 80, 0, 0))
            arena = ArenaMap(2, 1, walls, ((84, 40, 0), (84, 40, 0), (40, 40, 0), (84, 40, 0)))
            live.plan = replace(live.plan, arena=arena)

            def idle_bot(_path):
                bot = Mock(disconnected=False)
                bot.send.return_value = None
                bot.receive.side_effect = lambda request, timeout, tick=None: (
                    {"type": "ready", "protocol": PROTOCOL} if tick is None else IDLE.message(tick), None
                )
                return bot

            packets = {}

            def send(kind, **packet):
                packets[kind] = packet
                if kind == "round":
                    live.keyboard.update(live.plan.number, {"KeyJ"})

            with patch("tankarena.local_play.trusted_bot", side_effect=idle_bot) as launch:
                live.run(send, server.save_round)
            self.assertEqual(launch.call_count, 0)
            self.assertEqual(packets["round"]["player_seat"], 2)
            self.assertEqual(packets["round_end"]["frame"]["ammo"], [None, None, 4, None])
            player = server.history.summary(series_id)["ranking"][0]
            self.assertEqual((player["seat"], player["score"], player["kills"]), (2, 1, 3))
            self.assertEqual(server.start_round(series_id).player_seat, 2)

    def test_previous_roster_with_a_player_at_seat_zero_can_resume(self):
        with TemporaryDirectory() as temporary, LocalServer(
            ("127.0.0.1", 0), seed=4399, db_path=Path(temporary) / "arena.sqlite3"
        ) as server:
            roster = [{"name": "玩家", "kind": "human", "source": "keyboard"}]
            roster.extend({"name": name, "kind": "ai"} for name in NAMES[1:])
            server.history.create("legacy", "human", 4399, __version__, RULESET, Rules().public(), roster)
            legacy = server.start_round("legacy")
            self.assertEqual(legacy.player_seat, 0)
            self.assertFalse(legacy.practice)

    def test_local_player_seat_persists_across_rounds_and_keeps_replaced_ai(self):
        with TemporaryDirectory() as temporary, LocalServer(
            ("127.0.0.1", 0), seed=4399, db_path=Path(temporary) / "arena.sqlite3"
        ) as server:
            for invalid in (None, True, -1, 4, "2", 2.0):
                with self.assertRaises(ValueError):
                    server.create_series("human", invalid)
            self.assertIsNone(server.start_round(server.create_series("ai")).keyboard)
            server.release_round(server.active)
            for seat, name in enumerate(NAMES):
                with self.subTest(seat=seat):
                    series_id = server.create_series("human", seat)
                    first = server.start_round(series_id)
                    self.assertEqual(first.player_seat, seat)
                    self.assertIsNotNone(first.keyboard)
                    self.assertTrue(first.practice)
                    entry = server.history.lookup(series_id)["roster"][seat]
                    self.assertEqual((entry["name"], entry["kind"], entry["source"]), (name, "human", "keyboard"))
                    self.assertEqual((entry["replaces"]["name"], entry["replaces"]["kind"]), (name, "ai"))
                    scores = [[int(i == seat), 1] for i in range(len(NAMES))]
                    states = ["alive" if i == seat else "eliminated" for i in range(len(NAMES))]
                    record = {"result": {"tick": 30, "reason": "last_survivor", "scores": scores,
                                         "states": states}, "forfeits": {}}
                    summary = server.save_round(first, record, [], [score[0] for score in scores])
                    self.assertTrue(summary["practice"])
                    self.assertEqual((summary["ranking"][0]["seat"], summary["ranking"][0]["kills"]), (seat, 1))
                    second = server.start_round(series_id)
                    self.assertEqual((second.plan.number, second.player_seat), (2, seat))
                    server.release_round(second)
            recent = server.history.list_series()[0]
            self.assertEqual((recent["player"], recent["completed_rounds"], recent["practice"]), ("紫车", 1, True))

    def test_committed_rounds_rank_and_export_raw_events(self):
        with TemporaryDirectory() as temporary:
            history = LocalHistory(Path(temporary) / "arena.sqlite3")
            roster = [{"name": name, "kind": "ai"} for name in ("A", "B")]
            history.create("series", "ai", 4399, "1", "1", Rules().public(), roster)
            plan = next(schedule(4399, 2, 1))
            events = [{"tick": 2, "kind": "eliminated", "seat": 0,
                       "hits": [{"owner_id": 1}, {"owner_id": 1}]}]
            kills = [0, 0]
            add_kills(kills, events)
            record = {"result": {"tick": 3, "reason": "last_survivor",
                                 "scores": [[0, 1], [1, 1]], "states": ["eliminated", "alive"]},
                      "forfeits": {}}
            history.save_round("series", plan, record, events, kills)
            history.settle("series")
            summary = history.summary("series")
            self.assertIsNotNone(summary["settled_at"])
            self.assertEqual([(row["seat"], row["rank"], row["score"], row["kills"])
                              for row in summary["ranking"]], [(1, 1, 1, 1), (0, 2, 0, 0)])
            self.assertEqual(summary["rounds"][0]["map_seed"], str(plan.map_seed))
            export = Path(temporary) / "export.sqlite3"
            export.write_bytes(history.export())
            with closing(connect(export)) as db:
                self.assertEqual(db.execute("SELECT tick, kind FROM events").fetchall(), [(2, "eliminated")])

    def test_public_ammo_hud_does_not_change_strategy_observations(self):
        plan = next(schedule(42, 2, 1))
        game = Game(plan.arena, Rules(), range(2), plan.item_seed)
        game.tanks[0].ammo = 3
        self.assertEqual(spectator_frame(game)["ammo"], [3, 5])
        self.assertNotIn("ammo", game.snapshot(1))
        self.assertNotIn("ammo", game.snapshot(1)["tanks"][0])

    def test_self_and_multi_attacker_hits_do_not_get_a_kill(self):
        kills = [0, 0, 0]
        add_kills(kills, [
            {"kind": "eliminated", "seat": 0, "hits": [{"owner_id": 0}]},
            {"kind": "eliminated", "seat": 2, "hits": [{"owner_id": 0}, {"owner_id": 1}]},
            {"kind": "forfeit", "seat": 1},
        ])
        self.assertEqual(kills, [0, 0, 0])
