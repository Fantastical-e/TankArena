"""Deterministic maze topology, fine-grained terrain/posture/cause classifiers, and caching."""

from collections import deque
from functools import lru_cache
from json import loads
from math import hypot

from tankarena_geometry import Walls

from .maps import ArenaMap
from .rules import CELL_SIZE, WALL_WIDTH

WEAPON_LABELS = {
    "bullet": "普通弹",
    "laser": "激光",
    "frag": "爆裂碎片",
    "burst": "爆裂母弹",
    "guided": "手控弹",
    "multi": "多人合击",
    "forfeit": "判负",
}

TERRAIN_LABELS = {
    "dead_end": "死胡同",
    "wall_pinned": "贴墙受困",
    "hub": "多岔枢纽",
    "corner": "直角拐弯",
    "corridor": "直道走廊",
}

TERRAIN_DETAIL_LABELS = {
    "room_core": "大厅腹地",
    "room_edge": "大厅边口",
    "t_junction": "T 字三岔口",
    "crossroad": "十字四岔口",
    "corridor": "直道走廊",
    "corner": "L 型拐角",
    "dead_end_tip": "死胡同尽头",
    "dead_end_neck": "死胡同通道",
}

POSTURE_LABELS = {
    "wall_pinned": "贴墙卡位",
    "wall_end_snag": "墙头刮蹭",
    "map_perimeter": "地图外圈",
    "stationary": "静止/低速靶子",
}

CAUSE_LABELS = {
    "forfeit": "判负出局",
    "self_kill": "自杀/误伤",
    "friendly_fire": "队友误伤",
    "shield_pierced": "同帧穿盾",
    "unused_shield": "捏盾暴毙",
    "guided_distracted": "操弹分心",
    "dead_end_trapped": "死胡同被堵",
    "zero_ammo_caught": "空弹被追杀",
    "box_contest_death": "抢箱阵亡",
    "crossfire_pinch": "多面夹击",
    "laser_sniped": "激光狙杀",
    "burst_frag": "爆裂炸死",
    "guided_hit": "手控弹命中",
    "bank_shot": "跳弹击杀",
    "direct_duel": "正面对枪",
}

CAUSE_DETAIL_LABELS = {
    **CAUSE_LABELS,
    "self_bullet": "跳弹自杀",
    "self_burst": "爆裂自炸",
    "self_laser": "激光反噬",
    "bank_precision": "精准跳弹 (1–2跳)",
    "bank_stray": "高跳流弹 (3+跳)",
    "duel_cqc": "贴脸近战 (<120u)",
    "duel_mid": "中距对射 (120–280u)",
    "duel_long": "远距直瞄 (>280u)",
}

FACTOR_LABELS = {
    "in_dead_end": "身处死胡同",
    "zero_ammo": "空弹受击",
    "multi_threat": "多敌近身",
    "holding_shield": "捏盾未开",
    "controlling_item": "操弹分心",
    "high_bounce": "3+跳流弹",
    "wall_pinned": "贴墙受限",
    "stationary": "急停/低速",
}

PHASE_LABELS = {
    "early": "开局 (0–15s)",
    "mid": "中期 (15–35s)",
    "late": "残局 (35s+)",
}


def _point_rect_dist(x, y, left, top, right, bottom):
    dx = left - x if x < left else (x - right if x > right else 0.0)
    dy = top - y if y < top else (y - bottom if y > bottom else 0.0)
    return hypot(dx, dy)


