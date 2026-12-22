"""Read-only highlights and bounded response caching for the local review UI."""
from collections import OrderedDict
from json import loads
import sqlite3
from threading import Lock
from time import monotonic


class ReviewCache:
    """Observe commits through a stable, read-only SQLite connection per store.

    HTTP workers have different connections. data_version values can only be
    compared on the same connection. The observer never holds an open transaction.
    Cache encoded bytes, not mutable analytics objects or expanded replay frames.
    """
    def __init__(self, budget=16 * 1024 * 1024):
        self.lock = Lock()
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

    def close(self):
        with self.lock:
            self.closed = True
            for observer in self.observers.values():
                observer.close()
            self.observers.clear()
            self.entries.clear()
            self.size = 0


ORDER = {
    "recent": "r.completed_at DESC, e.tick DESC",
    "bank": "e.bounces DESC, r.completed_at DESC",
    "range": "e.shooter_dist DESC, r.completed_at DESC",
}


def highlights(history, kind):
    """One representative enemy elimination per playable round. No team kills."""
    kind = kind if kind in ORDER else "recent"
    condition = {"bank": "AND e.bounces > 0", "range": "AND e.shooter_dist > 0"}.get(kind, "")
    sort = {"recent":"finished DESC, tick","bank":"bounces","range":"distance"}[kind]
    order = ORDER[kind] + ", e.series_id, e.round_number, e.seq"
    with history.connection() as db:
        stats = db.execute("""SELECT count(*),coalesce(sum(duration_ticks),0),
                            (SELECT count(*) FROM replays) FROM rounds""").fetchone()
        rows = db.execute(f"""
            WITH ranked AS (
                SELECT e.series_id AS id, e.round_number AS round, e.tick, e.weapon,
                       e.killer_name AS killer, e.victim_name AS victim, e.bounces,
                       e.death_x AS x, e.death_y AS y, round(e.shooter_dist) AS distance,
                       r.completed_at AS finished,
                       row_number() OVER (PARTITION BY e.series_id,e.round_number ORDER BY {order}) AS pick
                FROM eliminations e JOIN rounds r ON r.series_id=e.series_id AND r.number=e.round_number
                JOIN replays p ON p.series_id=e.series_id AND p.round_number=e.round_number
                WHERE e.killer_seat IS NOT NULL AND e.is_self_kill=0 AND e.is_friendly_fire=0
                    AND e.weapon!='forfeit' {condition}
            )
            SELECT * FROM ranked WHERE pick=1
            ORDER BY {sort} DESC,
                     finished DESC, id, round LIMIT 8
        """).fetchall()
        items = []
        for row in rows:
            data = dict(row)
            data.pop('pick')
            meta = db.execute("""SELECT arena_json, map_seed, rules_json FROM rounds r
                JOIN series s ON s.id=r.series_id WHERE r.series_id=? AND r.number=?""",
                              (row["id"],row["round"])).fetchone()
            arena = loads(meta[0])
            data.update(arena={k: arena[k] for k in ("width", "height", "walls", "wall_width")},
                        map_seed=str(meta[1]), rate=loads(meta[2]).get("ticks_per_second", 60))
            items.append(data)
    return {"rounds": stats[0], "ticks": stats[1], "replays": stats[2], "items": items, "kind": kind}
