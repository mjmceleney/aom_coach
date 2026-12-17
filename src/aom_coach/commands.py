"""Lockstep command stream.

The stream is a sequence of turns (50 ms each). Every turn is:

    u32 turn | u8 0 | u8 flags | ... | [commands if flags & 0x20] | sync block

and ends with a sync block "01 19000000" + 25 * u32 checksums (100 bytes).
Turns are located by scanning for sync blocks and checking that the next turn
number follows. The stream ends with a debug string table, which stops the scan.

Each command starts with:

    01 | u32 type | [u32 x, 8 * ff]? | u8 type | u32 player | 8 * ff | u32 3
       | u32 1 | u32 player | u32 F | u32 n_units, n_units * u32 unit ids
       | u32 n_points, n_points * (f32 x, y, z)
       | u32 X | X bytes flags | 13 bytes | i32 a | i32 b | type-specific payload

Tribute leaves out the second player: `u32 0` stands in place of `u32 1 | u32 player` (ViRb3's aom-replay-tool template,
https://github.com/ViRb3/aom-replay-tool, calls it hasPlayerId2).

Bit 0x02 of the first flag byte marks a shift-queued order. Across 20 replays it was set only on task and build orders,
the two a player can queue, and 95% of those came after another order to the same units, against 74% of the rest.

The byte before the first command is the number of commands in the turn. A train order for a batch of units becomes
one Command per unit, as single clicks are, so everything downstream counts units by counting train commands.
Only commands whose payload is understood are decoded; everything is kept raw.
"""
from __future__ import annotations

import re
import struct
from dataclasses import dataclass, field, replace
from enum import IntEnum

TURN_SECONDS = 0.05
_SYNC = b'\x01\x19\x00\x00\x00'
_SYNC_LEN = 5 + 25 * 4
_CMD = re.compile(
    rb'\x01(.)\x00\x00\x00(?:.{4}\xff{8})?\1(.)\x00\x00\x00\xff{8}\x03\x00\x00\x00', re.S)


class CommandType(IntEnum):
    TASK = 0                # move / gather / attack / etc. with selected units
    RESEARCH = 1
    TRAIN = 2
    BUILD = 3
    SET_GATHER_POINT = 4    # building rally / gather point (pos or target_unit)
    DELETE = 7              # one object by id: a foundation, a finished building or a unit look the same
    USE_POWER = 12          # god power (cast by the player entity) or unit ability (cast by a unit)
    MARKET = 13             # buy/sell at the market: resource, signed amount (negative = sell)
    UNGARRISON = 14         # names the building (or transport) units come out of
    RESIGN = 16             # (subject player, sender player or -1, players remaining)
    TRIBUTE = 19            # resource, recipient player, amount, tax
    TOWN_BELL = 34          # names a town center; a toggle: ring, then all-clear, with identical bytes
    CHANGE_CONTROL_GROUP = 37  # second payload byte is control group index
    BUILDING_COMMAND = 23   # proto + protounitcommand on a building (e.g. training yard <-> tower)
    SET_STANCE = 25         # u8 stance index (aggressive, defensive, stand ground, passive); also sent by the game itself
    CANCEL = 45             # one queue item, by its number; "cancel all" sends one per item
    SET_FORMATION = 48      # formation index (0-2)
    UNIT_COMMAND = 53       # protounitcommand id (-1 = none/cancel)
    AUTOQUEUE = 66
    TIME_SHIFT = 68         # Atlantean building time shift
    BUILD_WALL = 69
    SEEK_SHELTER = 71       # villagers / units ordered to seek shelter
    RESEARCH_QUEUED = 72    # research pre-queued (e.g. age up clicked before affordable)


# Engine resource ids (gold, wood, food, favor), as used by market commands.
RESOURCES = {0: 'gold', 1: 'wood', 2: 'food', 3: 'favor'}