def _compute_cell_topology(arena):
    cols = arena.columns
    rows = arena.rows
    n = cols * rows
    neighbors = tuple(tuple(nbs) for nbs in arena.passages())
    neighbor_sets = tuple(frozenset(nbs) for nbs in neighbors)
    degree = tuple(len(nbs) for nbs in neighbors)

    half = WALL_WIDTH * 0.5
    rects = tuple(
        (min(x1, x2) - half, min(y1, y2) - half, max(x1, x2) + half, max(y1, y2) + half)
        for x1, y1, x2, y2 in arena.walls
    )
    endpoints = tuple({
        pt for x1, y1, x2, y2 in arena.walls for pt in ((x1, y1), (x2, y2))
    })

    # Corner check: degree == 2 and the two neighbor deltas are not opposite
    is_corner = [False] * n
    for c, nbs in enumerate(neighbors):
        if len(nbs) == 2 and (nbs[0] - c) + (nbs[1] - c) != 0:
            is_corner[c] = True

    # Open room detection: any cell belonging to a 2x2 fully-open square of cells
    in_room = [False] * n
    for r0 in range(rows - 1):
        base0 = r0 * cols
        base1 = base0 + cols
        for c0 in range(cols - 1):
            a, b = base0 + c0, base0 + c0 + 1
            d, e = base1 + c0, base1 + c0 + 1
            if (b in neighbor_sets[a] and d in neighbor_sets[a]
                    and e in neighbor_sets[b] and e in neighbor_sets[d]):
                in_room[a] = in_room[b] = in_room[d] = in_room[e] = True

    # Dead-end depth via iterative leaf peeling (0 = cycle/loop cell)
    rem_deg = list(degree)
    dead_depth = [0] * n
    peeled = [False] * n
    order = []
    q = deque(c for c in range(n) if rem_deg[c] <= 1)
    while q:
        u = q.popleft()
        if peeled[u]:
            continue
        peeled[u] = True
        order.append(u)
        for v in neighbors[u]:
            if not peeled[v]:
                rem_deg[v] -= 1
                if rem_deg[v] == 1:
                    q.append(v)
    for u in reversed(order):
        parent_d = 0
        for v in neighbors[u]:
            if not peeled[v]:
                parent_d = 0
                break
            if dead_depth[v] > 0:
                parent_d = dead_depth[v]
        dead_depth[u] = parent_d + 1

    return cols, rows, n, neighbors, degree, tuple(is_corner), tuple(in_room), tuple(dead_depth), rects, endpoints


