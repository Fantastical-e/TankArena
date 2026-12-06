from collections import deque
from dataclasses import dataclass
from hashlib import blake2b
from math import pi
from random import Random

from .geometry import Walls
from .rules import CELL_SIZE, WALL_WIDTH

MAP_SIZES = {2: (10, 6), 3: (12, 7), 4: (14, 8)}
LOOP_CHANCE = 0.22
CELLS_PER_ROOM = 45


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

    def center(self, cell):
        return ((cell % self.columns + 0.5) * CELL_SIZE, (cell // self.columns + 0.5) * CELL_SIZE)

    def cell_at(self, x, y):
        column = max(0, min(self.columns - 1, int(x // CELL_SIZE)))
        row = max(0, min(self.rows - 1, int(y // CELL_SIZE)))
        return row * self.columns + column

    def passages(self):
        geometry = Walls(self.walls, WALL_WIDTH)
        neighbors = [[] for _ in range(self.columns * self.rows)]
        for a, b in grid_edges(self.columns, self.rows):
            if geometry.clear(*self.center(a), *self.center(b)):
                neighbors[a].append(b)
                neighbors[b].append(a)
        return neighbors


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


def next_map(seed, players, used):
    for attempt in range(80):
        candidate = seed if attempt == 0 else derive_seed(seed, f"another-map:{attempt}")
        arena = make_map(candidate, players)
        if arena.walls not in used:
            used.add(arena.walls)
            return candidate, arena
    raise ValueError("could not find a new map")


def carve(cols, rows, rng):
    total = cols * rows
    all_edges = list(grid_edges(cols, rows))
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
    remaining = set(closed)
    for a, b in closed:
        if rng.random() >= LOOP_CHANCE:
            continue
        if makes_plain(neighbors, a, b) or makes_plain(neighbors, b, a):
            continue
        connect(neighbors, remaining, a, b)
    carve_rooms(cols, rows, neighbors, remaining, rng)
    return neighbors, remaining


def grid_edges(cols, rows):
    for cell in range(cols * rows):
        if cell % cols + 1 < cols:
            yield cell, cell + 1
        if cell // cols + 1 < rows:
            yield cell, cell + cols


def makes_plain(neighbors, a, b):
    return len(neighbors[a]) == 3 and (
        len(neighbors[b]) == 3 or any(len(neighbors[cell]) == 4 for cell in neighbors[a])
    )


def connect(neighbors, remaining, a, b):
    if (a, b) in remaining:
        remaining.remove((a, b))
        neighbors[a].append(b)
        neighbors[b].append(a)


def carve_rooms(cols, rows, neighbors, remaining, rng):
    anchors = [y * cols + x for y in range(rows - 1) for x in range(cols - 1)]
    rng.shuffle(anchors)
    used = set()
    rooms = 0
    for a in anchors:
        b, c, d = a + 1, a + cols, a + cols + 1
        room = {a, b, c, d}
        if used & room or sum(n not in room for cell in room for n in neighbors[cell]) < 2:
            continue
        for start, end in ((a, b), (a, c), (b, d), (c, d)):
            connect(neighbors, remaining, start, end)
        used.update(room)
        rooms += 1
        if rooms >= max(1, round(cols * rows / CELLS_PER_ROOM)):
            break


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
    sectors = [spawn_sector(x, y, cols * CELL_SIZE, rows * CELL_SIZE, players) for x, y in centers]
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
                          and sectors[cell] != sectors[source]
                          and spawn_separated(centers[source], centers[cell])
                          and not geometry.clear(*centers[source], *centers[cell])]
            if not candidates:
                break
            for cell in candidates:
                nearest[cell] = min(nearest[cell], steps[cell])
            selected.append(max(candidates, key=nearest.__getitem__))
        if len(selected) == players:
            return tuple((*centers[cell], heading(cell, rng.choice(neighbors[cell]), cols))
                         for cell in sorted(selected, key=sectors.__getitem__))
    return None


def spawn_separated(a, b):
    dx, dy = a[0] - b[0], a[1] - b[1]
    return dx * dx + dy * dy >= (2 * CELL_SIZE) ** 2


def spawn_sector(x, y, width, height, players):
    if players == 4:
        return 2 * int(y >= height / 2) + int(x >= width / 2)
    return min(players - 1, int(players * x / width))


def heading(cell, neighbor, cols):
    return {1: 0.0, cols: pi / 2, -1: pi, -cols: 3 * pi / 2}[neighbor - cell]


def spawn_order(seed, players, round_index):
    order = list(range(players))
    Random(derive_seed(seed, "seat-order")).shuffle(order)
    return tuple(order[(seat + round_index) % players] for seat in range(players))
