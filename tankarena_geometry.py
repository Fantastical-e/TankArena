"""Continuous wall queries shared by the referee and public SDK."""

from dataclasses import dataclass
from math import floor, hypot, sqrt

EPS = 1e-8
_TILE_SIZE = 80
_TILE_MARGIN = 24


@dataclass(frozen=True)
class WallHit:
    fraction: float
    normals: tuple[tuple[float, float], ...]


class Walls:
    """Horizontal and vertical segments with square ends and uniform thickness."""

    def __init__(self, segments, width):
        half = width / 2
        self.rectangles = [
            (min(x1, x2) - half, min(y1, y2) - half,
             max(x1, x2) + half, max(y1, y2) + half)
            for x1, y1, x2, y2 in segments
        ]

        # A short sweep stays in the starting tile plus its 24-unit margin.
        # Store in original order to preserve contact ties at wall intersections.
        self._tiles = {}
        if len(self.rectangles) > 12:
            for rect in self.rectangles:
                left, top, right, bottom = rect
                x0 = floor((left - _TILE_MARGIN) / _TILE_SIZE)
                x1 = floor((right + _TILE_MARGIN) / _TILE_SIZE)
                y0 = floor((top - _TILE_MARGIN) / _TILE_SIZE)
                y1 = floor((bottom + _TILE_MARGIN) / _TILE_SIZE)
                for i in range(x0, x1 + 1):
                    for j in range(y0, y1 + 1):
                        self._tiles.setdefault((i, j), []).append(rect)

    def sweep(self, x, y, dx, dy, radius=0):
        """Find the first contact of a point or disk and its outward wall normals."""
        if dx * dx + dy * dy <= EPS * EPS:
            return None
        best = float("inf")
        normals = []
        rectangles = self.rectangles
        margin = radius + EPS
        if self._tiles and abs(dx) + margin <= _TILE_MARGIN and abs(dy) + margin <= _TILE_MARGIN:
            rectangles = self._tiles.get((floor(x / _TILE_SIZE), floor(y / _TILE_SIZE)), ())
        min_x, max_x = (x, x + dx) if dx >= 0 else (x + dx, x)
        min_y, max_y = (y, y + dy) if dy >= 0 else (y + dy, y)
        for rect in rectangles:
            left, top, right, bottom = rect
            if (min_x > right + radius + EPS or max_x < left - radius - EPS
                    or min_y > bottom + radius + EPS or max_y < top - radius - EPS):
                continue
            candidates = (disk_contacts(x, y, dx, dy, radius, rect) if radius
                          else point_contacts(x, y, dx, dy, rect))
            for fraction, normal in candidates:
                if fraction < best - EPS:
                    best, normals = fraction, [normal]
                elif abs(fraction - best) <= EPS:
                    best = min(best, fraction)
                    if normal not in normals:
                        normals.append(normal)
        return WallHit(max(0.0, min(1.0, best)), tuple(normals)) if normals else None

    def contains(self, x, y, radius=0):
        for left, top, right, bottom in self.rectangles:
            if left + EPS < x < right - EPS and top + EPS < y < bottom - EPS:
                return True
            dx = max(left - x, 0, x - right)
            dy = max(top - y, 0, y - bottom)
            if radius > EPS and dx * dx + dy * dy < (radius - EPS) ** 2:
                return True
        return False

    def clear(self, x, y, target_x, target_y, radius=0):
        return not (self.contains(x, y, radius)
                    or self.contains(target_x, target_y, radius)
                    or self.sweep(x, y, target_x - x, target_y - y, radius))


def slab(origin, delta, lower, upper):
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
    near_x, far_x = slab(x, dx, left, right)
    near_y, far_y = slab(y, dy, top, bottom)
    enter = max(near_x, near_y)
    if not -EPS <= enter <= 1 + EPS or min(far_x, far_y) <= enter + EPS:
        return
    if abs(enter - near_x) <= EPS:
        yield enter, (-1.0 if dx > 0 else 1.0, 0.0)
    if abs(enter - near_y) <= EPS:
        yield enter, (0.0, -1.0 if dy > 0 else 1.0)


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

    # The offset of a square corner is a quarter-circle for a disk of finite radius.
    for cx, sx in ((left, -1), (right, 1)):
        for cy, sy in ((top, -1), (bottom, 1)):
            t = sweep_circle(x, y, dx, dy, cx, cy, radius, overlap=False)
            if t is None:
                continue
            nx, ny = x + t * dx - cx, y + t * dy - cy
            if sx * nx < -EPS or sy * ny < -EPS or nx * dx + ny * dy >= -EPS:
                continue
            length = hypot(nx, ny)
            if length > EPS:
                yield t, (nx / length, ny / length)


def reflect_velocity(vx, vy, normals):
    """Reflect over the contacting faces while preserving speed."""
    nx, ny = normals[0]
    if any(abs(nx * other_y - ny * other_x) > EPS for other_x, other_y in normals[1:]):
        return -vx, -vy
    normal_speed = vx * nx + vy * ny
    return vx - 2 * normal_speed * nx, vy - 2 * normal_speed * ny


def sweep_circle(x, y, dx, dy, cx, cy, radius, *, overlap=True):
    """First time a moving point touches a circle over the supplied segment."""
    ox, oy = x - cx, y - cy
    c = ox * ox + oy * oy - radius * radius
    b = ox * dx + oy * dy
    a = dx * dx + dy * dy
    if c <= EPS:
        # A target just touched at a wall is not hit when the reflected shot moves away.
        return 0.0 if b < -EPS or (overlap and (c < -EPS or a <= EPS * EPS)) else None
    if a <= EPS * EPS or b >= 0:
        return None
    disc = b * b - a * c
    # Near tangency, b² - ac loses precision. Re-evaluate the perpendicular
    # distance and clamp only roundoff at the scale of the input products.
    if abs(disc) <= 1e-12 * (b*b + a*(ox*ox + oy*oy + radius*radius)):
        cross = ox*dy - oy*dx
        limit = radius * sqrt(a)
        gap = limit - abs(cross)
        tol = 2e-15 * (limit + abs(ox*dy) + abs(oy*dx))
        if gap < -tol:
            return None
        disc = 0.0 if gap <= tol else gap * (limit + abs(cross))
    elif disc < 0:
        return None
    t = c / (-b + sqrt(disc))
    return max(0.0, min(1.0, t)) if -EPS <= t <= 1 + EPS else None
