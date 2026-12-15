"""Bounded summaries from completed matches. No replay decoding on the read path."""
from collections import Counter, defaultdict, deque
from itertools import groupby


def rate(n, d, scale=100, digits=1):
    return round(scale * n / d, digits) if d else None


AXES = {
    "rpm": "高频开火", "avg_speed": "高机动", "reverse_pct": "倒车多",
    "turn_pct": "频繁转向", "near_pct": "近距击杀多", "bank_pct": "跳弹占比高",
    "boxes_min": "积极拾箱", "avg_ammo": "余弹多",
}


def styles(rows):
    """Midrank percentiles, with ties sharing a position. No imputation."""
    radar = {r["key"]: {} for r in rows if r["stat_rounds"]}
    for axis in AXES:
        counts = Counter(r[axis] for r in rows if r["stat_rounds"] and r[axis] is not None)
        n = sum(counts.values())
        ranks = {}
        before = 0
        for value in sorted(counts):
            ranks[value] = round(100 * (before + (counts[value] - 1) / 2) / (n - 1), 1) if n >= 3 else None
            before += counts[value]
        for r in rows:
            if r["stat_rounds"]:
                radar[r["key"]][axis] = ranks.get(r[axis])
    for r in rows:
        r["tags"] = [label for axis, label in AXES.items()
                     if r["stat_rounds"] >= 5 and (radar[r["key"]][axis] or 0) >= 75
                     and (axis != "near_pct" or r["distance_n"] >= 5)
                     and (axis != "bank_pct" or r["bullet_kills"] >= 5)][:3]
    return radar


