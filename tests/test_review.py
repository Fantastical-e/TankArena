"""Read-only lobby and HTTP cache regressions. No strategy processes."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from tankarena.local_history import LocalHistory
from tankarena.review import ReviewCache, highlights


class ReviewTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name).resolve() / "arena.sqlite3"
        self.cache = ReviewCache(budget=8)
        self.addCleanup(self.cache.close)
        self.history = LocalHistory(self.path)
        self.addCleanup(self.history.close)

    def test_empty_and_unknown_filter(self):
        for kind in ("recent", "range", "bank", "unknown"):
            data = highlights(self.history, kind)
            self.assertEqual(data["items"], [])
            self.assertEqual(data["rounds"], 0)
        self.assertEqual(data["kind"], "recent")

    def test_external_commit_and_inflight_response(self):
        cache = self.cache
        key, hit = cache.lookup(self.path, "/analytics", True)
        self.assertIsNone(hit)
        cache.save(key, b"test", "text/html", "gzip")
        self.assertEqual(cache.lookup(self.path, "/analytics", True)[1][0], b"test")
        self.assertIsNone(cache.lookup(self.path, "/analytics", False)[1])
        with self.history.connection() as db:
            db.execute("CREATE TABLE dirty(x)")
        self.assertIsNone(cache.lookup(self.path, "/analytics", True)[1])
        cache.save(key, b"stale", "text/html", "gzip")
        self.assertIsNone(cache.lookup(self.path, "/analytics", True)[1])

    def test_eviction_and_shutdown(self):
        for name in ("A", "B"):
            key, _ = self.cache.lookup(self.path, name, False)
            self.cache.save(key, b"12345", "text/html", None)
        self.assertIsNone(self.cache.lookup(self.path, "A", False)[1])
        self.assertEqual(self.cache.size, 5)
        self.cache.close()
        self.assertEqual(self.cache.lookup(self.path, "B", False), (None, None))
