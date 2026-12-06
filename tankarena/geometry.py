from math import sqrt

EPS = 1e-8
NUDGE = 1e-6


class Walls:
    """Horizontal and vertical segments with square ends and uniform thickness."""

    def __init__(self, segments, width):
        half = width / 2
        self.rectangles = [
            (min(x1, x2) - half, min(y1, y2) - half,
             max(x1, x2) + half, max(y1, y2) + half)
            for x1, y1, x2, y2 in segments
        ]

    def sweep(self, x, y, dx, dy, radius=0):
        """Earliest time in [0, 1] and the axes blocked at that time."""
        best = None
        flip_x = flip_y = False
        min_x, max_x = sorted((x, x + dx))
        min_y, max_y = sorted((y, y + dy))
        for left, top, right, bottom in self.rectangles:
            left -= radius
            top -= radius
            right += radius
            bottom += radius
            if (min_x > right + EPS or max_x < left - EPS
                    or min_y > bottom + EPS or max_y < top - EPS):
                continue
            if abs(dx) <= EPS and not left + EPS < x < right - EPS:
                continue
            if abs(dy) <= EPS and not top + EPS < y < bottom - EPS:
                continue
            if abs(dx) <= EPS and abs(dy) <= EPS:
                continue
            near_x, far_x = slab(x, dx, left, right)
            near_y, far_y = slab(y, dy, top, bottom)
            enter = max(near_x, near_y)
            leave = min(far_x, far_y)
            if enter < -EPS or enter > 1 + EPS or leave <= enter + EPS:
                continue
            hit_x = abs(enter - near_x) <= EPS
            hit_y = abs(enter - near_y) <= EPS
            if best is None or enter < best - EPS:
                best = enter
                flip_x, flip_y = hit_x, hit_y
            elif abs(enter - best) <= EPS:
                flip_x |= hit_x
                flip_y |= hit_y
        return None if best is None else (max(0.0, min(1.0, best)), flip_x, flip_y)

    def contains(self, x, y, radius=0):
        return any(left - radius + EPS < x < right + radius - EPS
                   and top - radius + EPS < y < bottom + radius - EPS
                   for left, top, right, bottom in self.rectangles)

    def clear(self, x, y, target_x, target_y, radius=0):
        return not (self.contains(x, y, radius)
                    or self.contains(target_x, target_y, radius)
                    or self.sweep(x, y, target_x - x, target_y - y, radius))


def slab(origin, delta, lower, upper):
    if abs(delta) <= EPS:
        return -float("inf"), float("inf")
    if delta < 0:
        lower, upper = upper, lower
    return (lower - origin) / delta, (upper - origin) / delta


def sweep_circle(x, y, dx, dy, cx, cy, radius, *, overlap=True):
    """First time a moving point touches a circle over the supplied segment."""
    ox, oy = x - cx, y - cy
    c = ox * ox + oy * oy - radius * radius
    b = ox * dx + oy * dy
    if c <= EPS:
        return 0.0 if overlap or b < -EPS else None
    a = dx * dx + dy * dy
    if a <= EPS or b >= 0:
        return None
    disc = b * b - a * c
    if disc < 0:
        return None
    t = (-b - sqrt(disc)) / a
    return max(0.0, min(1.0, t)) if -EPS <= t <= 1 + EPS else None
