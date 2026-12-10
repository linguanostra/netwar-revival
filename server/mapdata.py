"""netWAR .map loader and walkability grid (decoded from Netwar.dll, see docs/MAPS.md).

Format of ``Tiles/<name>.map``:
    int32 width, int32 height              (always 128 x 128)
    width*height cells, each uint32 little-endian:
        low 16 bits  = tile graphic index
        high 16 bits = attributes
            bits 0-3   terrain type A
            bits 4-7   terrain type B
            bits 8-10  split shape (0 = all A; 1..7 = diagonal/half split between A and B)

The engine (FUN_00425dd0) maps a pixel position to a terrain type 0..15. A unit then looks
that type up in a per-unit-class 16-entry int table: a negative entry means *blocked*.
Position scale: world coordinate = pixel * 256, wire x/y (0x6B events) = world >> 6,
so 256 wire units == 1 tile when the tile edge is 64 px (to be confirmed with a trace).
"""

from __future__ import annotations

import heapq
import os
import struct
from dataclasses import dataclass, field

MAP_SIZE = 128
WIRE_UNITS_PER_TILE = 256  # assumes 64 px tiles; verify with captured traces

# Terrain tables read from Netwar.dll DGROUP (VA 0x482690.. step 0x20, 16 ints each).
# True => blocked for that unit class.
_B = lambda *blocked: tuple(i in blocked for i in range(16))  # noqa: E731
TERRAIN_BLOCKED = {
    "ground": _B(0, 1, 7, 8),                # 0x4826b0: default for most land units
    "amphibious": _B(0, 8, 9),               # 0x4826d0
    "hover": _B(0, 1, 6, 7, 8, 9, 15),       # 0x482690
    "air_low": _B(0, 1, 8, 9, 10, 11, 12, 15),  # 0x4826f0
    "slow": _B(0, 1, 2, 3, 4, 7, 8, 9, 15),  # 0x482710
}


def find_map_file(tiles_dir: str, name: str) -> str | None:
    """Case-insensitive lookup (game files ship as City_v1.map, server uses city_v1)."""
    want = name.lower() + ".map"
    try:
        for fn in os.listdir(tiles_dir):
            if fn.lower() == want:
                return os.path.join(tiles_dir, fn)
    except OSError:
        pass
    return None


@dataclass
class TileMap:
    name: str
    width: int
    height: int
    tiles: list[int]
    attrs: list[int]

    @classmethod
    def load(cls, path: str) -> "TileMap":
        with open(path, "rb") as f:
            data = f.read()
        w, h = struct.unpack_from("<ii", data, 0)
        if w <= 0 or h <= 0 or len(data) < 8 + w * h * 4:
            raise ValueError(f"bad map file {path}: {w}x{h}, {len(data)} bytes")
        words = struct.unpack_from(f"<{w * h * 2}H", data, 8)
        name = os.path.splitext(os.path.basename(path))[0]
        return cls(name, w, h, list(words[0::2]), list(words[1::2]))

    def terrain_options(self, tx: int, ty: int) -> tuple[int, int, int]:
        """Return (terrain A, terrain B, shape) for a tile."""
        a = self.attrs[ty * self.width + tx]
        return a & 0xF, (a >> 4) & 0xF, (a >> 8) & 7


