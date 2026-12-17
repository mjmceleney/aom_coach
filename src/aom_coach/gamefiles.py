"""Files read from the installed game's Data.bar, for what replays do not carry: the English text (gametext.py), what
creep (terrain that spreads, such as Gaia's Lush) does to units, and how deep each kind of water is. These are the
current patch's files, which can differ slightly from an older replay's. Without the game there is simply nothing, and
terrain.py treats all water as too deep to walk through.
"""
from __future__ import annotations

import functools
import os
import struct
from pathlib import Path

from .xmldata import parse_gd

_DEFAULT_GAME_DIR = r'C:\Program Files (x86)\Steam\steamapps\common\Age of Mythology Retold\game'
_TERRAIN_UNIT_EFFECTS = 'gameplay\\terrain_unit_effects.xml.XMB'
_WATER_BODIES = 'map_definitions\\water_bodies.xml.XMB'
_CREEP_TARGETS = {'self': 'own units', 'enemy': 'enemy units', 'everyone': 'all units'}
TERRAIN_HOW_TO_READ = ('Standing on the creep changes a unit: speed and maxHP amounts multiply, healRate is hit points '
                       'healed per second, and an amount of 1 for anything else turns it on. From the installed game.')


def data_bar() -> Path:
    """Set AOM_COACH_GAME_DIR if the game is not in the default Steam folder."""
    return Path(os.environ.get('AOM_COACH_GAME_DIR', _DEFAULT_GAME_DIR)) / 'data' / 'Data.bar'


def _lz4_block(src: bytes) -> bytes:
    """Decompress one LZ4 block: runs of literals, each followed by a copy from earlier output."""
    out, i = bytearray(), 0

    def length(n: int) -> int:  # 15 means more bytes follow, each added until one is below 255
        nonlocal i
        if n == 15:
            while True:
                n += src[i]
                i += 1
                if src[i - 1] != 255:
                    break
        return n

    while i < len(src):
        token = src[i]
        i += 1
        literals = length(token >> 4)
        out += src[i:i + literals]
        i += literals
        if i >= len(src):  # the last run has no copy
            break
        back = src[i] | src[i + 1] << 8
        i += 2
        for _ in range(length(token & 15) + 4):  # copies can overlap what they write, so byte by byte
            out.append(out[-back])
    return bytes(out)


def read_bar_file(bar: Path, wanted: str) -> bytes | None:
    """One file from a .bar archive (layout in docs/FORMAT.md), decompressed if needed, or None if absent."""
    with bar.open('rb') as f:
        header = f.read(296)
        if header[:4] != b'ESPN':
            return None
        f.seek(struct.unpack_from('<Q', header, 288)[0])
        directory = f.read()
        root_length = struct.unpack_from('<I', directory, 0)[0]
        p = 4 + 2 * root_length
        count = struct.unpack_from('<I', directory, p)[0]
        p += 4
        for _ in range(count):
            offset, unpacked_size, size, _, name_length = struct.unpack_from('<QIIII', directory, p)
            p += 24
            name = directory[p:p + 2 * name_length].decode('utf-16le')
            p += 2 * name_length + 4
            if name == wanted:
                f.seek(offset)
                stored = f.read(size)
                if size == unpacked_size:
                    return stored
                return _lz4_block(stored[16:]) if stored[:4] == b'alz4' else None
    return None


@functools.cache
def terrain_effects() -> list[dict]:
    """What standing on each creep does to units, one entry per change, e.g. Lush: own units heal 1 HP per second."""
    try:
        raw = read_bar_file(data_bar(), _TERRAIN_UNIT_EFFECTS)
        root = parse_gd(raw, 0) if raw else None
    except (OSError, struct.error, ValueError, IndexError):
        return []
    out = []
    for group in root.findall('terrainuniteffect') if root is not None else []:
        creep = group.find('creep')
        for e in group.findall('effect'):
            entry = {'creep': creep.text if creep is not None else None,
                     'affects': _CREEP_TARGETS.get(creep.attrs.get('target'), creep.attrs.get('target')) if creep is not None else None,
                     'change': e.attrs.get('type'), 'amount': float(e.attrs.get('amount') or 0),
                     'unit_types': [t.text for t in e.findall('target') if t.text],
                     'needs_tech': group.findtext('tech')}
            out.append({k: v for k, v in entry.items() if v not in (None, [])})
    return out


@functools.cache
def water_depths() -> dict[str, float]:
    """Each water body's depth by name, e.g. EgyptRiverNileShallow 0.49; empty without the game."""
    try:
        raw = read_bar_file(data_bar(), _WATER_BODIES)
        root = parse_gd(raw, 0) if raw else None
    except (OSError, struct.error, ValueError, IndexError):
        return {}
    return {body.attrs.get('name'): float(body.attrs.get('depth') or 0) for body in root.children} if root is not None else {}
