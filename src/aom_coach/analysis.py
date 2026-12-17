"""Per-game analysis built on top of the decoded command stream.

Everything here describes what players *ordered*, not what the simulation did:
a queued unit may have never been afforded, and units produced by auto-queue are
not individually visible.
"""
from __future__ import annotations

import json
import statistics
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from .archive import default_archive_dir
from .commands import Command, CommandType
from .facts import player_facts
from .replay import Replay, cached_on

DECIDED_S = 240  # a losing player's resignation this close to the end decided the game
WINDOW_S = 180   # seconds per timeline window


@dataclass
class Outcome:
    winning_team: int | None
    winners: list[int]
    eliminated: list[tuple[int, float]]  # (player id, seconds) in order
    method: str                           # 'resign', 'label' or 'unknown'
    you_won: bool | None = None          # from Replay.me's point of view
    note: str = ''


def _default_results_path() -> Path:
    return default_archive_dir().parent / 'results.json'


def _load_results(path: Path | None = None) -> dict[str, str]:
    """Manual results: {replay file hash: 'win' | 'loss'} from Replay.me's point of view."""
    path = path or _default_results_path()
    return json.loads(path.read_text()) if path.exists() else {}


def save_result(replay: Replay, result: str, path: Path | None = None) -> None:
    if result not in ('win', 'loss'):
        raise ValueError("result must be 'win' or 'loss'")
    path = path or _default_results_path()
    results = _load_results(path)
    results[replay.file_hash] = result
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(results, indent=2, sort_keys=True))


def detect_outcome(replay: Replay, results: dict[str, str] | None = None) -> Outcome:
    """Infer the winner from resign commands, falling back to manual results.

    A resign command names the resigning player as its subject. In multiplayer
    the resigning player sends it (other players echo it); in games against
    AI the host sends it on the AI's behalf when the AI resigns. Games ending
    by destruction or by quitting leave no trace, so those need a manual label.
    """
    ids = {p.id for p in replay.players}
    eliminated: dict[int, float] = {}
    for c in replay.commands:
        if c.type == CommandType.RESIGN and c.subject in ids and c.subject not in eliminated:
            eliminated[c.subject] = c.seconds
    elim = sorted(eliminated.items(), key=lambda kv: kv[1])
    me = replay.me
    teams = {p.team for p in replay.players if p.id not in eliminated}
    if len(teams) == 1:
        team = teams.pop()
        winners = [p.id for p in replay.players if p.team == team]
        return Outcome(team, winners, elim, 'resign', me.team == team if me else None)

    label = (results if results is not None else _load_results()).get(replay.file_hash)
    if label and me:
        won = label == 'win'
        others = {p.team for p in replay.players if p.team != me.team}
        team = me.team if won else (others.pop() if len(others) == 1 else None)
        winners = [p.id for p in replay.players if team is not None and p.team == team]
        return Outcome(team, winners, elim, 'label', won)
    note = 'no resignations recorded' if not elim else f'{len(teams)} teams still active at end'
    return Outcome(None, [], elim, 'unknown', None, note + '; label with `aom-coach label`')


@dataclass
class PlayerSummary:
    player_id: int
    commands: int
    commands_per_minute: float
    last_command_seconds: float
    age_ups: list[tuple[float, str, str]] = field(default_factory=list)  # (s, tech, techtype)
    techs: list[tuple[float, str]] = field(default_factory=list)
    trained: Counter = field(default_factory=Counter)        # proto name -> times queued
    trained_by_category: Counter = field(default_factory=Counter)
    autoqueued: list[tuple[float, str]] = field(default_factory=list)
    buildings: Counter = field(default_factory=Counter)
    first_building: dict[str, float] = field(default_factory=dict)


def summarize_player(replay: Replay, player_id: int) -> PlayerSummary:
    cmds: list[Command] = replay.commands_for(player_id)
    minutes = max(replay.duration_seconds / 60, 1e-9)
    s = PlayerSummary(player_id, len(cmds), len(cmds) / minutes,
                      cmds[-1].seconds if cmds else 0.0)
    facts = player_facts(replay)[player_id]
    s.age_ups = [(seconds, tech.name, tech.techtype or '') for seconds, tech in facts.researched if tech.is_age_up]
    s.techs = [(seconds, tech.name) for seconds, tech in facts.researched if not tech.is_age_up]
    for _, proto in facts.trained:
        s.trained[proto.name] += 1
        s.trained_by_category[proto.category] += 1
    s.autoqueued = [(seconds, proto.name) for seconds, proto in facts.auto_queue_toggles]
    for seconds, proto in facts.built:
        s.buildings[proto.name] += 1
        s.first_building.setdefault(proto.name, seconds)
    return s


def fmt_time(seconds: float) -> str:
    s = int(seconds)
    sign = '-' if s < 0 else ''
    s = abs(s)
    return f'{sign}{s // 60}:{s % 60:02d}'


def fmt_span(start: float, end: float) -> str:
    return f'{fmt_time(start)}-{fmt_time(end)}'


def parse_time(clock: str) -> int:
    """'M:SS' -> seconds."""
    minutes, seconds = clock.split(':')
    return int(minutes) * 60 + int(seconds)


def median_or_none(xs, ndigits: int | None = 1):
    """Median of numeric values in `xs`, rounded to `ndigits` (None for int), or None when empty."""
    vals = [x for x in xs if isinstance(x, (int, float))]
    return round(statistics.median(vals), ndigits) if vals else None


def decided_at(replay: Replay) -> tuple[int, float] | None:
    """(winning team, when) once the game was decided: the first resignation by a player of the losing team that came
    within DECIDED_S of the end. Players ease off then, so what the winners did afterwards is not judged."""
    def _build():
        outcome = detect_outcome(replay)
        team = {p.id: p.team for p in replay.players}
        return next(((outcome.winning_team, t) for pid, t in outcome.eliminated
                     if outcome.winning_team is not None and team[pid] != outcome.winning_team
                     and replay.duration_seconds - t <= DECIDED_S), None)
    return cached_on(replay, 'decided_at', _build)


def resigned_at(replay: Replay, player_id: int) -> float:
    """When the player resigned, otherwise the end of the game. The host sends an AI's resignation, so any sender counts."""
    return next((c.seconds for c in replay.commands
                 if c.type == CommandType.RESIGN and c.subject == player_id), replay.duration_seconds)


def end_of_play(replay: Replay, player_id: int) -> float:
    """Where a player's play stops being judged: when they resigned, or the game was decided for their team (see
    decided_at), otherwise the end of the game."""
    end = resigned_at(replay, player_id)
    decided = decided_at(replay)
    if decided and replay.player(player_id) and replay.player(player_id).team == decided[0]:
        end = min(end, decided[1])
    return end
