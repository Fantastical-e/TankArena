"""Unit tests for tankarena.headless_batch and headless LocalRound compatibility."""

from __future__ import annotations

import ctypes
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tankarena import headless_batch as hb
from tankarena.local_history import LocalHistory
from tankarena.local_play import LocalRound
from tankarena.match import plan_round
from tankarena.replay import reconstruct_round
from tankarena.rules import RULESET, Rules
from tests.test_replay_and_analytics import ScriptedBot, _make_roster


def _write_dummy_bots(root: Path, variant: int = 0) -> None:
    """Create 5 minimal valid bot_*.py files with a roster.json."""
    names = ("chatgpt", "minimax", "deepseek", "gemini", "claude")
    root.mkdir(parents=True, exist_ok=True)
    roster_cfg = {
        "green": "bot_chatgpt.py",
        "red": "bot_minimax.py",
        "blue": "bot_deepseek.py",
        "purple": "bot_gemini.py",
        "orange": "bot_claude.py",
    }
    (root / "roster.json").write_text(json.dumps(roster_cfg), encoding="utf-8")
    code = f'''import json, sys
for line in sys.stdin:
    msg = json.loads(line)
    t = msg.get("type")
    if t == "init":
        print(json.dumps({{"type": "ready", "protocol": 4}}), flush=True)
    elif t == "obs":
        tick = msg["tick"]
        print(json.dumps({{
            "type": "action", "tick": tick,
            "move": 1, "turn": {1 if variant else -1},
            "fire": (tick % 12 == 0), "hold_ticks": 1, "missile_turn": 0
        }}), flush=True)
    elif t == "end":
        break
'''
    for name in names:
        (root / f"bot_{name}.py").write_text(code, encoding="utf-8")


