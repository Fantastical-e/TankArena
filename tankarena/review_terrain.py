"""Rebuild archived grid passages without running live collision queries."""
from functools import lru_cache
from json import loads

from .analytics import TerrainTopology, cached_terrain_topology
from .maps import ArenaMap, MAP_SIZE, grid_edges
from .rules import CELL_SIZE, WALL_WIDTH


class _ArchiveGrid(ArenaMap):
    def passages(self):
        # Every line joining adjacent centres crosses one grid edge. Its
        # distance from all other edges is at least half a cell. This holds
        # only for grid-aligned walls narrower than a cell.
        cols, rows = self.columns, self.rows
        blocked = set()
        for wall in self.walls:
            if any(type(v) is not int or v % CELL_SIZE for v in wall):
                return super().passages()
            x, y, u, v = (coord // CELL_SIZE for coord in wall)
            if x == u:
                if 0 < x < cols:
                    for row in range(max(0, min(y, v)), min(rows, max(y, v))):
                        cell = row * cols + x
                        blocked.add((cell - 1, cell))
            elif y == v:
                if 0 < y < rows:
                    for col in range(max(0, min(x, u)), min(cols, max(x, u))):
                        cell = y * cols + col
                        blocked.add((cell - cols, cell))
            else:
                return super().passages()

        neighbors = [[] for _ in range(cols * rows)]
        for a, b in grid_edges(cols, rows):
            if (a, b) not in blocked:
                neighbors[a].append(b)
                neighbors[b].append(a)
        return neighbors


@lru_cache(maxsize=64)
def review_topology(arena_json):
    """Keep the original reader for historical formats and custom arenas."""
    if not arena_json:
        return None
    try:
        data = loads(arena_json)
        cols, rows = MAP_SIZE
        if (isinstance(data, dict) and data.get("walls")
                and data.get("cell_size") == CELL_SIZE and data.get("wall_width") == WALL_WIDTH < CELL_SIZE
                and data.get("width") == cols * CELL_SIZE and data.get("height") == rows * CELL_SIZE
                and data.get("columns", cols) == cols and data.get("rows", rows) == rows):
            return TerrainTopology(_ArchiveGrid(cols, rows, tuple(map(tuple, data["walls"])), ()))
    except (ValueError, TypeError):
        pass
    return cached_terrain_topology(arena_json)