@dataclass
class NavGrid:
    """Boolean walkability grid for one unit class on one map."""

    width: int
    height: int
    walkable: list[bool]
    unit_class: str = "ground"
    margin: int = 0
    _components: list[int] = field(default_factory=list, repr=False)

    @classmethod
    def build(cls, tm: TileMap, unit_class: str = "ground", margin: int = 0) -> "NavGrid":
        blocked = TERRAIN_BLOCKED[unit_class]
        ok = [True] * (tm.width * tm.height)
        for ty in range(tm.height):
            for tx in range(tm.width):
                a, b, shape = tm.terrain_options(tx, ty)
                bad = blocked[a] or (shape != 0 and blocked[b])
                ok[ty * tm.width + tx] = not bad
        grid = cls(tm.width, tm.height, ok, unit_class, 0)
        if margin > 0:
            grid = grid.eroded(margin)
        grid._label_components()
        return grid

    def eroded(self, r: int) -> "NavGrid":
        out = list(self.walkable)
        for y in range(self.height):
            for x in range(self.width):
                if not self.walkable[y * self.width + x]:
                    continue
                for dy in range(-r, r + 1):
                    for dx in range(-r, r + 1):
                        nx, ny = x + dx, y + dy
                        if 0 <= nx < self.width and 0 <= ny < self.height and not self.walkable[ny * self.width + nx]:
                            out[y * self.width + x] = False
        return NavGrid(self.width, self.height, out, self.unit_class, r)

    def _label_components(self) -> None:
        comp = [-1] * (self.width * self.height)
        n = 0
        for start in range(len(comp)):
            if comp[start] != -1 or not self.walkable[start]:
                continue
            stack = [start]
            comp[start] = n
            while stack:
                i = stack.pop()
                x, y = i % self.width, i // self.width
                for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                    nx, ny = x + dx, y + dy
                    if 0 <= nx < self.width and 0 <= ny < self.height:
                        j = ny * self.width + nx
                        if comp[j] == -1 and self.walkable[j]:
                            comp[j] = n
                            stack.append(j)
            n += 1
        self._components = comp

    def is_walkable(self, tx: int, ty: int) -> bool:
        return 0 <= tx < self.width and 0 <= ty < self.height and self.walkable[ty * self.width + tx]

    def component_of(self, tx: int, ty: int) -> int:
        if not self.is_walkable(tx, ty):
            return -1
        return self._components[ty * self.width + tx]

    def main_component_tiles(self) -> list[tuple[int, int]]:
        """Tiles of the largest connected walkable region (the playable area)."""
        counts: dict[int, int] = {}
        for c in self._components:
            if c >= 0:
                counts[c] = counts.get(c, 0) + 1
        if not counts:
            return []
        best = max(counts, key=counts.get)
        return [(i % self.width, i // self.width) for i, c in enumerate(self._components) if c == best]

    def find_path(self, start: tuple[int, int], goal: tuple[int, int]) -> list[tuple[int, int]] | None:
        """8-connected A* (no corner cutting). Returns tile path including both ends."""
        if not self.is_walkable(*start) or not self.is_walkable(*goal):
            return None
        if self.component_of(*start) != self.component_of(*goal):
            return None
        W = self.width
        open_heap: list[tuple[float, int]] = [(0.0, start[1] * W + start[0])]
        g = {start[1] * W + start[0]: 0.0}
        came: dict[int, int] = {}
        gi = goal[1] * W + goal[0]
        while open_heap:
            _, cur = heapq.heappop(open_heap)
            if cur == gi:
                path = [(cur % W, cur // W)]
                while cur in came:
                    cur = came[cur]
                    path.append((cur % W, cur // W))
                return path[::-1]
            cx, cy = cur % W, cur // W
            for dx in (-1, 0, 1):
                for dy in (-1, 0, 1):
                    if dx == 0 and dy == 0:
                        continue
                    nx, ny = cx + dx, cy + dy
                    if not self.is_walkable(nx, ny):
                        continue
                    if dx and dy and not (self.is_walkable(cx + dx, cy) and self.is_walkable(cx, cy + dy)):
                        continue
                    ni = ny * W + nx
                    ng = g[cur] + (1.4142 if dx and dy else 1.0)
                    if ng < g.get(ni, 1e18):
                        g[ni] = ng
                        came[ni] = cur
                        h = max(abs(goal[0] - nx), abs(goal[1] - ny)) + 0.4142 * min(abs(goal[0] - nx), abs(goal[1] - ny))
                        heapq.heappush(open_heap, (ng + h, ni))
        return None


def wire_to_tile(wx: int, wy: int) -> tuple[int, int]:
    return wx // WIRE_UNITS_PER_TILE, wy // WIRE_UNITS_PER_TILE


def tile_to_wire_center(tx: int, ty: int) -> tuple[int, int]:
    h = WIRE_UNITS_PER_TILE // 2
    return tx * WIRE_UNITS_PER_TILE + h, ty * WIRE_UNITS_PER_TILE + h


def discover_tiles_dir(explicit: str | None = None) -> str | None:
    """Find the game's Tiles directory: explicit arg, $NETWAR_GAME_DIR, or the launcher data dir."""
    cands = []
    if explicit:
        cands.append(explicit)
    env = os.environ.get("NETWAR_GAME_DIR")
    if env:
        cands.append(env)
    home = os.path.expanduser("~")
    cands += [
        os.path.join(home, "Library", "Application Support", "netWAR-Revival", "game"),
        os.path.join(home, ".local", "share", "netWAR-Revival", "game"),
    ]
    for c in cands:
        for sub in (os.path.join(c, "Tiles"), c):
            if os.path.isdir(sub) and find_map_file(sub, "city_v1"):
                return sub
    return None