@dataclass
class Command:
    turn: int
    player: int
    type: int
    units: tuple[int, ...] = ()
    points: tuple[tuple[float, float, float], ...] = ()
    payload: bytes = b''
    # decoded fields (populated for known types)
    proto_id: int | None = None
    tech_id: int | None = None
    pos: tuple[float, float, float] | None = None
    subject: int | None = None          # RESIGN: the player resigning; TRIBUTE: the player receiving
    power_id: int | None = None         # USE_POWER: index into the powers table
    is_god_power: bool | None = None    # USE_POWER: cast by the player (god power) vs by a unit (ability)
    target_unit: int | None = None      # USE_POWER / TASK: targeted entity id, if any
    resource: str | None = None         # MARKET / TRIBUTE
    amount: float | None = None         # MARKET: negative = sell; TRIBUTE: what the sender paid
    tax: float | None = None            # TRIBUTE: the tribute penalty, taken from what arrives (20% at the start)
    command_id: int | None = None       # UNIT_COMMAND / BUILDING_COMMAND: protounitcommands index; SET_STANCE: stance;
                                        # SET_FORMATION: formation
    item: int | None = None             # CANCEL: the queue item's number
    queued: bool = False                # TASK / BUILD: shift-queued after the units' current orders

    @property
    def seconds(self) -> float:
        return self.turn * TURN_SECONDS

    @property
    def type_name(self) -> str:
        try:
            return CommandType(self.type).name.lower()
        except ValueError:
            return f'unknown_{self.type}'


@dataclass
class Turn:
    number: int
    flags: int
    body: bytes
    commands: list[Command] = field(default_factory=list)


@dataclass
class StreamStats:
    turns: int = 0
    command_turns: int = 0
    commands: int = 0
    mismatched_turns: int = 0  # declared command count != decoded count

    @property
    def coverage(self) -> float:
        return 1 - self.mismatched_turns / self.command_turns if self.command_turns else 1.0


def iter_turns(stream: bytes):
    p = stream.find(_SYNC)
    if p < 0:
        return
    p += _SYNC_LEN
    number = 1
    while p + 10 < len(stream):
        t, _zero, flags = struct.unpack_from('<IBB', stream, p)
        if t != number:
            return
        q = p
        while True:
            q = stream.find(_SYNC, q + 1)
            if q < 0 or q + _SYNC_LEN + 4 > len(stream):
                q = -1
                break
            if struct.unpack_from('<I', stream, q + _SYNC_LEN)[0] == number + 1:
                break
        if q < 0:  # final turn: runs until the trailing debug table
            end = stream.find(_SYNC, p + 6)
            yield Turn(number, flags, stream[p + 6:end if end > 0 else len(stream)])
            return
        yield Turn(number, flags, stream[p + 6:q])
        p = q + _SYNC_LEN
        number += 1


