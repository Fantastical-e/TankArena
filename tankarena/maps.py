from dataclasses import dataclass
from hashlib import blake2b
from math import pi
from random import Random

from tankarena_geometry import Walls

from .rules import CELL_SIZE, WALL_WIDTH

PLAYER_COUNTS = (2, 3, 4, 5, 6)
MAP_SIZE = (14, 8)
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

    def passages(self):
        geometry = Walls(self.walls, WALL_WIDTH)
        neighbors = [[] for _ in range(self.columns * self.rows)]
        for a, b in grid_edges(self.columns, self.rows):
            if geometry.clear(*self.center(a), *self.center(b)):
                neighbors[a].append(b)
                neighbors[b].append(a)
        return neighbors


def make_map(seed, players):
    if players not in PLAYER_COUNTS:
        raise ValueError("a map supports 2 to 6 tanks")
    cols, rows = MAP_SIZE
    for attempt in range(80):
        maze_rng = Random(derive_seed(seed, f"maze:{attempt}"))
        spawn_rng = Random(derive_seed(seed, f"spawn:{attempt}"))
        edges, closed = carve(cols, rows, maze_rng)
        walls = wall_segments(cols, rows, closed)
        spawns = pick_spawns(cols, rows, edges, walls, spawn_rng, players)
        if spawns is not None:
            return ArenaMap(cols, rows, walls, spawns[:players])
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


def pick_spawns(cols, rows, neighbors, walls, rng, players=4):
    centers = [((cell % cols + 0.5) * CELL_SIZE, (cell // cols + 0.5) * CELL_SIZE)
               for cell in range(cols * rows)]
    sectors = [[] for _ in range(4)]
    for cell, (x, y) in enumerate(centers):
        if len(neighbors[cell]) >= 2:
            sectors[spawn_sector(x, y, cols * CELL_SIZE, rows * CELL_SIZE)].append(cell)
    rng.shuffle(sectors)
    for sector in sectors:
        rng.shuffle(sector)
    geometry = Walls(walls, WALL_WIDTH)

    def choose(selected):
        if len(selected) == len(sectors):
            return selected
        for cell in sectors[len(selected)]:
            point = centers[cell]
            if all(spawn_separated(point, centers[other])
                   and not geometry.clear(*point, *centers[other]) for other in selected):
                found = choose((*selected, cell))
                if found is not None:
                    return found
        return None

    selected = choose(())
    if selected is None:
        return None
    if players > 4:
        extras = [cell for cell in range(cols * rows) if len(neighbors[cell]) >= 2 and cell not in selected]
        rng.shuffle(extras)
        while len(selected) < players:
            chosen = next(
                (cell for cell in extras if cell not in selected and all(
                    spawn_separated(centers[cell], centers[other])
                    and not geometry.clear(*centers[cell], *centers[other]) for other in selected
                )),
                None,
            )
            if chosen is None:
                return None
            selected = (*selected, chosen)
    return tuple((*centers[cell], heading(cell, rng.choice(neighbors[cell]), cols))
                 for cell in selected)


def spawn_separated(a, b):
    dx, dy = a[0] - b[0], a[1] - b[1]
    return dx * dx + dy * dy >= (2 * CELL_SIZE) ** 2


def spawn_sector(x, y, width, height):
    return 2 * int(y >= height / 2) + int(x >= width / 2)


def heading(cell, neighbor, cols):
    return {1: 0.0, cols: pi / 2, -1: pi, -cols: 3 * pi / 2}[neighbor - cell]
