"""Deterministic action-stream replay codec and on-demand round reconstructor."""

from dataclasses import fields
from hashlib import sha256
from json import dumps, loads
import struct
import zlib

from .engine import Game
from .maps import ArenaMap
from .protocol import Action, IDLE
from .rules import CELL_SIZE, BulletRules, PowerupRules, Rules, TankRules

REPLAY_FORMAT_VERSION = 1

_ACTION_TABLE = tuple(
    Action(move=m, turn=t, fire=bool(f), missile_turn=mt)
    for m in (-1, 0, 1)
    for t in (-1, 0, 1)
    for f in (0, 1)
    for mt in (-1, 0, 1)
)


def encode_action(action):
    """Pack physical control fields of an Action into a single byte (0..53)."""
    if action is None:
        action = IDLE
    return (
        (action.move + 1) * 18
        + (action.turn + 1) * 6
        + (3 if action.fire else 0)
        + (action.missile_turn + 1)
    )


def decode_action(code):
    """Restore a cached Action instance from its encoded byte (0..53)."""
    return _ACTION_TABLE[code]


def compute_final_hash(game, *, legacy=False):
    """Verify final state and outcomes, or just final poses for older recordings."""
    parts = [str(game.tick), str(game.reason or "")]
    for tank in game.tanks:
        parts.append(f"{tank.state}:{tank.x:.3f}:{tank.y:.3f}:{tank.angle:.4f}")
    if legacy:
        return sha256("|".join(parts).encode("ascii")).hexdigest()[:16]
    # Keep the action codec unchanged. A prefix distinguishes old pose-only hashes.
    parts.append(dumps(game.outcomes, sort_keys=True, separators=(",", ":")))
    parts.extend(str(game.scores[t.id]) for t in game.tanks)
    return "outcomes-" + sha256("|".join(parts).encode("ascii")).hexdigest()[:32]


def pack_replay(action_bufs, forfeits_by_tick, game, standby_changes=()):
    """Compress seat-major action bytearrays and forfeit ticks into a DB-ready dict."""
    seat_count = len(action_bufs)
    header = struct.pack(f"<H{seat_count}I", seat_count, *(len(buf) for buf in action_bufs))
    raw = header + b"".join(action_bufs)
    # Older readers stop after the seat buffers. Append optional spectator
    # metadata without changing the physical action stream or its lengths.
    if standby_changes:
        raw += dumps(standby_changes, separators=(",", ":")).encode("ascii")
    blob = zlib.compress(raw, level=6)
    forfeits_clean = {
        str(tick): {str(seat): reason for seat, reason in sorted(fmap.items())}
        for tick, fmap in sorted(forfeits_by_tick.items())
        if fmap
    }
    return {
        "format_version": REPLAY_FORMAT_VERSION,
        "codec": "zlib",
        "ticks": int(game.tick),
        "seat_count": seat_count,
        "action_blob": blob,
        "forfeits_json": dumps(forfeits_clean, ensure_ascii=False, separators=(",", ":")),
        "final_hash": compute_final_hash(game),
        "raw_bytes": len(raw),
    }


def unpack_replay(action_blob, forfeits_json="{}", *, standby_changes=None):
    """Decompress a stored action_blob and forfeits_json back to seat byte slices."""
    raw = zlib.decompress(action_blob)
    (seat_count,) = struct.unpack_from("<H", raw, 0)
    lengths = struct.unpack_from(f"<{seat_count}I", raw, 2)
    offset = 2 + 4 * seat_count
    seat_bufs = []
    for length in lengths:
        seat_bufs.append(raw[offset:offset + length])
        offset += length
    if standby_changes is not None and offset < len(raw):
        for tick, states in loads(raw[offset:]):
            standby_changes[tick] = {int(s): state for s, state in states.items()}
    raw_forfeits = loads(forfeits_json) if forfeits_json else {}
    forfeits_by_tick = {
        int(tick): {int(seat): reason for seat, reason in fmap.items()}
        for tick, fmap in raw_forfeits.items()
    }
    return seat_bufs, forfeits_by_tick


