"""Offline tests for sharing match archives between machines."""

from dataclasses import replace
from pathlib import Path
import tempfile
import unittest

from tankarena.local_history import LocalHistory
from tankarena.match import plan_round
from tankarena.record_sync import merge_archive
from tankarena.rules import Rules


class RecordSyncTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.mac = LocalHistory(self.root / "mac.db")
        self.pc = LocalHistory(self.root / "pc.db")
        self.plan = plan_round(4399, 2, 1, set())

    def play(self, history, sid, number=1):
        if number == 1:
            history.create(sid, "ai", 1, "local", "0.17", Rules().public(),
                           [{"name": name, "kind": "ai"} for name in ("A", "B")])
        record = {"result": {"tick": 90, "reason": "last_survivor",
                             "scores": [[1, 1], [0, 1]], "states": ["alive", "eliminated"]},
                  "forfeits": {}}
        history.save_round(sid, replace(self.plan, number=number), record, [], [1, 0])

    def test_union_and_repeat(self):
        self.play(self.mac, "one")
        self.play(self.pc, "two")
        self.assertEqual(merge_archive(self.mac, self.root)["uploaded"], 1)
        result = merge_archive(self.pc, self.root)
        self.assertEqual((result["uploaded"], result["downloaded"]), (1, 1))
        self.play(self.pc, "two", 2)
        merge_archive(self.pc, self.root)
        self.assertEqual(merge_archive(self.mac, self.root)["downloaded"], 2)
        again = merge_archive(self.mac, self.root)
        self.assertEqual((again["uploaded"], again["downloaded"], again["rounds"]), (0, 0, 3))
        self.assertTrue((self.root / "sync-backups" / again["backup"]).is_file())

    def test_conflict_does_not_overwrite(self):
        self.play(self.mac, "one")
        merge_archive(self.mac, self.root)
        merge_archive(self.pc, self.root)
        with self.pc.connection() as db:
            db.execute("UPDATE rounds SET duration_ticks=99")
        with self.assertRaisesRegex(ValueError, "冲突"):
            merge_archive(self.pc, self.root)
        with self.pc.connection() as db:
            self.assertEqual(db.execute("SELECT duration_ticks FROM rounds").fetchone()[0], 99)
        self.assertEqual(merge_archive(self.mac, self.root)["uploaded"], 0)
