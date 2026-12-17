"""The map, all of it that matters to play: the replay's terrain (cliffs, water, textures and heights), everything that
stands on it over the game (Mother Nature's trees, mines and other objects, then the players' buildings and walls), and
walking routes over it. See docs/DESIGN-map.md.

The map is a grid of terrain tiles. A land unit cannot walk rock, cliffs or water deeper than wading depth from the start
(`base`), nor through what stands on a tile at the time: each Obstacle stands from `start` until `end`, so the grid at
any moment is `blocked(t, ...)`. When something is found to have gone (a tree cut, a building lost), `remove` ends it.
"""
from __future__ import annotations

import heapq
import math
import struct
from collections import defaultdict
from dataclasses import dataclass

from .battlefield import battlefield_for
from .commands import CommandType as T
from .gamefiles import water_depths
from .replay import Replay, cached_on

UNIT_R = 0.5        # a soldier's obstruction radius (0.49 for most infantry): a tile is blocked if one there would overlap
NEAR_FREE = 6       # tiles searched for a free tile when a route starts or ends on a blocked one
DIAGONAL = math.sqrt(2)
LAND_PASS = 0             # terrain_types.xml: PassableLand
BLOCKED_PASS = (1, 2, 4)  # water, underwater and rock can not be walked; land, shoreline and ice can
WADING = (3, 5)           # shoreline and ice can be walked even in deep water
LAND = 0xff               # the water map's value for no water
WADING_DEPTH = 1          # water bodies shallower than this can be walked through (shallows are 0.49, hybrid 0.99)
NOT_SOLID = ('NonCollideable', 'NonSolid')  # flags of objects units walk through (rotting logs, lilies, relics)
KEPT_GRIDS = 16           # grids kept for reuse: route searches at one time ask for the same grid again and again


@dataclass
class Obstacle:
    kind: str                   # 'tree', 'nature' (Mother Nature's other objects), 'building' or 'wall'
    name: str                   # the unit's name, e.g. TreeOak, MineGoldLarge, House; for a wall, its first piece's
    owner: int                  # 0 for Mother Nature
    tiles: list[int]
    start: float
    end: float = math.inf       # when it went: see Terrain.remove
    entity: int | None = None   # the map object's id, when known
    where: tuple[float, float] = (0.0, 0.0)
    pieces: int = 0             # for a wall: its pieces, not counting connectors
    half: float = 0.0           # for a wall: half its length


def _facing(c) -> tuple[float, float]:
    """The way a build order faces: its x and z after the position, or straight along z when the payload is short."""
    if len(c.payload) >= 28:
        dx, _, dz = struct.unpack_from('<3f', c.payload, 16)
        if math.isfinite(dx) and math.isfinite(dz) and (dx or dz):
            return dx, dz
    return 0.0, 1.0