class HeadlessBatchTests(unittest.TestCase):
    def test_win32_ctypes_struct_sizes_and_probes(self):
        if hb.os.name != "nt":
            self.skipTest("Windows-only check")
        self.assertEqual(ctypes.sizeof(hb._JOBOBJECT_EXTENDED_LIMIT_INFORMATION), 144)
        topo = hb.detect_cpu_topology()
        self.assertGreaterEqual(topo["physical_cores"], 1)
        self.assertGreaterEqual(topo["logical_threads"], topo["physical_cores"])
        mem = hb.get_memory_status()
        self.assertGreater(mem["total_mb"], 0)
        self.assertGreaterEqual(mem["free_mb"], 0)
        sampler = hb.SystemCpuSampler(min_interval_s=0.0)
        pct = sampler.sample()
        self.assertTrue(pct is None or (0.0 <= pct <= 100.0))

    def test_headless_local_round_matches_default_output_and_replay(self):
        rules = Rules(powerups_enabled=True, round_limit_ticks=420, finish_buffer_ticks=15)
        roster = _make_roster(5)
        plan = plan_round(4399, 5, 1, set())

        def run_mode(throttle: bool, emit_frames: bool):
            sent_events = []
            saved = {}

            def send(kind, **kwargs):
                sent_events.append(kind)

            def save(_live, record, events, kills, deaths, eliminations, stats):
                saved["record"] = record
                saved["events"] = events
                saved["kills"] = kills
                saved["deaths"] = deaths
                saved["eliminations"] = eliminations
                saved["stats"] = stats
                return {"ok": True}

            def make_bot(script_id):
                return ScriptedBot(seed=100 + int(script_id))

            scripts = {i: i for i in range(5)}
            with patch("tankarena.local_play.trusted_bot", side_effect=make_bot):
                live = LocalRound(
                    "s_cmp", None, plan, rules=rules, roster=roster, scripts=scripts,
                    throttle=throttle, emit_frames=emit_frames,
                )
                live.run(send, save)
            return sent_events, saved

        sent_default, out_default = run_mode(throttle=False, emit_frames=True)
        sent_headless, out_headless = run_mode(throttle=False, emit_frames=False)

        self.assertIn("round", sent_default)
        self.assertIn("frame", sent_default)
        self.assertIn("round_end", sent_default)
        self.assertEqual(sent_headless, [])

        self.assertEqual(out_default["record"]["result"], out_headless["record"]["result"])
        self.assertEqual(out_default["record"]["replay"]["action_blob"], out_headless["record"]["replay"]["action_blob"])
        self.assertEqual(out_default["record"]["replay"]["final_hash"], out_headless["record"]["replay"]["final_hash"])
        self.assertEqual(out_default["events"], out_headless["events"])
        self.assertEqual(out_default["kills"], out_headless["kills"])
        self.assertEqual(out_default["deaths"], out_headless["deaths"])
        self.assertEqual(out_default["eliminations"], out_headless["eliminations"])
        for a, b in zip(out_default["stats"], out_headless["stats"]):
            a_cmp = {k: v for k, v in a.items() if k != "powerups"}
            b_cmp = {k: v for k, v in b.items() if k != "powerups"}
            self.assertEqual(a_cmp, b_cmp)

        rebuilt = reconstruct_round(
            {**plan.arena.public(), "spawns": plan.arena.spawns},
            rules.public(), plan.item_seed, out_headless["record"]["replay"],
        )
        self.assertTrue(rebuilt["verified"])

    def test_finish_series_zero_vs_nonzero_and_stale_recovery(self):
        with TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "test.sqlite3"
            manifest = Path(tmp) / "manifest.jsonl"
            rules = Rules(powerups_enabled=True)
            roster = _make_roster(5)

            with LocalHistory(db_path, keep_open=True) as hist:
                hist.create("sid_empty", "ai", 1, "0.9.0", RULESET, rules.public(), roster)
                status = hb.finish_series(hist, "sid_empty", 0, manifest, reason="ctrl_c_abort")
                self.assertEqual(status, "deleted")
                self.assertIsNone(hist.lookup("sid_empty"))
                with hist.connection() as db:
                    tombstones = db.execute("SELECT COUNT(*) FROM sync_deleted").fetchone()[0]
                self.assertEqual(tombstones, 0)

                hist.create("sid_stale_live", "ai", 2, "0.9.0", RULESET, rules.public(), roster)
                hb.append_manifest(manifest, {"event": "series_start", "series_id": "sid_stale_live", "pid": 999991})

                hist.create("sid_stale_dead_empty", "ai", 3, "0.9.0", RULESET, rules.public(), roster)
                hb.append_manifest(manifest, {"event": "series_start", "series_id": "sid_stale_dead_empty", "pid": 999992})

                hist.create("sid_stale_dead_with_round", "ai", 4, "0.9.0", RULESET, rules.public(), roster)
                hb.append_manifest(manifest, {"event": "series_start", "series_id": "sid_stale_dead_with_round", "pid": 999993})
                plan = plan_round(4, 5, 1, set())
                record = {
                    "round": 1, "map_seed": plan.map_seed, "item_seed": plan.item_seed,
                    "spawns": plan.arena.spawns, "forfeits": {},
                    "result": {"tick": 10, "reason": "time_limit", "scores": [[0, 1]] * 5, "states": ["alive"] * 5},
                }
                hist.save_round("sid_stale_dead_with_round", plan, record, [], [0] * 5, [0] * 5)

                recovered = hb.settle_stale_from_manifest(
                    hist, manifest, pid_alive_fn=lambda pid: pid == 999991
                )
                self.assertEqual(
                    sorted(recovered),
                    sorted([
                        ("sid_stale_dead_empty", "deleted", 0),
                        ("sid_stale_dead_with_round", "settled", 1),
                    ]),
                )
                self.assertIsNone(hist.lookup("sid_stale_live")["settled_at"])
                self.assertIsNone(hist.lookup("sid_stale_dead_empty"))
                self.assertIsNotNone(hist.lookup("sid_stale_dead_with_round")["settled_at"])

    def test_end_to_end_batch_series_rolling_and_replay(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            bots_dir = root / "bots"
            _write_dummy_bots(bots_dir)
            db_path = root / "batch.sqlite3"
            manifest = root / "manifest.jsonl"
            rules = Rules(powerups_enabled=True, round_limit_ticks=90, finish_buffer_ticks=5)
            cfg = hb.BatchConfig(
                db_path=db_path,
                bots_dir=bots_dir,
                workers=1,
                rounds_per_series=2,
                total_rounds=3,
                seed=12345,
                manifest_path=manifest,
                max_cpu_pct=0.0,
                min_free_ram_mb=0,
                rules=rules,
                quiet=True,
            )
            code, summary = hb.run_batch(cfg)
            self.assertEqual(code, 0)
            self.assertEqual(summary["rounds"], 3)
            self.assertEqual(len(summary["series"]), 2)
            self.assertEqual(summary["series"][0][2], 2)
            self.assertEqual(summary["series"][1][2], 1)

            with LocalHistory(db_path, keep_open=True) as hist:
                for sid, status, n_rounds in summary["series"]:
                    self.assertEqual(status, "settled")
                    row = hist.lookup(sid)
                    self.assertEqual(row["mode"], "ai")
                    self.assertIsNotNone(row["settled_at"])
                    with hist.connection() as db:
                        nums = [r[0] for r in db.execute(
                            "SELECT number FROM rounds WHERE series_id = ? ORDER BY number", (sid,)
                        ).fetchall()]
                        self.assertEqual(nums, list(range(1, n_rounds + 1)))
                        walls = [json.loads(r[0])["walls"] for r in db.execute(
                            "SELECT arena_json FROM rounds WHERE series_id = ?", (sid,)
                        ).fetchall()]
                        self.assertEqual(len({tuple(map(tuple, w)) for w in walls}), n_rounds)
                    for rnum in range(1, n_rounds + 1):
                        bundle = hist.get_replay_bundle(sid, rnum)
                        rebuilt = reconstruct_round(
                            bundle["round"]["arena"], bundle["series"]["rules"],
                            bundle["round"]["item_seed"], bundle["replay"],
                        )
                        self.assertTrue(rebuilt["verified"])

    def test_sha_change_detection_message(self):
        with TemporaryDirectory() as tmp:
            bots_dir = Path(tmp) / "bots"
            _write_dummy_bots(bots_dir, variant=0)
            roster, _scripts, _hashes = hb.load_standard_roster(bots_dir)
            _, err0 = hb.current_script_hashes(bots_dir, roster)
            self.assertIsNone(err0)
            (bots_dir / "bot_gemini.py").write_text("# modified\n", encoding="utf-8")
            _, err1 = hb.current_script_hashes(bots_dir, roster)
            self.assertIsNotNone(err1)
            self.assertIn("bot_gemini.py", err1)

    def test_cli_validation(self):
        with self.assertRaises(ValueError):
            hb.run_batch(hb.BatchConfig(continuous=True, total_rounds=5))
        with self.assertRaises(ValueError):
            hb.run_batch(hb.BatchConfig(continuous=False, total_rounds=None, max_minutes=None))
        self.assertEqual(hb._parse_workers_list("1,2,2,3"), [1, 2, 3])
        with self.assertRaises(ValueError):
            hb._parse_workers_list("0,1")


if __name__ == "__main__":
    unittest.main()
