"""Offline laboratory tests. No external Git server or strategy processes."""

from http.client import HTTPConnection
import json
from pathlib import Path
import sqlite3
import subprocess
import tempfile
from threading import Thread
import unittest
from unittest.mock import patch

from tankarena.lab import fixtures, run_cases, seat
from tankarena.local_history import LocalHistory
from tankarena.local_play import LocalServer
from tankarena.match import plan_round
from tankarena.record_sync import sync_records
from tankarena.rules import Rules


def outcome():
    return {"result": {"tick": 90, "reason": "last_survivor", "scores": [[1, 1], [0, 1]],
                       "states": ["alive", "eliminated"]}, "forfeits": {},
            "replay": {"action_blob": b"mock", "ticks": 90, "seat_count": 2}}


def record(history, sid, owner="Alpha", number=1, arm=""):
    meta = dict(owner=owner, batch="trial", case_no=number, arm=arm, kind="paired" if arm else "duel")
    history.create(sid, "ai", 7, "test", "0.17", Rules().public(),
                   [{"name": name, "kind": "ai"} for name in (owner, "Other")],
                   experiment=meta if history.lab else None)
    history.save_round(sid, plan_round(7, 2, 1, set()), outcome(), [], [1, 0])
    history.settle(sid)


class LabTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.lab = LocalHistory(self.root / "lab.db", lab=True)
        self.main = LocalHistory(self.root / "main.db")

    def test_roles_and_case_uniqueness(self):
        for path, lab in ((self.lab.path, False), (self.main.path, True)):
            with self.assertRaises(ValueError):
                LocalHistory(path, lab=lab)
        with self.assertRaises(ValueError):
            LocalServer(("127.0.0.1", 0), seed=1, db_path=self.main.path, lab_db_path=self.main.path)
        record(self.lab, "first")
        with self.assertRaises(sqlite3.IntegrityError):
            record(self.lab, "duplicate")
        self.assertIsNone(self.lab.lookup("duplicate"))
        with self.assertRaises(ValueError):
            self.lab.delete_series("first")
        with self.assertRaises(ValueError):
            sync_records(self.main, pull_only=True)

    def test_selection_before_pagination_and_statistics(self):
        record(self.lab, "one", arm="A")
        record(self.lab, "two", arm="B")
        record(self.lab, "three", owner="Beta")
        filters = dict(kind="paired", owner="Alpha", batch="trial", arm="B")
        page = self.lab.list_series_page(page_size=1, experiment=filters)
        self.assertEqual((page["total"], page["items"][0]["id"]), (1, "two"))
        self.assertEqual(page["items"][0]["experiment"]["arm"], "B")
        stats = self.lab.analytics(experiment=filters)
        self.assertEqual(stats["overview"]["replay_count"], 1)
        self.assertEqual(self.lab.analytics(experiment={"owner": "Beta"})["overview"]["replay_count"], 1)
        self.assertEqual(self.main.experiments(), [])

    def test_pull_only_upload_and_independent_official_branch(self):
        repo = self.root / "shared.git"
        subprocess.run(["git", "init", "--bare", "-q", str(repo)], check=True)

        def git(*args):
            return subprocess.check_output(["git", "--git-dir", str(repo), "-c", "user.name=Test",
                                            "-c", "user.email=test@example.org", *args], input=b"").decode().strip()

        baseline = git("commit-tree", git("mktree"), "-m", "Empty")
        for branch in ("lab-records", "records"):
            git("update-ref", "refs/heads/" + branch, baseline)
        self.enterContext(patch("tankarena.record_sync.REPO", str(repo)))
        other = LocalHistory(self.root / "other.db", lab=True)
        record(self.lab, "mac")
        record(other, "pc", owner="Beta")
        self.assertEqual(sync_records(self.lab)["uploaded"], 1)
        before = git("rev-parse", "lab-records")
        response = sync_records(other, pull_only=True)
        self.assertEqual((response["downloaded"], response["uploaded"], response["rounds"]), (1, 0, 2))
        self.assertEqual(git("rev-parse", "lab-records"), before)
        self.assertEqual(sync_records(other, pull_only=True)["downloaded"], 0)
        self.assertEqual(sync_records(other)["uploaded"], 1)
        self.assertEqual(sync_records(self.lab, pull_only=True)["downloaded"], 1)
        self.assertEqual(git("rev-parse", "records"), baseline)
        with self.lab.connection() as db:
            db.execute("UPDATE lab_series SET note='different' WHERE series_id='pc'")
        with self.assertRaisesRegex(ValueError, "冲突"):
            sync_records(self.lab)

    def test_rotation_resume_and_rollback(self):
        strategy = self.root / "bot_test.py"
        strategy.write_bytes(b"# never executed")
        a, b, c = [seat(name, strategy) for name in ("A", "B", "C")]
        cases = list(fixtures("demo", 2, [a, b], swap=c))
        self.assertEqual(cases[0].seed, cases[1].seed)
        self.assertEqual(cases[0].seats[::-1], cases[2].seats)
        self.assertEqual(cases[0].seats.index(a), cases[1].seats.index(c))
        args = self.lab, "Alpha", "demo", cases

        def finish(live, send, save):
            save(live, outcome(), [], [1, 0], [0, 1], [], [])

        with patch("tankarena.lab.LocalRound.run", finish):
            self.assertEqual(run_cases(*args)["remaining"], 4)
            with patch.object(self.lab, "save_round", side_effect=ValueError):
                with self.assertRaises(ValueError):
                    run_cases(*args, trusted_local=True, limit=1)
            self.assertEqual(self.lab.list_series_page()["total"], 0)
            self.assertEqual(run_cases(*args, trusted_local=True, limit=1)["completed"], 1)
            self.assertEqual(run_cases(*args, trusted_local=True), {"skipped": 1, "completed": 3, "remaining": 0})
            self.assertEqual(run_cases(*args, trusted_local=True)["skipped"], 4)
            with self.assertRaisesRegex(ValueError, "不同配置"):
                run_cases(*args[:3], fixtures("different", 2, [a, b], swap=c), trusted_local=True)
            strategy.write_bytes(b"# changed")
            with self.assertRaisesRegex(ValueError, "版本变化"):
                run_cases(self.lab, "Beta", "new", cases, trusted_local=True)

    def test_http_sources_are_per_request(self):
        record(self.main, "same", owner="Main")
        record(self.lab, "same")
        srv = LocalServer(("127.0.0.1", 0), seed=7, db_path=self.main.path,
                          lab_db_path=self.lab.path, trusted_local=True)
        self.addCleanup(srv.server_close)
        thread = Thread(target=srv.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(srv.shutdown)

        def request(path, status=200, method="GET", headers=None):
            connection = HTTPConnection("127.0.0.1", srv.server_port, timeout=5)
            try:
                connection.request(method, path, headers=headers or {})
                response = connection.getresponse()
                self.assertEqual(response.status, status)
                return response.read()
            finally:
                connection.close()

        for suffix, marker in (("?db=lab", b"Alpha"), ("", b"Main"), ("?db=lab", b"Alpha")):
            self.assertIn(marker, request("/api/archive" + suffix))
        request("/api/archive?db=lab&db=main", 400)
        request("/api/archive?db=unknown", 400)
        request("/api/live?db=lab", 404)
        for path in ("/api/db/compact", "/api/series", "/api/series/delete", "/api/settle"):
            request(path + "?db=lab", 403, "POST")
        request("/api/db/pull?db=lab", 403, "POST")
        headers = {"Origin": f"http://127.0.0.1:{srv.server_port}", "X-TankArena-Sync": "1"}
        with patch("tankarena.local_play.sync_records", return_value={}) as sync:
            request("/api/db/pull?db=lab", method="POST", headers=headers)
            sync.assert_called_once_with(srv.lab_history, pull_only=True)
        self.assertEqual(json.loads(request("/api/archive?db=lab&lab_kind=team"))["total"], 0)

    def test_thread_releases_its_cached_handle(self):
        with LocalHistory(self.lab.path, lab=True, keep_open=True) as history:
            with history.connection() as db:
                db.execute("SELECT 1")
            history.close_thread()
            history.close_thread()
            with self.assertRaises(sqlite3.ProgrammingError):
                db.execute("SELECT 1")
            with history.connection() as new:
                self.assertIsNot(db, new)
