"""Compiled-XML game data embedded in the replay snapshot.

The snapshot's "GM"/"GD" chunk contains one "gd" chunk per game data file
(proto units, techs, civs, ...). Each holds an "XR" header, a table of element
names, a table of attribute names and a tree of "XN" nodes:

    "XN" u32 len | str text | u32 element_index | u32 line | u32 n_attrs
         | n_attrs * (u32 attr_index, str value) | u32 n_children | children

Strings are u32 character count followed by UTF-16LE.
Because every replay embeds its own copy, IDs always resolve against the game
version that recorded it.
"""
from __future__ import annotations

import struct
from dataclasses import dataclass, field


@dataclass
class XNode:
    tag: str
    text: str
    attrs: dict[str, str]
    children: list['XNode'] = field(default_factory=list)

    def find(self, tag: str) -> 'XNode | None':
        return next((c for c in self.children if c.tag == tag), None)

    def findall(self, tag: str) -> list['XNode']:
        return [c for c in self.children if c.tag == tag]

    def findtext(self, tag: str, default: str | None = None) -> str | None:
        c = self.find(tag)
        return c.text if c is not None else default


def _str(d: bytes, p: int) -> tuple[str, int]:
    n = struct.unpack_from('<I', d, p)[0]
    return d[p + 4:p + 4 + 2 * n].decode('utf-16le', 'replace'), p + 4 + 2 * n


def _strtable(d: bytes, p: int) -> tuple[list[str], int]:
    n = struct.unpack_from('<I', d, p)[0]
    p += 4
    out = []
    for _ in range(n):
        s, p = _str(d, p)
        out.append(s)
    return out, p


def _parse_node(d: bytes, p: int, el: list[str], at: list[str]) -> tuple[XNode, int]:
    if d[p:p + 2] != b'XN':
        raise ValueError(f'expected XN node at {p}')
    end = p + 6 + struct.unpack_from('<I', d, p + 2)[0]
    text, q = _str(d, p + 6)
    name, _line, nattr = struct.unpack_from('<III', d, q)
    q += 12
    attrs = {}
    for _ in range(nattr):
        a = struct.unpack_from('<I', d, q)[0]
        v, q = _str(d, q + 4)
        attrs[at[a]] = v
    nch = struct.unpack_from('<I', d, q)[0]
    q += 4
    node = XNode(el[name], text, attrs)
    for _ in range(nch):
        child, q = _parse_node(d, q, el, at)
        node.children.append(child)
    return node, end


def gd_chunk_offsets(snapshot: bytes) -> list[int]:
    """Offsets of each 'gd' data-file chunk inside the GD chunk."""
    gm = snapshot.find(b'GM', 0, 400_000)
    gd = snapshot.find(b'GD', gm)
    if gm < 0 or gd < 0:
        raise ValueError('game data (GM/GD) chunk not found')
    end = gd + 6 + struct.unpack_from('<I', snapshot, gd + 2)[0]
    p, out = gd + 6, []
    while p < end:
        if snapshot[p:p + 2] != b'gd':
            p += 1
            continue
        out.append(p)
        p += 6 + struct.unpack_from('<I', snapshot, p + 2)[0]
    return out


def gd_root_tag(snapshot: bytes, offset: int) -> str:
    """Root element name of a 'gd' chunk, without parsing the whole tree."""
    end = offset + 6 + struct.unpack_from('<I', snapshot, offset + 2)[0]
    xr = snapshot.find(b'XR', offset, end)
    if xr < 0:
        raise ValueError('gd chunk missing XR header')
    el, p = _strtable(snapshot, xr + 10)
    _at, p = _strtable(snapshot, p)
    x = snapshot.find(b'XN', p, end)
    if x < 0:
        raise ValueError('gd chunk missing XN root')
    _text, q = _str(snapshot, x + 6)
    return el[struct.unpack_from('<I', snapshot, q)[0]]


def gd_offsets_by_tag(snapshot: bytes) -> dict[str, int]:
    out = {}
    for o in gd_chunk_offsets(snapshot):
        try:
            out.setdefault(gd_root_tag(snapshot, o), o)
        except (struct.error, IndexError, ValueError):
            continue
    return out


def parse_gd(snapshot: bytes, offset: int) -> XNode:
    """Parse one 'gd' chunk into its root XNode."""
    end = offset + 6 + struct.unpack_from('<I', snapshot, offset + 2)[0]
    xr = snapshot.find(b'XR', offset, end)
    if xr < 0:
        raise ValueError('gd chunk missing XR header')
    el, p = _strtable(snapshot, xr + 10)
    at, p = _strtable(snapshot, p)
    xn = snapshot.find(b'XN', p, end)
    if xn < 0:
        raise ValueError('gd chunk missing XN root')
    root, _ = _parse_node(snapshot, xn, el, at)
    return root