class Terrain:
    """The map for one replay, and routes over it."""

    def __init__(self, replay: Replay):
        self.replay, self.bf = replay, battlefield_for(replay)
        self.layers = layers = replay.terrain
        if layers:
            self.width, self.depth, self.tile_size = layers.width, layers.depth, layers.tile
        else:  # an unreadable terrain chunk: open ground as far as the map's objects go
            self.width = self.depth = max(int(max((max(e.x, e.z) for e in replay.world), default=0) // 2) + 1, 1)
            self.tile_size = 2.0
        depths = water_depths()
        self.water_depths = [depths.get(name, math.inf) for name in layers.water_names] if layers else []
        self.base = bytearray(self.width * self.depth)
        for i in range(len(self.base) if layers else 0):
            kind, body = layers.pass_types[i], layers.water[i]
            deep = body != LAND and self.water_depths[body] >= WADING_DEPTH
            self.base[i] = kind in BLOCKED_PASS or (deep and kind not in WADING)
        self._grids: dict[tuple, bytearray] = {}
        self.obstacles = self._nature() + self._buildings() + self._walls()
        self._by_entity = {o.entity: o for o in self.obstacles if o.entity is not None}
        for c in replay.commands:  # a tree is cut from when an order first names it
            if c.type == T.TASK and (o := self._by_entity.get(c.target_unit)) and o.kind == 'tree':
                self.remove(c.target_unit, c.seconds)

    def remove(self, entity: int, t: float) -> None:
        """The map object was gone from this time on (a tree cut down, a building destroyed)."""
        if (o := self._by_entity.get(entity)) is not None:
            o.end = min(o.end, t)
            self._grids.clear()

    def tile(self, xz) -> int:
        i = min(max(int(xz[0] // self.tile_size), 0), self.width - 1)
        j = min(max(int(xz[1] // self.tile_size), 0), self.depth - 1)
        return i * self.depth + j

    def pass_type(self, xz) -> int:
        """The tile's index in terrain_types.xml (see snapshot.TerrainLayers)."""
        return self.layers.pass_types[self.tile(xz)] if self.layers else LAND_PASS

    def texture(self, xz) -> str | None:
        """The ground texture, e.g. norse\\norse_grass_1. Only on land: water and cliff tiles hold an index into a list
        not found in the replay."""
        if not self.layers or self.pass_type(xz) != LAND_PASS:
            return None
        return self.layers.texture_names[self.layers.textures[self.tile(xz)]]

    def water(self, xz) -> tuple[str, float] | None:
        """The water body there and its depth (inf without the game files), or None on land."""
        body = self.layers.water[self.tile(xz)] if self.layers else LAND
        return None if body == LAND else (self.layers.water_names[body], self.water_depths[body])

    def height(self, xz) -> float:
        """The ground's height, in map units, between the four corners of its tile."""
        if not self.layers:
            return 0.0
        u, v = xz[0] / self.tile_size, xz[1] / self.tile_size
        i, j = min(max(int(u), 0), self.width - 1), min(max(int(v), 0), self.depth - 1)
        fu, fv = min(max(u - i, 0.0), 1.0), min(max(v - j, 0.0), 1.0)
        h, row = self.layers.heights, self.depth + 1
        return ((h[i * row + j] * (1 - fv) + h[i * row + j + 1] * fv) * (1 - fu)
                + (h[(i + 1) * row + j] * (1 - fv) + h[(i + 1) * row + j + 1] * fv) * fu)

    def _footprint(self, xz, facing, rx: float, rz: float) -> list[int]:
        """Tiles whose centre lies within a box of half-sizes rx (across the facing) and rz (along it), grown by UNIT_R."""
        fx, fz = facing
        norm = math.hypot(fx, fz) or 1.0
        fx, fz = fx / norm, fz / norm
        ax, az = fz, -fx  # the long side of a wall runs across its facing
        rx, rz = rx + UNIT_R, rz + UNIT_R
        reach, size = math.hypot(rx, rz), self.tile_size
        out = []
        for i in range(max(int((xz[0] - reach) // size), 0), min(int((xz[0] + reach) // size), self.width - 1) + 1):
            for j in range(max(int((xz[1] - reach) // size), 0), min(int((xz[1] + reach) // size), self.depth - 1) + 1):
                dx, dz = (i + 0.5) * size - xz[0], (j + 0.5) * size - xz[1]
                if abs(dx * ax + dz * az) <= rx and abs(dx * fx + dz * fz) <= rz:
                    out.append(i * self.depth + j)
        return out

    def _radii(self, pr) -> tuple[float, float]:
        node = pr.node
        return (float(node.findtext('obstructionradiusx') or 0), float(node.findtext('obstructionradiusz') or 0)) \
            if node is not None else (0.0, 0.0)

    def _nature(self) -> list[Obstacle]:
        """Mother Nature's objects that units cannot walk through: trees, mines, berry bushes, settlements, ruins. Animals
        move, so they are left out. Only trees are known to go (when cut); a mine or bush that ran out is not known."""
        out = []
        for e in self.replay.world:
            pr = self.replay.data.proto(e.proto_id)
            if e.owner or pr is None or 'Immoveable' not in pr.flags or any(f in pr.flags for f in NOT_SOLID):
                continue
            rx, rz = self._radii(pr)
            if rx or rz:
                facing = (0.0, 1.0) if 'DontRotateObstruction' in pr.flags else e.facing
                out.append(Obstacle('tree' if 'Tree' in pr.unittypes else 'nature', pr.name, 0,
                                    self._footprint((e.x, e.z), facing, rx, rz), 0.0, entity=e.id, where=(e.x, e.z)))
        return out

    def _standing(self) -> dict:
        """(owner, position, ordered at) -> the battlefield's building, for its finish, abandonment and loss."""
        return {(b.owner, b.xz, b.at): b for b in self.bf.buildings}

    def _buildings(self) -> list[Obstacle]:
        """The players' buildings, from their order until lost (abandoned ones never), and the starting ones. Farms can
        be walked over."""
        known, out = self._standing(), []
        for c in self.replay.commands:
            if c.type != T.BUILD or not c.pos or (pr := self.replay.data.proto(c.proto_id)) is None:
                continue
            if 'AbstractWall' in pr.unittypes or 'AbstractFarm' in pr.unittypes:
                continue
            b = known.get((c.player, (c.pos[0], c.pos[2]), c.seconds))
            if b is None or b.abandoned_at is not None:
                continue
            out.append(Obstacle('building', pr.name, c.player, self._footprint(b.xz, _facing(c), *self._radii(pr)),
                                b.at, b.lost_at, b.id, b.xz))
        for e in self.replay.world:  # starting town centers and towers
            if e.owner and (pr := self.replay.data.proto(e.proto_id)) is not None and 'Building' in pr.unittypes:
                lost = next((b.lost_at for b in self.bf.buildings if b.starting and b.id == e.id), math.inf)
                out.append(Obstacle('building', pr.name, e.owner, self._footprint((e.x, e.z), e.facing, *self._radii(pr)),
                                    0.0, lost, e.id, (e.x, e.z)))
        return out

    def _walls(self) -> list[Obstacle]:
        """One obstacle per wall drag (a player's wall orders in one turn): the straight line from its first post to its
        last, standing from when its last piece was finished until a piece of it was lost. A drag with a piece left
        unfinished never closed."""
        known = self._standing()
        drags = defaultdict(list)
        for c in self.replay.commands:
            if c.type in (T.BUILD, T.BUILD_WALL) and c.pos and (pr := self.replay.data.proto(c.proto_id)) is not None \
                    and 'AbstractWall' in pr.unittypes:
                drags[(c.player, c.turn)].append((c, pr))
        out = []
        for (owner, _), orders in drags.items():
            facing = _facing(orders[0][0])
            norm = math.hypot(*facing) or 1.0
            ax, az = facing[1] / norm, -facing[0] / norm
            ends = []
            start, end, pieces = orders[0][0].seconds, math.inf, 0
            for c, pr in orders:
                xz, (rx, _) = (c.pos[0], c.pos[2]), self._radii(pr)
                ends += [(xz[0] - rx * ax, xz[1] - rx * az), (xz[0] + rx * ax, xz[1] + rx * az)]
                if (b := known.get((owner, xz, c.seconds))) is not None:
                    if b.abandoned_at is not None:
                        start = math.inf
                    start, end = max(start, b.ready), min(end, b.lost_at)
                pieces += 'WallConnector' not in pr.name
            a, b = min(ends, key=lambda p: p[0] * ax + p[1] * az), max(ends, key=lambda p: p[0] * ax + p[1] * az)
            mid = ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
            half = math.dist(a, b) / 2
            if start < end:
                out.append(Obstacle('wall', orders[0][1].name, owner, self._footprint(mid, facing, half, 1.0), start, end,
                                    where=mid, pieces=max(pieces, 1), half=half))
        return out

    def blocked(self, t: float, mover: int | None = None, without: tuple[int, ...] = ()) -> bytearray:
        """The grid at a time, 1 where a land unit cannot stand. For a mover's units their own team's walls are left out
        (gates), and so are the walls of the players in `without`. The last few grids are kept, so do not change one."""
        team = self.bf.team
        mover_team = None if mover is None else (team[mover] if team[mover] is not None else ('solo', mover))
        key = (t, mover_team, tuple(sorted(without)))
        if (grid := self._grids.get(key)) is not None:
            return grid
        grid = bytearray(self.base)
        for o in self.obstacles:
            if o.start <= t < o.end and not (o.kind == 'wall' and (o.owner in without or (
                    mover is not None and (o.owner == mover or (team[mover] is not None and team.get(o.owner) == team[mover]))))):
                for i in o.tiles:
                    grid[i] = 1
        if len(self._grids) >= KEPT_GRIDS:
            self._grids.clear()
        self._grids[key] = grid
        return grid

    def walls_standing(self, t: float, owners) -> bool:
        return any(o.kind == 'wall' and o.owner in owners and o.start <= t < o.end for o in self.obstacles)

    def _free(self, grid: bytearray, i: int) -> int | None:
        """The nearest free tile to a tile, within NEAR_FREE."""
        if not grid[i]:
            return i
        x0, z0 = divmod(i, self.depth)
        for r in range(1, NEAR_FREE + 1):
            for x in range(x0 - r, x0 + r + 1):
                for z in (z0 - r, z0 + r) if abs(x - x0) < r else range(z0 - r, z0 + r + 1):
                    if 0 <= x < self.width and 0 <= z < self.depth and not grid[x * self.depth + z]:
                        return x * self.depth + z
        return None

    def route(self, grid: bytearray, a, b, within: float = math.inf) -> tuple[float, set[int]] | None:
        """The shortest walk from a to b in map units, and its tiles (A*); None when there is no way through, or none
        within `within` map units. Units may not step diagonally past a blocked tile: trees touch at the corners, so a
        forest is solid."""
        width, depth = self.width, self.depth
        start, goal = self._free(grid, self.tile(a)), self._free(grid, self.tile(b))
        if start is None or goal is None:
            return None
        limit = within / self.tile_size
        gx, gz = divmod(goal, depth)

        def h(i: int) -> float:
            dx, dz = abs(i // depth - gx), abs(i % depth - gz)
            return max(dx, dz) + (DIAGONAL - 1) * min(dx, dz)
        best, came = {start: 0.0}, {start: None}
        heap = [(h(start), 0.0, start)]
        while heap:
            _, g, i = heapq.heappop(heap)
            if i == goal:
                tiles = set()
                while i is not None:
                    tiles.add(i)
                    i = came[i]
                return g * self.tile_size, tiles
            if g > best[i]:
                continue
            x, z = divmod(i, depth)
            for dx, dz in ((1, 0), (-1, 0), (0, 1), (0, -1), (1, 1), (1, -1), (-1, 1), (-1, -1)):
                nx, nz = x + dx, z + dz
                if not (0 <= nx < width and 0 <= nz < depth) or grid[nx * depth + nz]:
                    continue
                if dx and dz and (grid[nx * depth + z] or grid[x * depth + nz]):
                    continue  # no slipping between corners
                j, ng = nx * depth + nz, g + (DIAGONAL if dx and dz else 1.0)
                if ng < best.get(j, math.inf) and ng + h(j) <= limit:
                    best[j], came[j] = ng, i
                    heapq.heappush(heap, (ng + h(j), ng, j))
        return None

    def extra_walk(self, t: float, mover: int, owners: tuple[int, ...], a, b) -> float | None:
        """How much longer the walk from a to b was for the mover's units with the owners' walls than without, in map
        units: 0 when none of their walls stood, inf when the walls closed every way through, None when there was no
        way without them either. Walls can only make a route longer, so the route with them is only searched when the
        one without crosses one of them, and from b: walls usually ring b, so a search from there that finds no way
        out ends soon instead of covering the rest of the map."""
        if not self.walls_standing(t, owners):
            return 0.0
        free = self.route(self.blocked(t, mover, without=owners), a, b)
        if free is None:
            return None
        mine = {i for o in self.obstacles if o.kind == 'wall' and o.owner in owners and o.start <= t < o.end
                for i in o.tiles}
        d = self.depth
        near = mine | {i + delta for i in mine for delta in (-1, 1, -d, d)}
        if not near & free[1]:
            return 0.0
        walled = self.route(self.blocked(t, mover), b, a)
        return math.inf if walled is None else max(walled[0] - free[0], 0.0)

    def walled_off(self, t: float, mover: int, owners: tuple[int, ...], a, b) -> bool:
        """Whether the owners' walls closed every way from a to b for the mover's units (extra_walk is inf), searching
        only as far as that takes: no walls, or any way through with them, settles it."""
        if not self.walls_standing(t, owners) or self.route(self.blocked(t, mover), b, a):
            return False
        return self.route(self.blocked(t, mover, without=owners), a, b) is not None


def terrain_for(replay: Replay) -> Terrain:
    """The replay's one Terrain, built once."""
    return cached_on(replay, 'terrain', lambda: Terrain(replay))
