"""Tests for analysis completeness, AI digestability, and accuracy improvements."""
from __future__ import annotations

import json
import struct
from types import SimpleNamespace

import pytest

from aom_coach import (commands, digest, habits, mapdata, mcp_server, play_style,
                       raid_response, replay_benchmarks, strength, team_coord, unit_choices)
from aom_coach.commands import Command, CommandType as T
from aom_coach.god_power_notes import GOD_POWER_NOTES
from aom_coach.library import all_games, latest_game_data
from aom_coach.replay import load_replay


def _any_replay_game():
    for g in all_games(include_ai=True):
        if g.replay is not None:
            return g
    pytest.skip('no replay available')


def _any_team_replay():
    for g in all_games(include_ai=True):
        if g.replay is None:
            continue
        r = load_replay(g.replay)
        me = r.me or r.players[0]
        if sum(1 for p in r.players if p.team == me.team) >= 2:
            return g
    pytest.skip('no team replay available')


def test_mcp_instructions_under_limit():
    assert len(mcp_server.INSTRUCTIONS) < 4096


def test_decode_set_gather_point_and_control_group():
    # Build minimal synthetic command chunk for SET_GATHER_POINT (type 4) with pos (100.0, 5.0, 200.0)
    header = b'\x01\x04\x00\x00\x00\x04\x01\x00\x00\x00\xff\xff\xff\xff\xff\xff\xff\xff\x03\x00\x00\x00'
    body = (struct.pack('<II', 1, 1)
            + struct.pack('<II', 0, 1) + struct.pack('<I', 42)
            + struct.pack('<I', 0)
            + struct.pack('<I', 0) + b'\x00' * 13 + struct.pack('<ii', 0, 0)
            + struct.pack('<3f', 100.0, 5.0, 200.0))
    cmd = commands._decode(10, header + body, len(header))
    assert cmd.type == T.SET_GATHER_POINT
    assert cmd.pos == (100.0, 5.0, 200.0)

    # Target-entity variant (negative coords, entity id at offset 16)
    body_ent = (struct.pack('<II', 1, 1)
                + struct.pack('<II', 0, 1) + struct.pack('<I', 42)
                + struct.pack('<I', 0)
                + struct.pack('<I', 0) + b'\x00' * 13 + struct.pack('<ii', 0, 0)
                + struct.pack('<3fii', -1.0, -1.0, -1.0, 0, 777))
    cmd_ent = commands._decode(11, header + body_ent, len(header))
    assert cmd_ent.target_unit == 777

    # CHANGE_CONTROL_GROUP (type 37)
    hdr_cg = b'\x01\x25\x00\x00\x00\x25\x01\x00\x00\x00\xff\xff\xff\xff\xff\xff\xff\xff\x03\x00\x00\x00'
    body_cg = (struct.pack('<II', 1, 1)
               + struct.pack('<II', 0, 1) + struct.pack('<I', 99)
               + struct.pack('<I', 0)
               + struct.pack('<I', 0) + b'\x00' * 13 + struct.pack('<ii', 0, 0)
               + b'\x00\x03\x00\x00')
    cmd_cg = commands._decode(12, hdr_cg + body_cg, len(hdr_cg))
    assert cmd_cg.type == T.CHANGE_CONTROL_GROUP and cmd_cg.command_id == 3


def test_raid_response_detects_seek_shelter(monkeypatch):
    site = SimpleNamespace(owner=1, distance=lambda xz, t: 0.0)
    attack = {'site_obj': site, 't': 100.0, 't_end': 120.0, 'attacker_id': 2, 'xz': (10.0, 10.0)}
    g = SimpleNamespace(player=SimpleNamespace(id=1), jobs={10: [], 11: [], 12: []})
    g.workers_at = lambda s, t: {10, 11, 12}
    bf = SimpleNamespace(groups=[], moves={2: []})
    cmds = [Command(turn=int(105 * 20), player=1, type=T.SEEK_SHELTER, units=(10,))]
    replay = SimpleNamespace(commands_for=lambda pid: cmds)
    monkeypatch.setattr(raid_response, 'arrival', lambda r, b, a: 100.0)
    res = raid_response.response(replay, bf, g, attack)
    assert res is not None
    assert res['first_response_s'] == 5
    assert res['seek_shelter_at'] == 105.0


def test_god_power_notes_match_game_data():
    data = latest_game_data()
    if data is None:
        pytest.skip('no replay data available')
    valid = {p.name for p in data.powers if p.is_god_power}
    missing = [name for name in GOD_POWER_NOTES if name not in valid]
    assert not missing, f'Unknown god power keys in GOD_POWER_NOTES: {missing}'
    assert len(GOD_POWER_NOTES) >= 60


def test_unit_choices_includes_heroes_and_anti_building_siege():
    assert 'hero' in unit_choices.LAND_COMBAT
    g = _any_replay_game()
    r = load_replay(g.replay)
    p = r.me or r.players[0]
    res = unit_choices.unit_choices(r, p, r.duration_seconds * 0.7)
    if 'units' in res:
        assert any(u['unit'] for u in res['units'])


