"""Game setup read from the starting snapshot: build string, map and players."""
from __future__ import annotations

import re
import struct
from dataclasses import dataclass

_UTF16 = re.compile(rb'(?:[\x20-\x7e]\x00){3,}')
_MAP_SETTINGS = re.compile(rb'(?:[\x20-\x7e]\x00){1,60}\.\x00x\x00s\x00/\x00(?:[\x20-\x7e]\x00)+')
_MAP_EXTENSION = '.xs/'.encode('utf-16le')
_MAP_NAME_MAX_BYTES = 120  # the 60 UTF-16 characters _MAP_SETTINGS allows before the extension
# Player block: "BP" chunk, then a "P1" chunk (id, name), "P2" chunk (civ), ...
_PLAYER_BLOCK = re.compile(rb'BP(....)\?\x01\x00\x00P1', re.S)
# AI players carry "<Personality>.personality"; the recording player carries "human_assist".
_PERSONALITY = re.compile(rb'((?:[\x20-\x7e]\x00)+)' + re.escape('.personality'.encode('utf-16le')))
# Entity record in the "J1" world chunk: "H1" chunk, then an "EN" chunk (id, owner, position), then "P1" (proto id, ...).
_ENTITY = re.compile(rb'H1.{4}EN(.{4})', re.S)
# Lobby settings, the "ST" chunk first in "MP": u32, u32 count, then for each a name, an i32 type and a value. Layout
# from ViRb3's aom-replay-tool template (https://github.com/ViRb3/aom-replay-tool, ProfileKeys). Type 10 is a string and
# 3 is 8 bytes of game sync state; the rest are numbers.
_SETTING_FORMATS = {1: '<I', 2: '<i', 4: '<h', 6: '<B'}


@dataclass
class PlayerSetup:
    id: int
    name: str
    civ_id: int
    team: int | None = None
    color: int | None = None
    is_human: bool = False
    is_recorder: bool = False         # the local player whose machine saved the replay
    ai_personality: str | None = None
    profile_id: int | None = None     # the game's (and aomstats') profile id, from the lobby settings


# First option after the player slots in the map launch string.
GAME_MODES = {0: 'standard', 1: 'deathmatch'}


@dataclass
class WorldEntity:
    id: int
    owner: int      # player id; 0 = Mother Nature (trees, mines, settlements, relics, ...)
    proto_id: int
    x: float
    z: float
    y: float = 0.0                                # height, in map units
    facing: tuple[float, float] = (0.0, 1.0)      # the x and z it faces


@dataclass
class GameSetup:
    build: str
    map_name: str
    map_seed: int | None
    players: list[PlayerSetup]
    options: list[int]  # map launch options after the player slots (mostly not yet understood)
    settings: dict[str, int | str]  # lobby settings by name (see read_settings)

    @property
    def game_mode(self) -> str:
        if not self.options:
            return 'unknown'
        return GAME_MODES.get(self.options[0], f'mode_{self.options[0]}')


def _build_string(snapshot: bytes) -> str:
    m = _UTF16.search(snapshot, 0, 400)
    return m.group().decode('utf-16le') if m else ''


def _map_settings(snapshot: bytes) -> tuple[str, int | None, list[tuple[int, int, int]], list[int]]:
    """Random-map launch string: '0/<map>.xs/<seed>/<n>/' + (team, civ, color) per player + options."""
    # the pattern takes about a second to scan a whole snapshot, so start it where it can first match
    extension = snapshot.find(_MAP_EXTENSION)
    m = _MAP_SETTINGS.search(snapshot, max(0, extension - _MAP_NAME_MAX_BYTES)) if extension >= 0 else None
    if not m:
        return '', None, [], []
    parts = m.group().decode('utf-16le').split('/')
    map_name = parts[1].removesuffix('.xs')
    try:
        seed, n = int(parts[2]), int(parts[3])
        nums = [int(x) for x in parts[4:]]
        if len(nums) < 3 * n:
            raise IndexError
        slots = [tuple(nums[i:i + 3]) for i in range(0, 3 * n, 3)]
        return map_name, seed, slots, nums[3 * n:]
    except (ValueError, IndexError):
        return map_name, None, [], []


