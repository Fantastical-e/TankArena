"""Archive, start screen and HTTP cache regressions. No strategy processes."""
import gzip
from http.client import HTTPConnection
from json import dumps, loads
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from unittest import TestCase
from unittest.mock import patch

from tankarena.analytics import TerrainTopology
from tankarena.local_history import LocalHistory
from tankarena.local_play import LocalServer, UI
from tankarena.maps import ArenaMap
from tankarena.match import plan_round
from tankarena.review import ReviewCache, highlights
from tankarena.review_terrain import review_topology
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

    def test_archive_grid_matches_all_topology_fields(self):
        for seed in range(12):
            arena = plan_round(4399 + seed, 2 + seed % 4, 1, set()).arena
            expected = vars(TerrainTopology(arena))
            with patch.object(ArenaMap, "passages", side_effect=AssertionError):
                self.assertEqual(vars(review_topology(dumps(arena.public()))), expected)

    def test_archive_grid_legacy_and_irregular_walls(self):
        self.assertIsNone(review_topology(None))
        self.assertIsNone(review_topology("{}"))
        self.assertIsNone(review_topology("incomplete"))
        for walls in (
            ((240, 480, 240, 80), (160, 320, 560, 320)),
            ((119, 240, 119, 495),),
            ((80, 80, 160, 240),),
        ):
            arena = ArenaMap(14, 8, walls, ())
            payload = arena.public()
            expected = vars(TerrainTopology(arena))
            self.assertEqual(vars(review_topology(dumps(payload))), expected)
            del payload["cell_size"]
            self.assertEqual(vars(review_topology(dumps(payload))), expected)

    def test_chart_payload_is_not_duplicated_or_embedded_in_diagnostics(self):
        with LocalServer(("127.0.0.1", 0), seed=4399, db_path=self.path) as server:
            thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
            thread.start()
            try:
                def fetch(route):
                    conn = HTTPConnection(*server.server_address, timeout=5)
                    try:
                        conn.request("GET", route)
                        with conn.getresponse() as response:
                            self.assertEqual(response.status, 200)
                            raw = response.read().decode("utf-8")
                            if route.startswith("/api/"):
                                return loads(raw)
                            return loads(raw.split('id="initial">', 1)[1].split("</script>", 1)[0])["analytics"]
                    finally:
                        conn.close()

                rating = fetch("/analytics")["elo_history"]
                self.assertIn("rating", rating)
                self.assertNotIn("series", rating)
                self.assertNotIn("elo_history", fetch("/diagnostics"))
                full = fetch("/api/analytics")["elo_history"]
                self.assertEqual(full["series"], full["rating"])
                self.assertEqual(rating["rating"], full["rating"])
            finally:
                server.shutdown()
                thread.join()

    def test_menu_does_not_load_archive(self):
        menu = (UI / "menu.html").read_text(encoding="utf-8")
        self.assertEqual(menu.count('class="menu-art-text"'), 4)
        for marker in ("highlights", "play-clip", "availability", "lobby.css"):
            self.assertNotIn(marker, menu)
        with LocalServer(("127.0.0.1", 0), seed=4399, db_path=self.path) as server:
            with patch.object(server.history, "db_stats", side_effect=AssertionError):
                self.assertNotIn("archive_stats", server.menu())

    def test_encoding_negotiation_on_cached_pages_and_json(self):
        with LocalServer(("127.0.0.1", 0), seed=4399, db_path=self.path) as server:
            thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02})
            thread.start()
            try:
                for route in ("/analytics", "/api/highlights"):
                    baseline = None
                    for header, expected in (
                        ("gzip", "gzip"), ("gzip;q=0", None), ("not-gzip", None),
                        ("gzip; q=0.00, *;q=1", None), ("identity", None),
                        ("br, GZip ; Q=0.6", "gzip"), ("gzip; q=invalid", None),
                        ("*", "gzip"), ("", None), ("gzip", "gzip"),
                        ("identity;q=1, gzip;q=0.2", None), ("gzip;q=0.0,br", None),
                    ):
                        with self.subTest(route=route, header=header):
                            conn = HTTPConnection(*server.server_address, timeout=5)
                            try:
                                conn.request("GET", route, headers={"Accept-Encoding": header})
                                with conn.getresponse() as res:
                                    self.assertEqual(res.status, 200)
                                    self.assertEqual(res.getheader("Content-Encoding"), expected)
                                    self.assertEqual(res.getheader("Vary"), "Accept-Encoding")
                                    data = res.read()
                                    self.assertEqual(int(res.getheader("Content-Length")), len(data))
                                    raw = gzip.decompress(data) if expected else data
                                    if baseline is None:
                                        baseline = raw
                                    self.assertEqual(raw, baseline)
                            finally:
                                conn.close()
            finally:
                server.shutdown()
                thread.join()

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
