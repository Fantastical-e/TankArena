"""Deterministic maze topology and death-attribution classifiers for TankArena."""

from collections import deque
from math import hypot

from tankarena_geometry import Walls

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

CAUSE_LABELS = {
    "forfeit": "判负出局",
    "self_kill": "自杀/误伤",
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


def _point_rect_dist(x, y, left, top, right, bottom):
    dx = left - x if x < left else (x - right if x > right else 0.0)
    dy = top - y if y < top else (y - bottom if y > bottom else 0.0)
    return hypot(dx, dy)


class ArenaTopology:
    """Precomputed cell graph, dead-end depths, shortest-path distances, and wall clearances."""

    def __init__(self, arena):
        self.cols = arena.columns
        self.rows = arena.rows
        self.n = self.cols * self.rows
        self.cs = CELL_SIZE
        self.neighbors = tuple(tuple(nbs) for nbs in arena.passages())
        self.degree = tuple(len(nbs) for nbs in self.neighbors)

        half = WALL_WIDTH * 0.5
        self.rects = tuple(
            (min(x1, x2) - half, min(y1, y2) - half, max(x1, x2) + half, max(y1, y2) + half)
            for x1, y1, x2, y2 in arena.walls
        )
        self.walls = Walls(arena.walls, WALL_WIDTH)

        # Corner check: degree == 2 and the two neighbor deltas are not opposite
        is_corner = [False] * self.n
        for c, nbs in enumerate(self.neighbors):
            if len(nbs) == 2:
                d1 = nbs[0] - c
                d2 = nbs[1] - c
                if d1 + d2 != 0:
                    is_corner[c] = True
        self.is_corner = tuple(is_corner)

        # Dead-end depth via iterative leaf peeling (0 = cycle/loop cell)
        rem_deg = list(self.degree)
        dead_depth = [0] * self.n
        peeled = [False] * self.n
        order = []
        q = deque(c for c in range(self.n) if rem_deg[c] <= 1)
        while q:
            u = q.popleft()
            if peeled[u]:
                continue
            peeled[u] = True
            order.append(u)
            for v in self.neighbors[u]:
                if not peeled[v]:
                    rem_deg[v] -= 1
                    if rem_deg[v] == 1:
                        q.append(v)
        for u in reversed(order):
            parent_d = 0
            for v in self.neighbors[u]:
                if not peeled[v]:
                    parent_d = 0
                    break
                if dead_depth[v] > 0:
                    parent_d = dead_depth[v]
            dead_depth[u] = parent_d + 1
        self.dead_depth = tuple(dead_depth)

        # All-pairs shortest-path cell distances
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


def classify_cause(
    *,
    weapon,
    bounces,
    is_self_kill,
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
