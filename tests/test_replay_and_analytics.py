"""Tests for deterministic action-stream replay, WAL DB refactor, analytics v2, and benchmarks."""

import gzip
import json
import sqlite3
import time
import unittest
from contextlib import closing
from dataclasses import replace
from email.message import Message
from io import BytesIO
from math import pi
from pathlib import Path
from random import Random
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from tankarena.analytics import (
    TerrainTopology,
    classify_cause_detail,
    classify_death_phase,
    classify_postures,
    classify_tactical_factors,
    classify_terrain_detail,
)
from tankarena.local_history import LocalHistory, NOISE_EVENT_KINDS, PERSISTED_EVENT_KINDS
from tankarena.local_play import ASSETS, LocalHandler, LocalRound, LocalServer
from tankarena.maps import ArenaMap, make_map
from tankarena.match import plan_round
from tankarena.protocol import Action, IDLE
from tankarena.rating import MU0, SIGMA0, compute_openskill_ratings, openskill_step
from tankarena.replay import (
    compute_final_hash,
    decode_action,
    encode_action,
    pack_replay,
    reconstruct_round,
    unpack_replay,
)
from tankarena.rules import PROTOCOL, RULESET, Rules, TankRules


class ScriptedBot:
    """In-process deterministic bot that exercises movement, reversing, turning, firing, and latency."""

    def __init__(self, seed, *, forfeit_at=None, latency_ms=2.5):
        self.rng = Random(seed)
        self.forfeit_at = forfeit_at
        self.latency_ms = latency_ms
        self.disconnected = False
        self.last_latency_ms = None

    def send(self, message):
        return None

    def receive(self, request, timeout, tick=None):
        if tick is None:
            return {"type": "ready", "protocol": PROTOCOL}, None
        if self.forfeit_at is not None and tick >= self.forfeit_at:
            self.disconnected = True
            self.last_latency_ms = None
            return None, "process_exit"
        self.last_latency_ms = self.latency_ms + (tick % 7) * 0.4
        # Change controls every few ticks (realistic bot hold/switch pattern)
        if tick % 4 == 0:
            self._cur = Action(
                move=self.rng.choice((-1, 0, 1, 1)),
                turn=self.rng.choice((-1, 0, 1)),
                fire=(self.rng.random() < 0.25),
                hold_ticks=1,
                missile_turn=self.rng.choice((-1, 0, 1)),
            )
        act = getattr(self, "_cur", IDLE)
        return act.message(tick), None

    def close(self):
        pass


def _make_roster(n=5):
    names = ("ChatGPT", "Gemini", "DeepSeek", "MiniMax", "Claude")
    return [
        {
            "name": names[i],
            "kind": "ai",
            "controller": "strategy",
            "source": f"bot_{names[i].lower()}.py",
            "sha256": f"{i + 1:08d}" + "a" * 56,
            "sha8": f"{i + 1:08d}",
        }
        for i in range(n)
    ]