def test_strength_local_numbers_skips_favorable_flank():
    bf = SimpleNamespace(
        players={1: None, 2: None, 3: None, 4: None},
        team={1: 1, 2: 1, 3: 2, 4: 2},
        groups=[(300.0, 1, 15, (50.0, 50.0))],
        _near_enemy_building=lambda pid, xz, t: True,
        army_near=lambda pids, xz, t: 25 if 1 in pids else 10,
    )
    places = SimpleNamespace(name=lambda xz, t: 'enemy base')
    player = SimpleNamespace(id=1, team=1)
    rows = [{'t': 300, 'yours': 0.8, 'team': 0.5}]
    assert strength.attacked_while_weaker(rows, bf, places, player) == []


def test_team_digest_and_include_shared_reduce_size():
    g = _any_team_replay()
    full = digest.get_digest(g.key)
    assert full is not None
    assert 'unpriced_key_flags' in full['headline'] or full['headline']['turning_points'] is not None
    lean = digest.get_digest(g.key, include_shared=False, areas=['team_coordination'])
    assert 'lobby' not in lean and 'teams' not in lean
    assert list(lean['areas'].keys()) == ['team_coordination']

    td = digest.team_digest(g.key)
    assert td is not None and 'players' in td and len(td['players']) >= 2
    # Combined team_digest should be meaningfully smaller than fetching full digest per teammate
    per_player_total = sum(len(json.dumps(digest.get_digest(g.key, player=name))) for name in td['players'])
    assert len(json.dumps(td)) < per_player_total


def test_scouting_and_team_coord_on_replay():
    g = _any_team_replay()
    d = digest.get_digest(g.key)
    assert 'scouting' in d['areas']['scouting_and_map_control']
    tc = d['areas']['team_coordination']
    assert 'ally_attacks_total' in tc and 'synchronized_pushes' in tc


def test_cross_game_filters_accept_new_args(monkeypatch):
    monkeypatch.setattr(habits, 'replay_games', lambda god=None: [])
    res = habits.flag_habits(ladder='team', min_duration_min=10, max_duration_min=40, compare_recent=5)
    assert res['ladder'] == 'team' and res['wins'] == 0 and res['losses'] == 0

    monkeypatch.setattr(replay_benchmarks, 'replay_games', lambda god=None: [])
    rb = replay_benchmarks.replay_benchmarks(ladder='1v1', map_type='land')
    assert rb['ladder'] == '1v1' and rb['map_type'] == 'land'
    ps = play_style.play_style(ladder='team', map_type='water', compare_recent=5)
    assert ps['ladder'] == 'team' and ps['map_type'] == 'water'


def test_mcp_tools_have_annotations():
    import asyncio
    tools = asyncio.run(mcp_server.server.list_tools())
    assert len(tools) == 28
    by_name = {t.name: t for t in tools}
    assert all(t.annotations is not None for t in tools)
    assert by_name['refresh_data'].annotations.open_world_hint is True
    assert by_name['refresh_data'].annotations.read_only_hint is False
    assert by_name['minute_spreadsheet'].annotations.read_only_hint is False
    assert by_name['minute_spreadsheet'].annotations.open_world_hint is False
    for name, t in by_name.items():
        if name not in ('refresh_data', 'minute_spreadsheet'):
            assert t.annotations.read_only_hint is True, name


def test_portable_data_and_instructions_dirs(tmp_path, monkeypatch):
    from pathlib import Path
    from aom_coach import archive, config
    monkeypatch.delenv('AOM_COACH_ARCHIVE', raising=False)
    monkeypatch.delenv('AOM_COACH_DATA_DIR', raising=False)
    monkeypatch.delenv('AOM_COACH_INSTRUCTIONS_DIR', raising=False)

    monkeypatch.setenv('AOM_COACH_DATA_DIR', str(tmp_path))
    assert archive.default_archive_dir() == tmp_path / 'replays'
    assert config.data_dir() == tmp_path

    monkeypatch.setenv('AOM_COACH_ARCHIVE', str(tmp_path / 'elsewhere'))
    assert config.data_dir() == tmp_path  # the data folder stays put when the archive moves

    monkeypatch.delenv('AOM_COACH_ARCHIVE', raising=False)
    monkeypatch.delenv('AOM_COACH_DATA_DIR', raising=False)
    monkeypatch.setattr(archive, 'repo_root', lambda: None)
    monkeypatch.setattr(mcp_server, 'USER_INSTRUCTIONS_DIR', None)
    assert archive.default_archive_dir() == Path.home() / '.aom-coach' / 'replays'
    assert mcp_server._instructions_dir() == Path.home() / '.aom-coach' / 'user_instructions'

    monkeypatch.setenv('AOM_COACH_INSTRUCTIONS_DIR', str(tmp_path))
    assert mcp_server._instructions_dir() == tmp_path