def _players(snapshot: bytes) -> list[PlayerSetup]:
    out = []
    for m in _PLAYER_BLOCK.finditer(snapshot):
        block_end = m.start() + 6 + struct.unpack_from('<I', m.group(1))[0]
        p = m.end() - 2
        p1_len = struct.unpack_from('<I', snapshot, p + 2)[0]
        pid, _flag, name_len = struct.unpack_from('<IBI', snapshot, p + 6)
        if name_len > 64:
            continue
        name = snapshot[p + 15:p + 15 + 2 * name_len].decode('utf-16le', 'replace')
        q = p + 6 + p1_len
        civ = struct.unpack_from('<I', snapshot, q + 10)[0] if snapshot[q:q + 2] == b'P2' else -1
        is_recorder = snapshot.find('human_assist'.encode('utf-16le'), q, block_end) >= 0
        pm = None if is_recorder else _PERSONALITY.search(snapshot, q, block_end)
        personality = pm.group(1).decode('utf-16le') if pm else None
        out.append(PlayerSetup(pid, name, civ, is_human=personality is None,
                               is_recorder=is_recorder, ai_personality=personality))
    return out


def _chunk(snapshot: bytes, tag: bytes, p: int, end: int) -> tuple[int, int] | None:
    """(start, end) of the first chunk with this tag among the siblings from `p`."""
    while p + 6 <= end:
        size = struct.unpack_from('<I', snapshot, p + 2)[0]
        if snapshot[p:p + 2] == tag:
            return p, p + 6 + size
        p += 6 + size
    return None


def _world_chunk(snapshot: bytes) -> tuple[int, int] | None:
    return _chunk(snapshot, b'J1', 10, len(snapshot))  # BG header, then one u32 before its first child


@dataclass
class TerrainLayers:
    """The terrain at turn 0, read from the "TN" chunk (docs/FORMAT.md). Tile (i, j) covers x from i * tile and z from
    j * tile and is item i * depth + j of each tile layer; corner (i, j) is item i * (depth + 1) + j of `heights`."""
    width: int                 # tiles along x
    depth: int                 # tiles along z
    tile: float                # map units across a tile
    pass_types: bytes          # indexes map_definitions/terrain_types.xml: 0 land, 1 water, 2 underwater, 3 shoreline,
                               # 4 rock and cliffs that nothing can cross, 5 ice
    textures: tuple[int, ...]  # indexes texture_names
    texture_names: list[str]
    water: bytes               # 0xff is land; other values index water_names
    water_names: list[str]     # the game's water bodies (map_definitions/water_bodies.xml), whose depth is in the game files
    heights: tuple[float, ...] # each tile corner's height, in map units


def _names(snapshot: bytes, p: int) -> tuple[list[str], int]:
    """A u32 count, then that many (u32 length, UTF-16 text) names; and where they end."""
    out = []
    for _ in range(struct.unpack_from('<I', snapshot, p)[0]):
        n = struct.unpack_from('<I', snapshot, p + 4)[0]
        out.append(snapshot[p + 8:p + 8 + 2 * n].decode('utf-16le'))
        p += 4 + 2 * n
    return out, p + 4


