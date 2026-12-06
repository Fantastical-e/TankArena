from collections import deque
from dataclasses import dataclass
from hashlib import blake2b
from math import ceil, pi
from random import Random

from .geometry import Walls
from .rules import CELL_SIZE, WALL_WIDTH

MAP_SIZES = {2: (10, 6), 3: (12, 7), 4: (14, 8)}


def derive_seed(seed, label):
    raw = f"{seed}:{label}".encode("utf-8")
    return int.from_bytes(blake2b(raw, digest_size=8).digest(), "big")


@dataclass(frozen=True)
class ArenaMap:
    columns: int
    rows: int
    walls: tuple
    spawns: tuple

    @property
    def width(self):
        return self.columns * CELL_SIZE

    @property
    def height(self):
        return self.rows * CELL_SIZE

    def public(self):
        return {
            "width": self.width, "height": self.height, "cell_size": CELL_SIZE,
            "wall_width": WALL_WIDTH, "walls": self.walls,
        }


def make_map(seed, players):
    if players not in MAP_SIZES:
        raise ValueError("a map supports 2 to 4 tanks")
    cols, rows = MAP_SIZES[players]
    for attempt in range(80):
        maze_rng = Random(derive_seed(seed, f"maze:{attempt}"))
        spawn_rng = Random(derive_seed(seed, f"spawn:{attempt}"))
        edges, closed = carve(cols, rows, maze_rng)
        walls = wall_segments(cols, rows, closed)
        spawns = pick_spawns(cols, rows, edges, walls, players, spawn_rng)
        if spawns is not None:
            return ArenaMap(cols, rows, walls, spawns)
    raise ValueError("could not generate a map with valid spawns for this roster")


def carve(cols, rows, rng):
    total = cols * rows
    all_edges = []
    for cell in range(total):
        x, y = cell % cols, cell // cols
        if x + 1 < cols:
            all_edges.append((cell, cell + 1))
        if y + 1 < rows:
            all_edges.append((cell, cell + cols))
    rng.shuffle(all_edges)
    parents = list(range(total))

    def root(cell):
        while cell != parents[cell]:
            parents[cell] = parents[parents[cell]]
            cell = parents[cell]
        return cell

    neighbors = [[] for _ in range(total)]
    closed = []
    for a, b in all_edges:
        parent_a, parent_b = root(a), root(b)
        if parent_a != parent_b:
            parents[parent_b] = parent_a
            neighbors[a].append(b)
            neighbors[b].append(a)
        else:
            closed.append((a, b))
    # Open additional edges so an escape need not retrace the approach.
    doors = ceil(len(closed) * 0.4)
    for a, b in closed[:doors]:
        neighbors[a].append(b)
        neighbors[b].append(a)
    return neighbors, closed[doors:]


def wall_segments(cols, rows, closed):
    width, height = cols * CELL_SIZE, rows * CELL_SIZE
    walls = [(0, 0, width, 0), (width, 0, width, height),
             (0, height, width, height), (0, 0, 0, height)]
    for a, b in sorted(closed):
        x, y = (a % cols) * CELL_SIZE, (a // cols) * CELL_SIZE
        if b == a + 1:
            walls.append((x + CELL_SIZE, y, x + CELL_SIZE, y + CELL_SIZE))
        else:
            walls.append((x, y + CELL_SIZE, x + CELL_SIZE, y + CELL_SIZE))
    return tuple(walls)


def distances(neighbors, start):
    result = [-1] * len(neighbors)
    result[start] = 0
    queue = deque([start])
    while queue:
        cell = queue.popleft()
        for neighbor in neighbors[cell]:
            if result[neighbor] == -1:
                result[neighbor] = result[cell] + 1
                queue.append(neighbor)
    return result


def pick_spawns(cols, rows, neighbors, walls, players, rng):
    centers = [((cell % cols + 0.5) * CELL_SIZE, (cell // cols + 0.5) * CELL_SIZE)
               for cell in range(cols * rows)]
    quadrants = [(x >= cols * CELL_SIZE / 2, y >= rows * CELL_SIZE / 2) for x, y in centers]
    order = [cell for cell, exits in enumerate(neighbors) if len(exits) >= 2]
    rng.shuffle(order)
    geometry = Walls(walls, WALL_WIDTH)
    max_route = cols + rows - 2
    cache = {}
    for start in order[:min(len(order), 16)]:
        selected = [start]
        candidates = order.copy()
        nearest = [float("inf")] * len(centers)
        while len(selected) < players:
            source = selected[-1]
            if source not in cache:
                cache[source] = distances(neighbors, source)
            steps = cache[source]
            candidates = [cell for cell in candidates
                          if 3 <= steps[cell] <= max_route
                          and (players < 4 or quadrants[cell] != quadrants[source])
                          and spawn_separated(centers[source], centers[cell])
                          and not geometry.clear(*centers[source], *centers[cell])]
            if not candidates:
                break
            for cell in candidates:
                nearest[cell] = min(nearest[cell], steps[cell])
            selected.append(max(candidates, key=nearest.__getitem__))
        if len(selected) == players:
            return tuple((*centers[cell], heading(cell, rng.choice(neighbors[cell]), cols))
                         for cell in selected)
    return None


def spawn_separated(a, b):
    dx, dy = a[0] - b[0], a[1] - b[1]
    return dx * dx + dy * dy >= (2 * CELL_SIZE) ** 2


def heading(cell, neighbor, cols):
    return {1: 0.0, cols: pi / 2, -1: pi, -cols: 3 * pi / 2}[neighbor - cell]


def spawn_order(seed, players, round_index):
    order = list(range(players))
    Random(derive_seed(seed, "seat-order")).shuffle(order)
    return tuple(order[(seat + round_index) % players] for seat in range(players))
