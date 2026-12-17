"""English names and descriptions. Replays only hold their IDs (STR_POWER_BOLT_LR), so the text comes from the installed
game. It is the current patch's wording, which can differ slightly from an older replay's. Without the game, or if the
archive format changes, there is simply no text; nothing else depends on it.
"""
from __future__ import annotations

import functools
import re
import struct

from .gamefiles import data_bar, read_bar_file

_STRING_TABLE = 'strings\\English\\string_table.txt'
_ENTRY = re.compile(r'ID\s*=\s*"([^"]+)"\s*;\s*Str\s*=\s*"((?:[^"\\]|\\.)*)"')
_MARKUP = re.compile(r'<[^>]*>')
_VALUE_FILLED_BY_GAME = re.compile(r'\$\{\w+\}')  # the numbers are not in the string table
_LINE_BREAKS = re.compile(r'\s*(?:\\n|[\r\n])+\s*')


def _clean(text: str) -> str:
    """Drop what is only for the game's own text renderer: escapes, line breaks, icon tags and value placeholders."""
    text = _MARKUP.sub('', text.replace('\\"', '"'))
    return _LINE_BREAKS.sub(' ', _VALUE_FILLED_BY_GAME.sub('X', text)).strip()


@functools.cache
def strings() -> dict[str, str]:
    """String ID -> English text. Set AOM_COACH_GAME_DIR if the game is not in the default Steam folder."""
    try:
        raw = read_bar_file(data_bar(), _STRING_TABLE)
        return {key: _clean(text) for key, text in _ENTRY.findall(raw.decode('utf-8'))} if raw else {}
    except (OSError, struct.error, ValueError):
        return {}


def display_name(item) -> str:
    """What the game calls a unit, tech or god power ('WalkingBerryBushes' -> 'Walking Woods'); else its internal name."""
    return strings().get(item.node.findtext('displaynameid') or '', item.name) if item.node is not None else item.name


def description(item) -> str | None:
    """A unit's, tech's or god power's rollover text from the game."""
    if item.node is None:
        return None
    return strings().get(item.node.findtext('rollovertextid') or item.node.findtext('rolloverid') or '')