def _decode(turn: int, chunk: bytes, header_len: int) -> Command:
    player = chunk[header_len - 16]  # u32 player, followed by 8 * ff and u32 3
    ctype = struct.unpack_from('<I', chunk, 1)[0]
    cmd = Command(turn, player, ctype)
    try:
        q = header_len
        has_player2 = struct.unpack_from('<I', chunk, q)[0]
        q += 8 if has_player2 else 4  # u32 1 and u32 player, or u32 0 alone (tribute)
        _f, n_units = struct.unpack_from('<II', chunk, q)
        q += 8
        if n_units > 1000:
            raise ValueError
        cmd.units = struct.unpack_from(f'<{n_units}I', chunk, q)
        q += 4 * n_units
        n_points = struct.unpack_from('<I', chunk, q)[0]
        q += 4
        if n_points > 1000:
            raise ValueError
        cmd.points = tuple(struct.unpack_from('<3f', chunk, q + 12 * i) for i in range(n_points))
        q += 12 * n_points
        x = struct.unpack_from('<I', chunk, q)[0]
        if x > 64:
            raise ValueError
        cmd.queued = bool(x and chunk[q + 4:q + 5] and chunk[q + 4] & 0x02)
        q += 4 + x + 13 + 8
        cmd.payload = chunk[q:]
    except (struct.error, ValueError):
        return cmd
    pay = cmd.payload
    first = struct.unpack_from('<i', pay, 0)[0] if len(pay) >= 4 else None
    if ctype == CommandType.TASK and len(pay) >= 24:
        # i32 target entity (-1 = ground) | 4 bytes | f32 x3 target position | f32 1.0 | ...
        cmd.target_unit = None if first is None or first < 0 else first
    elif ctype == CommandType.SET_GATHER_POINT and len(pay) >= 12:
        x, y, z = struct.unpack_from('<3f', pay, 0)
        if x >= 0 and z >= 0:
            cmd.pos = (x, y, z)
        elif len(pay) >= 20:
            target = struct.unpack_from('<i', pay, 16)[0]
            if target >= 0:
                cmd.target_unit = target
    elif ctype in (CommandType.RESEARCH, CommandType.RESEARCH_QUEUED):
        cmd.tech_id = first
    elif ctype in (CommandType.TRAIN, CommandType.AUTOQUEUE):
        cmd.proto_id = first
    elif ctype in (CommandType.BUILD, CommandType.BUILD_WALL):  # BUILD_WALL, one wall post, has the same layout
        cmd.proto_id = first
        if len(pay) >= 16:
            cmd.pos = struct.unpack_from('<3f', pay, 4)
    elif ctype == CommandType.RESIGN:
        cmd.subject = first
    elif ctype == CommandType.CANCEL:
        cmd.item = first
    elif ctype == CommandType.USE_POWER and len(pay) >= 48:
        # i32 caster-proto-or--1 | f32 x3 target | f32 x3 target2 | 12 bytes | i32 target unit | u32 power
        cmd.pos = struct.unpack_from('<3f', pay, 4)
        target, cmd.power_id = struct.unpack_from('<iI', pay, 40)
        cmd.target_unit = None if target == -1 else target
        cmd.is_god_power = first == -1 and cmd.units == (player,)
    elif ctype == CommandType.MARKET and len(pay) >= 12:
        cmd.resource = RESOURCES.get(first, str(first))
        cmd.amount = struct.unpack_from('<f', pay, 8)[0]
    elif ctype == CommandType.TRIBUTE and len(pay) >= 16:
        # i32 resource | i32 recipient | f32 amount | f32 tax | u8
        cmd.resource = RESOURCES.get(first, str(first))
        cmd.subject = struct.unpack_from('<i', pay, 4)[0]
        cmd.amount, cmd.tax = struct.unpack_from('<2f', pay, 8)
    elif ctype in (CommandType.UNIT_COMMAND, CommandType.SET_FORMATION):
        cmd.command_id = first
    elif ctype == CommandType.SET_STANCE and pay:
        cmd.command_id = pay[0]
    elif ctype == CommandType.CHANGE_CONTROL_GROUP and len(pay) >= 2:
        cmd.command_id = pay[1]
    elif ctype == CommandType.BUILDING_COMMAND and len(pay) >= 8:
        cmd.proto_id = first
        cmd.command_id = struct.unpack_from('<i', pay, 4)[0]
    return cmd


def _batch_size(cmd: Command) -> int:
    """Units in one train order: i32 proto | i32 -1 | i8 -1 | u8 quantity. A batch (probably shift-click) is 5, otherwise 1."""
    return max(cmd.payload[9], 1) if cmd.type == CommandType.TRAIN and len(cmd.payload) >= 10 else 1


def parse_stream(stream: bytes) -> tuple[list[Turn], StreamStats]:
    turns, stats = [], StreamStats()
    for turn in iter_turns(stream):
        stats.turns += 1
        turns.append(turn)
        if not turn.flags & 0x20:
            continue
        stats.command_turns += 1
        matches = list(_CMD.finditer(turn.body))
        for i, m in enumerate(matches):
            end = matches[i + 1].start() if i + 1 < len(matches) else len(turn.body)
            cmd = _decode(turn.number, turn.body[m.start():end], m.end() - m.start())
            turn.commands += [cmd] + [replace(cmd) for _ in range(_batch_size(cmd) - 1)]
        stats.commands += len(matches)
        if not matches or matches[0].start() == 0 or turn.body[matches[0].start() - 1] != len(matches):
            stats.mismatched_turns += 1
    return turns, stats
