"""
bot_claude.py -- 「橘黄色坦克」 TankArena v0.15 / protocol v4 autonomous strategy.

Single file, Python 3.10-3.12 standard library plus the official public
geometry module (an identical embedded copy is used if it cannot be imported).

Architecture
------------
  Geo          exact referee wall queries, accelerated by a DDA bucket walk;
               occupancy rasters for tank / missile / near-wall checks
  MazeGraph    14x8 cell graph, all-pairs BFS, next hops, potential fields,
               cached cell line-of-sight
  Traj/trace   piecewise-linear projectile paths with referee-identical bounces
  World        observation parsing, enemy motion / turn / ammo / item models
  ProjBook     cached trajectories for every projectile in play
  Threats      per-tick hard threats (real projectiles, predicted frags,
               missile pursuit) and soft threats (virtual shots, danger zones)
  Planner      receding-horizon action-sequence search (survival core)
  Gunner       shot valuation: multi-hypothesis hits, escape analysis,
               self-hit rejection, lattice aim scanning
  ItemPilot    laser / shield / burst (launch + detonation) / guided missile
  Brain        strategy (aggression, targets, box races, staging) and the
               per-tick integration under a strict time budget
"""
from _team_guard import install_stdio_team_hook as _install_stdio_team_hook
_install_stdio_team_hook()

import gc
import json
import sys
import time
from math import atan2, ceil, cos, floor, hypot, pi, sin, sqrt
from random import Random

TAU = 2.0 * pi
INF = float("inf")
BIG = 10 ** 6
perf = time.perf_counter

# ---------------------------------------------------------------------------
# Section 0. Official geometry (with an identical embedded fallback)
# ---------------------------------------------------------------------------
try:
    from tankarena_geometry import EPS, disk_contacts, point_contacts, reflect_velocity
except Exception:  # pragma: no cover - fallback copy of the public module
    EPS = 1e-8

    def _slab(origin, delta, lower, upper):
        if abs(delta) <= EPS:
            return -float("inf"), float("inf")
        if delta < 0:
            return (upper - origin) / delta, (lower - origin) / delta
        return (lower - origin) / delta, (upper - origin) / delta

    def point_contacts(x, y, dx, dy, rect):
        left, top, right, bottom = rect
        if abs(dx) <= EPS and not left + EPS < x < right - EPS:
            return
        if abs(dy) <= EPS and not top + EPS < y < bottom - EPS:
            return
        near_x, far_x = _slab(x, dx, left, right)
        near_y, far_y = _slab(y, dy, top, bottom)
        enter = max(near_x, near_y)
        if not -EPS <= enter <= 1 + EPS or min(far_x, far_y) <= enter + EPS:
            return
        if abs(enter - near_x) <= EPS:
            yield enter, (-1.0 if dx > 0 else 1.0, 0.0)
        if abs(enter - near_y) <= EPS:
            yield enter, (0.0, -1.0 if dy > 0 else 1.0)

    def _sweep_circle(x, y, dx, dy, cx, cy, radius, *, overlap=True):
        ox, oy = x - cx, y - cy
        c = ox * ox + oy * oy - radius * radius
        b = ox * dx + oy * dy
        a = dx * dx + dy * dy
        if c <= EPS:
            return 0.0 if b < -EPS or (overlap and (c < -EPS or a <= EPS * EPS)) else None
        if a <= EPS * EPS or b >= 0:
            return None
        disc = b * b - a * c
        if disc < 0:
            return None
        t = c / (-b + sqrt(disc))
        return max(0.0, min(1.0, t)) if -EPS <= t <= 1 + EPS else None

    def disk_contacts(x, y, dx, dy, radius, rect):
        left, top, right, bottom = rect
        if abs(dx) > EPS:
            face = left - radius if dx > 0 else right + radius
            t = (face - x) / dx
            if -EPS <= t <= 1 + EPS and top - EPS <= y + t * dy <= bottom + EPS:
                yield t, (-1.0 if dx > 0 else 1.0, 0.0)
        if abs(dy) > EPS:
            face = top - radius if dy > 0 else bottom + radius
            t = (face - y) / dy
            if -EPS <= t <= 1 + EPS and left - EPS <= x + t * dx <= right + EPS:
                yield t, (0.0, -1.0 if dy > 0 else 1.0)
        for cx, sx in ((left, -1), (right, 1)):
            for cy, sy in ((top, -1), (bottom, 1)):
                t = _sweep_circle(x, y, dx, dy, cx, cy, radius, overlap=False)
                if t is None:
                    continue
                nx, ny = x + t * dx - cx, y + t * dy - cy
                if sx * nx < -EPS or sy * ny < -EPS or nx * dx + ny * dy >= -EPS:
                    continue
                length = hypot(nx, ny)
                if length > EPS:
                    yield t, (nx / length, ny / length)

    def reflect_velocity(vx, vy, normals):
        nx, ny = normals[0]
        if any(abs(nx * oy - ny * ox) > EPS for ox, oy in normals[1:]):
            return -vx, -vy
        ns = vx * nx + vy * ny
        return vx - 2 * ns * nx, vy - 2 * ns * ny


# ---------------------------------------------------------------------------
# Section 1. Small math helpers
# ---------------------------------------------------------------------------
def wrap(a):
    """Normalise an angle to [-pi, pi)."""
    return (a + pi) % TAU - pi


def clamp(v, lo, hi):
    return lo if v < lo else (hi if v > hi else v)


def tri(v):
    """Coerce anything into the protocol's {-1, 0, 1} integer domain."""
    try:
        v = float(v)
    except Exception:
        return 0
    if v != v:
        return 0
    return 1 if v > 0.5 else (-1 if v < -0.5 else 0)


def seg_pt_d2(ax, ay, bx, by, px, py):
    """Squared distance from point P to segment AB."""
    dx = bx - ax
    dy = by - ay
    qx = px - ax
    qy = py - ay
    l2 = dx * dx + dy * dy
    if l2 > 1e-12:
        u = (qx * dx + qy * dy) / l2
        if u < 0.0:
            u = 0.0
        elif u > 1.0:
            u = 1.0
        qx -= u * dx
        qy -= u * dy
    return qx * qx + qy * qy


def ray_circle(x, y, dx, dy, cx, cy, r):
    """Earliest t in [0, 1] at which x + t*dx enters circle (cx, cy, r)."""
    ox = x - cx
    oy = y - cy
    c = ox * ox + oy * oy - r * r
    if c <= 0.0:
        return 0.0
    b = ox * dx + oy * dy
    if b >= 0.0:
        return None
    a = dx * dx + dy * dy
    if a <= 1e-12:
        return None
    disc = b * b - a * c
    if disc < 0.0:
        return None
    t = c / (-b + sqrt(disc))
    return t if t <= 1.0 else None


def turn_toward(diff, tr):
    if diff > tr * 0.5:
        return 1
    if diff < -tr * 0.5:
        return -1
    return 0


# Motion primitives (move, turn).
PRIMS = ((1, 0), (1, -1), (1, 1), (0, 0), (0, -1), (0, 1), (-1, 0), (-1, -1), (-1, 1))


# ---------------------------------------------------------------------------
# Section 2. Configuration from the init message
# ---------------------------------------------------------------------------
class Cfg:
    def __init__(self, rules):
        rules = rules if isinstance(rules, dict) else {}
        tank = rules.get("tank") or {}
        bullet = rules.get("bullet") or {}
        pw = rules.get("powerups") or {}

        def num(d, k, default):
            try:
                v = float(d.get(k, default))
                return v if v == v else float(default)
            except Exception:
                return float(default)

        self.tps = int(num(rules, "ticks_per_second", 60)) or 60
        tps = float(self.tps)
        self.round_ticks = int(num(rules, "round_limit_ticks", 10800))
        self.buffer_ticks = int(num(rules, "finish_buffer_ticks", 60))
        self.powerups = bool(rules.get("powerups_enabled", True))
        self.tank_r = num(tank, "radius", 14)
        self.muzzle = num(tank, "muzzle_offset", 19)
        self.fwd = num(tank, "forward_speed", 140) / tps
        self.rev = num(tank, "reverse_speed", 140) / tps
        self.turn = num(tank, "turn_speed", 4.5) / tps
        self.b_r = num(bullet, "radius", 2.0)
        self.b_sp = num(bullet, "speed", 240) / tps
        self.b_life = int(num(bullet, "life_ticks", 480))
        self.b_maxb = int(num(bullet, "max_bounces", 12))
        self.mag = int(num(bullet, "magazine_size", 8))
        self.regen = int(num(bullet, "regen_ticks", 60))
        self.reload = int(num(bullet, "reload_ticks", 180))
        self.item_cd = int(num(pw, "cooldown_ticks", 12))
        self.laser_maxb = int(num(pw, "laser_max_bounces", 12))
        self.shield_life = int(num(pw, "shield_life_ticks", 480))
        self.burst_r = num(pw, "burst_radius", 4.0)
        self.burst_sp = num(pw, "burst_speed", 195) / tps
        self.burst_life = int(num(pw, "burst_life_ticks", 150))
        self.burst_maxb = int(num(pw, "burst_max_bounces", 8))
        self.frag_n = max(1, int(num(pw, "burst_frag_count", 16)))
        self.frag_r = num(pw, "burst_frag_radius", 1.5)
        self.frag_sp = num(pw, "burst_frag_speed", 320) / tps
        self.frag_life = int(num(pw, "burst_frag_life_ticks", 60))
        self.frag_maxb = int(num(pw, "burst_frag_max_bounces", 3))
        self.g_sp = num(pw, "guided_speed", 160) / tps
        self.g_turn = num(pw, "guided_turn_speed", 6.6) / tps
        self.g_life = int(num(pw, "guided_life_ticks", 360))
        self.box_r = num(pw, "box_radius", 6)
        # Derived reach of a tank per tick (with a small safety factor).
        self.reach = max(self.fwd, self.rev) * 1.03