def read_terrain(snapshot: bytes) -> TerrainLayers | None:
    """The terrain layers, or None if the terrain chunk is not laid out as expected."""
    world = _world_chunk(snapshot)
    terrain = world and _chunk(snapshot, b'TN', world[0] + 10, world[1])  # J1 has 4 bytes before its first child
    layers = terrain and _chunk(snapshot, b'T3', terrain[0] + 7, terrain[1])  # TN has 1 byte before it
    try:
        p, end = layers[0] + 10, layers[1]  # T3 has a u32 version before its first child
        names = _chunk(snapshot, b'TT', p, end)
        q = names[0] + 14  # the names start with a u32 1 and a u32 6, then the one pass type name, then the textures
        texture_names, _ = _names(snapshot, q + 4 + 2 * struct.unpack_from('<I', snapshot, q)[0])
        width, depth, tile = struct.unpack_from('<IIf', snapshot, names[1])
        p, n = names[1] + 16, width * depth

        def layer(tag: bytes, size: int) -> bytes:
            nonlocal p
            found = _chunk(snapshot, tag, p, end)
            p = found[1]
            return snapshot[found[0] + 10:found[0] + 10 + size * n]  # a u32 tile count before the tiles
        textures = struct.unpack(f'<{n}H', layer(b'TS', 2))
        pass_types = layer(b'PT', 1)
        water_info = _chunk(snapshot, b'WI', p, end)
        water_names, _ = _names(snapshot, water_info[0] + 10)  # a u32 before the count
        water = layer(b'WT', 1)
        corners = (width + 1) * (depth + 1)
        if struct.unpack_from('<I', snapshot, p)[0] != corners:
            return None
        heights = struct.unpack_from(f'<{corners}f', snapshot, p + 4)
    except (TypeError, struct.error, UnicodeDecodeError):
        return None
    return TerrainLayers(width, depth, tile, pass_types, textures, texture_names, water, water_names, heights)


def read_world(snapshot: bytes) -> list[WorldEntity]:
    """Every entity placed on the map at turn 0. Empty if the world chunk cannot be found."""
    world = _world_chunk(snapshot)
    if not world:
        return []
    p, end = world
    out = []
    for m in _ENTITY.finditer(snapshot, p, end):
        en_len = struct.unpack_from('<I', m.group(1))[0]
        q = m.end()
        if en_len < 56 or snapshot[q + en_len:q + en_len + 2] != b'P1':
            continue
        eid, _, owner = struct.unpack_from('<3I', snapshot, q)
        x, y, z, fx, _, fz = struct.unpack_from('<6f', snapshot, q + 32)
        proto = struct.unpack_from('<I', snapshot, q + en_len + 6)[0]
        out.append(WorldEntity(eid, owner, proto, x, z, y, (fx, fz)))
    return out


def _utf16(snapshot: bytes, p: int) -> tuple[str, int]:
    """A u32 character count and UTF-16LE text at p: (the text, where it ends)."""
    n = struct.unpack_from('<I', snapshot, p)[0]
    return snapshot[p + 4:p + 4 + 2 * n].decode('utf-16le', 'replace'), p + 4 + 2 * n


def read_settings(snapshot: bytes) -> dict[str, int | str]:
    """The lobby's settings by name: gamespeed, gamemapsize, gameplayer1name, gameplayer1rlinkid (the profile id), ...
    Empty when there are none (single-player games have none)."""
    mp = _chunk(snapshot, b'MP', 10, len(snapshot))
    st = mp and _chunk(snapshot, b'ST', mp[0] + 6, mp[1])
    if not st:
        return {}
    out = {}
    count = struct.unpack_from('<I', snapshot, st[0] + 10)[0]
    p = st[0] + 14
    for _ in range(count):
        name, p = _utf16(snapshot, p)
        kind = struct.unpack_from('<i', snapshot, p)[0]
        p += 4
        if kind == 10:
            out[name], p = _utf16(snapshot, p)
        elif kind == 3:
            out[name] = snapshot[p:p + 8].hex()
            p += 8
        elif fmt := _SETTING_FORMATS.get(kind):
            out[name] = struct.unpack_from(fmt, snapshot, p)[0]
            p += struct.calcsize(fmt)
        else:  # an unknown type: its size, and so everything after it, is unknown
            break
    return out


def read_setup(snapshot: bytes) -> GameSetup:
    map_name, seed, slots, options = _map_settings(snapshot)
    players = _players(snapshot)
    settings = read_settings(snapshot)
    for pl in players:
        if 1 <= pl.id <= len(slots):
            pl.team, _civ, pl.color = slots[pl.id - 1]
        profile_id = str(settings.get(f'gameplayer{pl.id}rlinkid', ''))
        pl.profile_id = int(profile_id) if profile_id.isdigit() else None
    return GameSetup(_build_string(snapshot), map_name, seed, players, options, settings)
