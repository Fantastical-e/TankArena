"""SQLite storage for completed local rounds and their referee events."""

from contextlib import closing, contextmanager
from datetime import datetime, timezone
from json import dumps, loads
from pathlib import Path
from sqlite3 import Row, connect
from tempfile import TemporaryDirectory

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
    score INTEGER NOT NULL, kills INTEGER NOT NULL, state TEXT NOT NULL, forfeit TEXT,
    PRIMARY KEY (series_id, round_number, seat),
    FOREIGN KEY (series_id, round_number) REFERENCES rounds(series_id, number)
);
CREATE TABLE IF NOT EXISTS events (
    series_id TEXT NOT NULL, round_number INTEGER NOT NULL, sequence INTEGER NOT NULL,
    tick INTEGER NOT NULL, kind TEXT NOT NULL, detail_json TEXT NOT NULL,
    PRIMARY KEY (series_id, round_number, sequence),
    FOREIGN KEY (series_id, round_number) REFERENCES rounds(series_id, number)
);
"""


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def pack(value):
    return dumps(value, ensure_ascii=False, separators=(",", ":"))


def add_kills(counts, events):
    for event in events:
        if event["kind"] == "eliminated":
            attackers = {hit["owner_id"] for hit in event["hits"]}
            if len(attackers) == 1:
                attacker = next(iter(attackers))
                if attacker is not None and attacker != event["seat"]:
                    counts[attacker] += 1


class LocalHistory:
    def __init__(self, path):
        self.path = Path(path).resolve()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connection() as db:
            db.executescript(SCHEMA)

    @contextmanager
    def connection(self):
        with closing(connect(self.path)) as db:
            db.row_factory = Row
            db.execute("PRAGMA foreign_keys = ON")
            with db:
                yield db

    def create(self, series_id, mode, seed, engine, ruleset, rules, roster):
        with self.connection() as db:
            db.execute(
                """INSERT INTO series
                   (id, mode, seed, started_at, engine, ruleset, rules_json, roster_json)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (series_id, mode, str(seed), now(), engine, ruleset, pack(rules), pack(roster)),
            )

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

    def save_round(self, series_id, plan, record, events, kills):
        result = record["result"]
        with self.connection() as db:
            db.execute(
                """INSERT INTO rounds VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (series_id, plan.number, str(plan.map_seed), str(plan.item_seed),
                 pack({**plan.arena.public(), "spawns": plan.arena.spawns}), pack(plan.bot_seeds),
                 result["tick"], result["reason"], now()),
            )
            db.executemany(
                "INSERT INTO entrants VALUES (?, ?, ?, ?, ?, ?, ?)",
                [(series_id, plan.number, seat, score[0], kills[seat], result["states"][seat],
                  record["forfeits"].get(seat)) for seat, score in enumerate(result["scores"])],
            )
            db.executemany(
                "INSERT INTO events VALUES (?, ?, ?, ?, ?, ?)",
                [(series_id, plan.number, sequence, event["tick"], event["kind"], pack(event))
                 for sequence, event in enumerate(events)],
            )

    def settle(self, series_id):
        with self.connection() as db:
            db.execute("UPDATE series SET settled_at = ? WHERE id = ? AND settled_at IS NULL", (now(), series_id))

    def list_series(self):
        with self.connection() as db:
            rows = db.execute(
                """SELECT s.id, s.mode, s.started_at, s.settled_at, s.rules_json, s.roster_json,
                          COUNT(r.number) AS completed_rounds
                   FROM series s LEFT JOIN rounds r ON r.series_id = s.id
                   GROUP BY s.id ORDER BY s.started_at DESC, s.rowid DESC"""
            )
            return [{"id": row["id"], "mode": row["mode"], "started_at": row["started_at"],
                     "settled_at": row["settled_at"], "completed_rounds": row["completed_rounds"],
                     "practice": row["mode"] == "human" and loads(row["rules_json"])["powerups_enabled"],
                     "player": next((entrant["name"] for entrant in loads(row["roster_json"])
                                     if entrant["kind"] == "human"), None)} for row in rows]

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
        with self.connection() as db:
            rounds = {row["number"]: {**dict(row), "entrants": []} for row in db.execute(
                """SELECT number, map_seed, duration_ticks, reason, completed_at FROM rounds
                   WHERE series_id = ? ORDER BY number""", (series_id,))}
            totals = [dict(entry, seat=seat, score=0, kills=0) for seat, entry in enumerate(series["roster"])]
            for row in db.execute(
                """SELECT round_number, seat, score, kills, state, forfeit FROM entrants
                   WHERE series_id = ? ORDER BY round_number, seat""", (series_id,)
            ):
                entry = dict(row)
                rounds[entry.pop("round_number")]["entrants"].append(entry)
                totals[entry["seat"]]["score"] += entry["score"]
                totals[entry["seat"]]["kills"] += entry["kills"]
        ranking = sorted(totals, key=lambda entry: -entry["score"])
        place = 0
        for index, entry in enumerate(ranking):
            if index == 0 or entry["score"] != ranking[index-1]["score"]:
                place = index + 1
            entry["rank"] = place
        return {"id": series_id, "mode": series["mode"], "seed": series["seed"],
                "started_at": series["started_at"], "settled_at": series["settled_at"],
                "practice": series["mode"] == "human" and series["rules"]["powerups_enabled"],
                "ticks_per_second": series["rules"]["ticks_per_second"],
                "rounds": list(rounds.values()), "ranking": ranking}
