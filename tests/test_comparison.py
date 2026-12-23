"""Public paired laboratory results and action-stream alignment."""

from http.client import HTTPConnection
from json import loads
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from unittest import TestCase

from tankarena.comparison import comparison
from tankarena.engine import Game
from tankarena.local_history import LocalHistory
from tankarena.local_play import LocalServer
from tankarena.match import plan_round
from tankarena.protocol import Action, IDLE
from tankarena.replay import encode_action, pack_replay
from tankarena.rules import Rules


class ComparisonTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.lab = LocalHistory(self.root / "lab.db", lab=True)
        self.addCleanup(self.lab.close)
        self.plan = plan_round(4399, 2, 1, set())

    def add(self, arm, number=1, *, batch="test", owner="Test", opponent="other",
            candidate="new", actions=None, flagged=False, settle=True, replay=True):
        sid = f"{owner}-{batch}-{number}{arm}"
        meta = dict(owner=owner, batch=batch, case_no=number, arm=arm, kind="paired")
        roster = [{"name": "Driver", "sha256": "old" if arm == "A" else candidate},
                  {"name": "Rival", "sha256": opponent}]
        rules = Rules()
        self.lab.create(sid, "ai", 4399, "local", "0.17", rules.public(), roster, experiment=meta)
        if not settle:
            return
        actions = actions or [[IDLE] * 3, [IDLE] * 2]
        game = Game(self.plan.arena, rules, range(2), self.plan.item_seed)
        for i in range(max(map(len, actions))):
            game.step({j: buf[i] for j, buf in enumerate(actions) if i < len(buf)})
        buffers = [bytes(map(encode_action, buf)) for buf in actions]
        result = dict(tick=game.tick, reason="last_survivor", scores=[[1, 1], [0, 1]],
                      states=["alive", "eliminated"])
        stats = [dict(seat=i, bot_name=r["name"], placement=i + 1, survival_ticks=len(actions[i]),
                      boxes_picked=2 - i, elim_tick=len(actions[i]) if i else None,
                      powerups={"_metrics": {"restarts": int(flagged and i == 1)}})
                 for i, r in enumerate(roster)]
        self.lab.save_round(sid, self.plan, dict(result=result, forfeits={}), [], [1, 0],
                            round_stats=stats, replay=pack_replay(buffers, {}, game) if replay else None)
        self.lab.settle(sid)

    def test_selects_one_owner_and_batch_and_checks_all_seats(self):
        self.add("A")
        self.add("B", actions=[[IDLE, Action(move=1, fire=True)], [IDLE]], flagged=True)
        self.add("A", 2)
        self.add("B", 2, actions=[[IDLE, Action(turn=1)], [Action(move=-1)]])
        self.add("A", 3)
        self.add("B", 3, actions=[[Action(turn=1)], [Action(turn=-1)]])
        self.add("A", 4)
        self.add("B", 4, actions=[[IDLE], [IDLE] * 4])
        self.add("A", owner="Another")
        self.add("B", batch="unrelated")
        data = comparison(self.lab, "Test", "test")
        self.assertEqual(len(data["options"]), 3)
        self.assertEqual(data["chosen"]["cases"], 4)
        self.assertEqual(data["skipped"], {})
        self.assertEqual([p["sha"] for p in data["players"]], ["old", "new"])
        first, second, third, fourth = data["pairs"]
        self.assertEqual(first["map"], str(self.plan.map_seed))
        self.assertEqual(first["seat"], 0)
        self.assertEqual(first["a"]["boxes"], 2)
        self.assertFalse(first["a"]["flagged"])
        self.assertTrue(first["b"]["flagged"])
        self.assertEqual(first["difference"]["tick"], 1)
        self.assertEqual(first["difference"]["b"], [1, 0, True, 0])
        self.assertEqual(second["difference"]["seat"], 1)
        self.assertEqual(second["difference"]["tick"], 0)
        self.assertEqual(third["difference"]["count"], 2)
        self.assertIsNone(fourth["difference"]["tick"])
        self.assertEqual([p["difference"]["origin"] for p in data["pairs"]],
                         ["target", "other", "both", "same"])
        self.assertIsNone(comparison(self.lab, batch="missing")["chosen"])

    def test_does_not_pool_mismatches_pending_or_unrelated_versions(self):
        self.add("A", 1)
        self.add("B", 1)
        self.add("A", 2)
        self.add("B", 2, opponent="different")
        self.add("A", 3)
        self.add("B", 3, candidate="third")
        self.add("A", 4)
        self.add("B", 4, settle=False)
        self.add("B", 5)
        for i in range(6, 11):
            self.add("A", i)
            self.add("B", i)
        with self.lab.connection() as db:
            db.execute("UPDATE rounds SET map_seed='other' WHERE series_id='Test-test-6B'")
            db.execute("UPDATE rounds SET item_seed='other' WHERE series_id='Test-test-7B'")
            db.execute("UPDATE rounds SET bot_seeds_json='[]' WHERE series_id='Test-test-8B'")
            db.execute("UPDATE rounds SET arena_json='{}' WHERE series_id='Test-test-9B'")
            db.execute("UPDATE series SET rules_json='bad' WHERE id='Test-test-10B'")
        data = comparison(self.lab)
        self.assertEqual([p["number"] for p in data["pairs"]], [1])
        self.assertEqual(data["skipped"], {"pending": 2, "mismatch": 7})

    def test_missing_or_invalid_replays_keep_scores(self):
        self.add("A", replay=False)
        self.add("B")
        self.add("A", 2)
        self.add("B", 2)
        with self.lab.connection() as db:
            db.execute("UPDATE replays SET action_blob=x'00' WHERE series_id='Test-test-2B'")
            db.execute("UPDATE round_stats SET powerup_json='bad' WHERE series_id='Test-test-2A'")
        first, second = comparison(self.lab)["pairs"]
        self.assertFalse(first["a"]["replay"])
        self.assertTrue(first["b"]["replay"])
        self.assertEqual(second["a"]["win"], 1)
        for pair in (first, second):
            self.assertIsNone(pair["difference"])

    def test_only_the_lab_serves_comparison_and_escapes_batch_names(self):
        with LocalHistory(self.root / "main.db") as regular:
            with self.assertRaises(ValueError):
                comparison(regular)
        batch = "</script><b>test</b>"
        self.add("A", batch=batch)
        self.add("B", batch=batch)
        with LocalServer(("127.0.0.1", 0), seed=1, db_path=self.root / "main.db",
                         lab_db_path=self.lab.path) as server:
            thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02})
            thread.start()
            try:
                conn = HTTPConnection(*server.server_address, timeout=5)
                self.addCleanup(conn.close)
                conn.request("GET", "/compare")
                response = conn.getresponse()
                self.assertEqual(response.status, 404)
                response.read()
                conn.request("GET", "/compare?db=lab")
                response = conn.getresponse()
                self.assertEqual(response.status, 200)
                body = response.read().decode("utf-8")
                self.assertNotIn(batch, body)
                data = loads(body.split('id="initial">', 1)[1].split("</script>", 1)[0])
                self.assertEqual(data["chosen"]["batch"], batch)
                self.assertEqual(len(data["pairs"]), 1)
                self.add("A", 2)
                with self.lab.connection() as db:
                    db.execute("UPDATE replays SET action_blob=x'00' WHERE series_id='Test-test-2A'")
                conn.request("GET", "/api/replay?db=lab&id=Test-test-2A&round=1")
                response = conn.getresponse()
                self.assertEqual(response.status, 422)
                self.assertIn("损坏", loads(response.read())["error"])
            finally:
                server.shutdown()
                thread.join()
