"""Archive, start screen and HTTP cache regressions. No strategy processes."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from tankarena.local_history import LocalHistory
from tankarena.local_play import LocalServer, UI
from tankarena.match import plan_round
from tankarena.review import ReviewCache, highlights
from tankarena.rules import Rules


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

    def test_menu_does_not_load_archive(self):
        menu = (UI / "menu.html").read_text(encoding="utf-8")
        self.assertEqual(menu.count('class="menu-art-text"'), 4)
        for marker in ("highlights", "play-clip", "availability", "lobby.css"):
            self.assertNotIn(marker, menu)
        with LocalServer(("127.0.0.1", 0), seed=4399, db_path=self.path) as server:
            with patch.object(server.history, "db_stats", side_effect=AssertionError):
                self.assertNotIn("archive_stats", server.menu())

    def test_archive_filters_and_one_enemy_kill_per_playable_round(self):
        roster = [{"name": name, "kind": "ai"} for name in "ABC"]
        plan = plan_round(4399, 3, 1, set())
        record = {"result": {"tick": 100, "reason": "last_survivor",
                             "states": ["alive", "eliminated", "eliminated"],
                             "scores": [[1, 1], [0, 1], [0, 1]]}, "forfeits": {}}
        replay = {"ticks": 100, "seat_count": 3, "action_blob": b"fixture"}
        event = dict(victim_seat=1, victim_name="B", killer_seat=0, killer_name="A",
                     weapon="bullet", death_x=20, death_y=30, cell_degree=2,
                     terrain_tag="corridor", cause_tag="direct")
        events = [
            dict(event, tick=15, shooter_dist=51, bounces=3),
            dict(event, tick=30, shooter_dist=165, victim_seat=2, victim_name="C"),
            dict(event, tick=31, shooter_dist=200, bounces=6, is_friendly_fire=True),
            dict(event, tick=32, shooter_dist=290, bounces=7, is_self_kill=True),
        ]
        for sid, mode, data in (("saved", "ai", replay), ("absent", "human", None)):
            self.history.create(sid, mode, 4399, "1", "0.17", Rules().public(), roster)
            self.history.save_round(sid, plan, record, [], [2, 0, 0], eliminations=events, replay=data)
        self.history.settle("saved")
        for kind, tick in (("recent", 30), ("bank", 15), ("range", 30)):
            data = highlights(self.history, kind)
            self.assertEqual((data["rounds"], data["replays"]), (2, 1))
            self.assertEqual([(r["id"], r["tick"]) for r in data["items"]], [("saved", tick)])
        for excluded in (dict(status="active"), dict(mode="human"), dict(ruleset="other")):
            self.assertEqual(highlights(self.history, "recent", **excluded)["items"], [])
        self.assertEqual(highlights(self.history, "bank", mode="ai", status="settled")["rounds"], 1)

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