# ---------------------------------------------------------------------------
# Section 3. Geometry: bucketed exact sweeps and occupancy rasters
# ---------------------------------------------------------------------------
class Geo:
    BUCKET = 80.0
    PAD = 18.0  # bucket registration padding; sweeps use radius <= PAD - 1

    def __init__(self, arena):
        self.W = float(arena.get("width", 1120))
        self.H = float(arena.get("height", 640))
        half = float(arena.get("wall_width", 6)) / 2.0
        rects = []
        for seg in arena.get("walls", []) or []:
            try:
                x1, y1, x2, y2 = (float(v) for v in seg)
            except Exception:
                continue
            rects.append((min(x1, x2) - half, min(y1, y2) - half,
                          max(x1, x2) + half, max(y1, y2) + half))
        self.rects = rects
        B = self.BUCKET
        self.nbx = max(1, int(ceil(self.W / B)))
        self.nby = max(1, int(ceil(self.H / B)))
        buckets = [[] for _ in range(self.nbx * self.nby)]
        P = self.PAD
        for i, (l, t, r, b) in enumerate(rects):
            bx0 = int(clamp(floor((l - P) / B), 0, self.nbx - 1))
            bx1 = int(clamp(floor((r + P) / B), 0, self.nbx - 1))
            by0 = int(clamp(floor((t - P) / B), 0, self.nby - 1))
            by1 = int(clamp(floor((b + P) / B), 0, self.nby - 1))
            for by in range(by0, by1 + 1):
                row = by * self.nbx
                for bx in range(bx0, bx1 + 1):
                    buckets[row + bx].append(i)
        self.buckets = [tuple(bk) for bk in buckets]
        self.gw = int(ceil(self.W))
        self.gh = int(ceil(self.H))
        # Tank raster: slightly smaller than the true radius so a real tank
        # (always >= 14 from walls) never starts inside the blocked area.
        self.tank_grid = self._raster(13.2)
        self.missile_grid = self._raster(2.6)
        self.near_grid = self._raster(21.0)

    # -- raster ------------------------------------------------------------
    def _raster(self, r):
        W = self.gw
        H = self.gh
        g = bytearray(W * H)
        ones = b"\x01" * (W + 2)
        for (l, t, rr, b) in self.rects:
            y0 = max(0, int(floor(t - r - 1)))
            y1 = min(H - 1, int(ceil(b + r + 1)))
            for yy in range(y0, y1 + 1):
                py = yy + 0.5
                if py < t:
                    dy = t - py
                elif py > b:
                    dy = py - b
                else:
                    dy = 0.0
                if dy >= r:
                    continue
                ext = sqrt(r * r - dy * dy)
                ix0 = max(0, int(ceil(l - ext - 0.5)))
                ix1 = min(W - 1, int(floor(rr + ext - 0.5)))
                if ix1 < ix0:
                    continue
                base = yy * W
                g[base + ix0:base + ix1 + 1] = ones[:ix1 - ix0 + 1]
        return g

    def grid_blocked(self, grid, x, y):
        if x < 0.0 or y < 0.0 or x >= self.gw or y >= self.gh:
            return True
        return grid[int(y) * self.gw + int(x)] != 0

    # -- exact sweep ---------------------------------------------------------
    def sweep(self, x, y, dx, dy, radius=0.0):
        """Identical result to tankarena_geometry.Walls.sweep -> (fraction, normals) | None."""
        if dx * dx + dy * dy <= EPS * EPS:
            return None
        if radius > self.PAD - 1.0:
            return self._sweep_all(x, y, dx, dy, radius)
        B = self.BUCKET
        nbx = self.nbx
        nby = self.nby
        cx = int(x // B)
        cy = int(y // B)
        if cx < 0:
            cx = 0
        elif cx >= nbx:
            cx = nbx - 1
        if cy < 0:
            cy = 0
        elif cy >= nby:
            cy = nby - 1
        if dx > EPS:
            sx = 1
            tmx = ((cx + 1) * B - x) / dx
            tdx = B / dx
        elif dx < -EPS:
            sx = -1
            tmx = (cx * B - x) / dx
            tdx = -B / dx
        else:
            sx = 0
            tmx = INF
            tdx = INF
        if dy > EPS:
            sy = 1
            tmy = ((cy + 1) * B - y) / dy
            tdy = B / dy
        elif dy < -EPS:
            sy = -1
            tmy = (cy * B - y) / dy
            tdy = -B / dy
        else:
            sy = 0
            tmy = INF
            tdy = INF
        if dx >= 0:
            minx, maxx = x, x + dx
        else:
            minx, maxx = x + dx, x
        if dy >= 0:
            miny, maxy = y, y + dy
        else:
            miny, maxy = y + dy, y
        rad = radius + EPS
        best = INF
        normals = None
        seen = set()
        rects = self.rects
        buckets = self.buckets
        while True:
            for i in buckets[cy * nbx + cx]:
                if i in seen:
                    continue
                seen.add(i)
                rect = rects[i]
                if (minx > rect[2] + rad or maxx < rect[0] - rad
                        or miny > rect[3] + rad or maxy < rect[1] - rad):
                    continue
                if radius:
                    cands = disk_contacts(x, y, dx, dy, radius, rect)
                else:
                    cands = point_contacts(x, y, dx, dy, rect)
                for f, n in cands:
                    if f < best - EPS:
                        best = f
                        normals = [n]
                    elif abs(f - best) <= EPS:
                        if f < best:
                            best = f
                        if n not in normals:
                            normals.append(n)
            texit = tmx if tmx < tmy else tmy
            if texit >= 1.0 + EPS or texit > best + EPS:
                break
            if tmx < tmy:
                cx += sx
                tmx += tdx
                if cx < 0 or cx >= nbx:
                    break
            else:
                cy += sy
                tmy += tdy
                if cy < 0 or cy >= nby:
                    break
        if normals is None:
            return None
        return (max(0.0, min(1.0, best)), tuple(normals))

    def _sweep_all(self, x, y, dx, dy, radius):
        best = INF
        normals = None
        minx, maxx = sorted((x, x + dx))
        miny, maxy = sorted((y, y + dy))
        for rect in self.rects:
            if (minx > rect[2] + radius + EPS or maxx < rect[0] - radius - EPS
                    or miny > rect[3] + radius + EPS or maxy < rect[1] - radius - EPS):
                continue
            cands = (disk_contacts(x, y, dx, dy, radius, rect) if radius
                     else point_contacts(x, y, dx, dy, rect))
            for f, n in cands:
                if f < best - EPS:
                    best = f
                    normals = [n]
                elif abs(f - best) <= EPS:
                    best = min(best, f)
                    if n not in normals:
                        normals.append(n)
        if normals is None:
            return None
        return (max(0.0, min(1.0, best)), tuple(normals))

    def contains(self, x, y, radius=0.0):
        B = self.BUCKET
        cx = int(clamp(x // B, 0, self.nbx - 1))
        cy = int(clamp(y // B, 0, self.nby - 1))
        if radius > self.PAD - 1.0:
            idx = range(len(self.rects))
        else:
            idx = self.buckets[cy * self.nbx + cx]
        for i in idx:
            left, top, right, bottom = self.rects[i]
            if left + EPS < x < right - EPS and top + EPS < y < bottom - EPS:
                return True
            ddx = max(left - x, 0.0, x - right)
            ddy = max(top - y, 0.0, y - bottom)
            if radius > EPS and ddx * ddx + ddy * ddy < (radius - EPS) ** 2:
                return True
        return False

    def clear(self, x, y, tx, ty, radius=0.0):
        """Same semantics as Walls.clear (used for the referee's muzzle test)."""
        return not (self.contains(x, y, radius) or self.contains(tx, ty, radius)
                    or self.sweep(x, y, tx - x, ty - y, radius))

    def ray_free(self, x, y, tx, ty, radius=0.0):
        return self.sweep(x, y, tx - x, ty - y, radius) is None


# ---------------------------------------------------------------------------
# Section 4. Maze graph
# ---------------------------------------------------------------------------
class MazeGraph:
    def __init__(self, geo, cell):
        self.geo = geo
        cs = float(cell) if cell else 80.0
        self.cs = cs
        self.cols = max(1, int(round(geo.W / cs)))
        self.rows = max(1, int(round(geo.H / cs)))
        n = self.cols * self.rows
        self.n = n
        self.centers = [((c % self.cols + 0.5) * cs, (c // self.cols + 0.5) * cs) for c in range(n)]
        adj = [[] for _ in range(n)]
        for c in range(n):
            cx = c % self.cols
            cy = c // self.cols
            for ddx, ddy in ((1, 0), (0, 1)):
                nx = cx + ddx
                ny = cy + ddy
                if nx >= self.cols or ny >= self.rows:
                    continue
                o = ny * self.cols + nx
                ax, ay = self.centers[c]
                bx, by = self.centers[o]
                if geo.clear(ax, ay, bx, by, 0.0):
                    adj[c].append(o)
                    adj[o].append(c)
        self.adj = [tuple(a) for a in adj]
        self.deg = [len(a) for a in adj]
        self.dist = []
        for g in range(n):
            d = [BIG] * n
            d[g] = 0
            q = [g]
            i = 0
            while i < len(q):
                u = q[i]
                i += 1
                du = d[u] + 1
                for v in self.adj[u]:
                    if d[v] > du:
                        d[v] = du
                        q.append(v)
            self.dist.append(d)
        # hop[g][c] = neighbour of c that is one step closer to g
        self.hop = []
        for g in range(n):
            dg = self.dist[g]
            row = [c for c in range(n)]
            for c in range(n):
                dc = dg[c]
                if dc == 0 or dc >= BIG:
                    continue
                for v in self.adj[c]:
                    if dg[v] == dc - 1:
                        row[c] = v
                        break
            self.hop.append(row)
        self._los = {}

    def cell_of(self, x, y):
        cx = int(x // self.cs)
        cy = int(y // self.cs)
        if cx < 0:
            cx = 0
        elif cx >= self.cols:
            cx = self.cols - 1
        if cy < 0:
            cy = 0
        elif cy >= self.rows:
            cy = self.rows - 1
        return cy * self.cols + cx

    def los(self, a, b):
        if a == b:
            return True
        key = (a, b) if a < b else (b, a)
        v = self._los.get(key)
        if v is None:
            ax, ay = self.centers[a]
            bx, by = self.centers[b]
            v = self.geo.ray_free(ax, ay, bx, by, 2.0)
            self._los[key] = v
        return v

    def pot(self, g, x, y, gx=None, gy=None):
        """Continuous path-distance potential towards goal cell g (goal point gx, gy)."""
        c = self.cell_of(x, y)
        dg = self.dist[g]
        d = dg[c]
        if d == 0:
            if gx is None:
                gx, gy = self.centers[g]
            return hypot(x - gx, y - gy)
        if d >= BIG:
            return 5000.0
        cx, cy = self.centers[c]
        nb = self.hop[g][c]
        nx, ny = self.centers[nb]
        ux = (nx - cx) / self.cs
        uy = (ny - cy) / self.cs
        rx = x - cx
        ry = y - cy
        s = rx * ux + ry * uy
        lat = rx * uy - ry * ux
        if lat < 0.0:
            lat = -lat
        return self.cs * d - s + 0.25 * lat

    def lookahead(self, x, y, g, gx, gy, radius=13.9, maxc=5):
        c = self.cell_of(x, y)
        dg = self.dist[g]
        if dg[c] >= BIG:
            return self.centers[c]
        if dg[c] == 0:
            if self.geo.ray_free(x, y, gx, gy, radius):
                return (gx, gy)
            return self.centers[c]
        pts = []
        cur = c
        hop = self.hop[g]
        while dg[cur] > 0 and len(pts) < maxc:
            cur = hop[cur]
            pts.append(self.centers[cur] if dg[cur] > 0 else (gx, gy))
        for p in reversed(pts):
            if self.geo.ray_free(x, y, p[0], p[1], radius):
                return p
        return self.centers[c]

    def path_cells(self, c, g, maxn=12):
        out = []
        dg = self.dist[g]
        if dg[c] >= BIG:
            return out
        hop = self.hop[g]
        cur = c
        while dg[cur] > 0 and len(out) < maxn:
            cur = hop[cur]
            out.append(cur)
        return out


# ---------------------------------------------------------------------------
# Section 5. Trajectories
# ---------------------------------------------------------------------------
class Traj:
    """Piecewise-linear path. legs: (t0, t1, x0, y0, vx, vy, bounces_before)."""
    __slots__ = ("legs", "t_end", "end", "ex", "ey", "evx", "evy")

    def __init__(self, legs, t_end, end, ex, ey, evx, evy):
        self.legs = legs
        self.t_end = t_end
        self.end = end
        self.ex = ex
        self.ey = ey
        self.evx = evx
        self.evy = evy

    def pos(self, t):
        if t < -1e-7 or t > self.t_end + 1e-7:
            return None
        for leg in self.legs:
            if t <= leg[1] + 1e-9:
                dt = t - leg[0]
                return (leg[2] + leg[4] * dt, leg[3] + leg[5] * dt, leg[6])
        leg = self.legs[-1]
        dt = t - leg[0]
        return (leg[2] + leg[4] * dt, leg[3] + leg[5] * dt, leg[6])

    def samples(self, start, count):
        """Positions at integer times start .. start+count (trajectory frame).
        The final entry is the end point when the path ends mid-step."""
        tend = self.t_end
        if start > tend + 1e-7:
            return []
        out = []
        legs = self.legs
        nl = len(legs)
        li = 0
        k = start
        last = start + count
        while k <= last:
            if k > tend + 1e-7:
                if k - 1 < tend - 1e-7:
                    out.append((self.ex, self.ey, legs[-1][6]))
                break
            while li < nl - 1 and k > legs[li][1] + 1e-9:
                li += 1
            leg = legs[li]
            dt = k - leg[0]
            out.append((leg[2] + leg[4] * dt, leg[3] + leg[5] * dt, leg[6]))
            k += 1
        return out


def trace(geo, x, y, vx, vy, radius, bounces, max_bounces, life, max_legs=40):
    """Continuous trace of a bouncing projectile. vx, vy per tick; life in ticks."""
    legs = []
    t = 0.0
    end = "life"
    while t < life - 1e-9:
        rem = life - t
        hit = geo.sweep(x, y, vx * rem, vy * rem, radius)
        if hit is None:
            legs.append((t, life, x, y, vx, vy, bounces))
            x += vx * rem
            y += vy * rem
            t = life
            break
        f, normals = hit
        dt = rem * f
        legs.append((t, t + dt, x, y, vx, vy, bounces))
        x += vx * dt
        y += vy * dt
        t += dt
        if bounces >= max_bounces:
            end = "wall"
            break
        bounces += 1
        vx, vy = reflect_velocity(vx, vy, normals)
        if len(legs) >= max_legs:
            end = "cap"
            break
    if not legs:
        legs.append((0.0, 0.0, x, y, vx, vy, bounces))
    return Traj(legs, t, end, x, y, vx, vy)


# ---------------------------------------------------------------------------
# Section 6. World model
# ---------------------------------------------------------------------------
class Enemy:
    __slots__ = ("id", "x", "y", "a", "vx", "vy", "shield", "move", "turn",
                 "item", "item_t", "prev_a", "prev_tick", "ammo", "ammo_tick",
                 "regen_at", "reload_at", "last_fire", "models", "cell", "seen")

    def __init__(self, eid, mag, tick):
        self.id = eid
        self.x = self.y = self.a = 0.0
        self.vx = self.vy = 0.0
        self.shield = 0
        self.move = 0
        self.turn = 0
        self.item = None
        self.item_t = -1
        self.prev_a = None
        self.prev_tick = -1
        self.ammo = mag
        self.ammo_tick = tick
        self.regen_at = None
        self.reload_at = None
        self.last_fire = -9999
        self.models = None
        self.cell = 0
        self.seen = tick

    def can_shoot(self):
        if self.item is None:
            return self.ammo > 0
        return self.item == "laser"


class World:
    def __init__(self, brain):
        self.b = brain
        self.enemies = {}
        self.me = None
        self.prev_boxes = {}
        self.prev_tick = -1
        self.known_proj = set()

    def update(self, obs):
        b = self.b
        cfg = b.cfg
        tick = int(obs.get("tick", 0) or 0)
        tanks = obs.get("tanks") or []
        me = None
        cur = {}
        for t in tanks:
            if not isinstance(t, dict):
                continue
            tid = t.get("id")
            if tid == b.self_id:
                me = t
            else:
                cur[tid] = t
        for eid in list(self.enemies):
            if eid not in cur:
                del self.enemies[eid]
        for eid, t in cur.items():
            e = self.enemies.get(eid)
            if e is None:
                e = Enemy(eid, cfg.mag, tick)
                self.enemies[eid] = e
            try:
                x = float(t["x"])
                y = float(t["y"])
                a = float(t.get("angle", 0.0) or 0.0)
                vx = float(t.get("vx", 0.0) or 0.0)
                vy = float(t.get("vy", 0.0) or 0.0)
            except Exception:
                continue
            if e.prev_a is not None and tick > e.prev_tick:
                da = wrap(a - e.prev_a) / (tick - e.prev_tick)
                e.turn = 1 if da > cfg.turn * 0.5 else (-1 if da < -cfg.turn * 0.5 else 0)
            e.prev_a = a
            e.prev_tick = tick
            e.x, e.y, e.a, e.vx, e.vy = x, y, a, vx, vy
            along = (vx * cos(a) + vy * sin(a)) / max(1e-6, cfg.fwd * cfg.tps)
            e.move = 1 if along > 0.4 else (-1 if along < -0.4 else 0)
            try:
                e.shield = int(t.get("shield_ticks", 0) or 0)
            except Exception:
                e.shield = 0
            if e.shield > 0 and e.item == "shield":
                e.item = None
            e.cell = b.maze.cell_of(x, y)
            e.seen = tick

        # New projectiles -> enemy shots / item usage.
        projs = obs.get("projectiles") or []
        fired = {}
        ids = set()
        for p in projs:
            if not isinstance(p, dict):
                continue
            pid = p.get("id")
            ids.add(pid)
            if pid in self.known_proj:
                continue
            own = p.get("owner_id")
            kind = p.get("kind")
            e = self.enemies.get(own)
            if e is None:
                continue
            if kind == "bullet":
                fired[own] = fired.get(own, 0) + 1
            elif kind in ("guided", "burst"):
                if e.item == kind:
                    e.item = None
        self.known_proj = ids
        for e in self.enemies.values():
            self._ammo(e, tick, fired.get(e.id, 0))
            if e.item == "laser" and tick - e.item_t > 30 * cfg.tps:
                e.item = None

        # Box pickups -> enemy item inference.
        boxes = obs.get("boxes") or []
        curb = {}
        for bx in boxes:
            if isinstance(bx, dict) and "id" in bx:
                curb[bx["id"]] = bx
        el = tick - self.prev_tick if self.prev_tick >= 0 else 1
        for bid, pb in self.prev_boxes.items():
            if bid in curb:
                continue
            try:
                life = int(pb.get("life_ticks", 0) or 0)
                bxp = float(pb["x"])
                byp = float(pb["y"])
            except Exception:
                continue
            if life <= el:
                continue
            reach = cfg.tank_r + cfg.box_r + 3.0 + cfg.fwd * el
            if me is not None and me.get("item") is not None:
                try:
                    if hypot(float(me["x"]) - bxp, float(me["y"]) - byp) < reach + 2.0:
                        continue
                except Exception:
                    pass
            best = None
            bd = INF
            for e in self.enemies.values():
                d = hypot(e.x - bxp, e.y - byp)
                if d < reach and d < bd:
                    bd = d
                    best = e
            if best is not None:
                best.item = pb.get("kind")
                best.item_t = tick
        self.prev_boxes = curb
        self.prev_tick = tick
        self.me = me
        return me

    def _ammo(self, e, tick, nfired):
        cfg = self.b.cfg

        def adv(to):
            while e.ammo_tick < to:
                e.ammo_tick += 1
                if e.regen_at is not None:
                    t = e.ammo_tick
                    if t >= e.reload_at:
                        e.ammo = cfg.mag
                    elif t >= e.regen_at:
                        e.ammo += 1
                        e.regen_at += cfg.regen
                    if e.ammo >= cfg.mag:
                        e.ammo = cfg.mag
                        e.regen_at = e.reload_at = None

        if e.ammo_tick > tick:
            e.ammo_tick = tick
        if tick - e.ammo_tick > 600:
            e.ammo_tick = tick - 600
        adv(tick - 1)
        if nfired:
            ft = tick - 1
            e.ammo = max(0, e.ammo - nfired)
            if e.regen_at is None:
                e.regen_at = ft + cfg.regen
            e.reload_at = ft + cfg.reload
            e.last_fire = ft
        adv(tick)


# ---------------------------------------------------------------------------
# Section 7. Projectile book (cached trajectories)
# ---------------------------------------------------------------------------
class PEntry:
    __slots__ = ("pid", "kind", "owner", "traj", "t0", "x", "y", "vx", "vy",
                 "angle", "life", "bounces", "frags")

    def __init__(self, pid, kind, owner, traj, t0):
        self.pid = pid
        self.kind = kind
        self.owner = owner
        self.traj = traj
        self.t0 = t0
        self.x = self.y = self.vx = self.vy = 0.0
        self.angle = 0.0
        self.life = 0
        self.bounces = 0
        self.frags = None


class ProjBook:
    def __init__(self, brain):
        self.b = brain
        self.cache = {}
        self.entries = []

    def radius_of(self, kind):
        cfg = self.b.cfg
        if kind == "burst":
            return cfg.burst_r, cfg.burst_maxb
        if kind == "frag":
            return cfg.frag_r, cfg.frag_maxb
        if kind == "guided":
            return cfg.b_r, 0
        return cfg.b_r, cfg.b_maxb

    def update(self, tick, projs):
        b = self.b
        cfg = b.cfg
        geo = b.geo
        tps = float(cfg.tps)
        newc = {}
        entries = []
        for p in projs:
            if not isinstance(p, dict):
                continue
            try:
                pid = p["id"]
                kind = p.get("kind") or "bullet"
                owner = p.get("owner_id")
                x = float(p["x"])
                y = float(p["y"])
                vx = float(p.get("vx", 0.0) or 0.0) / tps
                vy = float(p.get("vy", 0.0) or 0.0) / tps
                nb = int(p.get("bounces", 0) or 0)
                life = int(p.get("life_ticks", 1) or 1)
            except Exception:
                continue
            if kind == "guided":
                ent = PEntry(pid, kind, owner, None, tick)
                ang = p.get("angle")
                try:
                    ent.angle = float(ang) if ang is not None else atan2(vy, vx)
                except Exception:
                    ent.angle = atan2(vy, vx)
            else:
                ent = self.cache.get(pid)
                if ent is not None and ent.traj is not None:
                    q = ent.traj.pos(tick - ent.t0)
                    if q is None or abs(q[0] - x) > 0.9 or abs(q[1] - y) > 0.9:
                        ent = None
                else:
                    ent = None
                if ent is None:
                    r, mb = self.radius_of(kind)
                    traj = trace(geo, x, y, vx, vy, r, nb, mb, float(max(1, life)))
                    ent = PEntry(pid, kind, owner, traj, tick)
            ent.x = x
            ent.y = y
            ent.vx = vx
            ent.vy = vy
            ent.life = life
            ent.bounces = nb
            newc[pid] = ent
            entries.append(ent)
        self.cache = newc
        self.entries = entries

    def auto_frags(self, ent):
        """Predicted automatic detonation fragments of a burst shell.
        Returns list of (start_time_in_entry_frame, frag_traj)."""
        if ent.frags is not None:
            return ent.frags
        cfg = self.b.cfg
        tr = ent.traj
        out = []
        if tr is not None and tr.end in ("life", "wall"):
            start = int(ceil(tr.t_end - 1e-6))
            base = atan2(tr.evy, tr.evx) if (tr.evx or tr.evy) else 0.0
            for i in range(cfg.frag_n):
                ang = base + i * TAU / cfg.frag_n
                ft = trace(self.b.geo, tr.ex, tr.ey, cos(ang) * cfg.frag_sp, sin(ang) * cfg.frag_sp,
                           cfg.frag_r, 0, cfg.frag_maxb, float(cfg.frag_life))
                out.append((start, ft))
        ent.frags = out
        return out


# ---------------------------------------------------------------------------
# Section 8. Threat field
# ---------------------------------------------------------------------------
class Threats:
    __slots__ = ("H", "hard", "soft", "zone", "missiles", "any_hard", "missile_info")

    def __init__(self, H):
        self.H = H
        self.hard = [[] for _ in range(H + 1)]
        self.soft = [[] for _ in range(H + 1)]
        self.zone = [[] for _ in range(H + 1)]
        self.missiles = ()
        self.missile_info = []
        self.any_hard = False


HARD_MARGIN = 2.2


def add_hard_samples(thr, smp, k_first, R, need_bounce, mx, my, reach):
    """Register sample positions (k_first + j) as per-step hard threat segments."""
    H = thr.H
    if len(smp) < 2:
        return
    R2 = R * R
    Rf2 = (R + 30.0) ** 2
    hard = thr.hard
    added = False
    for j in range(1, len(smp)):
        k = k_first + j
        if k > H:
            break
        if k < 1:
            continue
        b = smp[j]
        if need_bounce and b[2] <= 0:
            continue
        a = smp[j - 1]
        lim = reach * k + R + 6.0
        lim2 = lim * lim
        if ((a[0] - mx) ** 2 + (a[1] - my) ** 2 > lim2
                and (b[0] - mx) ** 2 + (b[1] - my) ** 2 > lim2):
            continue
        hard[k].append((a[0], a[1], b[0], b[1], R2, R, Rf2))
        added = True
    if added:
        thr.any_hard = True


def add_soft_samples(thr, smp, k_first, R, w, mx, my, reach, step=1):
    H = thr.H
    if len(smp) < 2:
        return
    R2 = R * R
    soft = thr.soft
    for j in range(1, len(smp), step):
        k = k_first + j
        if k > H:
            break
        if k < 1:
            continue
        a = smp[j - 1]
        b = smp[j]
        lim = reach * k + R + 6.0
        lim2 = lim * lim
        if ((a[0] - mx) ** 2 + (a[1] - my) ** 2 > lim2
                and (b[0] - mx) ** 2 + (b[1] - my) ** 2 > lim2):
            continue
        soft[k].append((a[0], a[1], b[0], b[1], R2, w * step))


# ---------------------------------------------------------------------------
# Section 9. Motion planner (receding-horizon survival search)
# ---------------------------------------------------------------------------
class Planner:
    H = 48
    K1 = 10
    K2 = 22

    def __init__(self, brain):
        self.b = brain
        cfg = brain.cfg
        geo = brain.geo
        self.TR = cfg.turn
        self.spf = cfg.fwd
        self.spr = cfg.rev
        self.grid = geo.tank_grid
        self.gw = geo.gw
        self.gh = geo.gh
        self.mgrid = geo.missile_grid
        self.msp = cfg.g_sp
        self.mturn = cfg.g_turn
        self.mhit2 = (cfg.b_r + cfg.tank_r + 2.5) ** 2
        self.best_hit = None
        self.best_plan = None
        self.rolls = 0

    def roll(self, st, move, turn, k0, k1, thr):
        """Advance plan state st=(x, y, a, hit, minclr, soft, missiles) over ticks k0+1..k1."""
        x, y, a, hit, mclr, soft, ms = st
        if hit is not None or k1 <= k0:
            return st
        self.rolls += 1
        g = self.grid
        W = self.gw
        Hh = self.gh
        step = (self.spf if move > 0 else self.spr) * move
        dtn = self.TR * turn
        c = cos(a)
        s = sin(a)
        ct = st_ = 0.0
        if turn:
            ct = cos(dtn)
            st_ = sin(dtn)
        hard = thr.hard
        softl = thr.soft
        zone = thr.zone
        mg = self.mgrid
        msp = self.msp
        mt = self.mturn
        mhit2 = self.mhit2
        for k in range(k0 + 1, k1 + 1):
            if turn:
                a += dtn
                c, s = c * ct - s * st_, s * ct + c * st_
            if step:
                nx = x + c * step
                ny = y + s * step
                if 0.0 <= nx < W and 0.0 <= ny < Hh and not g[int(ny) * W + int(nx)]:
                    x = nx
                    y = ny
            for seg in hard[k]:
                ax, ay, bx, by, R2, R, Rf2 = seg
                dx = bx - ax
                dy = by - ay
                qx = x - ax
                qy = y - ay
                l2 = dx * dx + dy * dy
                if l2 > 1e-12:
                    u = (qx * dx + qy * dy) / l2
                    if u < 0.0:
                        u = 0.0
                    elif u > 1.0:
                        u = 1.0
                    qx -= u * dx
                    qy -= u * dy
                d2 = qx * qx + qy * qy
                if d2 < R2:
                    hit = k
                    break
                if d2 < Rf2:
                    clr = sqrt(d2) - R
                    if clr < mclr:
                        mclr = clr
            if hit is not None:
                break
            sl = softl[k]
            if sl:
                for (ax, ay, bx, by, R2, w) in sl:
                    dx = bx - ax
                    dy = by - ay
                    qx = x - ax
                    qy = y - ay
                    l2 = dx * dx + dy * dy
                    if l2 > 1e-12:
                        u = (qx * dx + qy * dy) / l2
                        if u < 0.0:
                            u = 0.0
                        elif u > 1.0:
                            u = 1.0
                        qx -= u * dx
                        qy -= u * dy
                    if qx * qx + qy * qy < R2:
                        soft += w
            zl = zone[k]
            if zl:
                for (zx, zy, r, w) in zl:
                    ddx = x - zx
                    ddy = y - zy
                    d2 = ddx * ddx + ddy * ddy
                    if d2 < r * r:
                        soft += w * (1.0 - sqrt(d2) / r)
            if ms:
                nms = []
                for (mx, my, ma) in ms:
                    dd = (atan2(y - my, x - mx) - ma + pi) % TAU - pi
                    if dd > mt:
                        dd = mt
                    elif dd < -mt:
                        dd = -mt
                    ma += dd
                    mx += cos(ma) * msp
                    my += sin(ma) * msp
                    if mx < 0.0 or my < 0.0 or mx >= W or my >= Hh or mg[int(my) * W + int(mx)]:
                        continue
                    if (mx - x) ** 2 + (my - y) ** 2 < mhit2:
                        hit = k
                        break
                    nms.append((mx, my, ma))
                ms = tuple(nms)
                if hit is not None:
                    break
        return (x, y, a, hit, mclr, soft, ms)

    @staticmethod
    def score(st, tac):
        x, y, a, hit, mclr, soft, ms = st
        if hit is not None:
            return -10000.0 + 150.0 * hit - 0.05 * soft
        if mclr > 20.0:
            mclr = 20.0
        return 4.0 * mclr - soft + tac(x, y, a)

    def run(self, x0, y0, a0, thr, tac, intents, deadline):
        H = thr.H
        K1 = self.K1
        K2 = self.K2
        self.rolls = 0
        st0 = (x0, y0, a0, None, 30.0, 0.0, thr.missiles)
        res = {}
        plan_of = {}
        pref = {}
        for p in PRIMS:
            m, t = p
            s1 = self.roll(st0, m, t, 0, K1, thr)
            s2 = self.roll(s1, m, t, K1, K2, thr)
            s3 = self.roll(s2, m, t, K2, H, thr)
            pref[p] = (s1, s2)
            res[p] = self.score(s3, tac)
            plan_of[p] = (p, H, None, s3)
        for it in intents:
            if not it:
                continue
            segs, bonus = it
            p = None
            s = st0
            k = 0
            for (m, t, kend) in segs:
                kend = min(H, int(kend))
                if kend <= k:
                    continue
                if p is None:
                    p = (m, t)
                s = self.roll(s, m, t, k, kend, thr)
                k = kend
            if p is None or p not in res:
                continue
            if k < H:
                s = self.roll(s, 0, 0, k, H, thr)
            sc = self.score(s, tac) + bonus
            if sc > res[p]:
                res[p] = sc
                plan_of[p] = (p, k, None, s)
        need = thr.any_hard or bool(thr.missiles)
        if not need:
            best = max(res.values())
            if best < -5000.0:
                need = True
        if need:
            order = sorted(PRIMS, key=lambda q: -res[q])
            done = False
            for kk, idx in ((K1, 0), (K2, 1)):
                if done:
                    break
                for p in order:
                    if perf() > deadline:
                        done = True
                        break
                    sp = pref[p][idx]
                    if sp[3] is not None:
                        continue
                    for q in PRIMS:
                        if q == p:
                            continue
                        s = self.roll(sp, q[0], q[1], kk, H, thr)
                        sc = self.score(s, tac)
                        if sc > res[p]:
                            res[p] = sc
                            plan_of[p] = (p, kk, q, s)
        best_p = max(res, key=lambda q: res[q])
        bs = res[best_p]
        self.best_plan = plan_of.get(best_p)
        self.best_hit = None
        if bs < -5000.0:
            self.best_hit = max(1, int(round((bs + 10000.0) / 150.0)))
        return res


# ---------------------------------------------------------------------------
# Section 10. Gunner: shot valuation, escape analysis, aim scanning
# ---------------------------------------------------------------------------
# Enemy escape repertoire: (move1, turn1, switch_after, move2, turn2)
ESCAPES = [(m, t, 10 ** 6, m, t) for (m, t) in PRIMS] + [
    (0, -1, 10, 1, 0), (0, 1, 10, 1, 0), (0, -1, 10, -1, 0), (0, 1, 10, -1, 0)]

OFFS_CORE = (0, -1, 1, -2, 2, -3, 3)
OFFS_REST = [m for m in sorted(range(-41, 43), key=lambda v: (abs(v), v)) if abs(m) > 3]


class Gunner:
    N = 150
    HORIZON = 160

    def __init__(self, brain):
        self.b = brain
        self.cache = {}
        self.mode = None
        self.ptr = 0
        self._mb = {}

    # -- per tick ------------------------------------------------------------
    def prepare(self):
        b = self.b
        self._mb = {}
        N = self.N
        for e in b.enemies:
            st = [(e.x, e.y)]
            if e.move == 0:
                e.models = [(1.0, st)]
            else:
                p1 = b.predict(e.x, e.y, e.a, e.move, e.turn, N)
                if e.turn:
                    p2 = b.predict(e.x, e.y, e.a, e.move, 0, N)
                    e.models = [(0.35, st), (0.40, p1), (0.25, p2)]
                else:
                    e.models = [(0.4, st), (0.6, p1)]

    # -- primitives ------------------------------------------------------------
    def bullet_traj(self, x, y, a, horizon):
        b = self.b
        cfg = b.cfg
        c = cos(a)
        s = sin(a)
        mx = x + c * cfg.muzzle
        my = y + s * cfg.muzzle
        if not b.geo.clear(x, y, mx, my, cfg.b_r):
            return None
        return trace(b.geo, mx, my, c * cfg.b_sp, s * cfg.b_sp, cfg.b_r, 0, cfg.b_maxb,
                     float(min(horizon, cfg.b_life)))

    @staticmethod
    def first_hit(smp, path, R2, lim=21.0):
        n = len(smp)
        np_ = len(path)
        if np_ == 1:
            px, py = path[0]
            for k in range(1, n):
                q = smp[k]
                if abs(q[0] - px) > lim or abs(q[1] - py) > lim:
                    continue
                p = smp[k - 1]
                if seg_pt_d2(p[0], p[1], q[0], q[1], px, py) < R2:
                    return k
            return None
        last = path[-1]
        for k in range(1, n):
            if k < np_:
                px, py = path[k]
            else:
                px, py = last
            q = smp[k]
            if abs(q[0] - px) > lim or abs(q[1] - py) > lim:
                continue
            p = smp[k - 1]
            if seg_pt_d2(p[0], p[1], q[0], q[1], px, py) < R2:
                return k
        return None

    @staticmethod
    def legs_near(legs, ex, ey, horizon, off=0.0, base=17.0, reach=2.4):
        hz = off + horizon
        for (t0, t1, x0, y0, vx, vy, nb) in legs:
            if t1 < off:
                continue
            if t0 > hz:
                break
            ta = t0 if t0 > off else off
            tb = t1 if t1 < hz else hz
            ax = x0 + vx * (ta - t0)
            ay = y0 + vy * (ta - t0)
            bx = x0 + vx * (tb - t0)
            by = y0 + vy * (tb - t0)
            sl = base + reach * (tb - off)
            if seg_pt_d2(ax, ay, bx, by, ex, ey) < sl * sl:
                return True
        return False

    # -- stage 1: multi-hypothesis hit test ---------------------------------------
    def stage1(self, traj, horizon):
        b = self.b
        best_v = 0.0
        best_e = None
        best_t = None
        total = 0.0
        smp = None
        R2 = 15.0 * 15.0
        for e in b.enemies:
            if e.models is None:
                continue
            if not self.legs_near(traj.legs, e.x, e.y, horizon):
                continue
            if smp is None:
                smp = traj.samples(0, int(horizon))
            p = 0.0
            tmin = INF
            for (w, path) in e.models:
                k = self.first_hit(smp, path, R2)
                if k is not None:
                    p += w
                    if k < tmin:
                        tmin = k
            if p <= 0.0:
                continue
            v = p / (1.0 + tmin / 50.0)
            if e.shield > tmin:
                v *= 0.35
            total += v
            if v > best_v:
                best_v = v
                best_e = e
                best_t = tmin
        if best_e is None:
            return 0.0, None, None, smp
        return best_v + 0.3 * (total - best_v), best_e, best_t, smp

    # -- stage 2: can the enemy escape this shot (plus everything else flying)? ----
    def bullets_for(self, e, K):
        r = self._mb.get(e.id)
        if r is not None and r[0] >= K:
            return r[1]
        b = self.b
        tick = b.tick
        out = []
        for ent in b.book.entries:
            if ent.traj is None or ent.kind == "guided":
                continue
            if ent.owner == e.id and ent.kind != "frag":
                continue
            off = tick - ent.t0
            if not self.legs_near(ent.traj.legs, e.x, e.y, K, off):
                continue
            smp = ent.traj.samples(off, K)
            if len(smp) >= 2:
                out.append(smp)
        self._mb[e.id] = (K, out)
        return out

    def stage2(self, smp, e, K):
        b = self.b
        cfg = b.cfg
        lists = [smp] + self.bullets_for(e, K)
        g = b.geo.tank_grid
        W = b.geo.gw
        Hh = b.geo.gh
        TR = cfg.turn
        R2 = 15.5 * 15.5
        hits = 0
        for (m1, t1, ksw, m2, t2) in ESCAPES:
            x = e.x
            y = e.y
            a = e.a
            hit = False
            for k in range(1, K + 1):
                if k == 1:
                    mv = e.move
                    tn = e.turn
                elif k - 1 <= ksw:
                    mv = m1
                    tn = t1
                else:
                    mv = m2
                    tn = t2
                if tn:
                    a += tn * TR
                if mv:
                    sp = (cfg.fwd if mv > 0 else cfg.rev) * mv
                    nx = x + cos(a) * sp
                    ny = y + sin(a) * sp
                    if 0.0 <= nx < W and 0.0 <= ny < Hh and not g[int(ny) * W + int(nx)]:
                        x = nx
                        y = ny
                for L in lists:
                    if k < len(L):
                        q = L[k]
                        if abs(q[0] - x) < 22.0 and abs(q[1] - y) < 22.0:
                            p = L[k - 1]
                            if seg_pt_d2(p[0], p[1], q[0], q[1], x, y) < R2:
                                hit = True
                                break
                if hit:
                    break
            if hit:
                hits += 1
        return hits / float(len(ESCAPES))

    # -- self-hit risk of a candidate shot -------------------------------------------
    def self_risk(self, smp, pose):
        if not smp:
            return 0.0
        x0, y0, a0 = pose
        hazard = False
        for k in range(1, len(smp)):
            p = smp[k]
            if p[2] > 0:
                lim = 2.4 * k + 22.0
                if (p[0] - x0) ** 2 + (p[1] - y0) ** 2 < lim * lim:
                    hazard = True
                    break
        if not hazard:
            return 0.0
        n = min(len(smp), 150)
        paths = self.b.hold_paths(x0, y0, a0, n)
        R2 = 17.5 * 17.5
        hits = 0
        for path in paths:
            np_ = len(path)
            for k in range(1, n):
                p = smp[k]
                if p[2] <= 0:
                    continue
                if k - 1 < np_:
                    px, py = path[k - 1]
                else:
                    px, py = path[-1]
                if abs(p[0] - px) < 24.0 and abs(p[1] - py) < 24.0:
                    q = smp[k - 1]
                    if seg_pt_d2(q[0], q[1], p[0], p[1], px, py) < R2:
                        hits += 1
                        break
        return hits / float(len(paths))

    # -- full valuation of firing a bullet from a pose ----------------------------------
    def fire_value(self, pose, deep):
        traj = self.bullet_traj(pose[0], pose[1], pose[2], self.HORIZON)
        if traj is None:
            return 0.0
        v, e, t, smp = self.stage1(traj, self.HORIZON)
        if e is None or v < 0.03 or smp is None:
            return 0.0
        risk = self.self_risk(smp, pose)
        if risk >= 0.34:
            return 0.0
        if deep and t is not None and t <= 95:
            K = min(len(smp) - 1, int(t) + 12)
            if K >= 1:
                f = self.stage2(smp, e, K)
                dec = 1.0 / (1.0 + t / 50.0)
                v2 = 0.3 * v + 0.7 * f * (0.55 + 0.45 * dec)
                if f >= 0.999:
                    v2 = max(v2, 0.92)
                if e.shield > t:
                    v2 *= 0.35
                v = v2
        return v - 0.5 * risk

    # -- lattice aim scan ------------------------------------------------------------
    def scan(self, x, y, a, mode, deadline, n_extra):
        b = self.b
        if mode != self.mode:
            self.cache = {}
            self.mode = mode
        if mode is None:
            return
        TR = b.cfg.turn
        seq = list(OFFS_CORE)
        L = len(OFFS_REST)
        for i in range(max(0, n_extra)):
            seq.append(OFFS_REST[(self.ptr + i) % L])
        self.ptr = (self.ptr + max(0, n_extra)) % L
        tick = b.tick
        for m in seq:
            if perf() > deadline:
                break
            ang = (a + m * TR) % TAU
            v = 0.0
            if mode == "gun":
                traj = self.bullet_traj(x, y, ang, 140)
                if traj is not None:
                    v = self.stage1(traj, 140)[0]
            elif mode == "laser":
                v = max(0.0, b.items.laser_value(x, y, ang)[0])
            elif mode == "burst":
                v = b.items.burst_launch_value(x, y, ang)
            key = int(round(ang / TR))
            self.cache[key] = (ang, v, tick, x, y)

    def best(self, x, y, a):
        b = self.b
        TR = b.cfg.turn
        tick = b.tick
        best_s = -INF
        best = (None, 0.0)
        stale = []
        for key, (ang, v, t, cx, cy) in self.cache.items():
            if tick - t > 16 or (cx - x) ** 2 + (cy - y) ** 2 > 900.0:
                stale.append(key)
                continue
            if v <= 0.0:
                continue
            m = abs(wrap(ang - a)) / TR
            s = v - 0.0035 * m
            if s > best_s:
                best_s = s
                best = (ang, v)
        for key in stale:
            del self.cache[key]
        return best


# ---------------------------------------------------------------------------
# Section 11. Item pilot: laser, burst, guided missile, shield
# ---------------------------------------------------------------------------
class ItemPilot:
    def __init__(self, brain):
        self.b = brain
        self.last_det = 0.0
        cfg = brain.cfg
        self.laser_len = (cfg.laser_maxb + 1) * hypot(brain.geo.W, brain.geo.H)
        self.g_target = None

    # -- laser ---------------------------------------------------------------------
    def laser_value(self, x, y, a):
        """Instant beam from pose (post-move). Returns (value, enemy)."""
        b = self.b
        cfg = b.cfg
        c = cos(a)
        s = sin(a)
        mx = x + c * cfg.muzzle
        my = y + s * cfg.muzzle
        if not b.geo.clear(x, y, mx, my, 0.0):
            return 0.0, None
        tr = trace(b.geo, mx, my, c, s, 0.0, 0, cfg.laser_maxb, self.laser_len)
        tps = float(cfg.tps)
        rin = cfg.tank_r - 1.0
        rout = cfg.tank_r + 3.0
        for (t0, t1, x0, y0, vx, vy, nb) in tr.legs:
            L = t1 - t0
            dx = vx * L
            dy = vy * L
            first = INF
            who = None
            val = 0.0
            for e in b.enemies:
                tO = ray_circle(x0, y0, dx, dy, e.x, e.y, rout)
                if tO is None:
                    continue
                tA = ray_circle(x0, y0, dx, dy, e.x, e.y, rin)
                tB = ray_circle(x0, y0, dx, dy, e.x + e.vx / tps, e.y + e.vy / tps, rin)
                if tA is not None and tB is not None:
                    v = 1.0
                    t = min(tA, tB)
                elif tA is not None or tB is not None:
                    v = 0.45
                    t = tA if tA is not None else tB
                else:
                    v = 0.08
                    t = tO
                if t < first:
                    first = t
                    who = e
                    val = v * (0.35 if e.shield > 0 else 1.0)
            if nb > 0:
                ts = ray_circle(x0, y0, dx, dy, x, y, cfg.tank_r + 3.0)
                if ts is not None and ts <= first:
                    return -1.0, None
            if who is not None:
                return val, who
        return 0.0, None

    # -- burst ---------------------------------------------------------------------
    def burst_launch_value(self, x, y, a):
        b = self.b
        cfg = b.cfg
        geo = b.geo
        c = cos(a)
        s = sin(a)
        mx = x + c * cfg.muzzle
        my = y + s * cfg.muzzle
        if not geo.clear(x, y, mx, my, cfg.burst_r):
            return 0.0
        tr = trace(geo, mx, my, c * cfg.burst_sp, s * cfg.burst_sp, cfg.burst_r, 0,
                   cfg.burst_maxb, float(cfg.burst_life))
        smp = tr.samples(0, cfg.burst_life)
        n = len(smp)
        if n < 2:
            return 0.0
        for k in range(1, min(n, 100)):
            p = smp[k]
            if p[2] > 0:
                lim = 2.4 * k + cfg.burst_r + cfg.tank_r + 6.0
                if (p[0] - x) ** 2 + (p[1] - y) ** 2 < lim * lim:
                    return 0.0
        best = 0.0
        dhit = cfg.burst_r + cfg.tank_r - 0.5
        for e in b.enemies:
            if e.models is None:
                continue
            if not Gunner.legs_near(tr.legs, e.x, e.y, float(cfg.burst_life), 0.0, 80.0, 2.4):
                continue
            acc = 0.0
            for (w, path) in e.models:
                np_ = len(path)
                last = path[-1]
                mind = INF
                kd = 1
                tx = ty = 0.0
                for k in range(1, n):
                    if k < np_:
                        px, py = path[k]
                    else:
                        px, py = last
                    p = smp[k]
                    d2 = (p[0] - px) ** 2 + (p[1] - py) ** 2
                    if d2 < mind:
                        mind = d2
                        kd = k
                        tx = px
                        ty = py
                d = sqrt(mind)
                if d < dhit:
                    val = 1.0
                elif d < 75.0:
                    val = 0.8 * (1.0 - (d - dhit) / (75.0 - dhit))
                    p = smp[kd]
                    if not geo.ray_free(p[0], p[1], tx, ty, cfg.frag_r):
                        val *= 0.2
                    dm = hypot(p[0] - x, p[1] - y)
                    if dm < 120.0:
                        val *= max(0.0, (dm - 40.0) / 80.0)
                else:
                    val = 0.0
                acc += w * val
            if e.shield > 0:
                acc *= 0.35
            if acc > best:
                best = acc
        return best

    def burst_detonate(self, bp, mx_, my_, ma_):
        """Decide manual detonation of our own shell. Returns (detonate, frag_trajs)."""
        b = self.b
        cfg = b.cfg
        geo = b.geo
        try:
            x = float(bp["x"])
            y = float(bp["y"])
            vx = float(bp.get("vx", 0.0) or 0.0)
            vy = float(bp.get("vy", 0.0) or 0.0)
            life = int(bp.get("life_ticks", 0) or 0)
        except Exception:
            return False, []
        base = atan2(vy, vx) if (vx or vy) else 0.0
        frags = []
        for i in range(cfg.frag_n):
            ang = base + i * TAU / cfg.frag_n
            frags.append(trace(geo, x, y, cos(ang) * cfg.frag_sp, sin(ang) * cfg.frag_sp,
                               cfg.frag_r, 0, cfg.frag_maxb, float(cfg.frag_life)))
        FL = cfg.frag_life
        R2 = (cfg.frag_r + cfg.tank_r - 0.5) ** 2
        ev = 0.0
        for e in b.enemies:
            if e.models is None:
                continue
            cand = [ft for ft in frags if Gunner.legs_near(ft.legs, e.x, e.y, float(FL))]
            if not cand:
                continue
            smps = [ft.samples(0, FL) for ft in cand]
            p = 0.0
            for (w, path) in e.models:
                for smp in smps:
                    if Gunner.first_hit(smp, path, R2) is not None:
                        p += w
                        break
            if e.shield > 0:
                p *= 0.35
            ev += p
        candm = [ft for ft in frags if Gunner.legs_near(ft.legs, mx_, my_, float(FL))]
        risk = 0.0
        if candm:
            smps = [ft.samples(0, FL) for ft in candm]
            paths = b.hold_paths(mx_, my_, ma_, FL + 1)
            R2s = (cfg.frag_r + cfg.tank_r + 2.0) ** 2
            hits = 0
            for path in paths:
                for smp in smps:
                    if Gunner.first_hit(smp, path, R2s) is not None:
                        hits += 1
                        break
            risk = hits / float(len(paths))
        det = False
        if risk < 0.34 and b.enemies:
            if ev >= 0.6:
                det = True
            elif ev >= 0.3 and (ev < self.last_det - 0.04 or life <= 3):
                det = True
            elif ev >= 0.12 and life <= 2:
                det = True
        self.last_det = ev
        return det, frags

    # -- guided missile --------------------------------------------------------------
    def guided_launch_ok(self, pose):
        b = self.b
        cfg = b.cfg
        geo = b.geo
        maze = b.maze
        x, y, a = pose
        if not b.enemies:
            return 0.0
        c = cos(a)
        s = sin(a)
        mx = x + c * cfg.muzzle
        my = y + s * cfg.muzzle
        if not geo.clear(x, y, mx, my, cfg.b_r):
            return 0.0
        if geo.sweep(mx, my, c * 40.0, s * 40.0, 3.0) is not None:
            return 0.0
        cm = maze.cell_of(mx, my)
        best = 0.0
        for e in b.enemies:
            d = maze.dist[e.cell][cm]
            if d > 11:
                continue
            if geo.ray_free(mx, my, e.x, e.y, 3.0):
                diff = abs(wrap(atan2(e.y - my, e.x - mx) - a))
                if diff < 0.3:
                    best = max(best, 1.0)
                continue
            path = maze.path_cells(cm, e.cell, 2)
            if not path:
                continue
            ccx, ccy = maze.centers[cm]
            nx, ny = maze.centers[path[0]]
            ang = atan2(ny - ccy, nx - ccx)
            if abs(wrap(ang - a)) < 0.4:
                best = max(best, 0.9 - 0.03 * d)
        return best

    def guided_heading(self, x, y):
        """Preferred tank heading for launching the missile at the current target."""
        b = self.b
        maze = b.maze
        e = b.target
        if e is None:
            return None
        if b.geo.ray_free(x, y, e.x, e.y, 3.0):
            return atan2(e.y - y, e.x - x)
        c = maze.cell_of(x, y)
        path = maze.path_cells(c, e.cell, 2)
        if not path:
            return None
        ccx, ccy = maze.centers[c]
        nx, ny = maze.centers[path[0]]
        return atan2(ny - ccy, nx - ccx)

    def guided_turn(self, gp):
        b = self.b
        cfg = b.cfg
        maze = b.maze
        geo = b.geo
        try:
            x = float(gp["x"])
            y = float(gp["y"])
            ang = gp.get("angle")
            if ang is None:
                a = atan2(float(gp.get("vy", 0.0) or 0.0), float(gp.get("vx", 0.0) or 0.0))
            else:
                a = float(ang)
        except Exception:
            return 0
        if not b.enemies:
            return 0
        cm = maze.cell_of(x, y)
        best = None
        bs = INF
        for e in b.enemies:
            d = maze.dist[e.cell][cm]
            sc = d * 80.0 + hypot(e.x - x, e.y - y) * 0.25 + (400.0 if e.shield > 30 else 0.0)
            if self.g_target is not None and e.id == self.g_target:
                sc -= 60.0
            if sc < bs:
                bs = sc
                best = e
        e = best
        self.g_target = e.id
        cells = maze.path_cells(cm, e.cell, 8)
        wps = [maze.centers[c] for c in cells if c != e.cell]
        wps.append(None)  # final waypoint: the target itself
        start = len(wps) - 1
        for i in range(min(len(wps), 5) - 1, -1, -1):
            p = wps[i]
            if p is None:
                p = (e.x, e.y)
            if geo.ray_free(x, y, p[0], p[1], 3.0):
                start = i
                break
        else:
            start = 0
        best_t = 0
        best_s = -INF
        for t1 in (0, -1, 1):
            sc = self._missile_roll(x, y, a, t1, wps, start, e, 42)
            if sc > best_s + 1e-9:
                best_s = sc
                best_t = t1
        return best_t

    def _missile_roll(self, x, y, a, t1, wps, idx, e, K):
        b = self.b
        cfg = b.cfg
        geo = b.geo
        mg = geo.missile_grid
        W = geo.gw
        Hh = geo.gh
        sp = cfg.g_sp
        mt = cfg.g_turn
        path = e.models[-1][1] if e.models else [(e.x, e.y)]
        np_ = len(path)
        hit2 = (cfg.b_r + cfg.tank_r - 0.5) ** 2
        ex, ey = e.x, e.y
        for k in range(1, K + 1):
            if k < np_:
                ex, ey = path[k]
            else:
                ex, ey = path[-1]
            if k == 1:
                tn = t1
            else:
                wp = wps[idx] if idx < len(wps) else None
                if wp is None:
                    tx, ty = ex, ey
                else:
                    tx, ty = wp
                dd = wrap(atan2(ty - y, tx - x) - a)
                tn = 1 if dd > mt * 0.5 else (-1 if dd < -mt * 0.5 else 0)
            a += tn * mt
            x += cos(a) * sp
            y += sin(a) * sp
            if x < 0.0 or y < 0.0 or x >= W or y >= Hh or mg[int(y) * W + int(x)]:
                return -2000.0 + 10.0 * k - b.maze.pot(e.cell, x, y, ex, ey)
            if (x - ex) ** 2 + (y - ey) ** 2 < hit2:
                return 1000.0 - k
            if idx < len(wps) - 1:
                wp = wps[idx]
                if wp is not None and (x - wp[0]) ** 2 + (y - wp[1]) ** 2 < 576.0:
                    idx += 1
        return -b.maze.pot(e.cell, x, y, ex, ey)


# ---------------------------------------------------------------------------
# Section 12. Brain: strategy + per-tick integration
# ---------------------------------------------------------------------------
BOX_VALUE = {"laser": 1.0, "guided": 0.85, "burst": 0.8, "shield": 0.7}


class Brain:
    PLAN_T = 0.013
    FIRE_T = 0.021
    SCAN_T = 0.027

    def __init__(self, init):
        t_start = perf()
        self.self_id = init.get("self_id")
        arena = init.get("arena") or {}
        self.cfg = Cfg(init.get("rules") or {})
        seed = init.get("bot_seed", 0)
        try:
            self.rng = Random(int(seed))
        except Exception:
            self.rng = Random(0)
        self.geo = Geo(arena)
        self.maze = MazeGraph(self.geo, arena.get("cell_size", 80))
        self.world = World(self)
        self.book = ProjBook(self)
        self.planner = Planner(self)
        self.gunner = Gunner(self)
        self.items = ItemPilot(self)
        self.tick = 0
        self.time_left = self.cfg.round_ticks
        self.enemies = []
        self.enemy_missiles = []
        self.boxes = []
        self.target = None
        self.goal = None
        self.goal_tick = -999
        self.goal_target = None
        self.nav_pt = None
        self.aggr = 0.35
        self.w_nav = 1.0
        self.hold_cache = {}
        self.hold_tick = -1
        self.pos_hist = []
        self.unstick_until = -1
        self.unstick_goal = None
        self.ema = 0.012
        self.scale = 1.0
        self.item = None
        self.item_since = 0
        self.ammo = self.cfg.mag
        self.shield_ticks = 0
        self.guided_alive = False
        # Precompute cell line-of-sight within the boot budget.
        maze = self.maze
        n = maze.n
        stop = False
        for i in range(n):
            if stop:
                break
            for j in range(i + 1, n):
                maze.los(i, j)
            if perf() - t_start > 0.6:
                stop = True

    # -- helpers --------------------------------------------------------------
    def predict(self, x, y, a, move, turn, n):
        g = self.geo.tank_grid
        W = self.geo.gw
        H = self.geo.gh
        cfg = self.cfg
        step = (cfg.fwd if move > 0 else cfg.rev) * move
        dt = cfg.turn * turn
        out = [(x, y)]
        c = cos(a)
        s = sin(a)
        ct = st = 0.0
        if turn:
            ct = cos(dt)
            st = sin(dt)
        stuck = False
        for _ in range(n):
            if turn:
                c, s = c * ct - s * st, s * ct + c * st
            if step and not stuck:
                nx = x + c * step
                ny = y + s * step
                if 0.0 <= nx < W and 0.0 <= ny < H and not g[int(ny) * W + int(nx)]:
                    x = nx
                    y = ny
                elif not turn:
                    stuck = True
            out.append((x, y))
        return out

    def hold_paths(self, x, y, a, n):
        if self.hold_tick != self.tick:
            self.hold_cache = {}
            self.hold_tick = self.tick
        key = (int(x * 4), int(y * 4), int(a * 100), n)
        r = self.hold_cache.get(key)
        if r is None:
            r = [self.predict(x, y, a, m, t, n) for (m, t) in PRIMS]
            self.hold_cache[key] = r
        return r

    def post_move(self, x, y, a, move, turn):
        cfg = self.cfg
        a2 = (a + turn * cfg.turn) % TAU
        sp = (cfg.fwd if move >= 0 else cfg.rev) * move
        if sp == 0:
            return (x, y, a2)
        dx = cos(a2) * sp
        dy = sin(a2) * sp
        h = self.geo.sweep(x, y, dx, dy, cfg.tank_r)
        f = h[0] if h is not None else 1.0
        return (x + dx * f, y + dy * f, a2)

    # -- threats -----------------------------------------------------------------
    def build_threats(self, x, y, det_frags, own_det):
        cfg = self.cfg
        H = self.planner.H
        thr = Threats(H)
        reach = cfg.reach
        tick = self.tick
        me = self.self_id
        HM = HARD_MARGIN
        missiles = []
        for ent in self.book.entries:
            kind = ent.kind
            if kind == "guided":
                if ent.owner != me:
                    missiles.append((ent.x, ent.y, ent.angle))
                continue
            if ent.traj is None:
                continue
            off = tick - ent.t0
            mine = ent.owner == me
            smp = ent.traj.samples(off, H)
            if kind == "burst":
                add_hard_samples(thr, smp, 0, cfg.burst_r + cfg.tank_r + HM, mine, x, y, reach)
                if not (mine and own_det):
                    Rf = cfg.frag_r + cfg.tank_r + HM
                    for (start, ft) in self.book.auto_frags(ent):
                        rel = start - off
                        if rel < 0 or rel > H:
                            continue
                        fs = ft.samples(0, H - rel)
                        add_hard_samples(thr, fs, rel, Rf, False, x, y, reach)
                if not mine:
                    for k in range(1, min(len(smp), H + 1), 2):
                        thr.zone[k].append((smp[k][0], smp[k][1], 95.0, 14.0))
            elif kind == "frag":
                add_hard_samples(thr, smp, 0, cfg.frag_r + cfg.tank_r + HM, False, x, y, reach)
            else:
                add_hard_samples(thr, smp, 0, cfg.b_r + cfg.tank_r + HM, mine, x, y, reach)
        for ft in det_frags:
            fs = ft.samples(0, H)
            add_hard_samples(thr, fs, 0, cfg.frag_r + cfg.tank_r + HM, False, x, y, reach)
        thr.missiles = tuple(missiles)
        self.add_virtual(thr, x, y)
        return thr

    def add_virtual(self, thr, x, y):
        cfg = self.cfg
        geo = self.geo
        R = cfg.b_r + cfg.tank_r + 2.0
        for e in self.enemies:
            if not e.can_shoot():
                continue
            if e.item == "laser":
                self.add_laser_soft(thr, e, x, y)
                continue
            d = hypot(e.x - x, e.y - y)
            if d > 700.0:
                continue
            self._virtual_shot(thr, e.x, e.y, e.a + e.turn * cfg.turn, 0, 9.0, R, x, y)
            if d < 450.0 and geo.ray_free(e.x, e.y, x, y, cfg.b_r):
                ang = atan2(y - e.y, x - e.x)
                tf = int(abs(wrap(ang - e.a)) / cfg.turn) + 1
                if tf <= 30:
                    self._virtual_shot(thr, e.x, e.y, ang, tf, 14.0, R, x, y)

    def _virtual_shot(self, thr, ex, ey, a, tstart, w, R, x, y):
        cfg = self.cfg
        H = thr.H
        if tstart >= H:
            return
        c = cos(a)
        s = sin(a)
        mx = ex + c * cfg.muzzle
        my = ey + s * cfg.muzzle
        if self.geo.contains(mx, my, cfg.b_r):
            return
        tr = trace(self.geo, mx, my, c * cfg.b_sp, s * cfg.b_sp, cfg.b_r, 0, 3, float(H - tstart + 1))
        smp = tr.samples(0, H - tstart)
        add_soft_samples(thr, smp, tstart, R, w, x, y, cfg.reach)

    def add_laser_soft(self, thr, e, x, y):
        cfg = self.cfg
        lim = cfg.reach * thr.H + 30.0
        lim2 = lim * lim
        R2 = (cfg.tank_r + 4.0) ** 2
        for j in (-4, 0, 4):
            a = e.a + j * cfg.turn
            c = cos(a)
            s = sin(a)
            mx = e.x + c * cfg.muzzle
            my = e.y + s * cfg.muzzle
            if self.geo.contains(mx, my, 0.0):
                continue
            tr = trace(self.geo, mx, my, c, s, 0.0, 0, cfg.laser_maxb, self.items.laser_len)
            for leg in tr.legs:
                L = leg[1] - leg[0]
                ax = leg[2]
                ay = leg[3]
                bx = ax + leg[4] * L
                by = ay + leg[5] * L
                if seg_pt_d2(ax, ay, bx, by, x, y) > lim2:
                    continue
                for k in (2, 6, 12, 20, 30, 42):
                    if k <= thr.H:
                        thr.soft[k].append((ax, ay, bx, by, R2, 22.0))

    # -- strategy -----------------------------------------------------------------
    def update_strategy(self, x, y):
        cfg = self.cfg
        n = len(self.enemies)
        elapsed = self.tick / float(cfg.tps)
        tl = self.time_left / float(cfg.tps)
        aggr = 0.30 + 0.45 * clamp((elapsed - 25.0) / 90.0, 0.0, 1.0)
        if n == 1:
            aggr += 0.2
        if self.shield_ticks > 60:
            aggr += 0.25
        if self.item in ("laser", "burst", "guided"):
            aggr += 0.15
        if self.item is None and self.ammo <= 1:
            aggr -= 0.25
        if n >= 3:
            aggr -= 0.08
        if tl < 45.0:
            aggr = max(aggr, 0.9)
        self.aggr = clamp(aggr, 0.05, 1.0)
        self.choose_target(x, y)
        self.choose_goal(x, y)

    def choose_target(self, x, y):
        maze = self.maze
        mc = maze.cell_of(x, y)
        best = None
        bs = INF
        prev = self.target.id if self.target is not None else None
        for e in self.enemies:
            d = maze.dist[e.cell][mc]
            if d >= BIG:
                d = 30
            sc = d + 0.004 * hypot(e.x - x, e.y - y)
            if e.shield > 90:
                sc += 2.5
            if e.ammo <= 0 and e.item is None:
                sc -= 1.5
            for o in self.enemies:
                if o is not e and maze.dist[o.cell][e.cell] <= 3 and maze.los(o.cell, e.cell):
                    sc -= 1.0
                    break
            if e.id == prev:
                sc -= 1.5
            if sc < bs:
                bs = sc
                best = e
        self.target = best

    def choose_goal(self, x, y):
        maze = self.maze
        mc = maze.cell_of(x, y)
        tick = self.tick
        if tick < self.unstick_until and self.unstick_goal is not None:
            c = self.unstick_goal
            self.goal = (c, maze.centers[c][0], maze.centers[c][1], "unstick")
            return
        if not self.enemies:
            self.goal = (mc, x, y, "hold")
            return
        bg = self.box_goal(x, y)
        if bg is not None:
            self.goal = bg
            return
        tid = self.target.id if self.target is not None else None
        if (self.goal is not None and self.goal[3] == "stage" and tick - self.goal_tick < 12
                and self.goal_target == tid):
            return
        self.goal = self.staging(mc)
        self.goal_tick = tick
        self.goal_target = tid

    def box_goal(self, x, y):
        cfg = self.cfg
        if self.item is not None or not cfg.powerups:
            return None
        maze = self.maze
        best = None
        bv = -INF
        for bx in self.boxes:
            try:
                kind = bx.get("kind")
                bxp = float(bx["x"])
                byp = float(bx["y"])
                life = int(bx.get("life_ticks", 0) or 0)
            except Exception:
                continue
            if kind == "shield" and self.shield_ticks > 0:
                continue
            bc = maze.cell_of(bxp, byp)
            my_eta = maze.pot(bc, x, y, bxp, byp) / cfg.fwd + 6.0
            if my_eta > life - 2 or my_eta > 900:
                continue
            en = INF
            for e in self.enemies:
                if e.item is not None:
                    continue
                en = min(en, maze.pot(bc, e.x, e.y, bxp, byp) / cfg.fwd)
            val = BOX_VALUE.get(kind, 0.6)
            ok = my_eta < en - 4.0 or (val >= 0.85 and my_eta < en + 12.0 and self.aggr >= 0.45)
            if not ok:
                continue
            sc = val - my_eta / 600.0
            if sc > bv:
                bv = sc
                best = (bc, bxp, byp, "box")
        return best

    def staging(self, mc):
        maze = self.maze
        T = self.target
        aggr = self.aggr
        D = 1 + int(round(3.0 * (1.0 - aggr)))
        if self.item == "guided" or self.guided_alive:
            D = max(D, 3)
        if self.item == "laser":
            D = min(D, 2)
        others = [e for e in self.enemies if e is not T]
        dme = maze.dist[mc]
        old = self.goal[0] if (self.goal is not None and self.goal[3] == "stage") else None
        mcells = [maze.cell_of(m[0], m[1]) for m in self.enemy_missiles]
        best_c = mc
        best_u = -INF
        for c in range(maze.n):
            dm = dme[c]
            if dm > 7:
                continue
            u = -5.0 * dm
            if T is not None:
                dT = maze.dist[T.cell][c]
                u -= 14.0 * abs(dT - D)
                if maze.los(c, T.cell):
                    u += 18.0 * aggr - 9.0
                if dT == 0:
                    u -= 15.0
            ex = 0.0
            for o in others:
                do = maze.dist[o.cell][c]
                if maze.los(c, o.cell):
                    ex += 1.0 if do <= 6 else 0.5
                if do <= 1:
                    ex += 1.0
            u -= 26.0 * ex
            if maze.deg[c] == 1:
                u -= 22.0
            elif maze.deg[c] >= 3:
                u += 4.0
            for mcl in mcells:
                if maze.dist[mcl][c] <= 2:
                    u -= 20.0
            if c == old:
                u += 6.0
            if u > best_u:
                best_u = u
                best_c = c
        cx, cy = maze.centers[best_c]
        return (best_c, cx, cy, "stage")

    def compute_heading(self, x, y, a, scan_mode):
        if scan_mode is not None:
            ang, v = self.gunner.best(x, y, a)
            th = {"gun": 0.05, "laser": 0.3, "burst": 0.22}.get(scan_mode, 0.1)
            if ang is not None and v >= th:
                return ang, 30.0, v
        if self.item == "guided":
            h = self.items.guided_heading(x, y)
            if h is not None:
                return h, 24.0, 0.0
        best = None
        bd = 650.0
        cfg = self.cfg
        for e in self.enemies:
            d = hypot(e.x - x, e.y - y)
            if d < bd and self.geo.ray_free(x, y, e.x, e.y, cfg.b_r):
                bd = d
                best = e
        if best is not None:
            t = bd / cfg.b_sp
            px = best.x + best.vx / cfg.tps * t * 0.5
            py = best.y + best.vy / cfg.tps * t * 0.5
            return atan2(py - y, px - x), 22.0, 0.0
        T = self.target
        if T is not None:
            maze = self.maze
            c = maze.cell_of(x, y)
            path = maze.path_cells(c, T.cell, 1)
            if path:
                nx, ny = maze.centers[path[0]]
                return atan2(ny - y, nx - x), 5.0, 0.0
        return None, 0.0, 0.0

    def make_intents(self, x, y, a, hd):
        cfg = self.cfg
        TR = cfg.turn
        out = []
        gcell, gx, gy, kind = self.goal
        tx, ty = self.nav_pt
        dgoal = hypot(gx - x, gy - y)
        arrive = 5.0 if kind == "box" else 9.0
        if dgoal > arrive:
            th = atan2(ty - y, tx - x)
            dist = hypot(tx - x, ty - y)
            diff = wrap(th - a)
            rev = abs(diff) > 2.3 or (hd is not None and abs(diff) > pi / 2
                                      and abs(wrap(hd - th)) > 2.0)
            if rev:
                diff = wrap(th + pi - a)
                mdir = -1
            else:
                mdir = 1
            t = turn_toward(diff, TR)
            n1 = int(abs(diff) / TR)
            nm = int(dist / cfg.fwd) + 2
            if abs(diff) < 0.7:
                out.append(([(mdir, t, n1), (mdir, 0, n1 + nm)], 6.0))
            else:
                out.append(([(0, t, n1), (mdir, 0, n1 + nm)], 6.0))
            if abs(diff) < 1.2:
                out.append(([(mdir, t, n1), (mdir, 0, n1 + nm)], 3.0))
        if hd is not None:
            dh = wrap(hd - a)
            t = turn_toward(dh, TR)
            n1 = max(1, int(abs(dh) / TR))
            out.append(([(0, t, n1)], 4.0))
        else:
            out.append(([(0, 0, 48)], 1.0))
        return out

    def make_tactical(self, hd, w_head):
        maze = self.maze
        gcell, gx, gy, kind = self.goal
        pot = maze.pot
        w_nav = self.w_nav
        near = self.geo.near_grid
        W = self.geo.gw
        Hh = self.geo.gh
        cell_of = maze.cell_of
        los = maze.los
        deg = maze.deg
        T = self.target
        ecells = []
        for e in self.enemies:
            w = 1.0
            if T is not None and e is T:
                w = 0.75 - 0.5 * self.aggr
            ecells.append((e.cell, w))
        expo_w = 20.0 if len(self.enemies) > 1 else 12.0
        missiles = self.enemy_missiles

        def tac(x, y, a):
            v = -w_nav * pot(gcell, x, y, gx, gy)
            if hd is not None:
                v -= w_head * abs((a - hd + pi) % TAU - pi)
            c = cell_of(x, y)
            ex = 0.0
            for (ce, w) in ecells:
                if los(c, ce):
                    ex += w
            v -= expo_w * ex
            if 0.0 <= x < W and 0.0 <= y < Hh and near[int(y) * W + int(x)]:
                v -= 5.0
            if deg[c] == 1 and kind != "box":
                v -= 10.0
            for (mx, my, ma) in missiles:
                d = hypot(x - mx, y - my)
                if d < 160.0:
                    v -= (160.0 - d) * 0.25
            return v
        return tac

    # -- triggers -----------------------------------------------------------------
    def fire_threshold(self, mode):
        aggr = self.aggr
        if mode == "gun":
            t = 0.40 - 0.15 * aggr
            if self.ammo >= self.cfg.mag - 1:
                t -= 0.07
            if self.ammo <= 2:
                t += 0.12
            if len(self.enemies) >= 3:
                t += 0.03
            return clamp(t, 0.15, 0.7)
        if mode == "laser":
            held = (self.tick - self.item_since) / float(self.cfg.tps)
            return 0.45 if (held > 15.0 or aggr >= 0.85) else 0.9
        if mode == "burst":
            return 0.42 - 0.1 * aggr
        if mode == "guided":
            return 0.5
        return 1.0

    def trigger_value(self, mode, pose, deep):
        if mode == "gun":
            return self.gunner.fire_value(pose, deep)
        if mode == "laser":
            return max(0.0, self.items.laser_value(pose[0], pose[1], pose[2])[0])
        if mode == "burst":
            return self.items.burst_launch_value(pose[0], pose[1], pose[2])
        if mode == "guided":
            return self.items.guided_launch_ok(pose)
        return 0.0

    def shield_wanted(self, x, y):
        pb = self.planner.best_hit
        if pb is not None and pb <= 6:
            return True
        for (mx, my, ma) in self.enemy_missiles:
            if hypot(mx - x, my - y) < 75.0:
                return True
        for ent in self.book.entries:
            if ent.kind == "burst" and ent.owner != self.self_id and hypot(ent.x - x, ent.y - y) < 80.0:
                return True
        for e in self.enemies:
            d = hypot(e.x - x, e.y - y)
            if (d < 300.0 and e.can_shoot()
                    and abs(wrap(atan2(y - e.y, x - e.x) - e.a)) < 0.35
                    and self.geo.ray_free(e.x, e.y, x, y, self.cfg.b_r)):
                return True
        ang, v = self.gunner.best(x, y, self.me_a)
        if v >= 0.25:
            return True
        if self.aggr >= 0.85 and self.target is not None and hypot(self.target.x - x, self.target.y - y) < 350.0:
            return True
        return False

    # -- main decision --------------------------------------------------------------
    def decide(self, obs, t0):
        cfg = self.cfg
        sc = self.scale
        plan_deadline = t0 + self.PLAN_T * sc
        fire_deadline = t0 + self.FIRE_T * sc
        scan_deadline = t0 + self.SCAN_T * sc
        self.tick = tick = int(obs.get("tick", 0) or 0)
        try:
            self.time_left = int(obs.get("time_left_ticks", 1) or 1)
        except Exception:
            self.time_left = 1
        me = self.world.update(obs)
        if me is None:
            return (0, 0, False, 0)
        x = float(me.get("x", 0.0))
        y = float(me.get("y", 0.0))
        a = float(me.get("angle", 0.0) or 0.0)
        self.me_a = a
        try:
            self.ammo = int(me.get("ammo", 0) or 0)
        except Exception:
            self.ammo = 0
        item = me.get("item")
        if item not in ("laser", "shield", "burst", "guided"):
            item = None
        if item != self.item:
            self.item_since = tick
        self.item = item
        try:
            cd = int(me.get("item_cooldown_ticks", 0) or 0)
            self.shield_ticks = int(me.get("shield_ticks", 0) or 0)
        except Exception:
            cd = 0
            self.shield_ticks = 0
        latched = bool(me.get("fire_latched", False))
        self.boxes = obs.get("boxes") or []
        self.book.update(tick, obs.get("projectiles") or [])
        self.enemies = list(self.world.enemies.values())
        self.enemy_missiles = [(e.x, e.y, e.angle) for e in self.book.entries
                               if e.kind == "guided" and e.owner != self.self_id]
        gp = obs.get("guided_projectile")
        bp = obs.get("burst_projectile")
        if not isinstance(gp, dict):
            gp = None
        if not isinstance(bp, dict):
            bp = None
        self.guided_alive = gp is not None
        self.gunner.prepare()

        # Trigger mode.
        if not self.enemies:
            mode = "none"
        elif gp is not None:
            mode = "none"
        elif bp is not None:
            mode = "detonate"
        elif item is None:
            mode = "gun" if self.ammo > 0 else "wait"
        elif item == "shield":
            mode = "shield" if (cd == 0 and self.shield_ticks == 0) else "wait"
        else:
            mode = item if cd == 0 else "wait"
        if item is None or item == "shield":
            scan_mode = "gun"
        elif item in ("laser", "burst") and bp is None:
            scan_mode = item
        else:
            scan_mode = None
        if not self.enemies:
            scan_mode = None

        # Own burst detonation (decided before planning so frags are dodged).
        det = False
        det_frags = []
        if mode == "detonate" and not latched:
            det, frags = self.items.burst_detonate(bp, x, y, a)
            if det:
                det_frags = frags

        self.update_strategy(x, y)
        gcell, gx, gy, gkind = self.goal
        self.nav_pt = self.maze.lookahead(x, y, gcell, gx, gy)
        hd, w_head, aimv = self.compute_heading(x, y, a, scan_mode)
        self.w_nav = 1.0
        if gkind in ("box", "unstick"):
            self.w_nav = 1.5
        elif aimv >= 0.25:
            self.w_nav = 0.5
        thr = self.build_threats(x, y, det_frags, det)
        tac = self.make_tactical(hd, w_head)
        intents = self.make_intents(x, y, a, hd)
        res = self.planner.run(x, y, a, thr, tac, intents, plan_deadline)
        ranked = sorted(res.items(), key=lambda kv: -kv[1])
        best_p, best_s = ranked[0]
        choice = best_p
        fire = False
        if not latched:
            if mode in ("gun", "laser", "burst", "guided"):
                thv = self.fire_threshold(mode)
                tol = 40.0 + 50.0 * self.aggr
                if best_s < -5000.0:
                    tol = 1e9
                total_best = best_s
                cnt = 0
                for p, s in ranked:
                    if cnt >= 5 or (cnt >= 1 and perf() > fire_deadline):
                        break
                    if s < best_s - tol:
                        break
                    cnt += 1
                    pose = self.post_move(x, y, a, p[0], p[1])
                    v = self.trigger_value(mode, pose, cnt <= 2)
                    if v >= thv:
                        tot = s + 130.0 * v
                        if tot > total_best:
                            total_best = tot
                            choice = p
                            fire = True
            elif mode == "shield":
                fire = self.shield_wanted(x, y)
            elif mode == "detonate":
                fire = det
        mt = 0
        if gp is not None:
            try:
                mt = self.items.guided_turn(gp)
            except Exception:
                mt = 0

        # Aim scan with the leftover budget (used next tick).
        if scan_mode is not None:
            px, py, pa = self.post_move(x, y, a, choice[0], choice[1])
            n_extra = 14 if sc >= 0.8 else 6
            self.gunner.scan(px, py, pa, scan_mode, scan_deadline, n_extra)

        # Stuck detection.
        self.pos_hist.append((x, y))
        if len(self.pos_hist) > 45:
            self.pos_hist.pop(0)
        if len(self.pos_hist) >= 45 and tick >= self.unstick_until:
            x0, y0 = self.pos_hist[0]
            if (hypot(x - x0, y - y0) < 6.0 and gkind in ("stage", "box")
                    and hypot(gx - x, gy - y) > 30.0):
                c = self.maze.cell_of(x, y)
                nbs = self.maze.adj[c]
                if nbs:
                    self.unstick_goal = nbs[self.rng.randrange(len(nbs))]
                    self.unstick_until = tick + 40
                self.pos_hist = []

        dt = perf() - t0
        self.ema = 0.9 * self.ema + 0.1 * dt
        if dt > 0.035:
            self.scale = max(0.45, self.scale * 0.8)
        elif self.ema > 0.026:
            self.scale = max(0.45, self.scale * 0.95)
        elif self.ema < 0.018:
            self.scale = min(1.0, self.scale * 1.02)
        return (choice[0], choice[1], bool(fire), mt)


# ---------------------------------------------------------------------------
# Section 13. Protocol loop (robust; never lets an exception escape)
# ---------------------------------------------------------------------------
def main():
    stdin = sys.stdin
    out = sys.stdout
    line = stdin.readline()
    if not line:
        return
    try:
        init = json.loads(line)
    except Exception:
        init = {}
    brain = None
    try:
        brain = Brain(init if isinstance(init, dict) else {})
    except Exception:
        brain = None
    try:
        gc.collect()
        if hasattr(gc, "freeze"):
            gc.freeze()
        gc.set_threshold(50000, 50, 100)
    except Exception:
        pass
    out.write(json.dumps({"type": "ready", "protocol": 4}) + "\n")
    out.flush()
    failures = 0
    for line in stdin:
        t_recv = perf()
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except Exception:
            continue
        if not isinstance(msg, dict):
            continue
        typ = msg.get("type")
        if typ == "end":
            break
        if typ != "observation":
            continue
        tick = msg.get("tick", 0)
        if type(tick) is not int:
            try:
                tick = int(tick)
            except Exception:
                tick = 0
        act = None
        if brain is not None:
            try:
                act = brain.decide(msg, t_recv)
                failures = 0
            except Exception:
                failures += 1
                act = None
        if act is None:
            act = (0, 0, False, 0)
        move, turn, fire, mt = act
        payload = {
            "type": "action", "tick": tick, "move": tri(move), "turn": tri(turn),
            "fire": bool(fire), "hold_ticks": 1, "missile_move": 0, "missile_turn": tri(mt),
        }
        out.write(json.dumps(payload, separators=(",", ":")) + "\n")
        out.flush()


if __name__ == "__main__":
    main()
