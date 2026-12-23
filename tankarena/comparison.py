"""Read-only same-map comparisons of completed A/B trials in the public lab."""
from collections import Counter, defaultdict
from itertools import groupby
from json import loads
import struct
import zlib

from .local_history import _safe_loads_dict
from .replay import decode_action, unpack_replay


def _identity(entry):
    return entry["name"], entry.get("sha256") or entry.get("sha8"), entry.get("team")


def _alignment(a, b):
    """Check the entire opponent order, not just the seat being compared."""
    if any(a[k] != b[k] for k in ("map_seed", "item_seed", "mode", "ruleset")):
        return None
    if any(r["extra_round"] for r in (a, b)):
        return None
    for key in ("rules_json", "bot_seeds_json"):
        if loads(a[key]) != loads(b[key]):
            return None
    left, right = loads(a["arena_json"]), loads(b["arena_json"])
    keys = ("width", "height", "cell_size", "wall_width", "walls", "spawns")
    if any(left[k] != right[k] for k in keys):
        return None
    rosters = [list(map(_identity, loads(row["roster_json"]))) for row in (a, b)]
    if len(rosters[0]) != len(rosters[1]) or any(not sha for roster in rosters for _, sha, _ in roster):
        return None
    changes = [i for i, (u, v) in enumerate(zip(*rosters)) if u != v]
    if len(changes) != 1:
        return None
    seat = changes[0]
    players = tuple(roster[seat] for roster in rosters)
    if players[0][1] == players[1][1] or players[0][2] != players[1][2]:
        return None
    return seat, players, len(rosters[0])


def _controls(code):
    action = decode_action(code)
    return [action.move, action.turn, action.fire, action.missile_turn]


def _difference(a, b, seat, count, durations):
    """Compare only the common action prefix. A trailing victory buffer is not a change."""
    if not a or not b:
        return None
    try:
        left, right = unpack_replay(a)[0], unpack_replay(b)[0]
    except (ValueError, TypeError, IndexError, struct.error, zlib.error):
        return None
    if len(left) != count or len(right) != count:
        return None
    # Some archive versions stop appending a seat's actions on elimination.
    if any(len(buf) > ticks for team, ticks in zip((left, right), durations) for buf in team):
        return None
    earliest, changed = None, []
    for i, (one, two) in enumerate(zip(left, right)):
        limit = min(len(one), len(two))
        if earliest is not None:
            limit = min(limit, earliest + 1)
        if one[:limit] == two[:limit]:
            continue
        tick = next(k for k in range(limit) if one[k] != two[k])
        if tick != earliest:
            earliest, changed = tick, []
        changed.append(i)
    origin = ("same" if not changed else "other" if seat not in changed
              else "both" if len(changed) > 1 else "target")
    result = {"tick": earliest, "origin": origin}
    if changed:
        # On a simultaneous change, show the tested driver's commands first.
        index = seat if seat in changed else changed[0]
        try:
            result.update(seat=index, count=len(changed), a=_controls(left[index][earliest]),
                          b=_controls(right[index][earliest]))
        except IndexError:
            return None
    return result


def _flagged(row):
    stats = _safe_loads_dict(row["powerup_json"]).get("_metrics")
    return bool(row["forfeit"] is not None or row["timeouts"]
                or isinstance(stats, dict) and stats.get("restarts"))


def _arm(game, seats, seat):
    player = seats[seat]
    return {
        "id": game["id"], "win": player["score"], "kills": player["kills"],
        "boxes": player["boxes_picked"], "death": player["elim_tick"],
        "duration": game["duration_ticks"], "replay": bool(game["action_blob"]),
        "flagged": any(_flagged(row) for row in seats.values()),
    }


def comparison(history, owner="", batch=""):
    """Return a single batch. Unfinished, incompatible and flagged pairs stay distinct."""
    if not history.lab:
        raise ValueError("同图对照只适用于实验库")
    with history.connection() as db:
        options = [dict(r) for r in db.execute("""
            SELECT l.owner, l.batch, count(DISTINCT l.case_no) AS cases
            FROM lab_series l JOIN series s ON s.id=l.series_id
            WHERE l.kind='paired'
            GROUP BY l.owner, l.batch ORDER BY max(s.started_at) DESC, l.owner, l.batch""")]
        chosen = next((r for r in options if (not owner or r["owner"] == owner)
                       and (not batch or r["batch"] == batch)), None)
        result = {"options": options, "chosen": chosen, "pairs": [], "players": []}
        if chosen is None:
            return result
        params = (chosen["owner"], chosen["batch"])
        entries = defaultdict(dict)
        for row in db.execute("""
            SELECT l.series_id, e.seat, e.score, e.kills, e.forfeit, s.boxes_picked, s.elim_tick,
                   s.timeouts, s.powerup_json
            FROM lab_series l JOIN entrants e ON e.series_id=l.series_id AND e.round_number=1
            LEFT JOIN round_stats s USING (series_id, round_number, seat)
            WHERE l.kind='paired' AND l.owner=? AND l.batch=?""", params):
            entries[row["series_id"]][row["seat"]] = row

        games = db.execute("""
            SELECT l.case_no, l.arm, s.id, s.settled_at, s.ruleset, s.mode, s.roster_json, s.rules_json,
                   r.map_seed, r.item_seed, r.arena_json, r.bot_seeds_json, r.duration_ticks, p.action_blob,
                   EXISTS(SELECT 1 FROM rounds x WHERE x.series_id=s.id AND x.number<>1) AS extra_round
            FROM lab_series l JOIN series s ON s.id=l.series_id
            LEFT JOIN rounds r ON r.series_id=s.id AND r.number=1
            LEFT JOIN replays p ON p.series_id=s.id AND p.round_number=1
            WHERE l.kind='paired' AND l.owner=? AND l.batch=? ORDER BY l.case_no, l.arm""", params)
        skipped = Counter()
        reference = None
        for number, group in groupby(games, key=lambda r: r["case_no"]):
            arms = list(group)
            if ([r["arm"] for r in arms] != ["A", "B"]
                    or not all(r["settled_at"] and r["arena_json"] for r in arms)):
                skipped["pending"] += 1
                continue
            a, b = arms
            try:
                alignment = _alignment(a, b)
            except (ValueError, TypeError, KeyError, AttributeError):
                alignment = None
            if alignment is None:
                skipped["mismatch"] += 1
                continue
            seat, players, count = alignment
            if any(set(entries[r["id"]]) != set(range(count)) for r in arms):
                skipped["pending"] += 1
                continue
            if reference is None:
                reference = players
                result["players"] = [{"name": name, "sha": (sha or "")[:8]} for name, sha, _ in players]
            if players != reference:
                skipped["mismatch"] += 1
                continue
            result["pairs"].append({
                "number": number, "map": str(a["map_seed"]), "seat": seat, "ruleset": a["ruleset"],
                "a": _arm(a, entries[a["id"]], seat), "b": _arm(b, entries[b["id"]], seat),
                "difference": _difference(a["action_blob"], b["action_blob"], seat, count,
                                          (a["duration_ticks"], b["duration_ticks"])),
            })
        result["skipped"] = dict(skipped)
        return result
