"""SQLite storage for completed local rounds, referee events, and structured analytics."""

from collections import defaultdict
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from json import dumps, loads
from pathlib import Path
from sqlite3 import Row, connect
from tempfile import TemporaryDirectory

from .analytics import CAUSE_LABELS, TERRAIN_LABELS, WEAPON_LABELS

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
    boxes_picked INTEGER NOT NULL DEFAULT 0,
    items_used INTEGER NOT NULL DEFAULT 0,
    shield_blocks INTEGER NOT NULL DEFAULT 0,
    zero_ammo_ticks INTEGER NOT NULL DEFAULT 0,
    ammo_sum INTEGER NOT NULL DEFAULT 0,
    dead_end_ticks INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (series_id, round_number, seat),
    FOREIGN KEY (series_id, round_number) REFERENCES rounds(series_id, number)
);
"""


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


def add_kills(counts, events):
    for event in events:
        if event["kind"] == "eliminated":
            attackers = {hit["owner_id"] for hit in event["hits"]}
            if len(attackers) == 1:
                attacker = next(iter(attackers))
                if attacker is not None and attacker != event["seat"]:
                    counts[attacker] += 1


def add_deaths(counts, events):
    for event in events:
        if event["kind"] in ("eliminated", "forfeit"):
            seat = event.get("seat")
            if seat is not None and 0 <= seat < len(counts):
                counts[seat] = 1


class LocalHistory:
    def __init__(self, path):
        self.path = Path(path).resolve()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connection() as db:
            db.executescript(SCHEMA)
            cols = {row["name"] for row in db.execute("PRAGMA table_info(entrants)")}
            if "deaths" not in cols:
                db.execute("ALTER TABLE entrants ADD COLUMN deaths INTEGER NOT NULL DEFAULT 0")
                db.execute("UPDATE entrants SET deaths = CASE WHEN state != 'alive' THEN 1 ELSE 0 END")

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

    def save_round(self, series_id, plan, record, events, kills, deaths=None,
                   eliminations=None, round_stats=None):
        result = record["result"]
        if deaths is None:
            deaths = [0 if st == "alive" else 1 for st in result["states"]]
        with self.connection() as db:
            db.execute(
                """INSERT INTO rounds VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (series_id, plan.number, str(plan.map_seed), str(plan.item_seed),
                 pack({**plan.arena.public(), "spawns": plan.arena.spawns}), pack(plan.bot_seeds),
                 result["tick"], result["reason"], now()),
            )
            db.executemany(
                """INSERT INTO entrants
                   (series_id, round_number, seat, score, kills, deaths, state, forfeit)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                [(series_id, plan.number, seat, score[0], kills[seat], deaths[seat], result["states"][seat],
                  record["forfeits"].get(seat)) for seat, score in enumerate(result["scores"])],
            )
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
                           is_self_kill, weapon, bounces, shield_pierced,
                           shooter_dist, shooter_cell_dist, death_x, death_y,
                           cell_degree, dead_end_depth, terrain_tag, nearby_enemies,
                           victim_ammo, victim_item, victim_controlling, victim_speed, cause_tag
                       ) VALUES (
                           ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?
                       )""",
                    [(
                        series_id, plan.number, seq, e["tick"],
                        e["victim_seat"], e["victim_name"], e.get("victim_sha"),
                        e.get("killer_seat"), e.get("killer_name"), e.get("killer_sha"),
                        int(bool(e.get("is_self_kill", False))), e["weapon"],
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
                           placement, survival_ticks, shots_fired, self_kills,
                           boxes_picked, items_used, shield_blocks,
                           zero_ammo_ticks, ammo_sum, dead_end_ticks
                       ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    [(
                        series_id, plan.number, s["seat"], s["bot_name"], s.get("bot_sha"),
                        int(s["placement"]), int(s["survival_ticks"]),
                        int(s.get("shots_fired", 0)), int(s.get("self_kills", 0)),
                        int(s.get("boxes_picked", 0)), int(s.get("items_used", 0)),
                        int(s.get("shield_blocks", 0)), int(s.get("zero_ammo_ticks", 0)),
                        int(s.get("ammo_sum", 0)), int(s.get("dead_end_ticks", 0)),
                    ) for s in round_stats],
                )

    def settle(self, series_id):
        with self.connection() as db:
            db.execute("UPDATE series SET settled_at = ? WHERE id = ? AND settled_at IS NULL", (now(), series_id))

    def list_series(self):
        with self.connection() as db:
            rows = db.execute(
                """SELECT s.id, s.mode, s.ruleset, s.started_at, s.settled_at, s.roster_json,
                          COUNT(r.number) AS completed_rounds
                   FROM series s LEFT JOIN rounds r ON r.series_id = s.id
                   GROUP BY s.id ORDER BY s.started_at DESC, s.rowid DESC"""
            )
            history = []
            for row in rows:
                record = dict(row)
                roster = loads(record.pop("roster_json"))
                record["practice"] = is_practice(roster)
                record["player"] = next((entry["name"] for entry in roster if entry["kind"] == "human"), None)
                record["versions"] = [
                    {"name": entry["name"], "sha8": roster_sha8(entry)}
                    for entry in roster if entry.get("controller") == "strategy"
                ]
                history.append(record)
            return history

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
            rounds = {row["number"]: {**dict(row), "entrants": [], "eliminations": []} for row in db.execute(
                """SELECT number, map_seed, duration_ticks, reason, completed_at FROM rounds
                   WHERE series_id = ? ORDER BY number""", (series_id,))}
            totals = [
                dict(entry, seat=seat, score=0, kills=0, deaths=0, self_kills=0, sha8=roster_sha8(entry))
                for seat, entry in enumerate(series["roster"])
            ]
            for row in db.execute(
                """SELECT round_number, seat, score, kills, deaths, state, forfeit FROM entrants
                   WHERE series_id = ? ORDER BY round_number, seat""", (series_id,)
            ):
                entry = dict(row)
                rounds[entry.pop("round_number")]["entrants"].append(entry)
                totals[entry["seat"]]["score"] += entry["score"]
                totals[entry["seat"]]["kills"] += entry["kills"]
                totals[entry["seat"]]["deaths"] += entry["deaths"]
            for row in db.execute(
                """SELECT round_number, seat, self_kills FROM round_stats
                   WHERE series_id = ?""", (series_id,)
            ):
                totals[row["seat"]]["self_kills"] += row["self_kills"]
            for row in db.execute(
                """SELECT round_number, seq, tick, victim_seat, victim_name, victim_sha,
                          killer_seat, killer_name, killer_sha, is_self_kill, weapon,
                          bounces, shield_pierced, shooter_dist, shooter_cell_dist,
                          cell_degree, dead_end_depth, terrain_tag, nearby_enemies,
                          victim_ammo, victim_item, victim_controlling, victim_speed, cause_tag
                   FROM eliminations WHERE series_id = ? ORDER BY round_number, seq""", (series_id,)
            ):
                item = dict(row)
                rn = item.pop("round_number")
                if rn in rounds:
                    rounds[rn]["eliminations"].append(item)
        ranking = sorted(totals, key=lambda entry: (-entry["score"], -entry["kills"], entry["deaths"]))
        place = 0
        for index, entry in enumerate(ranking):
            if index == 0 or entry["score"] != ranking[index - 1]["score"]:
                place = index + 1
            entry["rank"] = place
        return {
            "id": series_id, "mode": series["mode"], "seed": series["seed"],
            "started_at": series["started_at"], "settled_at": series["settled_at"],
            "practice": is_practice(series["roster"]),
            "ticks_per_second": series["rules"]["ticks_per_second"],
            "rounds": list(rounds.values()), "ranking": ranking,
            "labels": {"weapon": WEAPON_LABELS, "terrain": TERRAIN_LABELS, "cause": CAUSE_LABELS},
        }

    def analytics(self, *, ruleset=None, mode=None, group_by="model"):
        """Aggregate cross-series performance, death causes, terrains, weapons, and matchup matrix."""
        if group_by not in ("model", "version"):
            group_by = "model"
        with self.connection() as db:
            rulesets = [row["ruleset"] for row in db.execute(
                "SELECT DISTINCT ruleset FROM series ORDER BY ruleset DESC"
            )]
            modes = [row["mode"] for row in db.execute(
                "SELECT DISTINCT mode FROM series ORDER BY mode"
            )]

            clauses = []
            params = []
            if ruleset:
                clauses.append("s.ruleset = ?")
                params.append(ruleset)
            if mode:
                clauses.append("s.mode = ?")
                params.append(mode)
            where = ("WHERE " + " AND ".join(clauses)) if clauses else ""

            series_rows = db.execute(
                f"SELECT s.id, s.mode, s.ruleset, s.rules_json, s.roster_json FROM series s {where}",
                params,
            ).fetchall()
            series_meta = {}
            for row in series_rows:
                roster = loads(row["roster_json"])
                rules_pub = loads(row["rules_json"])
                series_meta[row["id"]] = {
                    "roster": roster,
                    "tps": float(rules_pub.get("ticks_per_second", 60)),
                    "practice": is_practice(roster),
                }

            total_rounds = db.execute(
                f"SELECT COUNT(*) AS n FROM rounds r JOIN series s ON s.id = r.series_id {where}",
                params,
            ).fetchone()["n"]

            def make_key(name, sha):
                if group_by == "version" and sha:
                    return f"{name}@{sha}"
                return name

            # 1. Leaderboard from entrants LEFT JOIN round_stats
            board = {}
            ent_rows = db.execute(
                f"""SELECT e.series_id, e.round_number, e.seat, e.score, e.kills, e.deaths,
                           rs.bot_name, rs.bot_sha, rs.placement, rs.survival_ticks,
                           rs.shots_fired, rs.self_kills, rs.boxes_picked, rs.items_used,
                           rs.shield_blocks, rs.zero_ammo_ticks, rs.ammo_sum, rs.dead_end_ticks
                    FROM entrants e
                    JOIN series s ON s.id = e.series_id
                    LEFT JOIN round_stats rs
                      ON rs.series_id = e.series_id AND rs.round_number = e.round_number AND rs.seat = e.seat
                    {where}""",
                params,
            ).fetchall()

            for row in ent_rows:
                meta = series_meta.get(row["series_id"])
                if meta is None:
                    continue
                seat = row["seat"]
                roster_entry = meta["roster"][seat] if seat < len(meta["roster"]) else {}
                name = row["bot_name"] or roster_entry.get("name") or f"席位{seat}"
                sha = row["bot_sha"] or roster_sha8(roster_entry)
                key = make_key(name, sha)
                acc = board.get(key)
                if acc is None:
                    acc = {
                        "key": key, "name": name, "sha8": sha if group_by == "version" else None,
                        "shas": set(), "rounds": 0, "wins": 0, "kills": 0, "deaths": 0,
                        "stat_rounds": 0, "placement_sum": 0, "survival_sec_sum": 0.0,
                        "shots_fired": 0, "self_kills": 0, "boxes_picked": 0,
                        "items_used": 0, "shield_blocks": 0,
                        "alive_ticks": 0, "zero_ammo_ticks": 0, "ammo_sum": 0, "dead_end_ticks": 0,
                    }
                    board[key] = acc
                if sha:
                    acc["shas"].add(sha)
                acc["rounds"] += 1
                acc["wins"] += row["score"]
                acc["kills"] += row["kills"]
                acc["deaths"] += row["deaths"]
                if row["survival_ticks"] is not None:
                    acc["stat_rounds"] += 1
                    acc["placement_sum"] += row["placement"]
                    acc["survival_sec_sum"] += row["survival_ticks"] / max(1.0, meta["tps"])
                    acc["shots_fired"] += row["shots_fired"]
                    acc["self_kills"] += row["self_kills"]
                    acc["boxes_picked"] += row["boxes_picked"]
                    acc["items_used"] += row["items_used"]
                    acc["shield_blocks"] += row["shield_blocks"]
                    acc["alive_ticks"] += row["survival_ticks"]
                    acc["zero_ammo_ticks"] += row["zero_ammo_ticks"]
                    acc["ammo_sum"] += row["ammo_sum"]
                    acc["dead_end_ticks"] += row["dead_end_ticks"]

            leaderboard = []
            for acc in board.values():
                r_cnt = max(1, acc["rounds"])
                sr_cnt = acc["stat_rounds"]
                at = max(1, acc["alive_ticks"])
                kd = acc["kills"] / acc["deaths"] if acc["deaths"] > 0 else float(acc["kills"])
                leaderboard.append({
                    "key": acc["key"],
                    "name": acc["name"],
                    "sha8": acc["sha8"],
                    "version_count": len(acc["shas"]),
                    "rounds": acc["rounds"],
                    "wins": acc["wins"],
                    "win_rate": round(100.0 * acc["wins"] / r_cnt, 1),
                    "kills": acc["kills"],
                    "deaths": acc["deaths"],
                    "kd": round(kd, 2),
                    "self_kills": acc["self_kills"] if sr_cnt else None,
                    "avg_placement": round(acc["placement_sum"] / sr_cnt, 2) if sr_cnt else None,
                    "avg_survival_s": round(acc["survival_sec_sum"] / sr_cnt, 1) if sr_cnt else None,
                    "avg_ammo": round(acc["ammo_sum"] / at, 2) if sr_cnt else None,
                    "zero_ammo_pct": round(100.0 * acc["zero_ammo_ticks"] / at, 1) if sr_cnt else None,
                    "dead_end_pct": round(100.0 * acc["dead_end_ticks"] / at, 1) if sr_cnt else None,
                    "boxes_picked": acc["boxes_picked"] if sr_cnt else None,
                    "shield_blocks": acc["shield_blocks"] if sr_cnt else None,
                    "stat_rounds": sr_cnt,
                })
            leaderboard.sort(key=lambda r: (-r["win_rate"], -r["wins"], -r["kd"], -r["kills"]))

            # 2. Death attribution: causes, terrains, weapons, killer -> victim matrix
            elim_rows = db.execute(
                f"""SELECT el.*
                    FROM eliminations el
                    JOIN series s ON s.id = el.series_id
                    {where}""",
                params,
            ).fetchall()

            causes_by = defaultdict(lambda: defaultdict(int))
            terrains_by = defaultdict(lambda: defaultdict(int))
            weapons_by = defaultdict(lambda: defaultdict(int))
            matrix = defaultdict(lambda: defaultdict(lambda: defaultdict(int)))

            for el in elim_rows:
                v_key = make_key(el["victim_name"], el["victim_sha"])
                causes_by[v_key][el["cause_tag"]] += 1
                causes_by["__ALL__"][el["cause_tag"]] += 1
                terrains_by[v_key][el["terrain_tag"]] += 1
                terrains_by["__ALL__"][el["terrain_tag"]] += 1

                if not el["is_self_kill"] and el["killer_name"]:
                    k_key = make_key(el["killer_name"], el["killer_sha"])
                    w = el["weapon"]
                    weapons_by[k_key][w] += 1
                    weapons_by["__ALL__"][w] += 1
                    matrix[k_key][v_key]["total"] += 1
                    matrix[k_key][v_key][w] += 1

            return {
                "filters": {
                    "ruleset": ruleset or "",
                    "mode": mode or "",
                    "group_by": group_by,
                    "rulesets": rulesets,
                    "modes": modes,
                },
                "overview": {
                    "series_count": len(series_rows),
                    "round_count": total_rounds,
                    "elimination_count": len(elim_rows),
                },
                "leaderboard": leaderboard,
                "causes": {k: dict(v) for k, v in causes_by.items()},
                "terrains": {k: dict(v) for k, v in terrains_by.items()},
                "weapons": {k: dict(v) for k, v in weapons_by.items()},
                "matrix": {
                    k: {vk: dict(vv) for vk, vv in v.items()}
                    for k, v in matrix.items()
                },
                "labels": {
                    "weapon": WEAPON_LABELS,
                    "terrain": TERRAIN_LABELS,
                    "cause": CAUSE_LABELS,
                },
            }
