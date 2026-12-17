"""High-level replay API."""
from __future__ import annotations

import hashlib
from collections import defaultdict
from dataclasses import dataclass
from functools import cached_property, lru_cache
from pathlib import Path

from .cancels import cancelled_orders
from .config import Config
from .commands import TURN_SECONDS, Command, CommandType, StreamStats, parse_stream
from .container import read_mythrec
from .gamedata import GameData
from .snapshot import GameSetup, TerrainLayers, WorldEntity, read_setup, read_terrain, read_world


# The game's default player colors (the first color set in gameplay\player_colors.xml), by color number; 0 is Mother
# Nature. The names are ours: the game file only has the RGB values.
COLOR_NAMES = {1: 'blue', 2: 'red', 3: 'yellow', 4: 'green', 5: 'cyan', 6: 'pink', 7: 'orange', 8: 'maroon', 9: 'teal',
               10: 'salmon', 11: 'purple', 12: 'gray'}


@dataclass
class Player:
    id: int
    name: str
    civ: str
    culture: str
    team: int | None
    color: int | None
    is_human: bool
    is_recorder: bool
    ai_personality: str | None
    profile_id: int | None = None  # the game's (and aomstats') profile id; multiplayer games only


class Replay:
    def __init__(self, path: str | Path):
        raw = read_mythrec(path)
        self.path = raw.path
        self._snapshot = raw.snapshot
        self.setup: GameSetup = read_setup(raw.snapshot)
        self.turns, self.stream_stats = parse_stream(raw.stream)
        self.commands: list[Command] = [c for t in self.turns for c in t.commands]
        self._caches: dict[str, object] = {}
        self._orders_cache: tuple[int, dict[int, list[Command]]] | None = None

    def cached(self, key: str, build):
        """A derived value kept on this replay for its lifetime, built once on first ask."""
        if key not in self._caches:
            self._caches[key] = build()
        return self._caches[key]

    def pop_cache(self, key: str, default=None):
        return self._caches.pop(key, default)

    def set_cache(self, key: str, value) -> None:
        self._caches[key] = value

    @cached_property
    def data(self) -> GameData:
        return GameData.from_snapshot(self._snapshot)

    @cached_property
    def world(self) -> list[WorldEntity]:
        """Everything on the map at turn 0, with its owner, type and position."""
        return read_world(self._snapshot)

    @cached_property
    def terrain(self) -> TerrainLayers | None:
        """The terrain at turn 0: cliffs, water, textures and heights (see snapshot.TerrainLayers)."""
        return read_terrain(self._snapshot)

    @property
    def build(self) -> str:
        return self.setup.build

    @property
    def map_name(self) -> str:
        return self.setup.map_name

    @property
    def game_mode(self) -> str:
        return self.setup.game_mode

    @cached_property
    def file_hash(self) -> str:
        """Short content hash; also the suffix of archived file names."""
        return hashlib.sha1(self.path.read_bytes()).hexdigest()[:10]

    @property
    def duration_seconds(self) -> float:
        return len(self.turns) * TURN_SECONDS

    @cached_property
    def players(self) -> list[Player]:
        out = []
        for p in self.setup.players:
            if p.id == 0:  # Mother Nature
                continue
            civ = self.data.civ(p.civ_id)
            out.append(Player(p.id, p.name, civ.name if civ else str(p.civ_id),
                              civ.culture if civ else '?', p.team, p.color, p.is_human,
                              p.is_recorder, p.ai_personality, p.profile_id))
        return out

    def player(self, key: int | str) -> Player | None:
        for p in self.players:
            if p.id == key or (isinstance(key, str) and p.name.lower() == key.lower()):
                return p
        return None

    def find_player(self, name: str | None) -> Player | None:
        """A player by exact or partial name; no name means you."""
        if not name:
            return self.me
        return self.player(name) or next((p for p in self.players if name.lower() in p.name.lower()), None)

    @property
    def recorder(self) -> Player | None:
        """The player whose machine saved this replay."""
        return next((p for p in self.players if p.is_recorder), None)

    @cached_property
    def me(self) -> Player | None:
        """The configured player, by profile id (Config.profile_id) or name (Config.player_name), otherwise the recorder."""
        cfg = Config.load()
        by_id = next((p for p in self.players if cfg.profile_id and p.profile_id == cfg.profile_id), None)
        return by_id or (self.player(cfg.player_name) if cfg.player_name else None) or self.recorder

    def describe(self, c: Command) -> str:
        """Human-readable subject of a command (unit, tech, power, trade, ...)."""
        d = self.data
        if c.type == CommandType.USE_POWER and (pw := d.power(c.power_id)):
            return f'{pw.name} ({"god power" if c.is_god_power else "unit ability"})'
        if c.type == CommandType.MARKET and c.amount is not None:
            return f'{"sell" if c.amount < 0 else "buy"} {abs(c.amount):.0f} {c.resource}'
        if c.type == CommandType.TRIBUTE and c.amount is not None:
            to = self.player(c.subject)
            return f'{c.amount:.0f} {c.resource} to {to.name if to else f"player {c.subject}"} (tax {c.tax:.0f})'
        if c.type == CommandType.SET_STANCE:
            return d.stance(c.command_id) or str(c.command_id)
        if c.type == CommandType.SET_FORMATION:
            return f'formation {c.command_id}'
        if c.type in (CommandType.UNIT_COMMAND, CommandType.BUILDING_COMMAND) and c.command_id is not None:
            name = d.unit_command(c.command_id) or 'none'
            return f'{d.proto(c.proto_id).name}: {name}' if d.proto(c.proto_id) else name
        if c.tech_id is not None and (t := d.tech(c.tech_id)):
            return t.name
        if c.proto_id is not None and (pr := d.proto(c.proto_id)):
            return pr.name
        if c.type == CommandType.RESIGN:
            return f'player {c.subject}'
        return ''

    @cached_property
    def _commands_by_player(self) -> dict[int, list[Command]]:
        by_player: dict[int, list[Command]] = defaultdict(list)
        for c in self.commands:
            by_player[c.player].append(c)
        return dict(by_player)

    def commands_for(self, player_id: int) -> list[Command]:
        return self._commands_by_player.get(player_id, [])

    @cached_property
    def cancelled(self) -> set[int]:
        """id() of each train or research order that never went through and was refunded: cancelled, or lost in the queue."""
        return cancelled_orders(self.commands, self.data) | self.lost_in_queue

    @cached_property
    def lost_in_queue(self) -> set[int]:
        """id() of each train or research order still queued when its building was lost (see training.lost_in_queue)."""
        from .training import lost_in_queue, redo_without_lost  # imported here: training needs this module
        cancelled = self.__dict__['cancelled'] = cancelled_orders(self.commands, self.data)  # losses are found without these
        try:
            lost = lost_in_queue(self)
            if lost:
                self.__dict__['cancelled'] = cancelled | lost
                redo_without_lost(self)
            return lost
        finally:
            del self.__dict__['cancelled']

    def orders_for(self, player_id: int) -> list[Command]:
        """A player's commands without cancelled orders: what was really trained, researched and paid for."""
        cancelled = self.cancelled
        cid = id(cancelled)
        if self._orders_cache is None or self._orders_cache[0] != cid:
            by_player: dict[int, list[Command]] = defaultdict(list)
            for c in self.commands:
                if id(c) not in cancelled:
                    by_player[c.player].append(c)
            self._orders_cache = (cid, dict(by_player))
        return self._orders_cache[1].get(player_id, [])

    @property
    def stats(self) -> StreamStats:
        return self.stream_stats


def cached_on(obj, key: str, build):
    """A derived value kept on `obj` (a Replay or test stub) for its lifetime, built once on first ask."""
    cache = getattr(obj, '_caches', None)
    if cache is None:
        cache = obj._caches = {}
    if key not in cache:
        cache[key] = build()
    return cache[key]


@lru_cache(maxsize=2)
def load_replay(path: Path) -> Replay:
    """A parsed replay, kept for the next tool call on the same game. Archived replay files never change, and each
    parsed one holds about 100 MB, hence only two."""
    return Replay(path)
