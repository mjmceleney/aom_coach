"""Outer .mythrec container: a small header, a zlib stream, then the raw command stream.

Layout (all little-endian):
    0x00   u32   format version (7)
    0x04   "RG"  magic
    0x17   u32   approximate turn count
    0x1b   u32   compressed payload size
    ...          "l33t" marker, u32 decompressed size, zlib stream
                 -> decompressed: the starting game snapshot ("BG" chunk tree)
    after zlib   uncompressed lockstep command stream
"""
from __future__ import annotations

import struct
import zlib
from dataclasses import dataclass
from pathlib import Path


class ReplayFormatError(ValueError):
    pass


@dataclass(frozen=True)
class RawReplay:
    path: Path
    version: int
    turn_count_hint: int
    snapshot: bytes   # decompressed starting game state
    stream: bytes     # command stream (turns + sync checksums)


def read_mythrec(path: str | Path) -> RawReplay:
    path = Path(path)
    data = path.read_bytes()
    if len(data) < 300 or data[4:6] != b'RG':
        raise ReplayFormatError(f'{path.name}: not a .mythrec replay (or still being recorded)')
    version = struct.unpack_from('<I', data, 0)[0]
    turn_hint = struct.unpack_from('<I', data, 0x17)[0]
    marker = data.find(b'l33t')
    if marker < 0:
        raise ReplayFormatError(f'{path.name}: missing l33t compression marker')
    try:
        expected = struct.unpack_from('<I', data, marker + 4)[0]
        dec = zlib.decompressobj()
        snapshot = dec.decompress(data[marker + 8:])
    except (struct.error, zlib.error) as e:
        raise ReplayFormatError(f'{path.name}: corrupt replay container ({e})') from e
    if len(snapshot) != expected:
        raise ReplayFormatError(f'{path.name}: snapshot size {len(snapshot)} != declared {expected}')
    return RawReplay(path, version, turn_hint, snapshot, dec.unused_data)
