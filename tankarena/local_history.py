"""SQLite storage (WAL mode) for local rounds, semantic events, replays, and rich analytics."""

import re
from collections import Counter, defaultdict, deque
from contextlib import closing, contextmanager, nullcontext
from datetime import datetime, timezone
from functools import lru_cache
from json import dumps, loads
from math import ceil
from pathlib import Path
from sqlite3 import OperationalError, Row, connect
from tempfile import TemporaryDirectory
from threading import Lock, local as thread_local

from .analytics import (
    CAUSE_DETAIL_LABELS,
    CAUSE_LABELS,
    FACTOR_LABELS,
    PHASE_LABELS,
    POSTURE_LABELS,
    TERRAIN_DETAIL_LABELS,
    TERRAIN_LABELS,
    WEAPON_LABELS,
    classify_cause_detail,
    classify_death_phase,
    classify_postures,
    classify_tactical_factors,
    classify_terrain_detail,
)
from .insights import Insights, styles
from .rating import compute_openskill_ratings
from .review_terrain import review_topology
from .rules import CELL_SIZE, COLORS
from .standings import challenge_summary, personal_summary, score_history, select_rounds, solo_challenges, team_series

PERSISTED_EVENT_KINDS = frozenset({
    "box_spawned", "box_expired", "pickup", "used", "shield_blocked",
    "laser", "burst_exploded", "eliminated", "forfeit", "finished",
})
NOISE_EVENT_KINDS = ("shot", "bounce", "projectile_end", "reloaded")
POWERUP_KINDS = ("laser", "shield", "burst", "guided")
ITEM_LABELS = {"laser": "反弹激光", "shield": "无敌护盾", "burst": "爆裂弹", "guided": "手控弹"}
CANONICAL_COLORS = {
    "MiniMax": "#e34849",
    "ChatGPT": "#2baa65",
    "Codex": "#2baa65",
    "DeepSeek": "#387de0",
    "Gemini": "#b678e1",
    "Claude": "#f28c28",
    "Player": "#1e2028",
    "黑车": "#1e2028",
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS series (
    id TEXT PRIMARY KEY, mode TEXT NOT NULL, seed TEXT NOT NULL,
    started_at TEXT NOT NULL, settled_at TEXT, engine TEXT NOT NULL,
    ruleset TEXT NOT NULL, rules_json TEXT NOT NULL, roster_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS rounds (
    series_id TEXT NOT NULL REFERENCES series(id), number INTEGER NOT NULL,
    map_seed TEXT NOT NULL, item_seed TEXT NOT NULL, arena_json TEXT NOT NULL,
    bot_seeds_json TEXT NOT NULL, duration_ticks INTEGER NOT NULL, reason TEXT NOT NULL,
    completed_at TEXT NOT NULL, PRIMARY KEY (series_id, number)
);
CREATE TABLE IF NOT EXISTS entrants (
    series_id TEXT NOT NULL, round_number INTEGER NOT NULL, seat INTEGER NOT NULL,
    score INTEGER NOT NULL, kills INTEGER NOT NULL, deaths INTEGER NOT NULL DEFAULT 0,
    state TEXT NOT NULL, forfeit TEXT,
    PRIMARY KEY (series_id, round_number, seat),
    FOREIGN KEY (series_id, round_number) REFERENCES rounds(series_id, number)
);
CREATE TABLE IF NOT EXISTS events (
    series_id TEXT NOT NULL, round_number INTEGER NOT NULL, sequence INTEGER NOT NULL,
    tick INTEGER NOT NULL, kind TEXT NOT NULL, detail_json TEXT NOT NULL,
    PRIMARY KEY (series_id, round_number, sequence),
    FOREIGN KEY (series_id, round_number) REFERENCES rounds(series_id, number)
);
CREATE TABLE IF NOT EXISTS eliminations (
    series_id TEXT NOT NULL,
    round_number INTEGER NOT NULL,
    seq INTEGER NOT NULL,
    tick INTEGER NOT NULL,
    victim_seat INTEGER NOT NULL,
    victim_name TEXT NOT NULL,
    victim_sha TEXT,
    killer_seat INTEGER,
    killer_name TEXT,
    killer_sha TEXT,
    is_self_kill INTEGER NOT NULL DEFAULT 0,
    is_friendly_fire INTEGER NOT NULL DEFAULT 0,
    weapon TEXT NOT NULL,
    bounces INTEGER NOT NULL DEFAULT 0,
    shield_pierced INTEGER NOT NULL DEFAULT 0,
    shooter_dist REAL,
    shooter_cell_dist INTEGER,
    death_x REAL NOT NULL,
    death_y REAL NOT NULL,
    cell_degree INTEGER NOT NULL,
    dead_end_depth INTEGER NOT NULL DEFAULT 0,
    terrain_tag TEXT NOT NULL,
    nearby_enemies INTEGER NOT NULL DEFAULT 0,
    victim_ammo INTEGER NOT NULL DEFAULT 0,
    victim_item TEXT,
    victim_controlling TEXT,
    victim_speed REAL NOT NULL DEFAULT 0,
    cause_tag TEXT NOT NULL,
    PRIMARY KEY (series_id, round_number, seq),
    FOREIGN KEY (series_id, round_number) REFERENCES rounds(series_id, number)
);
CREATE TABLE IF NOT EXISTS round_stats (
    series_id TEXT NOT NULL,
    round_number INTEGER NOT NULL,
    seat INTEGER NOT NULL,
    bot_name TEXT NOT NULL,
    bot_sha TEXT,
    placement INTEGER NOT NULL,
    survival_ticks INTEGER NOT NULL,
    shots_fired INTEGER NOT NULL DEFAULT 0,
    self_kills INTEGER NOT NULL DEFAULT 0,
    friendly_kills INTEGER NOT NULL DEFAULT 0,
    boxes_picked INTEGER NOT NULL DEFAULT 0,
    items_used INTEGER NOT NULL DEFAULT 0,
    shield_blocks INTEGER NOT NULL DEFAULT 0,
    zero_ammo_ticks INTEGER NOT NULL DEFAULT 0,
    ammo_sum INTEGER NOT NULL DEFAULT 0,
    dead_end_ticks INTEGER NOT NULL DEFAULT 0,
    death_order INTEGER NOT NULL DEFAULT 0,
    elim_tick INTEGER,
    distance_moved REAL NOT NULL DEFAULT 0,
    move_fwd_ticks INTEGER NOT NULL DEFAULT 0,
    move_rev_ticks INTEGER NOT NULL DEFAULT 0,
    turn_ticks INTEGER NOT NULL DEFAULT 0,
    item_hold_ticks INTEGER NOT NULL DEFAULT 0,
    shield_active_ticks INTEGER NOT NULL DEFAULT 0,
    powerup_json TEXT NOT NULL DEFAULT '{}',
    decisions INTEGER NOT NULL DEFAULT 0,
    latency_avg_ms REAL,
    latency_p95_ms REAL,
    latency_max_ms REAL,
    timeouts INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (series_id, round_number, seat),
    FOREIGN KEY (series_id, round_number) REFERENCES rounds(series_id, number)
);
CREATE TABLE IF NOT EXISTS replays (
    series_id TEXT NOT NULL,
    round_number INTEGER NOT NULL,
    format_version INTEGER NOT NULL DEFAULT 1,
    codec TEXT NOT NULL DEFAULT 'zlib',
    ticks INTEGER NOT NULL,
    seat_count INTEGER NOT NULL,
    action_blob BLOB NOT NULL,
    forfeits_json TEXT NOT NULL DEFAULT '{}',
    final_hash TEXT NOT NULL,
    raw_bytes INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (series_id, round_number),
    FOREIGN KEY (series_id, round_number) REFERENCES rounds(series_id, number)
);
CREATE INDEX IF NOT EXISTS idx_series_mode_started ON series(mode, started_at);
CREATE INDEX IF NOT EXISTS idx_round_stats_bot ON round_stats(bot_name);
CREATE INDEX IF NOT EXISTS idx_eliminations_victim ON eliminations(victim_name);
CREATE INDEX IF NOT EXISTS idx_eliminations_killer ON eliminations(killer_name);
CREATE INDEX IF NOT EXISTS idx_events_kind ON events(kind);
CREATE TABLE IF NOT EXISTS sync_known (
    sid TEXT PRIMARY KEY REFERENCES series(id) ON DELETE CASCADE, fingerprint TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sync_deleted (sid TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS sync_status (id INTEGER PRIMARY KEY CHECK(id=1), synced_at TEXT, revision TEXT);

"""

_ROUND_STATS_MIGRATIONS = (
    ("death_order", "INTEGER NOT NULL DEFAULT 0"),
    ("elim_tick", "INTEGER"),
    ("distance_moved", "REAL NOT NULL DEFAULT 0"),
    ("move_fwd_ticks", "INTEGER NOT NULL DEFAULT 0"),
    ("move_rev_ticks", "INTEGER NOT NULL DEFAULT 0"),
    ("turn_ticks", "INTEGER NOT NULL DEFAULT 0"),
    ("item_hold_ticks", "INTEGER NOT NULL DEFAULT 0"),
    ("shield_active_ticks", "INTEGER NOT NULL DEFAULT 0"),
    ("powerup_json", "TEXT NOT NULL DEFAULT '{}'"),
    ("decisions", "INTEGER NOT NULL DEFAULT 0"),
    ("latency_avg_ms", "REAL"),
    ("latency_p95_ms", "REAL"),
    ("latency_max_ms", "REAL"),
    ("timeouts", "INTEGER NOT NULL DEFAULT 0"),
    ("friendly_kills", "INTEGER NOT NULL DEFAULT 0"),
)

_TEAM_SUFFIX_RE = re.compile(r"-\d+号$")


def _base_model_name(name, roster_entry=None):
    if isinstance(roster_entry, dict) and roster_entry.get("model"):
        return str(roster_entry["model"])
    if not name:
        return ""
    return _TEAM_SUFFIX_RE.sub("", str(name))


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def pack(value):
    return dumps(value, ensure_ascii=False, separators=(",", ":"))


def is_practice(roster):
    return any(entry.get("controller") == "stationary" for entry in roster)


def roster_sha8(entry):
    if entry is None:
        return None
    sha8 = entry.get("sha8")
    if sha8:
        return sha8
    sha = entry.get("sha256")
    return sha[:8] if isinstance(sha, str) and sha else None


def _lineup_key(row, roster):
    """Seat order can change without changing the set of competing versions."""
    members = []
    for entry in roster:
        digest = roster_sha8(entry)
        if not digest and entry.get("kind") != "human":
            return None
        members.append((entry.get("team") or "", entry["name"], digest or "human"))
    return row["mode"], row["ruleset"], tuple(sorted(members))


def add_kills(counts, events, teams=None):
    for event in events:
        if event["kind"] == "eliminated":
            attackers = {hit["owner_id"] for hit in event["hits"] if hit.get("owner_id") is not None}
            if len(attackers) == 1:
                attacker = next(iter(attackers))
                victim = event["seat"]
                if attacker is not None and attacker != victim:
                    if teams is not None and teams[attacker] == teams[victim]:
                        continue
                    counts[attacker] += 1


def add_friendly_kills(counts, events, teams=None):
    if teams is None:
        return
    for event in events:
        if event["kind"] == "eliminated":
            attackers = {hit["owner_id"] for hit in event["hits"] if hit.get("owner_id") is not None}
            if len(attackers) == 1:
                attacker = next(iter(attackers))
                victim = event["seat"]
                if attacker is not None and attacker != victim and teams[attacker] == teams[victim]:
                    counts[attacker] += 1


def add_deaths(counts, events):
    for event in events:
        if event["kind"] == "eliminated":
            seat = event.get("seat")
            if seat is not None and 0 <= seat < len(counts):
                counts[seat] = 1


def _safe_loads_dict(raw):
    if not raw:
        return {}
    try:
        parsed = loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    except (ValueError, TypeError):
        return {}


LAB_KINDS = {"duel": "单挑", "melee": "多人混战", "paired": "同图换版", "team": "阵营对战"}
LAB_FILTERS = ("kind", "owner", "batch", "arm")
LAB_SCHEMA = """
CREATE TABLE IF NOT EXISTS lab_series (
    series_id TEXT PRIMARY KEY REFERENCES series(id) ON DELETE CASCADE,
    owner TEXT NOT NULL, batch TEXT NOT NULL,
    kind TEXT NOT NULL CHECK(kind IN ('duel','melee','paired','team')),
    arm TEXT NOT NULL DEFAULT '', case_no INTEGER NOT NULL, note TEXT NOT NULL DEFAULT ''
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_lab_case ON lab_series(owner, batch, arm, case_no);
"""


def _filter_experiments(clauses, params, experiment):
    # Both the archive and analytics use this same selection before pagination or ranking.
    fields = [field for field in LAB_FILTERS if experiment and experiment.get(field)]
    if fields:
        where = " AND ".join(field + "=?" for field in fields)
        clauses.append(f"s.id IN (SELECT series_id FROM lab_series WHERE {where})")
        params.extend(experiment[field] for field in fields)


def archive_filter(*, ruleset=None, mode=None, status=None, experiment=None):
    """Build the shared, parameterized selection for archive pages and their clips."""
    clauses, params = [], []
    _filter_experiments(clauses, params, experiment)
    if ruleset:
        clauses.append("s.ruleset = ?")
        params.append(ruleset)
    if mode:
        clauses.append("s.mode = ?")
        params.append(mode)
    if status == "settled":
        clauses.append("s.settled_at IS NOT NULL")
    elif status == "active":
        clauses.append("s.settled_at IS NULL")
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    return where, params


class LocalHistory:
    def __init__(self, path, *, keep_open=False, lab=False):
        self.path = Path(path).resolve()
        self.lab = lab
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._keep_open = keep_open
        self._tls = thread_local()
        self._conn_lock = Lock()
        self._open_conns = []
        with closing(connect(self.path, timeout=5.0)) as init_db:
            tables = {r[0] for r in init_db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if tables and ("lab_series" in tables) != lab:
                raise ValueError("数据库用途不匹配，请将正式库和实验库指向两个独立文件。")
            init_db.execute("PRAGMA journal_mode = WAL")
            try:
                init_db.execute("SELECT json_extract('{}', '$.runtime')")
                self._sqlite_json = True
            except OperationalError:  # Older builds without the SQLite JSON extension.
                self._sqlite_json = False
            init_db.execute("PRAGMA synchronous = NORMAL")
            init_db.execute("PRAGMA foreign_keys = ON")
            init_db.executescript(SCHEMA)
            if lab:
                init_db.executescript(LAB_SCHEMA)
            # Invalidate only a changed series, including edits by older app versions.
            tracked = ("series", "rounds", "entrants", "events", "eliminations", "round_stats", "replays")
            for table in tracked + (("lab_series",) if lab else ()):
                key = "id" if table == "series" else "series_id"
                for operation, source in (("INSERT", "NEW"), ("UPDATE", "OLD"), ("DELETE", "OLD")):
                    init_db.execute(f"""CREATE TRIGGER IF NOT EXISTS sync_{table}_{operation}
                        AFTER {operation} ON {table} BEGIN
                        DELETE FROM sync_known WHERE sid={source}.{key}; END""")
            ent_cols = {row[1] for row in init_db.execute("PRAGMA table_info(entrants)")}
            if "deaths" not in ent_cols:
                init_db.execute("ALTER TABLE entrants ADD COLUMN deaths INTEGER NOT NULL DEFAULT 0")
                init_db.execute("UPDATE entrants SET deaths = CASE WHEN state = 'eliminated' THEN 1 ELSE 0 END")
            el_cols = {row[1] for row in init_db.execute("PRAGMA table_info(eliminations)")}
            if "is_friendly_fire" not in el_cols:
                init_db.execute("ALTER TABLE eliminations ADD COLUMN is_friendly_fire INTEGER NOT NULL DEFAULT 0")
            rs_cols = {row[1] for row in init_db.execute("PRAGMA table_info(round_stats)")}
            for col_name, col_def in _ROUND_STATS_MIGRATIONS:
                if col_name not in rs_cols:
                    init_db.execute(f"ALTER TABLE round_stats ADD COLUMN {col_name} {col_def}")
            # Idempotent historical display-name & filename migration: Codex / bot_codex.py -> ChatGPT / bot_chatgpt.py
            init_db.execute("UPDATE round_stats SET bot_name = 'ChatGPT' WHERE bot_name = 'Codex'")
            init_db.execute("UPDATE eliminations SET victim_name = 'ChatGPT' WHERE victim_name = 'Codex'")
            init_db.execute("UPDATE eliminations SET killer_name = 'ChatGPT' WHERE killer_name = 'Codex'")
            legacy_series = init_db.execute(
                "SELECT id, roster_json FROM series WHERE roster_json LIKE '%\"Codex\"%' OR roster_json LIKE '%\"bot_codex.py\"%'"
            ).fetchall()
            for sid, rjson in legacy_series:
                try:
                    roster = loads(rjson)
                except (ValueError, TypeError):
                    continue
                changed = False
                for entry in roster:
                    if isinstance(entry, dict):
                        if entry.get("name") == "Codex":
                            entry["name"] = "ChatGPT"
                            changed = True
                        if entry.get("source") == "bot_codex.py":
                            entry["source"] = "bot_chatgpt.py"
                            changed = True
                if changed:
                    init_db.execute("UPDATE series SET roster_json = ? WHERE id = ?", (pack(roster), sid))
            init_db.commit()

    def _open_conn(self):
        db = connect(self.path, timeout=5.0)
        db.row_factory = Row
        db.execute("PRAGMA foreign_keys = ON")
        db.execute("PRAGMA synchronous = NORMAL")
        db.execute("PRAGMA busy_timeout = 5000")
        return db

    def close_thread(self):
        """Release a cached SQLite connection on the worker that opened it."""
        db = getattr(self._tls, "conn", None)
        if db is not None:
            del self._tls.conn
            with self._conn_lock:
                if db in self._open_conns:
                    self._open_conns.remove(db)
            db.close()

    def close(self):
        with self._conn_lock:
            conns, self._open_conns = self._open_conns, []
        self._tls = thread_local()
        for db in conns:
            try:
                db.close()
            except Exception:
                pass

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self.close()

    @contextmanager
    def connection(self):
        if not self._keep_open:
            with closing(self._open_conn()) as db:
                with db:
                    yield db
            return
        db = getattr(self._tls, "conn", None)
        if db is None:
            db = self._open_conn()
            self._tls.conn = db
            with self._conn_lock:
                self._open_conns.append(db)
        with db:
            yield db

    def _disk_bytes(self):
        total = 0
        for suffix in ("", "-wal", "-shm"):
            candidate = Path(str(self.path) + suffix)
            try:
                if candidate.is_file():
                    total += candidate.stat().st_size
            except OSError:
                pass
        return total

    def db_stats(self):
        with self.connection() as db:
            series_count = db.execute("SELECT COUNT(*) FROM series").fetchone()[0]
            round_count = db.execute("SELECT COUNT(*) FROM rounds").fetchone()[0]
            elim_count = db.execute("SELECT COUNT(*) FROM eliminations WHERE weapon != 'forfeit'").fetchone()[0]
            event_count = db.execute("SELECT COUNT(*) FROM events").fetchone()[0]
            placeholders = ",".join("?" for _ in NOISE_EVENT_KINDS)
            noise_count = db.execute(
                f"SELECT COUNT(*) FROM events WHERE kind IN ({placeholders})", NOISE_EVENT_KINDS
            ).fetchone()[0]
            rp = db.execute(
                "SELECT COUNT(*) AS n, COALESCE(SUM(LENGTH(action_blob)), 0) AS comp, "
                "COALESCE(SUM(raw_bytes), 0) AS raw FROM replays"
            ).fetchone()
        return {
            "file_bytes": self._disk_bytes(),
            "series_count": series_count,
            "round_count": round_count,
            "elimination_count": elim_count,
            "event_count": event_count,
            "noise_event_count": noise_count,
            "semantic_event_count": max(0, event_count - noise_count),
            "replay_count": rp["n"],
            "replay_bytes": rp["comp"],
            "replay_raw_bytes": rp["raw"],
        }

    def compact_noise_events(self):
        """Delete high-frequency legacy noise rows from events and VACUUM the database."""
        before = self._disk_bytes()
        placeholders = ",".join("?" for _ in NOISE_EVENT_KINDS)
        with self.connection() as db:
            cursor = db.execute(f"DELETE FROM events WHERE kind IN ({placeholders})", NOISE_EVENT_KINDS)
            deleted = cursor.rowcount
        self.close()
        with closing(connect(self.path, timeout=15.0, isolation_level=None)) as db:
            db.execute("PRAGMA busy_timeout = 15000")
            db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            db.execute("VACUUM")
            db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        after = self._disk_bytes()
        return {
            "deleted_rows": deleted,
            "before_bytes": before,
            "after_bytes": after,
            "saved_bytes": max(0, before - after),
            "stats": self.db_stats(),
        }

    def create(self, series_id, mode, seed, engine, ruleset, rules, roster, *, experiment=None,
               _db=None, started_at=None):
        if self.lab != (experiment is not None):
            raise ValueError("实验场次需要单独的实验库和批次信息。")
        with self.connection() if _db is None else nullcontext(_db) as db:
            db.execute(
                """INSERT INTO series
                   (id, mode, seed, started_at, engine, ruleset, rules_json, roster_json)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (series_id, mode, str(seed), started_at or now(), engine, ruleset, pack(rules), pack(roster)),
            )
            if experiment is not None:
                db.execute(
                    "INSERT INTO lab_series (series_id,owner,batch,kind,arm,case_no,note) VALUES (?,?,?,?,?,?,?)",
                    (series_id, experiment["owner"], experiment["batch"], experiment["kind"],
                     experiment.get("arm", ""), experiment["case_no"], experiment.get("note", "")),
                )

    def experiments(self):
        if not self.lab:
            return []
        with self.connection() as db:
            return [dict(row) for row in db.execute(
                """SELECT l.owner,l.batch,l.kind,l.arm,l.note,COUNT(*) AS rounds
                   FROM lab_series l JOIN rounds r ON l.series_id=r.series_id
                   GROUP BY l.owner,l.batch,l.kind,l.arm,l.note
                   ORDER BY l.owner,l.batch,l.arm"""
            )]

    def lookup(self, series_id):
        with self.connection() as db:
            row = db.execute("SELECT * FROM series WHERE id = ?", (series_id,)).fetchone()
            if row is None:
                return None
            data = dict(row)
            data["rules"] = loads(data.pop("rules_json"))
            data["roster"] = loads(data.pop("roster_json"))
            return data

    def arenas(self, series_id):
        with self.connection() as db:
            rows = db.execute("SELECT arena_json FROM rounds WHERE series_id = ?", (series_id,))
            return {tuple(map(tuple, loads(row["arena_json"])["walls"])) for row in rows}

    def save_round(self, series_id, plan, record, events, kills, deaths=None,
                   eliminations=None, round_stats=None, replay=None, *, _db=None):
        result = record["result"]
        # Older callers counted all exits, including technical forfeits.
        deaths = [int(st == "eliminated") for st in result["states"]]
        if replay is None and isinstance(record, dict):
            replay = record.get("replay")
        with self.connection() if _db is None else nullcontext(_db) as db:
            db.execute(
                """INSERT INTO rounds VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (series_id, plan.number, str(plan.map_seed), str(plan.item_seed),
                 pack({**plan.arena.public(), "spawns": plan.arena.spawns,
                       **({"runtime": record["runtime"]} if record.get("runtime") else {})}), pack(plan.bot_seeds),
                 result["tick"], result["reason"], now()),
            )
            db.executemany(
                """INSERT INTO entrants
                   (series_id, round_number, seat, score, kills, deaths, state, forfeit)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                [(series_id, plan.number, seat, score[0], kills[seat], deaths[seat], result["states"][seat],
                  record["forfeits"].get(seat)) for seat, score in enumerate(result["scores"])],
            )
            if events:
                db.executemany(
                    "INSERT INTO events VALUES (?, ?, ?, ?, ?, ?)",
                    [(series_id, plan.number, sequence, event["tick"], event["kind"], pack(event))
                     for sequence, event in enumerate(events)],
                )
            if eliminations:
                db.executemany(
                    """INSERT INTO eliminations (
                           series_id, round_number, seq, tick,
                           victim_seat, victim_name, victim_sha,
                           killer_seat, killer_name, killer_sha,
                           is_self_kill, is_friendly_fire, weapon, bounces, shield_pierced,
                           shooter_dist, shooter_cell_dist, death_x, death_y,
                           cell_degree, dead_end_depth, terrain_tag, nearby_enemies,
                           victim_ammo, victim_item, victim_controlling, victim_speed, cause_tag
                       ) VALUES (
                           ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?
                       )""",
                    [(
                        series_id, plan.number, seq, e["tick"],
                        e["victim_seat"], e["victim_name"], e.get("victim_sha"),
                        e.get("killer_seat"), e.get("killer_name"), e.get("killer_sha"),
                        int(bool(e.get("is_self_kill", False))),
                        int(bool(e.get("is_friendly_fire", False))),
                        e["weapon"],
                        int(e.get("bounces", 0)), int(bool(e.get("shield_pierced", False))),
                        e.get("shooter_dist"), e.get("shooter_cell_dist"),
                        float(e["death_x"]), float(e["death_y"]),
                        int(e["cell_degree"]), int(e.get("dead_end_depth", 0)),
                        e["terrain_tag"], int(e.get("nearby_enemies", 0)),
                        int(e.get("victim_ammo", 0)), e.get("victim_item"),
                        e.get("victim_controlling"), float(e.get("victim_speed", 0.0)),
                        e["cause_tag"],
                    ) for seq, e in enumerate(eliminations)],
                )
            if round_stats:
                db.executemany(
                    """INSERT INTO round_stats (
                           series_id, round_number, seat, bot_name, bot_sha,
                           placement, survival_ticks, shots_fired, self_kills, friendly_kills,
                           boxes_picked, items_used, shield_blocks,
                           zero_ammo_ticks, ammo_sum, dead_end_ticks,
                           death_order, elim_tick, distance_moved,
                           move_fwd_ticks, move_rev_ticks, turn_ticks,
                           item_hold_ticks, shield_active_ticks, powerup_json,
                           decisions, latency_avg_ms, latency_p95_ms, latency_max_ms, timeouts
                       ) VALUES (
                           ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                           ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?
                       )""",
                    [(
                        series_id, plan.number, s["seat"], s["bot_name"], s.get("bot_sha"),
                        int(s["placement"]), int(s["survival_ticks"]),
                        int(s.get("shots_fired", 0)), int(s.get("self_kills", 0)),
                        int(s.get("friendly_kills", 0)),
                        int(s.get("boxes_picked", 0)), int(s.get("items_used", 0)),
                        int(s.get("shield_blocks", 0)), int(s.get("zero_ammo_ticks", 0)),
                        int(s.get("ammo_sum", 0)), int(s.get("dead_end_ticks", 0)),
                        int(s.get("death_order", 0)), s.get("elim_tick"),
                        round(float(s.get("distance_moved", 0.0)), 1),
                        int(s.get("move_fwd_ticks", 0)), int(s.get("move_rev_ticks", 0)),
                        int(s.get("turn_ticks", 0)), int(s.get("item_hold_ticks", 0)),
                        int(s.get("shield_active_ticks", 0)),
                        s["powerup_json"] if isinstance(s.get("powerup_json"), str)
                        else pack(s.get("powerups", {})),
                        int(s.get("decisions", 0)),
                        s.get("latency_avg_ms"), s.get("latency_p95_ms"), s.get("latency_max_ms"),
                        int(s.get("timeouts", 0)),
                    ) for s in round_stats],
                )
            if replay is not None:
                db.execute(
                    """INSERT INTO replays (
                           series_id, round_number, format_version, codec, ticks,
                           seat_count, action_blob, forfeits_json, final_hash, raw_bytes
                       ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        series_id, plan.number,
                        int(replay.get("format_version", 1)),
                        str(replay.get("codec", "zlib")),
                        int(replay["ticks"]), int(replay["seat_count"]),
                        replay["action_blob"],
                        replay.get("forfeits_json", "{}"),
                        str(replay.get("final_hash", "")),
                        int(replay.get("raw_bytes", 0)),
                    ),
                )

    def settle(self, series_id):
        with self.connection() as db:
            db.execute("UPDATE series SET settled_at = ? WHERE id = ? AND settled_at IS NULL", (now(), series_id))

    @staticmethod
    def remove_series(db, series_id):
        for tbl in ("replays", "eliminations", "round_stats", "events", "entrants", "rounds"):
            db.execute(f"DELETE FROM {tbl} WHERE series_id = ?", (series_id,))
        db.execute("DELETE FROM series WHERE id = ?", (series_id,))

    def sync_status(self):
        with self.connection() as db:
            row = db.execute("SELECT synced_at FROM sync_status WHERE id=1").fetchone()
            pending = db.execute("SELECT COUNT(*) FROM sync_deleted").fetchone()[0]
            return {"synced_at": row[0] if row else None, "pending": pending}

    def delete_series(self, series_id):
        """Permanently delete a series and all its rounds, entrants, events, stats, eliminations, and replays."""
        if self.lab:
            raise ValueError("共享实验记录不能从对局档案中删除。")
        with self.connection() as db:
            row = db.execute("SELECT id FROM series WHERE id = ?", (series_id,)).fetchone()
            if row is None:
                return False
            if db.execute("SELECT 1 FROM rounds WHERE series_id=? LIMIT 1", (series_id,)).fetchone():
                db.execute("INSERT OR IGNORE INTO sync_deleted VALUES (?)", (series_id,))
            self.remove_series(db, series_id)
            return True

    def _format_series_row(self, row):
        record = dict(row)
        roster = loads(record.pop("roster_json"))
        record["practice"] = is_practice(roster)
        record["player"] = next((entry["name"] for entry in roster if entry["kind"] == "human"), None)
        record["tanks"] = [
            entry["name"]
            for entry in roster if entry.get("controller") != "stationary"
        ]
        record["versions"] = [
            {"name": entry["name"], "sha8": roster_sha8(entry)}
            for entry in roster if entry.get("controller") == "strategy"
        ]
        if record.get("mode") == "team":
            red_ents = [e for e in roster if e.get("team") == "red"]
            blue_ents = [e for e in roster if e.get("team") == "blue"]
            red_m = _base_model_name(red_ents[0]["name"], red_ents[0]) if red_ents else "?"
            blue_m = _base_model_name(blue_ents[0]["name"], blue_ents[0]) if blue_ents else "?"
            record["red_model"] = red_m
            record["red_count"] = len(red_ents)
            record["blue_model"] = blue_m
            record["blue_count"] = len(blue_ents)
            record["team_matchup"] = f"红 {len(red_ents)}×{red_m} vs 蓝 {len(blue_ents)}×{blue_m}"
        return record

    def list_series(self):
        with self.connection() as db:
            rows = db.execute(
                """SELECT s.id, s.mode, s.ruleset, s.started_at, s.settled_at, s.roster_json,
                          COUNT(r.number) AS completed_rounds,
                          COUNT(rp.round_number) AS replay_rounds
                   FROM series s
                   LEFT JOIN rounds r ON r.series_id = s.id
                   LEFT JOIN replays rp ON rp.series_id = r.series_id AND rp.round_number = r.number
                   GROUP BY s.id ORDER BY s.started_at DESC, s.rowid DESC"""
            )
            return [self._format_series_row(row) for row in rows]

    def list_series_page(self, *, page=1, page_size=15, ruleset=None, mode=None, status=None,
                         experiment=None):
        page = max(1, int(page))
        page_size = max(1, min(50, int(page_size)))
        where, params = archive_filter(ruleset=ruleset, mode=mode, status=status, experiment=experiment)
        with self.connection() as db:
            rulesets = [r["ruleset"] for r in db.execute(
                "SELECT DISTINCT ruleset FROM series ORDER BY ruleset DESC"
            )]
            modes = [r["mode"] for r in db.execute(
                "SELECT DISTINCT mode FROM series ORDER BY mode"
            )]
            total = db.execute(f"SELECT COUNT(*) FROM series s {where}", params).fetchone()[0]
            total_pages = max(1, ceil(total / page_size)) if total else 1
            page = min(page, total_pages)
            offset = (page - 1) * page_size
            rows = db.execute(
                f"""SELECT s.id, s.mode, s.ruleset, s.started_at, s.settled_at, s.roster_json,
                           COUNT(r.number) AS completed_rounds,
                           COUNT(rp.round_number) AS replay_rounds
                    FROM series s
                    LEFT JOIN rounds r ON r.series_id = s.id
                    LEFT JOIN replays rp ON rp.series_id = r.series_id AND rp.round_number = r.number
                    {where}
                    GROUP BY s.id
                    ORDER BY s.started_at DESC, s.rowid DESC
                    LIMIT ? OFFSET ?""",
                (*params, page_size, offset),
            )
            items = [self._format_series_row(row) for row in rows]
            if self.lab and items:
                ids = [item["id"] for item in items]
                index = {r["series_id"]: dict(r) for r in db.execute(
                    "SELECT * FROM lab_series WHERE series_id IN (" + ",".join("?" for _ in ids) + ")", ids)}
                for item in items:
                    item["experiment"] = index[item["id"]]
        return {
            "items": items,
            "page": page,
            "page_size": page_size,
            "total": total,
            "total_pages": total_pages,
            "filters": {
                "rulesets": rulesets,
                "modes": modes,
                "ruleset": ruleset or "",
                "mode": mode or "",
                "status": status or "",
            },
            "db_stats": self.db_stats(),
        }

    def get_replay_bundle(self, series_id, round_number):
        """Load everything needed to reconstruct and display a single round replay."""
        series = self.lookup(series_id)
        if series is None:
            return None
        with self.connection() as db:
            round_row = db.execute(
                """SELECT number, map_seed, item_seed, arena_json, duration_ticks, reason, completed_at
                   FROM rounds WHERE series_id = ? AND number = ?""",
                (series_id, round_number),
            ).fetchone()
            if round_row is None:
                return None
            replay_row = db.execute(
                """SELECT format_version, codec, ticks, seat_count, action_blob,
                          forfeits_json, final_hash, raw_bytes
                   FROM replays WHERE series_id = ? AND round_number = ?""",
                (series_id, round_number),
            ).fetchone()
            if replay_row is None:
                return None
            elims = [dict(r) for r in db.execute(
                """SELECT seq, tick, victim_seat, victim_name, killer_seat, killer_name,
                          is_self_kill, is_friendly_fire, weapon, bounces, shield_pierced, shooter_dist,
                          terrain_tag, dead_end_depth, cause_tag, victim_ammo, victim_item
                   FROM eliminations WHERE series_id = ? AND round_number = ? ORDER BY seq""",
                (series_id, round_number),
            )]
            rstats = [dict(r) for r in db.execute(
                """SELECT seat, bot_name, placement, survival_ticks, death_order, elim_tick,
                          shots_fired, self_kills, friendly_kills, boxes_picked, items_used, shield_blocks,
                          distance_moved, latency_avg_ms, latency_p95_ms
                   FROM round_stats WHERE series_id = ? AND round_number = ? ORDER BY seat""",
                (series_id, round_number),
            )]
            replay_nums = [r["round_number"] for r in db.execute(
                "SELECT round_number FROM replays WHERE series_id = ? ORDER BY round_number",
                (series_id,),
            )]
        return {
            "series": series,
            "round": {
                "number": round_row["number"],
                "map_seed": round_row["map_seed"],
                "item_seed": round_row["item_seed"],
                "arena": loads(round_row["arena_json"]),
                "duration_ticks": round_row["duration_ticks"],
                "reason": round_row["reason"],
                "completed_at": round_row["completed_at"],
            },
            "replay": dict(replay_row),
            "eliminations": elims,
            "round_stats": rstats,
            "replay_rounds": replay_nums,
        }

    def export(self):
        with TemporaryDirectory() as temporary:
            path = Path(temporary) / "tankarena.sqlite3"
            with self.connection() as source, closing(connect(path)) as destination:
                source.backup(destination)
            return path.read_bytes()

    def summary(self, series_id):
        series = self.lookup(series_id)
        if series is None:
            return None
        tps = float(series["rules"].get("ticks_per_second", 60))
        tank_r = float(series["rules"].get("tank", {}).get("radius", 14.0))
        with self.connection() as db:
            replay_map = {
                row["round_number"]: row["sz"]
                for row in db.execute(
                    "SELECT round_number, LENGTH(action_blob) AS sz FROM replays WHERE series_id = ?",
                    (series_id,),
                )
            }
            round_topos = {}
            rounds = {}
            for row in db.execute(
                """SELECT number, map_seed, arena_json, duration_ticks, reason, completed_at FROM rounds
                   WHERE series_id = ? ORDER BY number""", (series_id,)
            ):
                rn = row["number"]
                round_topos[rn] = review_topology(row["arena_json"])
                rounds[rn] = {
                    "number": rn,
                    "map_seed": row["map_seed"],
                    "duration_ticks": row["duration_ticks"],
                    "reason": row["reason"],
                    "completed_at": row["completed_at"],
                    "entrants": [],
                    "eliminations": [],
                    "stats": [],
                    "semantic_events": [],
                    "has_replay": rn in replay_map,
                    "replay_bytes": replay_map.get(rn, 0),
                }
            totals = [
                dict(
                    entry, seat=seat, score=0, kills=0, deaths=0, forfeits=0, self_kills=0, friendly_kills=0,
                    sha8=roster_sha8(entry), _stat_n=0, _place_sum=0, _surv_sum=0.0,
                    _boxes=0, _shots=0, _lat_sum=0.0, _lat_n=0, _first_outs=0,
                )
                for seat, entry in enumerate(series["roster"])
            ]
            for row in db.execute(
                """SELECT round_number, seat, score, kills, (state = 'eliminated') AS deaths, state, forfeit FROM entrants
                   WHERE series_id = ? ORDER BY round_number, seat""", (series_id,)
            ):
                entry = dict(row)
                rounds[entry.pop("round_number")]["entrants"].append(entry)
                totals[entry["seat"]]["score"] += entry["score"]
                totals[entry["seat"]]["kills"] += entry["kills"]
                totals[entry["seat"]]["deaths"] += entry["deaths"]
                totals[entry["seat"]]["forfeits"] += int(entry["state"] == "forfeit")

            for row in db.execute(
                """SELECT round_number, seat, bot_name, bot_sha, placement, survival_ticks,
                          shots_fired, self_kills, friendly_kills, boxes_picked, items_used, shield_blocks,
                          zero_ammo_ticks, ammo_sum, dead_end_ticks,
                          death_order, elim_tick, distance_moved,
                          move_fwd_ticks, move_rev_ticks, turn_ticks,
                          item_hold_ticks, shield_active_ticks, powerup_json,
                          decisions, latency_avg_ms, latency_p95_ms, latency_max_ms, timeouts
                   FROM round_stats WHERE series_id = ? ORDER BY round_number, placement, seat""",
                (series_id,),
            ):
                item = dict(row)
                rn = item.pop("round_number")
                seat = item["seat"]
                dur = max(1, rounds[rn]["duration_ticks"]) if rn in rounds else 1
                surv_s = item["survival_ticks"] / max(1.0, tps)
                move_tot = item["move_fwd_ticks"] + item["move_rev_ticks"]
                item["survival_s"] = round(surv_s, 1)
                item["survival_pct"] = round(min(100.0, 100.0 * item["survival_ticks"] / dur), 1)
                item["avg_speed"] = round(item["distance_moved"] / surv_s, 1) if (surv_s > 0 and item["distance_moved"] > 0) else None
                item["reverse_pct"] = round(100.0 * item["move_rev_ticks"] / move_tot, 1) if move_tot > 0 else None
                item["powerups"] = _safe_loads_dict(item.pop("powerup_json", "{}"))
                item["powerups"].pop("_metrics", None)
                if rn in rounds:
                    rounds[rn]["stats"].append(item)
                t = totals[seat]
                t["self_kills"] += item["self_kills"]
                t["friendly_kills"] += item.get("friendly_kills", 0)
                t["_stat_n"] += 1
                t["_place_sum"] += item["placement"]
                t["_surv_sum"] += surv_s
                t["_boxes"] += item["boxes_picked"]
                t["_shots"] += item["shots_fired"]
                if item["death_order"] == 1:
                    t["_first_outs"] += 1
                if item["latency_avg_ms"] is not None and item["decisions"] > 0:
                    t["_lat_sum"] += item["latency_avg_ms"] * item["decisions"]
                    t["_lat_n"] += item["decisions"]

            for row in db.execute(
                """SELECT round_number, seq, tick, victim_seat, victim_name, victim_sha,
                          killer_seat, killer_name, killer_sha, is_self_kill, is_friendly_fire, weapon,
                          bounces, shield_pierced, shooter_dist, shooter_cell_dist,
                          death_x, death_y, cell_degree, dead_end_depth, terrain_tag,
                          nearby_enemies, victim_ammo, victim_item, victim_controlling,
                          victim_speed, cause_tag
                   FROM eliminations WHERE series_id = ? ORDER BY round_number, seq""", (series_id,)
            ):
                item = dict(row)
                rn = item.pop("round_number")
                topo = round_topos.get(rn)
                item["terrain_detail"] = classify_terrain_detail(
                    topo, item["death_x"], item["death_y"],
                    cell_degree=item["cell_degree"], dead_end_depth=item["dead_end_depth"],
                )
                item["postures"] = classify_postures(
                    topo, item["death_x"], item["death_y"], item["victim_speed"], tank_radius=tank_r,
                )
                item["cause_detail"] = classify_cause_detail(
                    item["cause_tag"], weapon=item["weapon"], bounces=item["bounces"],
                    is_self_kill=bool(item["is_self_kill"]), shooter_dist=item["shooter_dist"],
                )
                if rn in rounds:
                    rounds[rn]["eliminations"].append(item)

            sem_placeholders = ",".join("?" for _ in PERSISTED_EVENT_KINDS)
            for row in db.execute(
                f"""SELECT round_number, tick, kind, detail_json FROM events
                    WHERE series_id = ? AND kind IN ({sem_placeholders})
                    ORDER BY round_number, sequence""",
                (series_id, *sorted(PERSISTED_EVENT_KINDS)),
            ):
                rn = row["round_number"]
                if rn in rounds:
                    detail = _safe_loads_dict(row["detail_json"])
                    rounds[rn]["semantic_events"].append({
                        "tick": row["tick"],
                        "kind": row["kind"],
                        "seat": detail.get("seat"),
                        "item": detail.get("item"),
                        "cause": detail.get("cause"),
                        "reason": detail.get("reason"),
                    })

        total_rounds = len(rounds)
        for entry in totals:
            sn = entry.pop("_stat_n")
            place_sum = entry.pop("_place_sum")
            surv_sum = entry.pop("_surv_sum")
            boxes = entry.pop("_boxes")
            shots = entry.pop("_shots")
            lat_sum = entry.pop("_lat_sum")
            lat_n = entry.pop("_lat_n")
            first_outs = entry.pop("_first_outs")
            entry["win_rate"] = round(100.0 * entry["score"] / total_rounds, 1) if total_rounds else 0.0
            entry["avg_placement"] = round(place_sum / sn, 2) if sn else None
            entry["avg_survival_s"] = round(surv_sum / sn, 1) if sn else None
            entry["boxes_picked"] = boxes if sn else None
            entry["shots_fired"] = shots if sn else None
            entry["first_outs"] = first_outs if sn else None
            entry["latency_avg_ms"] = round(lat_sum / lat_n, 2) if lat_n else None

        ranking = sorted(totals, key=lambda entry: (-entry["score"], -entry["kills"], entry["deaths"]))
        place = 0
        for index, entry in enumerate(ranking):
            if index == 0 or entry["score"] != ranking[index - 1]["score"]:
                place = index + 1
            entry["rank"] = place

        team_summary = None
        if series["mode"] == "team":
            seat_team = {seat: entry.get("team") for seat, entry in enumerate(series["roster"])}
            ts = {}
            for tm, label, color in (("red", "红队", "#e34849"), ("blue", "蓝队", "#387de0")):
                members = [e for e in totals if e.get("team") == tm]
                model = _base_model_name(members[0]["name"], members[0]) if members else ""
                ts[tm] = {
                    "team": tm,
                    "label": label,
                    "color": color,
                    "model": model,
                    "count": len(members),
                    "score": 0,
                    "kills": sum(m["kills"] for m in members),
                    "deaths": sum(m["deaths"] for m in members),
                    "friendly_kills": sum(m.get("friendly_kills", 0) for m in members),
                    "self_kills": sum(m.get("self_kills", 0) for m in members),
                    "win_rate": 0.0,
                    "avg_survivors_on_win": None,
                    "_win_surv_sum": 0,
                }
            for r in rounds.values():
                win_tm = None
                red_alive = 0
                blue_alive = 0
                for ent in r["entrants"]:
                    tm = seat_team.get(ent["seat"])
                    if ent["score"] == 1 and tm in ts:
                        win_tm = tm
                    if ent["state"] == "alive":
                        if tm == "red":
                            red_alive += 1
                        elif tm == "blue":
                            blue_alive += 1
                r["winner_team"] = win_tm
                r["red_survivors"] = red_alive
                r["blue_survivors"] = blue_alive
                if win_tm in ts:
                    ts[win_tm]["score"] += 1
                    ts[win_tm]["_win_surv_sum"] += (red_alive if win_tm == "red" else blue_alive)
            for tm_info in ts.values():
                surv_sum = tm_info.pop("_win_surv_sum")
                tm_info["win_rate"] = round(100.0 * tm_info["score"] / total_rounds, 1) if total_rounds else 0.0
                tm_info["avg_survivors_on_win"] = (
                    round(surv_sum / tm_info["score"], 2) if tm_info["score"] > 0 else None
                )
            team_summary = ts

        return {
            "id": series_id, "mode": series["mode"], "seed": series["seed"],
            "ruleset": series["ruleset"],
            "started_at": series["started_at"], "settled_at": series["settled_at"],
            "practice": is_practice(series["roster"]),
            "ticks_per_second": series["rules"]["ticks_per_second"],
            "rounds": list(rounds.values()), "ranking": ranking,
            "team_summary": team_summary,
            "replay_count": len(replay_map),
            "labels": {
                "weapon": WEAPON_LABELS,
                "terrain": TERRAIN_LABELS,
                "terrain_detail": TERRAIN_DETAIL_LABELS,
                "posture": POSTURE_LABELS,
                "cause": CAUSE_LABELS,
                "cause_detail": CAUSE_DETAIL_LABELS,
                "item": ITEM_LABELS,
            },
        }

    def analytics(self, *, ruleset=None, mode=None, group_by="model", scope="all",
                  compact=False, environment="", items="", date_from="", date_to="", experiment=None):
        """Aggregate cross-series Elo, clutch, playstyle, powerup ROI, latency, deaths, and heatmap."""
        if group_by not in ("model", "version") or mode == "team":
            group_by = "model"
        if scope not in ("all", "lineup", "20", "50"):
            scope = "all"
        with self.connection() as db:
            rulesets = [row["ruleset"] for row in db.execute(
                "SELECT DISTINCT ruleset FROM series ORDER BY ruleset DESC"
            )]
            modes = [row["mode"] for row in db.execute(
                "SELECT DISTINCT mode FROM series ORDER BY mode"
            )]

            clauses, params = [], []
            _filter_experiments(clauses, params, experiment)
            if ruleset:
                clauses.append("s.ruleset = ?")
                params.append(ruleset)
            if mode == "team":
                clauses.append("s.mode = 'team'")
            elif mode:
                clauses.append("s.mode = ?")
                params.append(mode)
            else:
                # Keep personal FFA/human analytics strictly isolated from Red-vs-Blue team battles!
                clauses.append("s.mode != 'team'")
            where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
            is_team_query = (mode == "team")

            # A batch repeats the same rules and seat order across many maps.
            # Cache only within this read, so no player data survives a database change.
            read_rules = lru_cache(maxsize=16)(loads)
            read_roster = lru_cache(maxsize=256)(loads)
            series_rows = db.execute(
                f"SELECT s.id, s.mode, s.ruleset, s.started_at, s.settled_at, s.rules_json, s.roster_json "
                f"FROM series s {where} ORDER BY s.started_at ASC, s.rowid ASC",
                params,
            )
            series_meta = {}
            for row in series_rows:
                roster = read_roster(row["roster_json"])
                # Exclude stationary-target practice series from competitive ratings & leaderboard
                if is_practice(roster):
                    continue
                rules_pub = read_rules(row["rules_json"])
                series_meta[row["id"]] = {
                    "roster": roster,
                    "ruleset": row["ruleset"],
                    "mode": row["mode"],
                    "settled": bool(row["settled_at"]),
                    "lineup": _lineup_key(row, roster),
                    "tps": float(rules_pub.get("ticks_per_second", 60)),
                    "powerups": rules_pub.get("powerups_enabled"),
                    "tank_r": float(rules_pub.get("tank", {}).get("radius", 14.0)),
                    "practice": False,
                    "started_at": row["started_at"],
                }

            insights = Insights(spatial=not compact)
            # Summary views do not need to carry every maze across the SQLite
            # boundary. Read only the runtime tag, with a portable JSON fallback.
            arena_column = "NULL" if compact and self._sqlite_json else "r.arena_json"
            runtime_column = ("CASE WHEN json_valid(r.arena_json) THEN json_extract(r.arena_json, '$.runtime') END"
                              if self._sqlite_json else "NULL")
            rounds = db.execute(
                f"""SELECT r.series_id, r.number, {arena_column} AS arena_json, {runtime_column} AS runtime,
                           r.duration_ticks, r.reason, r.completed_at
                    FROM rounds r JOIN series s ON s.id = r.series_id {where}
                    ORDER BY s.started_at ASC, s.rowid ASC, r.number ASC""",
                params,
            )
            environments = set()
            selected_rounds = deque(maxlen=int(scope) if scope in ("20", "50") else None)
            for rr in rounds:
                if rr["series_id"] not in series_meta:
                    continue
                runtime = (rr["runtime"] if self._sqlite_json
                           else _safe_loads_dict(rr["arena_json"]).get("runtime"))
                env = runtime or "未记录"
                environments.add(env)
                if environment and env != environment:
                    continue
                if date_from and rr["completed_at"][:10] < date_from:
                    continue
                if date_to and rr["completed_at"][:10] > date_to:
                    continue
                if items and series_meta[rr["series_id"]]["powerups"] != (items == "on"):
                    continue
                selected_rounds.append(rr)
            round_rows = select_rounds(list(selected_rounds), series_meta, scope)
            selected_ids = Counter(r["series_id"] for r in round_rows)
            series_meta = {sid: meta for sid, meta in series_meta.items() if sid in selected_ids}
            total_rounds = len(round_rows)
            round_dur = {(r["series_id"], r["number"]): max(1, r["duration_ticks"]) for r in round_rows}
            round_arena_json = {} if compact else {
                (r["series_id"], r["number"]): r["arena_json"] for r in round_rows
            }
            round_dates = {(r["series_id"], r["number"]): r["completed_at"] for r in round_rows}

            # Push small cohorts into indexed composite-key lookups. Keep the
            # variable count below SQLite's older 999-parameter limit.
            if len(round_dur) <= 450:
                placeholders = ",".join(["(?,?)"] * len(round_dur))
                chosen = "IN (VALUES " + placeholders + ")" if placeholders else "IS NULL"
                params = [part for pair in round_dur for part in pair]

                def selected(alias):
                    if not round_dur:
                        return "WHERE 0"
                    return f"WHERE ({alias}.series_id,{alias}.round_number) {chosen}"
            else:
                def selected(alias):
                    return where

            replay_keys = {
                (r["series_id"], r["round_number"])
                for r in db.execute(
                    f"SELECT rp.series_id, rp.round_number FROM replays rp JOIN series s ON s.id = rp.series_id {selected('rp')}",
                    params,
                )
                if (r["series_id"], r["round_number"]) in round_dur
            }
            replay_count = len(replay_keys)

            def make_key(name, sha):
                if group_by == "version" and sha:
                    return f"{name}@{sha}"
                return name

            # 1. Load entrants LEFT JOIN round_stats
            ent_rows = db.execute(
                f"""SELECT e.series_id, e.round_number, e.seat, e.score, e.kills, (e.state = 'eliminated') AS deaths, e.state, e.forfeit,
                           rs.bot_name, rs.bot_sha, rs.placement, rs.survival_ticks,
                           rs.shots_fired, rs.self_kills, rs.friendly_kills, rs.boxes_picked, rs.items_used,
                           rs.shield_blocks, rs.zero_ammo_ticks, rs.ammo_sum, rs.dead_end_ticks,
                           rs.death_order, rs.elim_tick, rs.distance_moved,
                           rs.move_fwd_ticks, rs.move_rev_ticks, rs.turn_ticks,
                           rs.item_hold_ticks, rs.shield_active_ticks, rs.powerup_json,
                           rs.decisions, rs.latency_avg_ms, rs.latency_p95_ms, rs.latency_max_ms, rs.timeouts
                    FROM entrants e
                    JOIN series s ON s.id = e.series_id
                    LEFT JOIN round_stats rs
                      ON rs.series_id = e.series_id AND rs.round_number = e.round_number AND rs.seat = e.seat
                    {selected("e")}
                    ORDER BY s.started_at, s.rowid, e.round_number, e.seat""",
                params,
            )

            board = {}
            round_entries = defaultdict(list)
            powerup_roi = {}

            def ensure_roi(k):
                roi = powerup_roi.get(k)
                if roi is None:
                    roi = {
                        "items": {kind: {"picked": 0, "used": 0, "kills": 0, "blocks": 0} for kind in POWERUP_KINDS},
                        "with_box_rounds": 0, "with_box_wins": 0,
                        "no_box_rounds": 0, "no_box_wins": 0,
                    }
                    powerup_roi[k] = roi
                return roi

            ensure_roi("__ALL__")

            for row in ent_rows:
                sid = row["series_id"]
                meta = series_meta.get(sid)
                if meta is None or (sid, row["round_number"]) not in round_dur:
                    continue
                seat = row["seat"]
                roster_entry = meta["roster"][seat] if seat < len(meta["roster"]) else {}
                raw_name = row["bot_name"] or roster_entry.get("name") or f"席位{seat}"
                name = _base_model_name(raw_name, roster_entry) if is_team_query else raw_name
                sha = row["bot_sha"] or roster_sha8(roster_entry)
                key = make_key(name, sha)
                acc = board.get(key)
                if acc is None:
                    acc = {
                        "key": key, "name": name, "sha8": sha if group_by == "version" else None,
                        "color": None,
                        "shas": set(), "rounds": 0, "wins": 0, "kills": 0, "deaths": 0,
                        "forfeits": 0, "stat_rounds": 0, "placement_sum": 0,
                        "resolved_place_sum": 0, "resolved_place_n": 0,
                        "survival_sec_sum": 0.0, "survival_pct_sum": 0.0,
                        "shots_fired": 0, "self_kills": 0, "friendly_kills": 0, "boxes_picked": 0,
                        "items_used": 0, "shield_blocks": 0,
                        "alive_ticks": 0, "zero_ammo_ticks": 0, "ammo_sum": 0, "dead_end_ticks": 0,
                        "distance_moved": 0.0, "move_alive_sec": 0.0,
                        "move_fwd_ticks": 0, "move_rev_ticks": 0, "turn_ticks": 0, "move_stat_ticks": 0,
                        "item_hold_s": 0, "shield_active_s": 0,
                        "decisions": 0, "lat_weighted_sum": 0.0, "lat_p95_list": [], "lat_max": None,
                        "timeouts": 0,
                        "top2_rounds": 0, "top2_eligible": 0,
                        "clutch_wins": 0, "clutch_entries": 0,
                        "first_bloods": 0, "first_blood_eligible": 0,
                        "first_outs": 0, "first_out_eligible": 0,
                        "multi_kill_rounds": 0,
                    }
                    board[key] = acc
                if sha:
                    acc["shas"].add(sha)
                if name in CANONICAL_COLORS:
                    acc["color"] = CANONICAL_COLORS[name]
                elif 0 <= seat < len(COLORS):
                    acc["color"] = COLORS[seat]
                acc["rounds"] += 1
                acc["wins"] += row["score"]
                acc["kills"] += row["kills"]
                acc["deaths"] += row["deaths"]
                if row["state"] == "forfeit" or row["forfeit"]:
                    acc["forfeits"] += 1

                r_key = (sid, row["round_number"])
                acc["last_played"] = max(acc.get("last_played", ""), round_dates[r_key])
                dur = round_dur.get(r_key, 1)
                tps = max(1.0, meta["tps"])
                round_entries[r_key].append({
                    "key": key,
                    "seat": seat,
                    "team": roster_entry.get("team"),
                    "score": row["score"],
                    "kills": row["kills"],
                    "deaths": row["deaths"],
                    "friendly_kills": int(row["friendly_kills"] or 0) if row["survival_ticks"] is not None else 0,
                    "self_kills": int(row["self_kills"] or 0) if row["survival_ticks"] is not None else 0,
                    "state": row["state"],
                    "placement": row["placement"], "shots": row["shots_fired"],
                    "practice": meta["practice"],
                })

                if row["survival_ticks"] is not None:
                    acc["stat_rounds"] += 1
                    acc["placement_sum"] += row["placement"]
                    surv_s = row["survival_ticks"] / tps
                    acc["survival_sec_sum"] += surv_s
                    acc["survival_pct_sum"] += min(100.0, 100.0 * row["survival_ticks"] / dur)
                    acc["shots_fired"] += row["shots_fired"]
                    acc["self_kills"] += row["self_kills"]
                    acc["friendly_kills"] += int(row["friendly_kills"] or 0)
                    acc["boxes_picked"] += row["boxes_picked"]
                    acc["items_used"] += row["items_used"]
                    acc["shield_blocks"] += row["shield_blocks"]
                    acc["alive_ticks"] += row["survival_ticks"]
                    acc["zero_ammo_ticks"] += row["zero_ammo_ticks"]
                    acc["ammo_sum"] += row["ammo_sum"]
                    acc["dead_end_ticks"] += row["dead_end_ticks"]
                    pdata = _safe_loads_dict(row["powerup_json"])
                    extra = pdata.get("_metrics")
                    # New telemetry distinguishes a stationary seat from missing movement data.
                    if extra or row["distance_moved"] or row["move_fwd_ticks"] or row["move_rev_ticks"] or row["turn_ticks"]:
                        acc["distance_moved"] += row["distance_moved"]
                        acc["move_alive_sec"] += surv_s
                        acc["move_fwd_ticks"] += row["move_fwd_ticks"]
                        acc["move_rev_ticks"] += row["move_rev_ticks"]
                        acc["turn_ticks"] += row["turn_ticks"]
                        acc["move_stat_ticks"] += row["survival_ticks"]
                    acc["item_hold_s"] += row["item_hold_ticks"] / tps
                    acc["shield_active_s"] += row["shield_active_ticks"] / tps
                    if row["decisions"] > 0 and row["latency_avg_ms"] is not None:
                        acc["decisions"] += row["decisions"]
                        acc["lat_weighted_sum"] += row["latency_avg_ms"] * row["decisions"]
                        if row["latency_p95_ms"] is not None:
                            acc["lat_p95_list"].append(row["latency_p95_ms"])
                        if row["latency_max_ms"] is not None:
                            acc["lat_max"] = (
                                row["latency_max_ms"]
                                if acc["lat_max"] is None
                                else max(acc["lat_max"], row["latency_max_ms"])
                            )
                    acc["timeouts"] += row["timeouts"]

                    insights.add_stats(key, row, extra, tps)
                    if meta["powerups"] is False:
                        ensure_roi(key)
                        continue
                    # Powerup ROI accumulation
                    for target_k in (key, "__ALL__"):
                        roi = ensure_roi(target_k)
                        if row["boxes_picked"] > 0:
                            roi["with_box_rounds"] += 1
                            roi["with_box_wins"] += row["score"]
                        else:
                            roi["no_box_rounds"] += 1
                            roi["no_box_wins"] += row["score"]
                        for kind in POWERUP_KINDS:
                            kd = pdata.get(kind)
                            if isinstance(kd, dict):
                                slot = roi["items"][kind]
                                slot["picked"] += int(kd.get("p", 0))
                                slot["used"] += int(kd.get("u", 0))
                                slot["kills"] += int(kd.get("k", 0))
                                slot["blocks"] += int(kd.get("b", 0))
                                if "effective" in kd:
                                    for name in ("effective", "multi", "manual", "wall", "expired", "delay"):
                                        slot[name] = slot.get(name, 0) + kd.get(name, 0)
                                    slot["tracked"] = slot.get("tracked", 0) + kd["u"]

            # 2. Reconstruct missing legacy placements from semantic events, then run OpenSkill Plackett-Luce
            need_legacy_ticks = any(
                e["placement"] is None
                for ents in round_entries.values()
                for e in ents
            )
            legacy_elim_ticks = defaultdict(dict)
            if need_legacy_ticks:
                ev_where = selected("ev")
                ev_where += (" AND " if ev_where else " WHERE ") + "ev.kind IN ('eliminated','forfeit')"
                for ev_row in db.execute(
                    f"""SELECT ev.series_id, ev.round_number, ev.tick, ev.detail_json
                        FROM events ev JOIN series s ON s.id = ev.series_id
                        {ev_where}""",
                    params,
                ):
                    detail = _safe_loads_dict(ev_row["detail_json"])
                    seat = detail.get("seat")
                    if seat is not None:
                        legacy_elim_ticks[(ev_row["series_id"], ev_row["round_number"])][int(seat)] = int(ev_row["tick"])

            def round_info(rr):
                sid, number = rr["series_id"], rr["number"]
                return {
                    "sid": sid, "number": number, "completed_at": rr["completed_at"],
                    "ruleset": series_meta[sid]["ruleset"],
                    "duration": round(rr["duration_ticks"] / max(1, series_meta[sid]["tps"]), 1),
                    "reason": rr["reason"], "has_replay": (sid, number) in replay_keys,
                }

            rating_rounds = []
            games = []
            for rr in round_rows:
                r_key = (rr["series_id"], rr["number"])
                ents = round_entries.get(r_key)
                if not ents or len(ents) < 2 or ents[0]["practice"]:
                    continue
                n = len(ents)
                if all(e["placement"] is not None for e in ents):
                    resolved_ranks = [int(e["placement"]) for e in ents]
                    has_full_order = True
                else:
                    ev_map = legacy_elim_ticks.get(r_key)
                    if ev_map:
                        dur = round_dur.get(r_key, 1)
                        raw_keys = [
                            (
                                0 if e["state"] == "alive" else 1,
                                -(dur if e["state"] == "alive" else ev_map.get(e["seat"], -1)),
                            )
                            for e in ents
                        ]
                        has_full_order = True
                    else:
                        raw_keys = [
                            (0 if e["score"] == 1 else (1 if e["state"] == "alive" else 2), 0)
                            for e in ents
                        ]
                        has_full_order = False
                    order_idx = sorted(range(n), key=lambda idx: raw_keys[idx])
                    resolved_ranks = [1] * n
                    rk = 1
                    for pos, idx in enumerate(order_idx):
                        if pos > 0 and raw_keys[idx] != raw_keys[order_idx[pos - 1]]:
                            rk = pos + 1
                        resolved_ranks[idx] = rk

                # Reconstructed full placement average + Top-2 and 1v1 Clutch stats
                if has_full_order:
                    for i, e in enumerate(ents):
                        board[e["key"]]["resolved_place_sum"] += resolved_ranks[i]
                        board[e["key"]]["resolved_place_n"] += 1
                is_final = False
                if n >= 3 and has_full_order:
                    top2_indices = [i for i in range(n) if resolved_ranks[i] <= 2]
                    for i, e in enumerate(ents):
                        board[e["key"]]["top2_eligible"] += 1
                        if resolved_ranks[i] <= 2:
                            board[e["key"]]["top2_rounds"] += 1
                    # Only count true decisive or mutual-elim final 1v1 showdowns; timeout draws aren't clutch losses
                    if len(top2_indices) == 2 and rr["reason"] != "timeout":
                        is_final = True
                        for i in top2_indices:
                            e = ents[i]
                            board[e["key"]]["clutch_entries"] += 1
                            board[e["key"]]["clutch_wins"] += e["score"]

                if not is_team_query:
                    games.append({
                        **round_info(rr),
                        "final": is_final,
                        "tracked": all(e["placement"] is not None for e in ents),
                        "entries": [
                            {"key": e["key"], "rank": resolved_ranks[i] if has_full_order else None,
                             "score": e["score"], "kills": e["kills"]}
                            for i, e in enumerate(ents)
                        ],
                    })
                rating_rounds.append({
                    "series_id": rr["series_id"],
                    "entries": [(ents[i]["key"], resolved_ranks[i]) for i in range(n)],
                })

            os_ratings, elo_history = compute_openskill_ratings(rating_rounds, board.keys())
            if not is_team_query:
                elo_history.update(score_history(games, elo_history["labels"]))

            # 3. Death attribution, First Blood/Out, Multi-Kills, Weapons, Matrix & Spatial Heatmap
            elim_rows = db.execute(
                f"""SELECT el.*
                    FROM eliminations el
                    JOIN series s ON s.id = el.series_id
                    {selected("el")}
                    ORDER BY s.started_at ASC, s.rowid ASC, el.round_number ASC, el.seq ASC""",
                params,
            )

            causes_by = defaultdict(lambda: defaultdict(int))
            causes_detail_by = defaultdict(lambda: defaultdict(int))
            terrains_by = defaultdict(lambda: defaultdict(int))
            terrains_detail_by = defaultdict(lambda: defaultdict(int))
            postures_by = defaultdict(lambda: defaultdict(int))
            factors_by = defaultdict(lambda: defaultdict(int))
            phases_by = defaultdict(lambda: defaultdict(int))
            elim_totals = defaultdict(int)
            weapons_by = defaultdict(lambda: defaultdict(int))
            matrix = defaultdict(lambda: defaultdict(lambda: defaultdict(int)))

            hm_cols, hm_rows = 14, 8
            hm_grids = defaultdict(lambda: [0] * (hm_cols * hm_rows))
            hm_points = defaultdict(lambda: deque(maxlen=400))
            elim_samples = deque(maxlen=2500)

            elims_by_round = defaultdict(list)
            for el in elim_rows:
                if (el["series_id"], el["round_number"]) not in round_dur:
                    continue
                meta = series_meta[el["series_id"]]
                v_entry = meta["roster"][el["victim_seat"]] if el["victim_seat"] < len(meta["roster"]) else None
                k_seat_el = el["killer_seat"]
                k_entry = (
                    meta["roster"][k_seat_el]
                    if (k_seat_el is not None and 0 <= k_seat_el < len(meta["roster"])) else None
                )
                v_disp = _base_model_name(el["victim_name"], v_entry) if is_team_query else el["victim_name"]
                k_disp = (
                    (_base_model_name(el["killer_name"], k_entry) if is_team_query else el["killer_name"])
                    if el["killer_name"] else None
                )
                v_key = make_key(v_disp, el["victim_sha"] or roster_sha8(v_entry))
                is_ff_el = bool(el["is_friendly_fire"]) if "is_friendly_fire" in el.keys() else False
                k_key = None
                if not el["is_self_kill"] and not is_ff_el and k_disp:
                    k_key = make_key(k_disp, el["killer_sha"] or roster_sha8(k_entry))
                r_key = (el["series_id"], el["round_number"])
                elims_by_round[r_key].append((el, v_key, k_key))
                # Keep administrative exits for placement and team headcounts only.
                if el["weapon"] == "forfeit":
                    continue

                elim_totals[v_key] += 1
                elim_totals["__ALL__"] += 1
                causes_by[v_key][el["cause_tag"]] += 1
                causes_by["__ALL__"][el["cause_tag"]] += 1
                if k_key:
                    w = el["weapon"]
                    weapons_by[k_key][w] += 1
                    weapons_by["__ALL__"][w] += 1
                    if w == "bullet" and el["bounces"] >= 1:
                        weapons_by[k_key]["bank_bullet"] += 1
                        weapons_by["__ALL__"]["bank_bullet"] += 1
                    matrix[k_key][v_key]["total"] += 1
                    matrix[k_key][v_key][w] += 1

                if compact:
                    continue
                topo = review_topology(round_arena_json.get(r_key))
                t_det = classify_terrain_detail(
                    topo, el["death_x"], el["death_y"],
                    cell_degree=el["cell_degree"], dead_end_depth=el["dead_end_depth"],
                )
                postures = classify_postures(
                    topo, el["death_x"], el["death_y"], el["victim_speed"], tank_radius=meta["tank_r"],
                )
                c_det = classify_cause_detail(
                    el["cause_tag"], weapon=el["weapon"], bounces=el["bounces"],
                    is_self_kill=bool(el["is_self_kill"]), shooter_dist=el["shooter_dist"],
                )
                factors = classify_tactical_factors(el, postures)
                phase = classify_death_phase(el["tick"], meta["tps"])

                causes_detail_by[v_key][c_det] += 1
                causes_detail_by["__ALL__"][c_det] += 1
                terrains_by[v_key][el["terrain_tag"]] += 1
                terrains_by["__ALL__"][el["terrain_tag"]] += 1
                terrains_detail_by[v_key][t_det] += 1
                terrains_detail_by["__ALL__"][t_det] += 1
                phases_by[v_key][phase] += 1
                phases_by["__ALL__"][phase] += 1
                for p_tag in postures:
                    postures_by[v_key][p_tag] += 1
                    postures_by["__ALL__"][p_tag] += 1
                for f_tag in factors:
                    factors_by[v_key][f_tag] += 1
                    factors_by["__ALL__"][f_tag] += 1

                # Spatial heatmap bin + scatter point
                cx = max(0, min(hm_cols - 1, int(el["death_x"] // CELL_SIZE)))
                cy = max(0, min(hm_rows - 1, int(el["death_y"] // CELL_SIZE)))
                cell_idx = cy * hm_cols + cx
                hm_grids[v_key][cell_idx] += 1
                hm_grids["__ALL__"][cell_idx] += 1
                pt = [round(el["death_x"], 1), round(el["death_y"], 1), c_det, el["weapon"]]
                hm_points[v_key].append(pt)
                hm_points["__ALL__"].append(pt)

                killer_label = (
                    "自杀" if el["is_self_kill"]
                    else (
                        f"队友误伤 ({el['killer_name']})" if is_ff_el and el["killer_name"]
                        else (el["killer_name"] or ("裁判" if el["weapon"] == "forfeit" else "多人合击"))
                    )
                )
                elim_samples.append({
                    "sid": el["series_id"],
                    "rn": el["round_number"],
                    "tick": el["tick"],
                    "tps": int(round(meta["tps"])),
                    "has_replay": r_key in replay_keys,
                    "v_key": v_key,
                    "victim": el["victim_name"],
                    "killer": killer_label, "k_key": k_key,
                    "weapon": el["weapon"],
                    "bounces": el["bounces"],
                    "x": round(el["death_x"], 1),
                    "y": round(el["death_y"], 1),
                    "terrain": t_det,
                    "cause": c_det,
                    "postures": postures,
                    "factors": factors,
                    "phase": phase,
                })


            for rr in round_rows:
                rk = (rr["series_id"], rr["number"])
                insights.add_round(rr, round_entries[rk], elims_by_round.get(rk, ()),
                                   series_meta[rk[0]]["tps"], rk in replay_keys, is_team_query)

            # Compute First Blood, First Out, Multi-Kill rounds (separate first_blood_tick vs first_out_tick!)
            stat_round_keys = {
                r_key for r_key, ents in round_entries.items()
                if any(e["placement"] is not None for e in ents)
            }
            eligible_elim_rounds = set(elims_by_round.keys()) | stat_round_keys
            for r_key in eligible_elim_rounds:
                participants = {e["key"] for e in round_entries.get(r_key, [])}
                for pk in participants:
                    if pk in board:
                        board[pk]["first_blood_eligible"] += 1
                        board[pk]["first_out_eligible"] += 1
                r_elims = elims_by_round.get(r_key)
                if not r_elims:
                    continue
                first_out_tick = min(el["tick"] for el, _, _ in r_elims)
                first_blood_tick = min((el["tick"] for el, _, kk in r_elims if kk), default=None)
                fb_credited = set()
                fo_credited = set()
                round_kills = defaultdict(int)
                for el, v_key, k_key in r_elims:
                    if el["tick"] == first_out_tick:
                        if v_key in board and v_key not in fo_credited:
                            board[v_key]["first_outs"] += 1
                            fo_credited.add(v_key)
                    if first_blood_tick is not None and el["tick"] == first_blood_tick:
                        if k_key and k_key in board and k_key not in fb_credited:
                            board[k_key]["first_bloods"] += 1
                            fb_credited.add(k_key)
                    if k_key:
                        round_kills[k_key] += 1
                for k_key, cnt in round_kills.items():
                    if cnt >= 2 and k_key in board:
                        board[k_key]["multi_kill_rounds"] += 1

            # 4. Assemble leaderboard, radar, latency, and powerup ROI
            leaderboard = []
            latency_rows = []
            for acc in board.values():
                key = acc["key"]
                r_cnt = max(1, acc["rounds"])
                sr_cnt = acc["stat_rounds"]
                at = max(1, acc["alive_ticks"])
                kd = acc["kills"] / acc["deaths"] if acc["deaths"] > 0 else float(acc["kills"])
                os_r = os_ratings[key]
                cur_elo = os_r["elo"]
                avg_spd = round(acc["distance_moved"] / acc["move_alive_sec"], 1) if acc["move_alive_sec"] > 0 else None
                move_tot = acc["move_fwd_ticks"] + acc["move_rev_ticks"]
                rev_pct = round(100.0 * acc["move_rev_ticks"] / move_tot, 1) if move_tot > 0 else None
                turn_pct = round(100.0 * acc["turn_ticks"] / acc["move_stat_ticks"], 1) if acc["move_stat_ticks"] > 0 else None
                avg_ammo = round(acc["ammo_sum"] / at, 2) if sr_cnt else None
                zero_ammo_pct = round(100.0 * acc["zero_ammo_ticks"] / at, 1) if sr_cnt else None
                dead_end_pct = round(100.0 * acc["dead_end_ticks"] / at, 1) if sr_cnt else None
                lat_avg = round(acc["lat_weighted_sum"] / acc["decisions"], 2) if acc["decisions"] > 0 else None
                lat_p95 = None
                if acc["lat_p95_list"]:
                    s_p95 = sorted(acc["lat_p95_list"])
                    lat_p95 = round(s_p95[len(s_p95) // 2], 2)
                lat_max = round(acc["lat_max"], 2) if acc["lat_max"] is not None else None
                fb_rate = round(100.0 * acc["first_bloods"] / acc["first_blood_eligible"], 1) if acc["first_blood_eligible"] else None
                fo_rate = round(100.0 * acc["first_outs"] / acc["first_out_eligible"], 1) if acc["first_out_eligible"] else None
                top2_rate = round(100.0 * acc["top2_rounds"] / acc["top2_eligible"], 1) if acc["top2_eligible"] else None
                clutch_rate = round(100.0 * acc["clutch_wins"] / acc["clutch_entries"], 1) if acc["clutch_entries"] else None
                avg_place = (
                    round(acc["resolved_place_sum"] / acc["resolved_place_n"], 2)
                    if acc["resolved_place_n"] > 0
                    else (round(acc["placement_sum"] / sr_cnt, 2) if sr_cnt else None)
                )

                row_out = {
                    "key": key,
                    "name": acc["name"],
                    "sha8": acc["sha8"],
                    "color": acc["color"],
                    "version_count": len(acc["shas"]),
                    "versions": sorted(acc["shas"]),
                    "last_played": acc["last_played"],
                    "rounds": acc["rounds"],
                    "wins": acc["wins"],
                    "win_rate": round(100.0 * acc["wins"] / r_cnt, 1),
                    "elo": cur_elo,
                    "elo_delta": os_r["elo_delta"],
                    "rating_sigma": os_r["rating_sigma"],
                    "mu": os_r["mu"],
                    "sigma": os_r["sigma"],
                    "strength": os_r["strength"],
                    "strength_vs_min": os_r["strength_vs_min"],
                    "pred_win_pct": os_r["pred_win_pct"],
                    "tier": os_r["tier"],
                    "kills": acc["kills"],
                    "deaths": acc["deaths"],
                    "kills_avg": round(acc["kills"] / r_cnt, 2),
                    "kd": round(kd, 2),
                    "self_kills": acc["self_kills"] if sr_cnt else None,
                    "friendly_kills": acc["friendly_kills"] if sr_cnt else None,
                    "forfeits": acc["forfeits"],
                    "avg_placement": avg_place,
                    "top2_rate": top2_rate,
                    "top2_rounds": acc["top2_rounds"],
                    "top2_eligible": acc["top2_eligible"],
                    "clutch_wins": acc["clutch_wins"],
                    "clutch_1v1_rate": clutch_rate,
                    "clutch_1v1_n": acc["clutch_entries"],
                    "first_blood_rate": fb_rate,
                    "first_eligible": acc["first_blood_eligible"],
                    "first_out_rate": fo_rate,
                    "multi_kill_rounds": acc["multi_kill_rounds"],
                    "avg_survival_s": round(acc["survival_sec_sum"] / sr_cnt, 1) if sr_cnt else None,
                    "avg_survival_pct": round(acc["survival_pct_sum"] / sr_cnt, 1) if sr_cnt else None,
                    "shots_fired": acc["shots_fired"] if sr_cnt else None,
                    **insights.metrics(key, acc),
                    "avg_ammo": avg_ammo,
                    "zero_ammo_pct": zero_ammo_pct,
                    "dead_end_pct": dead_end_pct,
                    "boxes_picked": acc["boxes_picked"] if sr_cnt else None,
                    "items_used": acc["items_used"] if sr_cnt else None,
                    "shield_blocks": acc["shield_blocks"] if sr_cnt else None,
                    "avg_speed": avg_spd,
                    "reverse_pct": rev_pct,
                    "turn_pct": turn_pct,
                    "item_hold_avg_s": round(acc["item_hold_s"] / sr_cnt, 1) if sr_cnt else None,
                    "shield_active_avg_s": round(acc["shield_active_s"] / sr_cnt, 1) if sr_cnt else None,
                    "decisions": acc["decisions"],
                    "latency_avg_ms": lat_avg,
                    "latency_p95_ms": lat_p95,
                    "latency_max_ms": lat_max,
                    "timeouts": acc["timeouts"],
                    "stat_rounds": sr_cnt,
                }
                leaderboard.append(row_out)

                latency_rows.append({
                    "key": key, "name": acc["name"], "sha8": acc["sha8"], "color": acc["color"],
                    "decisions": acc["decisions"], "avg_ms": lat_avg,
                    "p95_ms": lat_p95, "max_ms": lat_max,
                    "timeouts": acc["timeouts"], "forfeits": acc["forfeits"],
                })

            radar = styles(leaderboard)
            leaderboard.sort(key=lambda r: (-r["elo"], -r["win_rate"], -r["kills"]))
            latency_rows.sort(key=lambda r: (r["avg_ms"] is None, r["avg_ms"] if r["avg_ms"] is not None else 9999))

            # Finalize powerup ROI percentages
            roi_out = {}
            for k, roi in powerup_roi.items():
                items_fmt = {}
                for kind, slot in roi["items"].items():
                    picked = slot["picked"]
                    used = slot["used"]
                    kills = slot["kills"]
                    blocks = slot["blocks"]
                    eff = blocks if kind == "shield" else kills
                    items_fmt[kind] = {
                        **{name: slot.get(name, 0) for name in ("tracked", "multi", "manual", "wall", "expired", "delay")},
                        "effective": slot.get("effective"),
                        "yield": round(eff / used, 2) if used else None,
                        "picked": picked,
                        "used": used,
                        "kills": kills,
                        "blocks": blocks,
                        "use_rate_pct": round(100.0 * used / picked, 1) if picked else None,
                        # Legacy API consumers use this as a yield per 100 uses.
                        "effect_rate_pct": round(100.0 * eff / used, 1) if used else None,
                    }
                wb_r, nb_r = roi["with_box_rounds"], roi["no_box_rounds"]
                roi_out[k] = {
                    "items": items_fmt,
                    "with_box_wins": roi["with_box_wins"],
                    "no_box_wins": roi["no_box_wins"],
                    "with_box_rounds": wb_r,
                    "with_box_win_rate": round(100.0 * roi["with_box_wins"] / wb_r, 1) if wb_r else None,
                    "no_box_rounds": nb_r,
                    "no_box_win_rate": round(100.0 * roi["no_box_wins"] / nb_r, 1) if nb_r else None,
                }

            team_analytics = None
            if is_team_query:
                t_models = {}
                t_matchups = {}
                t_red_wins = 0
                t_blue_wins = 0
                t_draws = 0
                t_total_ff = 0
                t_total_ek = 0
                t_total_comebacks = 0
                recent_ff_cases = []
                challenges = []
                team_games = []

                def ensure_tm(model_name):
                    rec = t_models.get(model_name)
                    if rec is None:
                        rec = {
                            "model": model_name,
                            "color": CANONICAL_COLORS.get(model_name, "#244e43"),
                            "team_rounds": 0,
                            "team_wins": 0,
                            "enemy_kills": 0,
                            "deaths": 0,
                            "friendly_kills": 0,
                            "self_kills": 0,
                            "win_surv_sum": 0,
                            "comeback_entries": 0,
                            "comeback_wins": 0,
                            "ff_weapons": defaultdict(int),
                        }
                        t_models[model_name] = rec
                    return rec

                for rr in round_rows:
                    r_key = (rr["series_id"], rr["number"])
                    ents = round_entries.get(r_key, [])
                    if not ents:
                        continue
                    red_ents = [e for e in ents if e.get("team") == "red"]
                    blue_ents = [e for e in ents if e.get("team") == "blue"]
                    if not red_ents or not blue_ents:
                        continue
                    win_tm = (
                        "red" if any(e["score"] == 1 for e in red_ents)
                        else ("blue" if any(e["score"] == 1 for e in blue_ents) else None)
                    )
                    info = round_info(rr)
                    challenges.extend(solo_challenges(red_ents, blue_ents, win_tm, info))
                    team_games.append({
                        **info,
                        "winner": win_tm,
                        "red": red_ents[0]["key"], "red_count": len(red_ents),
                        "blue": blue_ents[0]["key"], "blue_count": len(blue_ents),
                    })
                    if win_tm == "red":
                        t_red_wins += 1
                    elif win_tm == "blue":
                        t_blue_wins += 1
                    else:
                        t_draws += 1

                    fmt = f"{len(red_ents)}v{len(blue_ents)}"
                    mu = t_matchups.setdefault(fmt, {
                        "formation": fmt, "rounds": 0, "red_wins": 0, "blue_wins": 0, "draws": 0, "friendly_kills": 0,
                    })
                    mu["rounds"] += 1
                    if win_tm == "red":
                        mu["red_wins"] += 1
                    elif win_tm == "blue":
                        mu["blue_wins"] += 1
                    else:
                        mu["draws"] += 1

                    # Detect numerical-disadvantage comeback opportunities from elimination timeline
                    r_elims = elims_by_round.get(r_key, [])
                    cur_alive = {"red": len(red_ents), "blue": len(blue_ents)}
                    was_underdog = {"red": cur_alive["red"] < cur_alive["blue"], "blue": cur_alive["blue"] < cur_alive["red"]}
                    meta_s = series_meta[rr["series_id"]]
                    seat_tm_map = {s: entry.get("team") for s, entry in enumerate(meta_s["roster"])}
                    for el_row, _, _ in r_elims:
                        vtm = seat_tm_map.get(el_row["victim_seat"])
                        if vtm in cur_alive:
                            cur_alive[vtm] = max(0, cur_alive[vtm] - 1)
                        if cur_alive["red"] > 0 and cur_alive["blue"] > 0:
                            if cur_alive["red"] < cur_alive["blue"]:
                                was_underdog["red"] = True
                            elif cur_alive["blue"] < cur_alive["red"]:
                                was_underdog["blue"] = True
                        is_ff_row = bool(el_row["is_friendly_fire"]) if "is_friendly_fire" in el_row.keys() else False
                        if is_ff_row and el_row["killer_name"]:
                            ks = el_row["killer_seat"]
                            ke = meta_s["roster"][ks] if (ks is not None and 0 <= ks < len(meta_s["roster"])) else None
                            km = _base_model_name(el_row["killer_name"], ke)
                            ensure_tm(km)["ff_weapons"][el_row["weapon"]] += 1
                            recent_ff_cases.append({
                                "sid": rr["series_id"],
                                "rn": rr["number"],
                                "tick": el_row["tick"],
                                "tps": int(round(meta_s["tps"])),
                                "has_replay": r_key in replay_keys,
                                "killer": el_row["killer_name"],
                                "victim": el_row["victim_name"],
                                "model": km,
                                "weapon": el_row["weapon"],
                                "bounces": el_row["bounces"],
                            })

                    for tm_name, tm_ents in (("red", red_ents), ("blue", blue_ents)):
                        first_e = meta_s["roster"][tm_ents[0]["seat"]]
                        model_n = _base_model_name(first_e["name"], first_e)
                        rec = ensure_tm(model_n)
                        rec["team_rounds"] += 1
                        won = (win_tm == tm_name)
                        if won:
                            rec["team_wins"] += 1
                            rec["win_surv_sum"] += sum(1 for e in tm_ents if e["state"] == "alive")
                        ek = sum(e["kills"] for e in tm_ents)
                        dk = sum(e["deaths"] for e in tm_ents)
                        fk = sum(e["friendly_kills"] for e in tm_ents)
                        sk = sum(e["self_kills"] for e in tm_ents)
                        rec["enemy_kills"] += ek
                        rec["deaths"] += dk
                        rec["friendly_kills"] += fk
                        rec["self_kills"] += sk
                        t_total_ek += ek
                        t_total_ff += fk
                        mu["friendly_kills"] += fk
                        if was_underdog[tm_name]:
                            rec["comeback_entries"] += 1
                            if won:
                                rec["comeback_wins"] += 1
                                t_total_comebacks += 1

                model_rows = []
                for rec in t_models.values():
                    tr = max(1, rec["team_rounds"])
                    tot_hits = rec["enemy_kills"] + rec["friendly_kills"]
                    net_kd = (rec["enemy_kills"] - rec["friendly_kills"]) / max(1, rec["deaths"])
                    model_rows.append({
                        "model": rec["model"],
                        "color": rec["color"],
                        "team_rounds": rec["team_rounds"],
                        "team_wins": rec["team_wins"],
                        "team_win_rate": round(100.0 * rec["team_wins"] / tr, 1),
                        "enemy_kills": rec["enemy_kills"],
                        "deaths": rec["deaths"],
                        "friendly_kills": rec["friendly_kills"],
                        "self_kills": rec["self_kills"],
                        "net_kd": round(net_kd, 2),
                        "friendly_fire_pct": round(100.0 * rec["friendly_kills"] / tot_hits, 1) if tot_hits else 0.0,
                        "avg_survivors_on_win": round(rec["win_surv_sum"] / rec["team_wins"], 2) if rec["team_wins"] else None,
                        "comeback_entries": rec["comeback_entries"],
                        "comeback_wins": rec["comeback_wins"],
                        "comeback_rate": round(100.0 * rec["comeback_wins"] / rec["comeback_entries"], 1) if rec["comeback_entries"] else None,
                        "ff_weapons": dict(rec["ff_weapons"]),
                    })
                model_rows.sort(key=lambda r: (-r["team_win_rate"], -r["net_kd"], -r["enemy_kills"]))
                tot_k_all = t_total_ek + t_total_ff
                team_analytics = {
                    "overview": {
                        "series_count": len(series_meta),
                        "round_count": total_rounds,
                        "red_wins": t_red_wins,
                        "blue_wins": t_blue_wins,
                        "draws": t_draws,
                        "enemy_kills": t_total_ek,
                        "friendly_kills": t_total_ff,
                        "friendly_fire_pct": round(100.0 * t_total_ff / tot_k_all, 1) if tot_k_all else 0.0,
                        "comebacks": t_total_comebacks,
                    },
                    "models": model_rows,
                    "challenges": challenge_summary(challenges),
                    "recent": team_games[-20:],
                    "lineups": team_series(team_games),
                    "matchups": sorted(t_matchups.values(), key=lambda m: -m["rounds"]),
                    "recent_ff_cases": list(reversed(recent_ff_cases[-20:])),
                }

            top_elo = max(leaderboard, key=lambda r: r["elo"], default=None)
            return {
                "filters": {
                    "ruleset": ruleset or "",
                    "mode": mode or "",
                    "group_by": group_by,
                    "scope": scope,
                    "environments": sorted(environments), "environment": environment, "items": items,
                    "date_from": date_from, "date_to": date_to,
                    "rulesets": rulesets,
                    "modes": modes,
                },
                "overview": {
                    "series_count": len(series_meta),
                    "round_count": total_rounds,
                    "rulesets": sorted({m["ruleset"] for m in series_meta.values()}),
                    "stat_rounds": len(stat_round_keys),
                    "unverified_lineup": scope == "lineup" and any(
                        m["lineup"] is None for m in series_meta.values()
                    ),
                    "last_played": round_rows[-1]["completed_at"] if round_rows else None,
                    "elimination_count": elim_totals["__ALL__"],
                    "replay_count": replay_count,
                    "top_elo_name": top_elo["key"] if top_elo else None,
                    "top_elo_rating": top_elo["elo"] if top_elo else None,
                    "top_strength": top_elo["strength"] if top_elo else None,
                    "top_tier": top_elo["tier"] if top_elo else None,
                },
                "leaderboard": leaderboard,
                "recent_series": [
                    {"id": sid, "mode": meta["mode"], "ruleset": meta["ruleset"],
                     "started_at": meta["started_at"], "settled": meta["settled"],
                     "included": selected_ids[sid]}
                    for sid, meta in list(series_meta.items())[-5:][::-1]
                ],
                "standings": personal_summary(games) if not is_team_query else None,
                "team_analytics": team_analytics,
                "colors": {acc["key"]: acc["color"] for acc in board.values() if acc["color"]},
                "elo_history": elo_history,
                "radar": radar,
                "insights": insights.export(),
                "powerup_roi": roi_out,
                "latency": latency_rows,
                "heatmap": {
                    "cols": hm_cols,
                    "rows": hm_rows,
                    "width": hm_cols * CELL_SIZE,
                    "height": hm_rows * CELL_SIZE,
                    "grids": {k: g for k, g in hm_grids.items()},
                    "points": {k: list(pts) for k, pts in hm_points.items()},
                },
                "causes": {k: dict(v) for k, v in causes_by.items()},
                "causes_detail": {k: dict(v) for k, v in causes_detail_by.items()},
                "terrains": {k: dict(v) for k, v in terrains_by.items()},
                "terrains_detail": {k: dict(v) for k, v in terrains_detail_by.items()},
                "postures": {k: dict(v) for k, v in postures_by.items()},
                "tactical_factors": {k: dict(v) for k, v in factors_by.items()},
                "death_phases": {k: dict(v) for k, v in phases_by.items()},
                "elim_totals": dict(elim_totals),
                "elim_samples": list(elim_samples),
                "elim_samples_truncated": not compact and elim_totals["__ALL__"] > len(elim_samples),
                "weapons": {k: dict(v) for k, v in weapons_by.items()},
                "matrix": {
                    k: {vk: dict(vv) for vk, vv in v.items()}
                    for k, v in matrix.items()
                },
                "labels": {
                    "weapon": WEAPON_LABELS,
                    "terrain": TERRAIN_LABELS,
                    "terrain_detail": TERRAIN_DETAIL_LABELS,
                    "posture": POSTURE_LABELS,
                    "cause": CAUSE_LABELS,
                    "cause_detail": CAUSE_DETAIL_LABELS,
                    "factor": FACTOR_LABELS,
                    "phase": PHASE_LABELS,
                    "item": ITEM_LABELS,
                },
            }
