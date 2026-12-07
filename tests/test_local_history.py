import unittest
from contextlib import closing
from pathlib import Path
from sqlite3 import connect
from tempfile import TemporaryDirectory

from tankarena.local_history import LocalHistory, add_kills
from tankarena.local_play import spectator_frame
from tankarena.engine import Game
from tankarena.match import schedule
from tankarena.rules import Rules


class LocalHistoryTests(unittest.TestCase):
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
