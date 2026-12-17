"""Tests against every replay in the archive (tests/fixtures/replays by default, set in conftest.py).

Tests are skipped when no replays are archived.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from aom_coach import CommandType, Replay, detect_outcome, summarize_player
from aom_coach.analysis import fmt_time
from aom_coach.archive import default_archive_dir
from aom_coach.container import read_mythrec
from aom_coach.snapshot import _map_settings

ARCHIVE = default_archive_dir()
FILES = sorted(ARCHIVE.glob('*.mythrec')) if ARCHIVE.exists() else []
needs_replays = pytest.mark.skipif(not FILES, reason=f'no replays archived in {ARCHIVE}')


@pytest.fixture(scope='module', params=FILES, ids=[f.stem for f in FILES])
def replay(request):
    return Replay(request.param)


# --- unit tests (no replay files needed) ---

def test_map_settings_parse():
    s = '0/marsh.xs/3059/2/1/23/1/2/3/2/0/0/1'.encode('utf-16le')
    name, seed, slots, options = _map_settings(b'\x00' * 10 + s)
    assert (name, seed) == ('marsh', 3059)
    assert slots == [(1, 23, 1), (2, 3, 2)]
    assert options == [0, 0, 1]


def test_fmt_time():
    assert fmt_time(0) == '0:00'
    assert fmt_time(754.9) == '12:34'


# --- properties every replay should satisfy ---

@needs_replays
def test_stream_fully_parsed(replay):
    assert replay.stats.turns > 100
    assert replay.stats.coverage >= 0.99
    hint = read_mythrec(replay.path).turn_count_hint
    assert abs(len(replay.turns) - hint) <= 5


@needs_replays
def test_players(replay):
    players = replay.players
    assert len(players) >= 2
    assert sum(p.is_recorder for p in players) == 1
    assert all(p.team is not None for p in players)
    known = {c.name for c in replay.data.civs}
    assert all(p.civ in known and p.civ != 'Nature' for p in players)


@needs_replays
def test_game_data_tables(replay):
    data = replay.data
    assert len(data.protos) > 1000 and len(data.techs) > 1000
    villagers = [p for p in data.protos if p.category == 'villager']
    assert any(p.name == 'VillagerGreek' for p in villagers)
    assert data.protos[[p.name for p in data.protos].index('Hoplite')].cost == {'Food': 50.0, 'Gold': 40.0}
    assert any(t.is_age_up and t.techtype == 'ClassicalAge' for t in data.techs)


@needs_replays
def test_decoded_commands_resolve(replay):
    for c in replay.commands:
        if c.type in (CommandType.TRAIN, CommandType.BUILD):
            assert replay.data.proto(c.proto_id) is not None
        elif c.type in (CommandType.RESEARCH, CommandType.RESEARCH_QUEUED):
            assert replay.data.tech(c.tech_id) is not None


@needs_replays
def test_every_player_ages_in_order(replay):
    order = ['ClassicalAge', 'HeroicAge', 'MythicAge']
    for p in replay.players:
        # a player can click one age twice, changing their mind about the god
        ages = list(dict.fromkeys(t for _s, _n, t in summarize_player(replay, p.id).age_ups if t in order))
        assert ages == order[:len(ages)], (p.name, ages)


def test_ai_resign_outcome_and_manual_label():
    r = Replay(ARCHIVE / 'sample_ai_1v1.mythrec')
    out = detect_outcome(r)
    assert out.method == 'resign' and out.you_won is True and out.winning_team == r.recorder.team
    # a resignation always takes precedence over a manual label
    assert detect_outcome(r, results={r.file_hash: 'loss'}).you_won is True

    # without resignations, manual label fallback decides the outcome
    no_resign = SimpleNamespace(players=r.players, commands=[], me=r.me, file_hash='abc123')
    assert detect_outcome(no_resign, results={}).method == 'unknown'
    labeled = detect_outcome(no_resign, results={'abc123': 'loss'})
    assert (labeled.method, labeled.you_won, labeled.winning_team) == ('label', False, 2)