class Insights:
    def __init__(self, *, spatial=True):
        self.spatial = spatial
        self.counts = defaultdict(Counter)
        self.trends = defaultdict(lambda: deque(maxlen=50))
        self.clips = defaultdict(lambda: deque(maxlen=12))
        self.stages = defaultdict(lambda: defaultdict(Counter))
        self.regions = defaultdict(lambda: defaultdict(Counter))
        self.cells = defaultdict(Counter)
        self.losses = defaultdict(Counter)
        self.engine = Counter()

    def add_stats(self, key, row, extra, tps):
        c = self.counts[key]
        seconds = row["survival_ticks"] / tps
        c["seconds"] += seconds
        self.trends[key].append([row["shots_fired"], seconds, row["zero_ammo_ticks"] / tps,
                                 row["boxes_picked"], row["self_kills"], row["score"]])
        if not extra:
            return
        c["measured"] += 1
        c["sample_shots"] += row["shots_fired"]
        c["sample_timeouts"] += row["timeouts"]
        c["sample_ticks"] += row["survival_ticks"]
        for field in ("hit", "requests", "restarts", "episodes", "resumes", "idle_deaths",
                      "full", "first_box", "eligible"):
            c[field] += extra.get(field, 0)
        c["idle_s"] += extra.get("idle", 0) / tps
        c["resume_s"] += extra.get("resume_ticks", 0) / tps
        if "p99" in extra:
            c["p99"] = max(c["p99"], extra["p99"])
        if "engine" in extra:
            engine = extra["engine"]
            self.engine["rounds"] += 1
            self.engine["peak"] = max(self.engine["peak"], engine["peak"])
            for field in ("steps", "physics_ms", "duration"):
                self.engine[field] += engine[field]
        if not self.spatial:
            return
        for cell, ticks in extra.get("cells", {}).items():
            i = int(cell)
            if 0 <= i < 112:
                self.cells[key][i] += ticks / tps
                self.cells["__ALL__"][i] += ticks / tps
        for label, ticks in extra.get("terrain", {}).items():
            for who in (key, "__ALL__"):
                self.regions[who][label]["seconds"] += ticks / tps
        if "death_cell" in extra:
            for who in (key, "__ALL__"):
                self.losses[who][extra["death_cell"]] += 1
                self.regions[who][extra["death_zone"]]["deaths"] += 1

    def add_round(self, rr, entries, events, tps, replay, team):
        # Include zero-kill rounds but never charge shots from untracked rounds.
        expected = {e["seat"] for e in entries if e["state"] != "alive"}
        if len(events) != len(expected) or {ev["victim_seat"] for ev, _, _ in events} != expected:
            return
        seats = {e["seat"]: e for e in entries}
        if any(k and ev["killer_seat"] not in seats for ev, _, k in events):
            return
        alive = set(seats)
        exited = {}
        buffer = None
        for e in entries:
            if e["shots"] is not None:
                self.counts[e["key"]]["matched_shots"] += e["shots"]
                self.counts[e["key"]]["matched"] += 1

        def clip(tag, event, who, other=None):
            if replay:
                self.clips[tag].append([rr["series_id"], rr["number"], event["tick"], tps, who, other])

        entered = set()
        credited = Counter()
        for tick, group in groupby(events, key=lambda x: x[0]["tick"]):
            group = list(group)
            n = len(alive)
            if not team and n not in entered:
                for seat in alive:
                    self.stages[seats[seat]["key"]][n]["entries"] += 1
                entered.add(n)
            for ev, victim, attacker in group:
                if ev["weapon"] == "forfeit":
                    continue
                v = self.counts[victim]
                v["lost"] += 1
                v["death_ammo"] += ev["victim_ammo"]
                v["unused"] += int(bool(ev["victim_item"]))
                if not team:
                    self.stages[victim][n]["deaths"] += 1
                if buffer == ev["victim_seat"]:
                    v["buffer_self" if ev["is_self_kill"] else "buffer_hit"] += 1
                    clip("缓冲期翻车", ev, victim, attacker)
                if not attacker:
                    if ev["is_self_kill"]:
                        clip("自伤出局", ev, victim)
                    continue
                a = self.counts[attacker]
                if not team and ev["killer_seat"] in alive:
                    self.stages[attacker][n]["kills"] += 1
                if ev["killer_seat"] in exited and exited[ev["killer_seat"]] == "eliminated":
                    a["posthumous"] += 1
                    clip("阵亡后反杀", ev, attacker, victim)
                if ev["shooter_dist"] is not None and ev["killer_seat"] in alive:
                    a["distance_n"] += 1
                    a["near"] += ev["shooter_dist"] <= 160
                if ev["weapon"] == "bullet" and seats[ev["killer_seat"]]["shots"] is not None:
                    a["bullets"] += 1
                    a["bank"] += ev["bounces"] > 0
                    a["bounces"] += ev["bounces"]
                if ev["bounces"] >= 2:
                    clip("多次反弹", ev, attacker, victim)
                if ev["shield_pierced"]:
                    clip("击穿护盾", ev, attacker, victim)
                credited[ev["killer_seat"]] += 1
                if credited[ev["killer_seat"]] == 2:
                    clip("单局多杀", ev, attacker, victim)
            for ev, _, _ in group:
                seat = ev["victim_seat"]
                alive.discard(seat)
                exited[seat] = seats[seat]["state"]
            if not team and len(alive) == 1 and tick + 1 < rr["duration_ticks"]:
                buffer = next(iter(alive))
                c = self.counts[seats[buffer]["key"]]
                c["buffers"] += 1
                c["buffer_wins"] += seats[buffer]["score"]
        continued = not events or events[-1][0]["tick"] + 1 < rr["duration_ticks"]
        if not team and continued and alive and len(alive) not in entered:
            for seat in alive:
                self.stages[seats[seat]["key"]][len(alive)]["entries"] += 1

    def metrics(self, key, acc):
        c = self.counts[key]
        measured = c["measured"]
        result = dict(
            shots_avg=rate(acc["shots_fired"], acc["stat_rounds"], 1),
            rpm=rate(acc["shots_fired"], c["seconds"], 60),
            boxes_min=rate(acc["boxes_picked"], c["seconds"], 60, 2),
            bullet_kills=c["bullets"] if c["matched"] else None,
            matched_shots=c["matched_shots"], matched_rounds=c["matched"],
            shots_per_kill=rate(c["matched_shots"], c["bullets"], 1),
            bank_pct=rate(c["bank"], c["bullets"]), bank_kills=c["bank"],
            avg_bounces=rate(c["bounces"], c["bullets"], 1, 2),
            death_ammo=rate(c["death_ammo"], c["lost"], 1, 2),
            unused=c["unused"] if c["lost"] else None,
            near_pct=rate(c["near"], c["distance_n"]), distance_n=c["distance_n"],
            buffer_rate=rate(c["buffer_wins"], c["buffers"]),
            hit_pct=rate(c["hit"], c["sample_shots"]), full_pct=rate(c["full"], c["sample_ticks"]),
            timeout_rate=rate(c["sample_timeouts"], c["requests"], 10000, 2),
            resume_rate=rate(c["resumes"], c["episodes"]),
            recovery_avg=rate(c["resume_s"], c["resumes"], 1, 2),
            first_box_pct=rate(c["first_box"], c["eligible"]),
            p99_peak=c.get("p99"), tracked_new=measured,
        )
        for field in ("buffers", "buffer_wins", "buffer_hit", "buffer_self", "posthumous"):
            result[field] = c[field] if c["matched"] and (field == "posthumous" or self.stages.get(key)) else None
        for field in ("sample_shots", "hit", "requests", "sample_timeouts", "idle_s", "episodes",
                      "resumes", "idle_deaths", "restarts", "first_box", "eligible"):
            result[field] = round(c[field], 2) if measured else None
        return result

    def export(self):
        trends = {}
        for key, series in self.trends.items():
            windows = {}
            for n in (10, 20, 50):
                if len(series) >= n:
                    shots, sec, empty, boxes, suicides, wins = map(sum, zip(*list(series)[-n:]))
                    windows[n] = [rate(wins, n), rate(shots, sec, 60), rate(empty, sec),
                                  rate(boxes, n, 1, 2), suicides]
            trends[key] = windows
        return dict(trends=trends, stages=self.stages, clips={k: list(reversed(v)) for k, v in self.clips.items()},
                    engine=self.engine, regions=self.regions, cells=self.cells, losses=self.losses)
