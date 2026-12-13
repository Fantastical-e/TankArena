"""Read-only summaries for the local standings and round explorer."""

from collections import Counter, defaultdict, deque
from itertools import permutations


def select_rounds(rounds, series, scope):
    """Select completed rounds before computing ratings, diagnostic data or replays."""
    if not rounds or scope == "all":
        return rounds
    if scope in ("20", "50"):
        return rounds[-int(scope):]

    # Anchor to a recorded lineup, never to the files currently on disk. A new
    # unplayed series must not hide the last set of comparable games.
    latest = rounds[-1]["series_id"]
    lineup = series[latest]["lineup"]
    if lineup is None:
        return [r for r in rounds if r["series_id"] == latest]
    return [r for r in rounds if series[r["series_id"]]["lineup"] == lineup]


def score_history(games, labels):
    """Sample actual scores at the same rounds as the rating chart."""
    samples = {int(label[1:]): index for index, label in enumerate(labels)}
    totals = Counter()
    form = defaultdict(lambda: deque(maxlen=10))
    scores = {}
    rolling = {}
    for i, game in enumerate(games, 1):
        for entry in game["entries"]:
            key = entry["key"]
            totals[key] += entry["score"]
            form[key].append(entry["score"])
        if i not in samples:
            continue
        for key in totals:
            if key not in scores:
                scores[key] = [None] * len(samples)
                rolling[key] = [None] * len(samples)
            scores[key][samples[i]] = totals[key]
            rolling[key][samples[i]] = round(100 * sum(form[key]) / len(form[key]), 1)
    return {"points": scores, "form": rolling}


def personal_summary(games):
    """Count only shared appearances when comparing two players in a mixed field."""
    placements = defaultdict(Counter)
    pairs = defaultdict(dict)
    current = Counter()
    best = Counter()
    for game in games:
        for entry in game["entries"]:
            key = entry["key"]
            rank = entry["rank"]
            if rank is not None:
                placements[key][rank] += 1
            current[key] = current[key] + 1 if entry["score"] else 0
            best[key] = max(best[key], current[key])
        for a, b in permutations(game["entries"], 2):
            if a["key"] == b["key"]:
                continue
            pair = pairs[a["key"]].setdefault(b["key"], {
                "rounds": 0, "wins": 0, "ahead": 0, "ties": 0, "ranked": 0,
                "finals": 0, "final_wins": 0, "tracked": 0,
            })
            pair["rounds"] += 1
            pair["wins"] += a["score"]
            pair["tracked"] += game["tracked"]
            if a["rank"] is not None and b["rank"] is not None:
                pair["ranked"] += 1
                pair["ahead"] += a["rank"] < b["rank"]
                pair["ties"] += a["rank"] == b["rank"]
                if game["final"] and max(a["rank"], b["rank"]) <= 2:
                    pair["finals"] += 1
                    pair["final_wins"] += a["score"]

    return {
        "placements": placements,
        "pairs": pairs,
        "best_streak": best,
        "recent": games[-20:],
    }


def solo_challenges(red, blue, winner, round_info):
    """Each side with one tank is a possible challenger, regardless of team color."""
    for color, own, other in (("red", red, blue), ("blue", blue, red)):
        if len(own) != 1 or len({e["key"] for e in other}) != 1:
            continue
        # A mirror duel would count the same game as both a win and a loss.
        if len(other) == 1 and own[0]["key"] == other[0]["key"]:
            continue
        yield {
            **round_info,
            "model": own[0]["key"],
            "opponent": other[0]["key"],
            "count": len(other),
            "result": "draw" if not winner else ("win" if winner == color else "loss"),
            "opponent_friendly_kills": sum(e["friendly_kills"] for e in other),
        }


def team_series(games):
    """Separate team lineups even when they have the same formation."""
    groups = {}
    for game in games:
        key = (game["red"], game["red_count"], game["blue"], game["blue_count"])
        row = groups.setdefault(key, {
            "red": key[0], "red_count": key[1], "blue": key[2], "blue_count": key[3],
            "red_wins": 0, "blue_wins": 0, "draws": 0, "rounds": 0, "recent": [],
        })
        row["rounds"] += 1
        row[game["winner"] + "_wins" if game["winner"] else "draws"] += 1
        row["recent"].append(game)
        del row["recent"][:-10]
    return sorted(groups.values(), key=lambda row: -row["rounds"])


def challenge_summary(attempts):
    groups = {}
    for game in attempts:
        key = (game["model"], game["opponent"], game["count"])
        row = groups.setdefault(key, {
            "model": key[0], "opponent": key[1], "count": key[2],
            "win": 0, "draw": 0, "loss": 0, "opponent_friendly_kills": 0, "recent": [],
        })
        row[game["result"]] += 1
        row["opponent_friendly_kills"] += game["opponent_friendly_kills"]
        row["recent"].append(game)
        del row["recent"][:-10]
    return list(groups.values())