class ReplayAndAnalyticsTests(unittest.TestCase):
    def test_action_codec_bijection_all_54_states(self):
        seen = set()
        for m in (-1, 0, 1):
            for t in (-1, 0, 1):
                for f in (False, True):
                    for mt in (-1, 0, 1):
                        act = Action(move=m, turn=t, fire=f, missile_turn=mt)
                        code = encode_action(act)
                        self.assertTrue(0 <= code < 54)
                        self.assertNotIn(code, seen)
                        seen.add(code)
                        restored = decode_action(code)
                        self.assertEqual(
                            (restored.move, restored.turn, restored.fire, restored.missile_turn),
                            (m, t, f, mt),
                        )
        self.assertEqual(len(seen), 54)

    def test_deterministic_replay_with_combat_powerups_and_forfeits(self):
        with TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "arena.sqlite3"
            history = LocalHistory(db_path)
            roster = _make_roster(5)
            rules = Rules(powerups_enabled=True, round_limit_ticks=900, finish_buffer_ticks=15)
            history.create("s1", "ai", 4399, "0.9.0", RULESET, rules.public(), roster)
            plan = plan_round(4399, 5, 1, set())
            scripts = {i: Path(f"bot_{i}.py") for i in range(5)}
            live = LocalRound("s1", None, plan, rules=rules, roster=roster, scripts=scripts)

            bots = [
                ScriptedBot(100 + i, forfeit_at=120 if i == 4 else None, latency_ms=1.5 + i)
                for i in range(5)
            ]
            bot_iter = iter(bots)

            def save_cb(lv, record, events, kills, deaths, eliminations, round_stats):
                history.save_round(
                    lv.series_id, lv.plan, record, events, kills, deaths,
                    eliminations=eliminations, round_stats=round_stats,
                )
                return history.summary(lv.series_id)

            with (
                patch("tankarena.local_play.trusted_bot", side_effect=lambda _p: next(bot_iter)),
                patch.object(live.stopped, "wait"),
            ):
                live.run(lambda *_a, **_kw: None, save_cb)

            # 1. Events table must contain zero noise events
            with history.connection() as db:
                kinds = {r["kind"] for r in db.execute("SELECT DISTINCT kind FROM events")}
            self.assertTrue(kinds.issubset(PERSISTED_EVENT_KINDS), f"unexpected event kinds: {kinds}")
            self.assertEqual(history.db_stats()["noise_event_count"], 0)
            self.assertEqual(history.db_stats()["replay_count"], 1)

            # 2. Deterministic replay must verify bit-exact against final_hash
            bundle = history.get_replay_bundle("s1", 1)
            self.assertIsNotNone(bundle)
            rebuilt = reconstruct_round(
                bundle["round"]["arena"],
                bundle["series"]["rules"],
                bundle["round"]["item_seed"],
                bundle["replay"],
            )
            self.assertTrue(rebuilt["verified"], f"hash mismatch: {rebuilt['actual_hash']} != {rebuilt['expected_hash']}")
            self.assertEqual(rebuilt["ticks"], bundle["round"]["duration_ticks"])
            self.assertGreater(len(rebuilt["frames"]), 5)

            # 3. Verify round_stats fields (death_order, movement, latency)
            summary = history.summary("s1")
            r0 = summary["rounds"][0]
            self.assertTrue(r0["has_replay"])
            self.assertGreater(r0["replay_bytes"], 10)
            self.assertEqual(len(r0["stats"]), 5)
            orders = [s["death_order"] for s in r0["stats"]]
            self.assertIn(1, orders)  # at least first eliminated recorded
            for s in r0["stats"]:
                self.assertGreater(s["decisions"], 0)
                self.assertIsNotNone(s["latency_avg_ms"])
                self.assertIsNotNone(s["latency_p95_ms"])
                self.assertGreaterEqual(s["latency_max_ms"], s["latency_p95_ms"])

    def test_replay_respects_historical_rules_and_detects_mismatch(self):
        with TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "hist.sqlite3"
            history = LocalHistory(db_path)
            roster = _make_roster(2)
            custom_rules = Rules(
                powerups_enabled=True,
                round_limit_ticks=240,
                finish_buffer_ticks=10,
                tank=TankRules(forward_speed=155, reverse_speed=140, turn_speed=5.0),
            )
            history.create("s_custom", "ai", 777, "0.9.0", "0.16", custom_rules.public(), roster)
            plan = plan_round(777, 2, 1, set())
            scripts = {0: Path("b0.py"), 1: Path("b1.py")}
            live = LocalRound("s_custom", None, plan, rules=custom_rules, roster=roster, scripts=scripts)
            bots = iter([ScriptedBot(11), ScriptedBot(22)])

            def save_cb(lv, record, events, kills, deaths, eliminations, round_stats):
                history.save_round(
                    lv.series_id, lv.plan, record, events, kills, deaths,
                    eliminations=eliminations, round_stats=round_stats,
                )
                return history.summary(lv.series_id)

            with (
                patch("tankarena.local_play.trusted_bot", side_effect=lambda _p: next(bots)),
                patch.object(live.stopped, "wait"),
            ):
                live.run(lambda *_a, **_kw: None, save_cb)

            bundle = history.get_replay_bundle("s_custom", 1)
            rebuilt_ok = reconstruct_round(
                bundle["round"]["arena"], bundle["series"]["rules"],
                bundle["round"]["item_seed"], bundle["replay"],
            )
            self.assertTrue(rebuilt_ok["verified"])

            # Running the same action stream under DIFFERENT physics rules must flag verified=False
            rebuilt_wrong = reconstruct_round(
                bundle["round"]["arena"], Rules(powerups_enabled=True).public(),
                bundle["round"]["item_seed"], bundle["replay"],
            )
            self.assertFalse(rebuilt_wrong["verified"])

    def test_legacy_db_migration_and_compact_noise_events(self):
        with TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "legacy.sqlite3"
            con = sqlite3.connect(db_path)
            con.executescript("""
                CREATE TABLE series (id TEXT PRIMARY KEY, mode TEXT NOT NULL, seed TEXT NOT NULL, started_at TEXT NOT NULL, settled_at TEXT, engine TEXT NOT NULL, ruleset TEXT NOT NULL, rules_json TEXT NOT NULL, roster_json TEXT NOT NULL);
                CREATE TABLE rounds (series_id TEXT NOT NULL, number INTEGER NOT NULL, map_seed TEXT NOT NULL, item_seed TEXT NOT NULL, arena_json TEXT NOT NULL, bot_seeds_json TEXT NOT NULL, duration_ticks INTEGER NOT NULL, reason TEXT NOT NULL, completed_at TEXT NOT NULL, PRIMARY KEY (series_id, number));
                CREATE TABLE entrants (series_id TEXT NOT NULL, round_number INTEGER NOT NULL, seat INTEGER NOT NULL, score INTEGER NOT NULL, kills INTEGER NOT NULL, state TEXT NOT NULL, forfeit TEXT, PRIMARY KEY (series_id, round_number, seat));
                CREATE TABLE events (series_id TEXT NOT NULL, round_number INTEGER NOT NULL, sequence INTEGER NOT NULL, tick INTEGER NOT NULL, kind TEXT NOT NULL, detail_json TEXT NOT NULL, PRIMARY KEY (series_id, round_number, sequence));
            """)
            roster = _make_roster(2)
            con.execute(
                "INSERT INTO series VALUES (?,?,?,?,?,?,?,?,?)",
                ("old1", "ai", "1", "2026-01-01T00:00:00+00:00", "2026-01-01T00:05:00+00:00",
                 "0.9.0", "0.16", json.dumps(Rules(powerups_enabled=True).public()), json.dumps(roster)),
            )
            con.execute(
                "INSERT INTO rounds VALUES (?,?,?,?,?,?,?,?,?)",
                ("old1", 1, "1", "1", "{}", "[]", 600, "last_survivor", "2026-01-01T00:01:00+00:00"),
            )
            con.execute("INSERT INTO entrants VALUES (?,?,?,?,?,?,?)", ("old1", 1, 0, 1, 1, "alive", None))
            con.execute("INSERT INTO entrants VALUES (?,?,?,?,?,?,?)", ("old1", 1, 1, 0, 0, "eliminated", None))
            # Insert 2000 noise rows + 3 semantic rows
            noise_rows = [
                ("old1", 1, seq, seq % 500, NOISE_EVENT_KINDS[seq % len(NOISE_EVENT_KINDS)],
                 json.dumps({"tick": seq % 500, "kind": "bounce", "x": 123.4567890123, "y": 234.5678901234}))
                for seq in range(2000)
            ]
            con.executemany("INSERT INTO events VALUES (?,?,?,?,?,?)", noise_rows)
            con.execute("INSERT INTO events VALUES (?,?,?,?,?,?)", ("old1", 1, 2000, 100, "box_spawned", "{}"))
            con.execute("INSERT INTO events VALUES (?,?,?,?,?,?)", ("old1", 1, 2001, 500, "eliminated", "{}"))
            con.execute("INSERT INTO events VALUES (?,?,?,?,?,?)", ("old1", 1, 2002, 600, "finished", "{}"))
            con.commit()
            con.close()

            history = LocalHistory(db_path)
            st_before = history.db_stats()
            self.assertEqual(st_before["noise_event_count"], 2000)
            self.assertEqual(st_before["semantic_event_count"], 3)

            res = history.compact_noise_events()
            self.assertEqual(res["deleted_rows"], 2000)
            self.assertLess(res["after_bytes"], res["before_bytes"])
            self.assertEqual(res["stats"]["noise_event_count"], 0)
            self.assertEqual(res["stats"]["semantic_event_count"], 3)

    def test_analytics_elo_clutch_roi_heatmap_and_pagination(self):
        with TemporaryDirectory() as tmp:
            history = LocalHistory(Path(tmp) / "an.sqlite3")
            roster = _make_roster(4)
            rules = Rules(powerups_enabled=True, round_limit_ticks=600, finish_buffer_ticks=10)
            for s_idx in range(3):
                sid = f"series_{s_idx}"
                history.create(sid, "ai", 1000 + s_idx, "0.9.0", RULESET, rules.public(), roster)
                if s_idx < 2:
                    history.settle(sid)
                for rn in range(1, 3):
                    plan = plan_round(1000 + s_idx, 4, rn, set())
                    # Seat 0 always wins, seat 1 always 2nd, seat 2 3rd, seat 3 first out
                    scores = [[1, 1], [0, 1], [0, 1], [0, 1]]
                    states = ["alive", "eliminated", "eliminated", "eliminated"]
                    kills = [3, 0, 0, 0]
                    deaths = [0, 1, 1, 1]
                    record = {"result": {"tick": 400, "reason": "last_survivor", "scores": scores, "states": states},
                              "forfeits": {}}
                    elims = [
                        {
                            "tick": 100, "victim_seat": 3, "victim_name": "MiniMax", "victim_sha": "00000004",
                            "killer_seat": 0, "killer_name": "ChatGPT", "killer_sha": "00000001",
                            "is_self_kill": False, "weapon": "laser", "bounces": 1, "shield_pierced": False,
                            "shooter_dist": 200.0, "shooter_cell_dist": 3, "death_x": 120.0, "death_y": 120.0,
                            "cell_degree": 2, "dead_end_depth": 0, "terrain_tag": "corridor",
                            "nearby_enemies": 1, "victim_ammo": 8, "victim_item": None,
                            "victim_controlling": None, "victim_speed": 100.0, "cause_tag": "laser_sniped",
                        },
                        {
                            "tick": 200, "victim_seat": 2, "victim_name": "DeepSeek", "victim_sha": "00000003",
                            "killer_seat": 0, "killer_name": "ChatGPT", "killer_sha": "00000001",
                            "is_self_kill": False, "weapon": "bullet", "bounces": 2, "shield_pierced": False,
                            "shooter_dist": 180.0, "shooter_cell_dist": 2, "death_x": 500.0, "death_y": 300.0,
                            "cell_degree": 1, "dead_end_depth": 1, "terrain_tag": "dead_end",
                            "nearby_enemies": 1, "victim_ammo": 0, "victim_item": None,
                            "victim_controlling": None, "victim_speed": 0.0, "cause_tag": "dead_end_trapped",
                        },
                        {
                            "tick": 320, "victim_seat": 1, "victim_name": "Gemini", "victim_sha": "00000002",
                            "killer_seat": 0, "killer_name": "ChatGPT", "killer_sha": "00000001",
                            "is_self_kill": False, "weapon": "frag", "bounces": 0, "shield_pierced": False,
                            "shooter_dist": 90.0, "shooter_cell_dist": 1, "death_x": 880.0, "death_y": 500.0,
                            "cell_degree": 3, "dead_end_depth": 0, "terrain_tag": "hub",
                            "nearby_enemies": 1, "victim_ammo": 5, "victim_item": None,
                            "victim_controlling": None, "victim_speed": 150.0, "cause_tag": "burst_frag",
                        },
                    ]
                    rstats = [
                        {
                            "seat": 0, "bot_name": "ChatGPT", "bot_sha": "00000001", "placement": 1,
                            "survival_ticks": 400, "shots_fired": 6, "boxes_picked": 2, "items_used": 2,
                            "death_order": 0, "distance_moved": 1100.0, "move_fwd_ticks": 300, "move_rev_ticks": 50,
                            "turn_ticks": 120, "ammo_sum": 2800,
                            "powerups": {"laser": {"p": 1, "u": 1, "k": 1, "b": 0}, "burst": {"p": 1, "u": 1, "k": 1, "b": 0}},
                            "decisions": 100, "latency_avg_ms": 3.2, "latency_p95_ms": 7.5, "latency_max_ms": 11.0,
                        },
                        {
                            "seat": 1, "bot_name": "Gemini", "bot_sha": "00000002", "placement": 2,
                            "survival_ticks": 320, "shots_fired": 4, "boxes_picked": 0, "items_used": 0,
                            "death_order": 3, "elim_tick": 320, "distance_moved": 800.0, "move_fwd_ticks": 200, "move_rev_ticks": 80,
                            "turn_ticks": 100, "ammo_sum": 2200, "decisions": 80,
                            "latency_avg_ms": 4.0, "latency_p95_ms": 8.0, "latency_max_ms": 12.0,
                        },
                        {
                            "seat": 2, "bot_name": "DeepSeek", "bot_sha": "00000003", "placement": 3,
                            "survival_ticks": 200, "shots_fired": 3, "boxes_picked": 0, "items_used": 0,
                            "death_order": 2, "elim_tick": 200, "distance_moved": 450.0, "move_fwd_ticks": 120, "move_rev_ticks": 40,
                            "turn_ticks": 60, "ammo_sum": 1200, "decisions": 60,
                            "latency_avg_ms": 5.0, "latency_p95_ms": 9.0, "latency_max_ms": 15.0,
                        },
                        {
                            "seat": 3, "bot_name": "MiniMax", "bot_sha": "00000004", "placement": 4,
                            "survival_ticks": 100, "shots_fired": 1, "boxes_picked": 0, "items_used": 0,
                            "death_order": 1, "elim_tick": 100, "distance_moved": 200.0, "move_fwd_ticks": 60, "move_rev_ticks": 20,
                            "turn_ticks": 30, "ammo_sum": 700, "decisions": 30,
                            "latency_avg_ms": 6.0, "latency_p95_ms": 12.0, "latency_max_ms": 18.0,
                        },
                    ]
                    history.save_round(sid, plan, record, [], kills, deaths, eliminations=elims, round_stats=rstats)

            an = history.analytics(group_by="model")
            lb = {r["name"]: r for r in an["leaderboard"]}
            self.assertGreater(lb["ChatGPT"]["elo"], 1500)
            self.assertLess(lb["MiniMax"]["elo"], 1500)
            self.assertEqual(lb["ChatGPT"]["clutch_1v1_rate"], 100.0)
            self.assertEqual(lb["Gemini"]["clutch_1v1_rate"], 0.0)
            self.assertEqual(lb["ChatGPT"]["first_blood_rate"], 100.0)
            self.assertEqual(lb["MiniMax"]["first_out_rate"], 100.0)
            self.assertEqual(lb["ChatGPT"]["multi_kill_rounds"], 6)
            self.assertEqual(an["weapons"]["ChatGPT"]["bank_bullet"], 6)
            self.assertEqual(an["powerup_roi"]["ChatGPT"]["items"]["laser"]["effect_rate_pct"], 100.0)
            self.assertEqual(sum(an["heatmap"]["grids"]["__ALL__"]), 18)
            self.assertEqual(len(an["elo_history"]["labels"]), 6)

            p1 = history.list_series_page(page=1, page_size=2, status="settled")
            self.assertEqual((p1["total"], len(p1["items"]), p1["total_pages"]), (2, 2, 1))
            p_act = history.list_series_page(page=1, page_size=2, status="active")
            self.assertEqual((p_act["total"], len(p_act["items"])), (1, 1))

    def test_storage_and_cpu_benchmark_50_rounds(self):
        """50 simulated 5-tank rounds with replays & full stats must stay compact (<1.5 MB) and fast."""
        with TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "bench50.sqlite3"
            with LocalHistory(db_path, keep_open=True) as history:
                roster = _make_roster(5)
                rules = Rules(powerups_enabled=True, round_limit_ticks=1500, finish_buffer_ticks=20)
                history.create("bench50", "ai", 2026, "0.9.0", RULESET, rules.public(), roster)
                scripts = {i: Path(f"b{i}.py") for i in range(5)}
                used_maps = set()
                save_ms = []

                for rnum in range(1, 51):
                    plan = plan_round(2026, 5, rnum, used_maps)
                    used_maps.add(plan.arena.walls)
                    live = LocalRound("bench50", None, plan, rules=rules, roster=roster, scripts=scripts)
                    bots = iter([ScriptedBot(rnum * 100 + i) for i in range(5)])

                    def save_cb(lv, record, events, kills, deaths, eliminations, round_stats):
                        t0 = time.perf_counter()
                        history.save_round(
                            lv.series_id, lv.plan, record, events, kills, deaths,
                            eliminations=eliminations, round_stats=round_stats,
                        )
                        save_ms.append((time.perf_counter() - t0) * 1000.0)
                        return {"rounds": []}

                    with (
                        patch("tankarena.local_play.trusted_bot", side_effect=lambda _p: next(bots)),
                        patch.object(live.stopped, "wait"),
                    ):
                        live.run(lambda *_a, **_kw: None, save_cb)

                history.close()
                # Checkpoint WAL so file_bytes reflects true on-disk footprint
                with closing(sqlite3.connect(db_path)) as c:
                    c.execute("PRAGMA wal_checkpoint(TRUNCATE)")

                stats = history.db_stats()
                avg_save = sum(save_ms) / len(save_ms)
                self.assertEqual(stats["round_count"], 50)
                self.assertEqual(stats["replay_count"], 50)
                self.assertEqual(stats["noise_event_count"], 0)
                self.assertLess(stats["file_bytes"], 1_500_000, f"50-round DB too large: {stats['file_bytes']} bytes")
                self.assertLess(stats["replay_bytes"], 350_000, f"50-round replays too large: {stats['replay_bytes']} bytes")
                self.assertLess(avg_save, 5.0, f"avg save_round too slow: {avg_save:.2f} ms")

                # Spot-check replay verification on rounds 1, 25, 50
                for rn in (1, 25, 50):
                    bundle = history.get_replay_bundle("bench50", rn)
                    rebuilt = reconstruct_round(
                        bundle["round"]["arena"], bundle["series"]["rules"],
                        bundle["round"]["item_seed"], bundle["replay"],
                    )
                    self.assertTrue(rebuilt["verified"], f"round {rn} replay verification failed")

    def test_http_routes_and_apis_end_to_end(self):
        class _DummyServer:
            def __init__(self, history):
                self.history = history
                self.active = None
                self.trusted_local = False

            def menu(self):
                return {"names": ("红车", "绿车", "蓝车", "紫车", "橘车"), "colors": (),
                        "ai_count": 0, "has_ai": False, "notice": "", "archive_stats": self.history.db_stats()}

            def can_start(self, _series):
                return False

            def compact_database(self):
                return self.history.compact_noise_events()

        def call_handler(server, method, path, *, headers=None, body=b""):
            h = LocalHandler.__new__(LocalHandler)
            h.server = server
            h.command = method
            h.path = path
            h.requestline = f"{method} {path} HTTP/1.1"
            h.request_version = "HTTP/1.1"
            h.close_connection = True
            h.headers = Message()
            for k, v in (headers or {}).items():
                h.headers[k] = v
            h.rfile = BytesIO(body)
            h.wfile = BytesIO()
            h.connection = Mock()
            if method == "GET":
                h.do_GET()
            else:
                h.do_POST()
            raw = h.wfile.getvalue()
            head, _, payload = raw.partition(b"\r\n\r\n")
            lines = head.decode("iso-8859-1").split("\r\n")
            status = int(lines[0].split(" ", 2)[1])
            resp_headers = {}
            for line in lines[1:]:
                if ":" in line:
                    k, v = line.split(":", 1)
                    resp_headers[k.strip().lower()] = v.strip()
            return status, resp_headers, payload

        with TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "http.sqlite3"
            with LocalHistory(db_path, keep_open=True) as history:
                roster = _make_roster(3)
                rules = Rules(powerups_enabled=True, round_limit_ticks=240, finish_buffer_ticks=10)
                history.create("s_http", "ai", 9001, "0.9.0", RULESET, rules.public(), roster)
                plan = plan_round(9001, 3, 1, set())
                live = LocalRound("s_http", None, plan, rules=rules, roster=roster,
                                  scripts={0: Path("b0.py"), 1: Path("b1.py"), 2: Path("b2.py")})
                bots = iter([ScriptedBot(1), ScriptedBot(2), ScriptedBot(3)])
                with (
                    patch("tankarena.local_play.trusted_bot", side_effect=lambda _p: next(bots)),
                    patch.object(live.stopped, "wait"),
                ):
                    live.run(
                        lambda *_a, **_kw: None,
                        lambda lv, rec, evs, k, d, el, rs: (
                            history.save_round(lv.series_id, lv.plan, rec, evs, k, d, eliminations=el, round_stats=rs),
                            history.summary(lv.series_id),
                        )[1],
                    )
                history.settle("s_http")
                srv = _DummyServer(history)

                # /database -> 302 /analytics
                st, hdrs, _ = call_handler(srv, "GET", "/database")
                self.assertEqual(st, 302)
                self.assertEqual(hdrs.get("location"), "/analytics")

                # All HTML pages
                for route in ("/", "/analytics", "/diagnostics", "/profile", "/archive",
                              "/results?id=s_http", "/replay?id=s_http&round=1"):
                    st, _, body = call_handler(srv, "GET", route)
                    text = body.decode("utf-8")
                    self.assertEqual(st, 200, f"{route} -> {st}")
                    self.assertNotIn("__INITIAL_STATE__", text)
                    self.assertNotIn("__SITE_HEADER__", text)
                    if route == "/":
                        self.assertNotIn('class="title-top"', text)
                    else:
                        self.assertIn('href="/style.css"', text)
                        self.assertIn('href="/standings.css"', text)
                        self.assertIn('class="site-nav"', text)
                        self.assertIn('← 主菜单', text)
                        tabs = [
                            text.find(">总览排行<"),
                            text.find(">战术诊断<"),
                            text.find(">选手档案<"),
                            text.find(">对局档案<"),
                        ]
                        self.assertTrue(all(pos > 0 for pos in tabs), f"{route} missing nav tabs")
                        self.assertEqual(tabs, sorted(tabs), f"{route} nav tab order mismatch")
                        if route in ("/analytics", "/diagnostics", "/profile", "/archive"):
                            self.assertEqual(text.count('aria-current="page"'), 1, f"{route} aria-current")
                        else:
                            self.assertIn('nav-tab is-parent', text, f"{route} missing parent nav state")
                            self.assertIn('>对局档案<', text)

                # All static assets
                for asset in ASSETS:
                    st, _, body = call_handler(srv, "GET", asset)
                    self.assertEqual(st, 200, f"{asset} -> {st}")
                    self.assertGreater(len(body), 50)

                # JSON APIs
                for api in ("/api/analytics", "/api/archive", "/api/summary?id=s_http"):
                    st, _, body = call_handler(srv, "GET", api)
                    self.assertEqual(st, 200, f"{api} -> {st}")
                    self.assertIsInstance(json.loads(body.decode("utf-8")), dict)

                # Gzipped /api/replay
                st, hdrs, body = call_handler(
                    srv, "GET", "/api/replay?id=s_http&round=1",
                    headers={"Accept-Encoding": "gzip"},
                )
                self.assertEqual(st, 200)
                self.assertEqual(hdrs.get("content-encoding"), "gzip")
                rp = json.loads(gzip.decompress(body).decode("utf-8"))
                self.assertTrue(rp["verified"])
                self.assertGreater(len(rp["frames"]), 2)

                # POST /api/db/compact
                st, _, body = call_handler(srv, "POST", "/api/db/compact")
                self.assertEqual(st, 200)
                self.assertEqual(json.loads(body.decode("utf-8"))["deleted_rows"], 0)

    def test_fine_grained_terrain_posture_cause_factors_and_phases(self):
        # Build a 5x3 test arena exercising all 8 macro terrain classes:
        # Columns 0..2, Rows 0..1 form a 3x2 open room (cells 0,1,2,5,6,7) -> cell 6? Wait: let's design a crisp 5x3:
        # Outer boundary 400x240:
        # - Open 3x3 room on cols 0..2, rows 0..2 -> cell (1,1) has degree 4 => room_core; cell (0,0) has degree 2 => room_edge!
        # - Wall between col 2 and 3 except opening at row 1 -> col 3..4 has corridors/corners/t_junction/dead_end!
        w, h = 400, 240
        outer = ((0, 0, w, 0), (0, h, w, h), (0, 0, 0, h), (w, 0, w, h))
        # Separate col 2 and col 3 at rows 0 and 2 (leaving passage at row 1):
        # Add wall (240,0)-(240,80), (240,160)-(240,240), and wall (320,80)-(400,80) so cell (0,4)=4 is dead_end_tip,
        # cell (0,3)=3 is dead_end_neck leading to 4 (wait: passage (0,3)-(1,3) open, (0,3)-(0,4) open, (0,4) closed below).
        inner = (
            (240, 0, 240, 80),
            (240, 160, 240, 240),
            (320, 80, 400, 80),
        )
        arena = ArenaMap(5, 3, outer + inner, ((40, 40, 0), (360, 200, pi)))
        topo = TerrainTopology(arena)

        # (r=1,c=1) center (120,120): inside 3x3 open room with degree 4 -> room_core
        self.assertEqual(classify_terrain_detail(topo, 120, 120), "room_core")
        # (r=0,c=0) center (40,40): inside 3x3 open room with degree 2 -> room_edge
        self.assertEqual(classify_terrain_detail(topo, 40, 40), "room_edge")
        # (r=0,c=4) center (360,40): leaf cell (deg 1) -> dead_end_tip
        self.assertEqual(classify_terrain_detail(topo, 360, 40), "dead_end_tip")
        # (r=0,c=3) center (280,40): deg 2 leading only into dead_end_tip -> dead_end_neck
        self.assertEqual(classify_terrain_detail(topo, 280, 40), "dead_end_neck")
        # (r=1,c=3) center (280,120): connects left, up, right, down -> crossroad (not in 2x2 room since (0,2)-(0,3) walled and (2,2)-(2,3) walled, wait (1,3)-(1,4)-(2,4)-(2,3) is a 2x2 room! Let's wall (240,160)-(320,160)?)
        # Test explicit T-junction, corridor, corner, crossroad on a second minimal arena
        inner2 = (
            (0, 80, 80, 80),      # isolate (0,0) dead_end
            (160, 80, 240, 80),   # cycle around (1,0)-(2,0)-(3,0)-(3,1)-(2,1)-(1,1)
            (0, 160, 160, 160),   # bottom corridor
            (240, 160, 320, 160),
        )
        arena2 = ArenaMap(4, 3, ((0, 0, 320, 0), (0, 240, 320, 240), (0, 0, 0, 240), (320, 0, 320, 240)) + inner2,
                          ((40, 40, 0), (280, 200, pi)))
        topo2 = TerrainTopology(arena2)
        self.assertEqual(classify_terrain_detail(topo2, 120, 40), "t_junction")
        self.assertEqual(classify_terrain_detail(topo2, 200, 40), "corridor")
        self.assertEqual(classify_terrain_detail(topo2, 280, 40), "corner")
        self.assertEqual(classify_terrain_detail(topo2, 200, 120), "t_junction")

        # Pure crossroad (degree 4 on a cycle, NOT part of any 2x2 open room):
        # 5x5 arena with the 4 diagonal cells (1,1),(1,3),(3,1),(3,3) walled off as pillars
        def box_walls(c, r):
            x0, y0 = c * 80, r * 80
            return (
                (x0, y0, x0 + 80, y0), (x0, y0 + 80, x0 + 80, y0 + 80),
                (x0, y0, x0, y0 + 80), (x0 + 80, y0, x0 + 80, y0 + 80),
            )
        inner3 = box_walls(1, 1) + box_walls(3, 1) + box_walls(1, 3) + box_walls(3, 3)
        arena3 = ArenaMap(5, 5, ((0, 0, 400, 0), (0, 400, 400, 400), (0, 0, 0, 400), (400, 0, 400, 400)) + inner3,
                          ((200, 200, 0), (200, 40, pi)))
        topo3 = TerrainTopology(arena3)
        self.assertEqual(classify_terrain_detail(topo3, 200, 200), "crossroad")

        # Micro-postures
        postures = classify_postures(topo, 18.0, 18.0, victim_speed=0.0, tank_radius=14.0)
        self.assertIn("wall_pinned", postures)
        self.assertIn("map_perimeter", postures)
        self.assertIn("stationary", postures)
        # Right next to interior wall endpoint (240, 80) -> wall_end_snag
        postures_end = classify_postures(topo, 240.0, 98.0, victim_speed=150.0, tank_radius=14.0)
        self.assertIn("wall_end_snag", postures_end)

        # Fine-grained causes
        self.assertEqual(classify_cause_detail("self_kill", weapon="bullet", is_self_kill=True), "self_bullet")
        self.assertEqual(classify_cause_detail("self_kill", weapon="frag", is_self_kill=True), "self_burst")
        self.assertEqual(classify_cause_detail("self_kill", weapon="laser", is_self_kill=True), "self_laser")
        self.assertEqual(classify_cause_detail("bank_shot", weapon="bullet", bounces=2), "bank_precision")
        self.assertEqual(classify_cause_detail("bank_shot", weapon="bullet", bounces=5), "bank_stray")
        self.assertEqual(classify_cause_detail("direct_duel", weapon="bullet", shooter_dist=80.0), "duel_cqc")
        self.assertEqual(classify_cause_detail("direct_duel", weapon="bullet", shooter_dist=200.0), "duel_mid")
        self.assertEqual(classify_cause_detail("direct_duel", weapon="bullet", shooter_dist=340.0), "duel_long")

        # Tactical non-exclusive multi-factors & death phases
        el_mock = {
            "dead_end_depth": 2, "victim_ammo": 0, "nearby_enemies": 2,
            "victim_item": "shield", "victim_controlling": "guided",
            "weapon": "bullet", "bounces": 4,
        }
        factors = classify_tactical_factors(el_mock, ["wall_pinned", "stationary"])
        self.assertEqual(
            set(factors),
            {"in_dead_end", "zero_ammo", "multi_threat", "holding_shield",
             "controlling_item", "high_bounce", "wall_pinned", "stationary"},
        )
        self.assertEqual(classify_death_phase(300, 60), "early")
        self.assertEqual(classify_death_phase(1200, 60), "mid")
        self.assertEqual(classify_death_phase(2400, 60), "late")

    def test_openskill_plackett_luce_zero_sum_ties_debut_and_legacy_recovery(self):
        # 1. Strict zero-sum tie symmetry: 1v1 draw, 3-way tie, 2-way tie for 1st ahead of 3rd
        for entries in (
            [("A", 1), ("B", 1)],
            [("A", 1), ("B", 1), ("C", 1)],
            [("A", 1), ("B", 1), ("C", 3)],
        ):
            keys = [k for k, _ in entries]
            mu = {k: MU0 for k in keys}
            sigma = {k: SIGMA0 for k in keys}
            openskill_step(mu, sigma, entries)
            self.assertAlmostEqual(sum(mu.values()), len(keys) * MU0, places=9)
            if len({rk for _, rk in entries}) == 1:
                for k in keys:
                    self.assertAlmostEqual(mu[k], MU0, places=9)
            else:
                self.assertAlmostEqual(mu["A"], mu["B"], places=9)
                self.assertGreater(mu["A"], MU0)
                self.assertLess(mu["C"], MU0)

        # 2. Fast convergence, multiplicative strength & mid-series debut null prefix
        rounds_seq = []
        for i in range(10):
            rounds_seq.append({
                "series_id": "s1",
                "entries": [("Alpha", 1), ("Beta", 2), ("Gamma", 3), ("Delta", 4)],
            })
        for i in range(10):
            rounds_seq.append({
                "series_id": "s2",
                "entries": [("Alpha", 1), ("Beta", 2), ("Newcomer", 3), ("Gamma", 4), ("Delta", 5)],
            })
        ratings, hist = compute_openskill_ratings(
            rounds_seq, ["Alpha", "Beta", "Newcomer", "Gamma", "Delta"]
        )
        self.assertGreater(ratings["Alpha"]["elo"], 1800)
        self.assertLess(ratings["Delta"]["elo"], 1250)
        self.assertGreater(ratings["Alpha"]["strength"], 2.5)
        self.assertGreater(ratings["Alpha"]["strength_vs_min"], 5.0)
        self.assertEqual(hist["series_breaks"], [10])
        # Newcomer must be None for rounds 0..9 and non-None from round 10 onward
        self.assertTrue(all(v is None for v in hist["rating"]["Newcomer"][:10]))
        self.assertTrue(all(v is not None for v in hist["rating"]["Newcomer"][10:]))
        # Win share at every snapshot sums to ~100%
        for idx in (0, 9, 10, 19):
            tot_w = sum(
                hist["win_share"][k][idx]
                for k in hist["win_share"]
                if hist["win_share"][k][idx] is not None
            )
            self.assertAlmostEqual(tot_w, 100.0, delta=0.5)

        # 3. Legacy round placement reconstruction from events.eliminated when round_stats is absent
        with TemporaryDirectory() as tmp:
            h = LocalHistory(Path(tmp) / "leg_place.sqlite3")
            roster = _make_roster(3)
            rules = Rules(powerups_enabled=True).public()
            h.create("leg", "ai", 42, "0.9.0", "0.16", rules, roster)
            for rn in range(1, 6):
                plan = plan_round(42, 3, rn, set())
                rec = {
                    "result": {"tick": 400, "reason": "last_survivor",
                               "scores": [[1, 1], [0, 1], [0, 1]],
                               "states": ["alive", "eliminated", "eliminated"]},
                    "forfeits": {},
                }
                # Seat 2 dies early (tick 80), Seat 1 survives much longer (tick 320) -> Seat 1 = #2, Seat 2 = #3
                evs = [
                    {"tick": 80, "kind": "eliminated", "seat": 2, "hits": [{"owner_id": 0}]},
                    {"tick": 320, "kind": "eliminated", "seat": 1, "hits": [{"owner_id": 0}]},
                    {"tick": 400, "kind": "finished", "reason": "last_survivor", "scoring": [0]},
                ]
                h.save_round("leg", plan, rec, evs, [2, 0, 0], [0, 1, 1])
            an = h.analytics(group_by="model")
            lb = {r["name"]: r for r in an["leaderboard"]}
            # ChatGPT (seat 0) > Gemini (seat 1, #2 every round) > DeepSeek (seat 2, #3 every round)
            self.assertGreater(lb["ChatGPT"]["elo"], lb["Gemini"]["elo"])
            self.assertGreater(lb["Gemini"]["elo"], lb["DeepSeek"]["elo"])
            self.assertEqual(lb["Gemini"]["top2_rate"], 100.0)
            self.assertEqual(lb["DeepSeek"]["top2_rate"], 0.0)


if __name__ == "__main__":
    unittest.main()
