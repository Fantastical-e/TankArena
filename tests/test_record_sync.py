"""Offline tests for sharing match archives between machines."""

from dataclasses import replace
import gzip
import json
from pathlib import Path
import tempfile
import unittest
import subprocess
from unittest.mock import patch

from tankarena.local_history import LocalHistory
from tankarena.match import plan_round
from tankarena.record_sync import Archive, read_series, series_key, sync_records
from tankarena.rules import Rules


class RecordSyncTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.repo = self.root / "remote.git"
        subprocess.run(["git", "init", "--bare", "-q", str(self.repo)], check=True)
        tree = self.git("mktree")
        commit = self.git("commit-tree", tree, "-m", "Start")
        self.git("update-ref", "refs/heads/records", commit)
        self.enterContext(patch("tankarena.record_sync.REPO", str(self.repo)))
        self.mac = LocalHistory(self.root / "mac.db")
        self.pc = LocalHistory(self.root / "pc.db")
        self.plan = plan_round(4399, 2, 1, set())

    def git(self, *args):
        return subprocess.check_output(["git", "--git-dir", str(self.repo), "-c", "user.name=Test",
                                        "-c", "user.email=test@example.org", *args], input=b"").decode().strip()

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
        self.assertEqual(sync_records(self.mac)["uploaded"], 1)
        result = sync_records(self.pc)
        self.assertEqual((result["uploaded"], result["downloaded"]), (1, 1))
        self.play(self.pc, "two", 2)
        sync_records(self.pc)
        self.assertEqual(sync_records(self.mac)["downloaded"], 2)
        again = sync_records(self.mac)
        self.assertEqual((again["uploaded"], again["downloaded"], again["rounds"]), (0, 0, 3))
        self.assertTrue(again["unchanged"])
        self.assertFalse((self.root / "sync-backups").exists())

    def test_conflict_does_not_overwrite(self):
        self.play(self.mac, "one")
        sync_records(self.mac)
        sync_records(self.pc)
        with self.pc.connection() as db:
            db.execute("UPDATE rounds SET duration_ticks=99")
        with self.assertRaisesRegex(ValueError, "冲突"):
            sync_records(self.pc)
        with self.pc.connection() as db:
            self.assertEqual(db.execute("SELECT duration_ticks FROM rounds").fetchone()[0], 99)
        self.assertEqual(sync_records(self.mac)["uploaded"], 0)

    def test_deletion_wins_against_offline_copy_and_continuation(self):
        self.play(self.mac, "one")
        self.play(self.mac, "kept")
        sync_records(self.mac)
        sync_records(self.pc)
        self.play(self.pc, "one", 2)
        self.mac.delete_series("one")
        self.assertEqual(self.mac.sync_status()["pending"], 1)
        self.assertEqual(sync_records(self.mac)["published"], 1)
        self.assertEqual(self.mac.sync_status()["pending"], 0)
        result = sync_records(self.pc)
        self.assertEqual((result["removed"], result["uploaded"], result["rounds"]), (1, 0, 1))
        self.assertIsNone(self.pc.lookup("one"))
        self.assertTrue(sync_records(self.pc)["unchanged"])
        paths = self.git("ls-tree", "-r", "--name-only", "records").splitlines()
        self.assertEqual(len(paths), 2)
        self.assertTrue(any(p.endswith("/deleted") for p in paths))

    def test_only_new_round_and_settlement(self):
        self.play(self.mac, "one")
        first = sync_records(self.mac)
        sync_records(self.pc)
        self.play(self.mac, "one", 2)
        second = sync_records(self.mac)
        delta = self.git("diff", "--name-only", first["commit"], second["commit"]).splitlines()
        self.assertEqual(len(delta), 1)
        self.assertTrue(delta[0].endswith("/2.json.gz"))
        self.mac.settle("one")
        third = sync_records(self.mac)
        self.assertTrue(self.git("diff", "--name-only", second["commit"], third["commit"]).endswith("/settled"))
        self.assertEqual(sync_records(self.pc)["downloaded"], 1)
        self.assertEqual(self.mac.lookup("one"), self.pc.lookup("one"))
        with patch("tankarena.record_sync.read_series", side_effect=AssertionError):
            self.assertTrue(sync_records(self.pc)["unchanged"])

    def test_push_failure_keeps_pending_deletion_and_rolls_back_import(self):
        self.play(self.mac, "one")
        sync_records(self.mac)
        sync_records(self.pc)
        self.pc.delete_series("one")
        self.play(self.mac, "two")
        sync_records(self.mac)
        with patch("tankarena.record_sync.Archive.publish", side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                sync_records(self.pc)
        self.assertIsNone(self.pc.lookup("two"))
        self.assertEqual(self.pc.sync_status()["pending"], 1)
        self.assertEqual(sync_records(self.pc)["published"], 1)
        self.assertEqual(sync_records(self.mac)["removed"], 1)

    def test_concurrent_push_requires_retry_without_losing_either_side(self):
        self.play(self.mac, "mac")
        self.play(self.pc, "pc")
        original = Archive.publish

        def race(archive, count):
            with patch.object(Archive, "publish", original):
                sync_records(self.pc)
            original(archive, count)

        with patch.object(Archive, "publish", race):
            with self.assertRaisesRegex(RuntimeError, "push"):
                sync_records(self.mac)
        result = sync_records(self.mac)
        self.assertEqual((result["uploaded"], result["downloaded"], result["rounds"]), (1, 1, 2))
        self.assertEqual(sync_records(self.pc)["rounds"], 2)

    def test_legacy_bundle_stays_intact_until_deleted(self):
        self.play(self.mac, "legacy")
        self.play(self.mac, "legacy", 2)
        with self.mac.connection() as db:
            raw = json.dumps(read_series(db, "legacy")).encode()
        work = self.root / "work"
        work.mkdir()
        archive = Archive(self.root / "old.git", work)
        archive.checkout([])
        name = f"records-v1/{series_key('legacy')}.json.gz"
        archive.write(name, gzip.compress(raw))
        archive.publish(2)
        original = self.git("rev-parse", "records:" + name)
        self.assertEqual(sync_records(self.pc)["downloaded"], 2)
        self.play(self.pc, "legacy", 3)
        self.assertEqual(sync_records(self.pc)["uploaded"], 1)
        self.assertEqual(self.git("rev-parse", "records:" + name), original)
        self.assertEqual(sync_records(self.mac)["downloaded"], 1)
        self.mac.delete_series("legacy")
        sync_records(self.mac)
        self.assertEqual(sync_records(self.pc)["rounds"], 0)
        self.assertEqual(self.git("ls-tree", "-r", "--name-only", "records"),
                         f"records-v2/{series_key('legacy')}/deleted")
