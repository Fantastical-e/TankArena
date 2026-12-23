"""Read-only highlights and bounded response caching for the local review UI."""
from collections import OrderedDict
from contextlib import contextmanager
from json import loads
import sqlite3
from threading import Condition
from time import monotonic

from .local_history import archive_filter


class ReviewCache:
    """Observe commits through a stable, read-only SQLite connection per store.

    HTTP workers have different connections. data_version values can only be
    compared on the same connection. The observer never holds an open transaction.
    Cache encoded bytes, not mutable analytics objects or expanded replay frames.
    """
    def __init__(self, budget=16 * 1024 * 1024):
        self.lock = Condition()
        self.inflight = set()
        self.entries = OrderedDict()
        self.observers = {}
        self.budget = budget
        self.size = 0
        self.closed = False

    def version(self, path):
        if path not in self.observers:
            self.observers[path] = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True,
                                                   check_same_thread=False, timeout=0.2)
        return self.observers[path].execute("PRAGMA data_version").fetchone()[0]

    def lookup(self, path, url, gzip_ok):
        with self.lock:
            if self.closed or len(url) > 2048:
                return None, None
            try:
                version = self.version(path)
            except sqlite3.Error:
                return None, None
            key = (path, version, url, gzip_ok)
            if key in self.entries:
                expires, value = self.entries.pop(key)
                if expires > monotonic():
                    self.entries[key] = expires, value
                    return key, value
                self.size -= len(value[0])
            return key, None

    @contextmanager
    def request(self, path, url, gzip_ok):
        """Let concurrent readers share a cold build for the same DB revision."""
        owner = None
        deadline = monotonic() + 15
        with self.lock:
            while True:
                key, hit = self.lookup(path, url, gzip_ok)
                if key is None or hit is not None:
                    break
                if key not in self.inflight:
                    owner = key
                    self.inflight.add(key)
                    break
                remaining = deadline - monotonic()
                if remaining <= 0:
                    break  # A slow producer must not block independent retries indefinitely.
                self.lock.wait(remaining)
        try:
            yield key, hit
        finally:
            if owner is not None:
                with self.lock:
                    self.inflight.discard(owner)
                    self.lock.notify_all()

    def save(self, key, body, mime, encoding):
        if not key or len(body) > self.budget:
            return
        with self.lock:
            if self.closed:
                return
            try:
                if self.version(key[0]) != key[1]:
                    return
            except sqlite3.Error:
                return
            if key in self.entries:
                self.size -= len(self.entries.pop(key)[1][0])
            self.entries[key] = monotonic() + 120, (body, mime, encoding)
            self.size += len(body)
            while self.size > self.budget or len(self.entries) > 24:
                self.size -= len(self.entries.popitem(last=False)[1][1][0])
            self.lock.notify_all()

    def close(self):
        with self.lock:
            self.closed = True
            for observer in self.observers.values():
                observer.close()
            self.observers.clear()
            self.entries.clear()
            self.inflight.clear()
            self.lock.notify_all()
            self.size = 0


# Within a round use raw distance to break ties; round only for display.
ORDER = {
    "recent": ("r.completed_at DESC, e.tick DESC", ""),
    "bank": ("e.bounces DESC, r.completed_at DESC, e.tick DESC", "AND e.bounces > 0"),
    "range": ("e.shooter_dist DESC, r.completed_at DESC, e.tick DESC", "AND e.shooter_dist > 0"),
}


def highlights(history, kind, **filters):
    """Pick up to eight enemy eliminations, at most one per replayable round."""
    kind = kind if kind in ORDER else "recent"
    sort, condition = ORDER[kind]
    column = {"recent": "finished", "bank": "bounces", "range": "distance"}[kind]
    where, params = archive_filter(**filters)
    order = sort + ", e.series_id, e.round_number, e.seq"
    with history.connection() as db:
        stats = db.execute(f"""
            SELECT count(*), coalesce(sum(r.duration_ticks), 0), count(p.round_number)
            FROM series s JOIN rounds r ON r.series_id=s.id
            LEFT JOIN replays p ON p.series_id=r.series_id AND p.round_number=r.number
            {where}""", params).fetchone()
        # Rank only small event rows. Avoid loading the replay blobs or decoding
        # every arena before the final limit.
        rows = db.execute(f"""
            WITH ranked AS (
                SELECT e.series_id AS id, e.round_number AS round, e.tick, e.weapon,
                       e.killer_name AS killer, e.victim_name AS victim, e.bounces,
                       e.death_x AS x, e.death_y AS y, e.shooter_dist AS distance,
                       r.completed_at AS finished,
                       row_number() OVER (PARTITION BY e.series_id, e.round_number ORDER BY {order}) AS pick
                FROM series s JOIN rounds r ON r.series_id=s.id
                JOIN eliminations e ON e.series_id=r.series_id AND e.round_number=r.number
                JOIN replays p ON p.series_id=r.series_id AND p.round_number=r.number
                {where or "WHERE 1"}
                  AND e.killer_seat IS NOT NULL AND e.is_self_kill=0 AND e.is_friendly_fire=0
                  AND e.death_x IS NOT NULL AND e.death_y IS NOT NULL
                  AND e.weapon!='forfeit' {condition}
            ), top AS (
                SELECT * FROM ranked WHERE pick=1
                ORDER BY {column} DESC,
                         finished DESC, tick DESC, id, round LIMIT 8
            )
            SELECT t.id, t.round, t.tick, t.weapon, t.killer, t.victim, t.bounces, t.x, t.y,
                   round(t.distance) AS distance, t.finished, r.arena_json, r.map_seed, s.rules_json
            FROM top t JOIN rounds r ON r.series_id=t.id AND r.number=t.round
            JOIN series s ON s.id=t.id
            ORDER BY t.{column} DESC, t.finished DESC, t.tick DESC, t.id, t.round
        """, params).fetchall()
        items = []
        for row in rows:
            data = dict(row)
            arena = loads(data.pop("arena_json"))
            data["arena"] = {k: arena[k] for k in ("width", "height", "walls", "wall_width")}
            data["map_seed"] = str(data["map_seed"])
            data["rate"] = loads(data.pop("rules_json")).get("ticks_per_second", 60)
            items.append(data)
    return {"rounds": stats[0], "ticks": stats[1], "replays": stats[2], "items": items, "kind": kind}