class TerrainTopology:
    """Lightweight cell topology without O(N^2) shortest-path table (fast for analytics queries)."""

    def __init__(self, arena):
        (
            self.cols, self.rows, self.n, self.neighbors, self.degree,
            self.is_corner, self.in_room, self.dead_depth, self.rects, self.endpoints,
        ) = _compute_cell_topology(arena)
        self.cs = CELL_SIZE

    def cell_of(self, x, y):
        c = int(x // self.cs)
        if c < 0:
            c = 0
        elif c >= self.cols:
            c = self.cols - 1
        r = int(y // self.cs)
        if r < 0:
            r = 0
        elif r >= self.rows:
            r = self.rows - 1
        return r * self.cols + c

    def min_wall_dist(self, x, y):
        best = 1e9
        for left, top, right, bottom in self.rects:
            d = _point_rect_dist(x, y, left, top, right, bottom)
            if d < best:
                best = d
        return best

    def min_endpoint_dist(self, x, y):
        best = 1e9
        for ex, ey in self.endpoints:
            d = hypot(x - ex, y - ey)
            if d < best:
                best = d
        return best


class ArenaTopology(TerrainTopology):
    """Full cell graph including all-pairs shortest-path distances for live match telemetry."""

    def __init__(self, arena):
        super().__init__(arena)
        self.walls = Walls(arena.walls, WALL_WIDTH)
        dist = []
        for src in range(self.n):
            row = [-1] * self.n
            row[src] = 0
            dq = deque([src])
            while dq:
                u = dq.popleft()
                du = row[u] + 1
                for v in self.neighbors[u]:
                    if row[v] == -1:
                        row[v] = du
                        dq.append(v)
            dist.append(tuple(row))
        self.dist = tuple(dist)


@lru_cache(maxsize=2048)
def cached_terrain_topology(arena_json):
    """Build and cache lightweight TerrainTopology from a serialized rounds.arena_json string."""
    if not arena_json:
        return None
    try:
        data = loads(arena_json)
        if not isinstance(data, dict) or not data.get("walls") or not data.get("width"):
            return None
        cell_size = int(data.get("cell_size", CELL_SIZE))
        cols = int(data.get("columns", int(data["width"]) // cell_size))
        rows = int(data.get("rows", int(data["height"]) // cell_size))
        walls = tuple(tuple(w) for w in data["walls"])
        spawns = tuple(tuple(s) for s in data.get("spawns", ()))
        return TerrainTopology(ArenaMap(cols, rows, walls, spawns))
    except (ValueError, TypeError, KeyError, ZeroDivisionError):
        return None


def classify_terrain(topo, x, y, tank_radius=14.0):
    cell = topo.cell_of(x, y)
    if topo.dead_depth[cell] > 0:
        return "dead_end"
    if topo.min_wall_dist(x, y) <= tank_radius + 2.5:
        return "wall_pinned"
    if topo.degree[cell] >= 3:
        return "hub"
    if topo.is_corner[cell]:
        return "corner"
    return "corridor"


def classify_terrain_detail(topo, x, y, *, cell_degree=None, dead_end_depth=None):
    """Classify death location into 8 mutually exclusive macro topological terrain classes."""
    if topo is not None:
        cell = topo.cell_of(x, y)
        deg = topo.degree[cell]
        dd = topo.dead_depth[cell]
        if dd > 0:
            return "dead_end_tip" if deg <= 1 else "dead_end_neck"
        if topo.in_room[cell]:
            return "room_core" if deg >= 4 else "room_edge"
        if deg >= 4:
            return "crossroad"
        if deg == 3:
            return "t_junction"
        if topo.is_corner[cell]:
            return "corner"
        return "corridor"
    # Fallback when historical round has no stored wall geometry
    dd = int(dead_end_depth or 0)
    deg = int(cell_degree or 2)
    if dd > 0:
        return "dead_end_tip" if deg <= 1 else "dead_end_neck"
    if deg >= 4:
        return "crossroad"
    if deg == 3:
        return "t_junction"
    return "corridor"


def classify_postures(topo, x, y, victim_speed, tank_radius=14.0):
    """Return all independent micro-position/posture tags active at the death instant."""
    tags = []
    if topo is not None:
        if topo.min_wall_dist(x, y) <= tank_radius + 2.5:
            tags.append("wall_pinned")
        if topo.min_endpoint_dist(x, y) <= tank_radius + 8.0:
            tags.append("wall_end_snag")
        r, col = divmod(topo.cell_of(x, y), topo.cols)
        if r in (0, topo.rows - 1) or col in (0, topo.cols - 1):
            tags.append("map_perimeter")
    if victim_speed is not None and float(victim_speed) <= 25.0:
        tags.append("stationary")
    return tags


def classify_cause(
    *,
    weapon,
    bounces,
    is_self_kill,
    is_friendly_fire=False,
    shield_pierced,
    victim_item,
    victim_controlling,
    dead_end_depth,
    victim_ammo,
    near_box,
    nearby_enemies,
):
    if weapon == "forfeit":
        return "forfeit"
    if is_self_kill:
        return "self_kill"
    if is_friendly_fire:
        return "friendly_fire"
    if shield_pierced:
        return "shield_pierced"
    if victim_item == "shield":
        return "unused_shield"
    if victim_controlling == "guided":
        return "guided_distracted"
    if dead_end_depth > 0:
        return "dead_end_trapped"
    if victim_ammo == 0:
        return "zero_ammo_caught"
    if near_box:
        return "box_contest_death"
    if nearby_enemies >= 2:
        return "crossfire_pinch"
    if weapon == "laser":
        return "laser_sniped"
    if weapon in ("frag", "burst"):
        return "burst_frag"
    if weapon == "guided":
        return "guided_hit"
    if weapon == "bullet" and bounces >= 1:
        return "bank_shot"
    return "direct_duel"


def classify_cause_detail(cause_tag, *, weapon, bounces=0, is_self_kill=False, shooter_dist=None):
    """Refine coarse cause_tag into fine-grained tactical death causes."""
    if cause_tag == "self_kill" or is_self_kill:
        if weapon == "bullet":
            return "self_bullet"
        if weapon in ("frag", "burst"):
            return "self_burst"
        if weapon == "laser":
            return "self_laser"
        return "self_kill"
    if cause_tag == "bank_shot":
        return "bank_stray" if int(bounces or 0) >= 3 else "bank_precision"
    if cause_tag == "direct_duel":
        if shooter_dist is None:
            return "direct_duel"
        d = float(shooter_dist)
        if d < 120.0:
            return "duel_cqc"
        if d < 280.0:
            return "duel_mid"
        return "duel_long"
    return cause_tag


def classify_tactical_factors(el, postures=()):
    """Extract all non-exclusive tactical risk factors present at elimination."""
    factors = []
    if int(el["dead_end_depth"] or 0) > 0:
        factors.append("in_dead_end")
    if int(el["victim_ammo"] or 0) == 0:
        factors.append("zero_ammo")
    if int(el["nearby_enemies"] or 0) >= 2:
        factors.append("multi_threat")
    if el["victim_item"] == "shield":
        factors.append("holding_shield")
    if el["victim_controlling"] in ("guided", "burst"):
        factors.append("controlling_item")
    if el["weapon"] == "bullet" and int(el["bounces"] or 0) >= 3:
        factors.append("high_bounce")
    if "wall_pinned" in postures:
        factors.append("wall_pinned")
    if "stationary" in postures:
        factors.append("stationary")
    return factors


def classify_death_phase(tick, tps=60.0):
    """Bucket elimination timestamp into early (0-15s), mid (15-35s), or late (35s+)."""
    sec = float(tick or 0) / max(1.0, float(tps))
    if sec < 15.0:
        return "early"
    if sec < 35.0:
        return "mid"
    return "late"