def _build_dataclass(cls, data):
    if not isinstance(data, dict):
        return cls()
    valid = {f.name for f in fields(cls)}
    kwargs = {}
    for key, val in data.items():
        if key not in valid:
            continue
        if cls is PowerupRules and key == "weights" and isinstance(val, list):
            val = tuple((str(item[0]), int(item[1])) for item in val)
        kwargs[key] = val
    return cls(**kwargs)


def rules_from_dict(data):
    """Reconstruct a Rules dataclass from serialized series.rules_json."""
    if not isinstance(data, dict):
        return Rules()
    tank = _build_dataclass(TankRules, data.get("tank"))
    bullet = _build_dataclass(BulletRules, data.get("bullet"))
    powerups = _build_dataclass(PowerupRules, data.get("powerups"))
    valid = {f.name for f in fields(Rules)} - {"tank", "bullet", "powerups"}
    kwargs = {key: data[key] for key in valid if key in data}
    return Rules(tank=tank, bullet=bullet, powerups=powerups, **kwargs)


def arena_from_dict(data):
    """Reconstruct an ArenaMap from serialized rounds.arena_json."""
    cell_size = int(data.get("cell_size", CELL_SIZE))
    columns = int(data.get("columns", int(data["width"]) // cell_size))
    rows = int(data.get("rows", int(data["height"]) // cell_size))
    walls = tuple(tuple(w) for w in data["walls"])
    spawns = tuple(tuple(s) for s in data["spawns"])
    return ArenaMap(columns, rows, walls, spawns)


def _round_event(event, game):
    kind = event["kind"]
    out = {"tick": event["tick"], "kind": kind}
    if "id" in event:
        out["id"] = event["id"]
    if "seat" in event:
        out["seat"] = event["seat"]
    if kind == "shot":
        out["projectile"] = event.get("projectile", "bullet")
        out["x"] = round(event["x"], 2)
        out["y"] = round(event["y"], 2)
        if "angle" in event and event["angle"] is not None:
            out["angle"] = round(event["angle"], 3)
    elif kind in ("bounce", "projectile_end", "burst_exploded", "box_spawned"):
        out["x"] = round(event["x"], 2)
        out["y"] = round(event["y"], 2)
        if "cause" in event:
            out["cause"] = event["cause"]
        if "item" in event:
            out["item"] = event["item"]
    elif kind == "laser":
        out["points"] = [[round(pt[0], 2), round(pt[1], 2)] for pt in event.get("points", ())]
    elif kind in ("pickup", "used", "shield_blocked"):
        tank = game.tanks[event["seat"]]
        out["x"] = round(tank.x, 2)
        out["y"] = round(tank.y, 2)
        if "item" in event:
            out["item"] = event["item"]
    elif kind == "eliminated":
        out["x"] = round(event["x"], 2)
        out["y"] = round(event["y"], 2)
        out["hits"] = event.get("hits", [])
    elif kind == "forfeit":
        out["reason"] = event.get("reason")
    return out


def _compact_frame(game):
    tanks = []
    for tank in game.tanks:
        if tank.state != "alive":
            continue
        tanks.append({
            "id": tank.id,
            "x": round(tank.x, 2),
            "y": round(tank.y, 2),
            "angle": round(tank.angle, 3),
            "shield_ticks": max(0, tank.shield_until - game.tick),
        })
    projectiles = []
    for shot in game.projectiles:
        entry = {
            "id": shot.id,
            "owner_id": shot.owner_id,
            "kind": shot.kind,
            "x": round(shot.x, 2),
            "y": round(shot.y, 2),
            "vx": round(shot.vx, 1),
            "vy": round(shot.vy, 1),
            "life_ticks": shot.life_ticks,
        }
        if shot.angle is not None:
            entry["angle"] = round(shot.angle, 3)
        projectiles.append(entry)
    boxes = [
        {
            "id": box.id,
            "kind": box.kind,
            "x": round(box.x, 2),
            "y": round(box.y, 2),
            "life_ticks": box.expire_at - game.tick,
        }
        for box in game.boxes
        if box.expire_at > game.tick
    ]
    return {
        "tick": game.tick,
        "forfeits": dict(game.forfeits),
        "standby": {t.id: game.standby[t.id] for t in game.alive() if t.id in game.standby},
        "time_left_ticks": max(0, game.rules.round_limit_ticks - game.tick),
        "tanks": tanks,
        "projectiles": projectiles,
        "boxes": boxes,
        "ammo": [tank.ammo if tank.state == "alive" else None for tank in game.tanks],
        "items": [
            {"kind": tank.item, "charges": tank.item_charges} if tank.state == "alive" and tank.item else None
            for tank in game.tanks
        ],
        "shield_max_ticks": game.rules.powerups.shield_life_ticks,
        "box_max_ticks": game.rules.powerups.box_life_ticks,
        "burst_max_ticks": game.rules.powerups.burst_life_ticks,
        "laser_max_bounces": game.rules.powerups.laser_max_bounces,
        "buffer_ticks": max(0, game.buffer_until - game.tick) if game.buffer_until is not None else 0,
    }


_TRACE_KINDS = frozenset({
    "shot", "bounce", "projectile_end", "laser", "burst_exploded",
    "pickup", "used", "shield_blocked", "eliminated",
})
_KEY_KINDS = frozenset({
    "box_spawned", "pickup", "used", "shield_blocked",
    "laser", "burst_exploded", "eliminated", "forfeit",
})


def reconstruct_round(arena_dict, rules_dict, item_seed, replay_row, *, sample_every=2, teams=None):
    """Deterministically step the authoritative Game engine to rebuild full playback frames."""
    arena = arena_from_dict(arena_dict)
    rules = rules_from_dict(rules_dict)
    standby_changes = {}
    seat_bufs, forfeits_by_tick = unpack_replay(
        replay_row["action_blob"], replay_row.get("forfeits_json", "{}"), standby_changes=standby_changes
    )
    seat_count = len(seat_bufs)
    game = Game(arena, rules, range(seat_count), int(item_seed), teams=teams)
    kills = [0] * seat_count
    deaths = [0] * seat_count

    frames = [{
        "frame": _compact_frame(game),
        "kills": list(kills),
        "deaths": list(deaths),
        "events": [],
    }]
    pending_traces = []
    key_events = []

    max_ticks = max(int(replay_row["ticks"]), rules.round_limit_ticks)
    while game.reason is None and game.tick < max_ticks:
        tick = game.tick
        if tick in standby_changes:
            game.standby = standby_changes[tick]
        actions = {}
        for seat in range(seat_count):
            buf = seat_bufs[seat]
            if tick < len(buf):
                actions[seat] = _ACTION_TABLE[buf[tick]]
        step_events = game.step(actions, forfeits_by_tick.get(tick))
        for ev in step_events:
            kind = ev["kind"]
            if kind == "eliminated":
                seat = ev["seat"]
                deaths[seat] = 1
                attackers = {h["owner_id"] for h in ev.get("hits", []) if h.get("owner_id") is not None}
                if len(attackers) == 1:
                    attacker = next(iter(attackers))
                    if attacker != seat and (teams is None or teams[attacker] != teams[seat]):
                        kills[attacker] += 1
            if kind in _TRACE_KINDS or kind in _KEY_KINDS:
                rounded = _round_event(ev, game)
                if kind in _TRACE_KINDS:
                    pending_traces.append(rounded)
                if kind in _KEY_KINDS:
                    key_events.append(rounded)

        if game.reason is not None or game.tick % sample_every == 0:
            frames.append({
                "frame": _compact_frame(game),
                "kills": list(kills),
                "deaths": list(deaths),
                "events": pending_traces,
            })
            pending_traces = []

    expected_hash = replay_row.get("final_hash") or ""
    legacy = not expected_hash.startswith("outcomes-")
    actual_hash = compute_final_hash(game, legacy=legacy)
    return {
        "verification_scope": "pose" if legacy else "outcomes",
        "verified": bool(expected_hash) and actual_hash == expected_hash,
        "expected_hash": expected_hash,
        "actual_hash": actual_hash,
        "ticks": game.tick,
        "reason": game.reason,
        "ticks_per_second": rules.ticks_per_second,
        "sample_every": sample_every,
        "arena": arena.public(),
        "tank": rules.public()["tank"],
        "ammo_capacity": rules.bullet.magazine_size,
        "replay_bytes": len(replay_row["action_blob"]),
        "raw_bytes": int(replay_row.get("raw_bytes", 0)),
        "frames": frames,
        "key_events": key_events,
    }
