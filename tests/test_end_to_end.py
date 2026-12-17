"""End-to-end tests on the scrubbed AI fixtures plus synthetic unit tests for aomstats, aggregators, and cancels."""
from __future__ import annotations

import csv
import gzip
import json
import statistics
import time
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from aom_coach import (
    analysis,
    aomstats,
    battlefield,
    cancels,
    digest,
    favor,
    gamefiles,
    habits,
    library,
    mapdata,
    mcp_server,
    naval,
    play_style,
    prepare,
    relics,
    replay_benchmarks,
    stats,
    terrain,
)
from aom_coach.commands import Command, CommandType as T
from aom_coach.config import Config
from aom_coach.places import Places
from aom_coach.replay import load_replay
from aom_coach.report import build_report, player_bases


# --- Bucket 1: End-to-end tests on scrubbed AI fixtures ---


def test_mcp_tools_return_data_on_2v2_fixture():
    game = 'replay:2v2'
    d = mcp_server.game_digest(game)
    assert d['game']['key'] == game and d['game']['sources'] == ['replay']
    td = mcp_server.team_digest(game)
    assert len(td['players']) == 2

    moves = mcp_server.army_movements(game)
    assert 'movements' in moves or 'players' in moves
    one = mcp_server.army_movements(game, player='SamplePlayer001')
    assert one

    orders = mcp_server.player_orders(game, 'SamplePlayer001', start_min=0, end_min=10)
    assert orders['player'] == 'SamplePlayer001' and orders['orders']

    g_opts = mcp_server.god_options(game=game, age='classical')
    assert g_opts['context']['map_water']['water'] == 'naval combat'

    ti = mcp_server.tech_impact(game, ['CopperWeapons'], at_min=15)
    assert 'techs' in ti or 'economy' in ti or ti

    vuln = mcp_server.vulnerability(game)
    assert 'attacks_on_your_team' in vuln

    nav = mcp_server.naval_review(game)
    assert 'players' in nav and 'timeline' in nav

    eco = mcp_server.economy_review(game)
    assert 'timeline' in eco and 'flags' in eco

    gp = mcp_server.god_power_review(game)
    assert 'casts' in gp and 'never_cast' in gp

    uc = mcp_server.unit_choices(game, at_min=15)
    assert 'units' in uc or 'note' in uc

    fav = mcp_server.favor_review(game)
    assert 'timeline' in fav and 'culture' in fav

    rel = mcp_server.relics(game)
    assert rel['relics_on_map'] > 0

    tr = mcp_server.trade(game)
    assert tr['caravans_trained'] > 0

    stl = mcp_server.settlements(game)
    assert 'settlements' in stl

    lk = mcp_server.lookup('Villager', game=game, at_min=15)
    assert 'in_this_game' in lk

    tt = mcp_server.tech_tree('Quetzalcoatl')
    assert 'ages' in tt

    sheet = mcp_server.minute_spreadsheet(game)
    csv_path = Path(sheet['file'])
    assert csv_path.exists()
    with csv_path.open(encoding='utf-8') as f:
        rows = list(csv.DictReader(f))
    assert len({r['player'] for r in rows}) == 4


def test_failed_and_empty_game_lookups_raise_tool_error():
    assert library.find_game('') is None
    assert library.find_game('replay:') is None
    with pytest.raises(ToolError, match='not found'):
        mcp_server.game_digest('nonexistent-game-id')
    with pytest.raises(ToolError, match='no replay'):
        mcp_server.economy_review('nonexistent-game-id')
    with pytest.raises(ToolError, match='not a god power'):
        mcp_server.god_power_impact('replay:2v2', 'Hoplite')


def test_replays_are_reused_across_tools():
    g = library.find_game('replay:2v2')
    assert g is not None
    assert load_replay(g.replay) is load_replay(g.replay)


def test_digest_layout_cache_and_prepare_game():
    g = library.find_game('replay:2v2')
    d = digest.get_digest(g.key)
    for key in ('game', 'player', 'headline', 'teams', 'lobby', 'team_checkpoints', 'by_window', 'areas', 'missing_sources'):
        assert key in d
    assert list(d['areas']) == list(digest.AREAS)

    first = prepare.prepare_game(g)
    assert len(first['players']) == 4
    second = prepare.prepare_game(g)
    assert second['digests_built'] == 0


def test_map_terrain_water_naval_settlements_relics_and_places():
    g = library.find_game('replay:2v2')
    r = load_replay(g.replay)
    layers = r.terrain
    assert layers is not None and layers.width > 100 and layers.depth > 100
    assert 2 in layers.pass_types or 1 in layers.pass_types  # water on Anatolia

    map_ = terrain.terrain_for(r)
    misses = [abs(map_.height((e.x, e.z)) - e.y) for e in r.world]
    assert statistics.median(misses) < 0.5
    assert any(o.kind in ('tree', 'nature') for o in map_.obstacles)

    bases = player_bases(r)
    assert len(bases) == 4
    places = Places(battlefield.battlefield_for(r))
    assert isinstance(places.name((bases[1][0], bases[1][1]), 0.0), str)

    nav = naval.naval_review(r, r.me)
    assert nav['timeline']
    assert mapdata.settlement_review(r, r.me)['settlements']
    assert relics.relic_review(r, r.me)['relics_on_map'] > 0


def test_favor_review_across_four_cultures():
    r = load_replay(library.find_game('replay:2v2').replay)
    assert len(r.players) == 4
    for p in r.players:
        rev = favor.favor_review(r, p)
        assert 'timeline' in rev and 'culture' in rev


def test_god_power_impact_and_review_without_game_text(monkeypatch):
    gw = mcp_server.god_power_impact('replay:2v2', 'Flaming Weapons', at_min=15)
    assert 'impact' in gw
    dm = mcp_server.god_power_impact('replay:2v2', 'DwarvenMine', at_min=15)
    assert 'at_this_age' in dm['impact']
    mt = mcp_server.god_power_impact('replay:2v2', 'Meteor', at_min=15)
    assert 'Meteor' in mt['impact']['hits']
    sp = mcp_server.god_power_impact('replay:2v2', 'Spy', at_min=15)
    assert isinstance(sp['impact'], str)

    monkeypatch.setattr(gamefiles, 'data_bar', lambda: Path('nonexistent/Data.bar'))
    monkeypatch.setattr('aom_coach.gametext.strings', lambda: {})
    rev = mcp_server.god_power_review('replay:2v2')
    assert rev['descriptions'] == {}


# --- Bucket 2: Synthetic unit tests (no replays needed) ---


def test_aomstats_only_report_digest_and_trends(tmp_path, monkeypatch):
    monkeypatch.setattr(aomstats, 'stats_dir', lambda: tmp_path)
    monkeypatch.setattr(library, 'data_dir', lambda: tmp_path)
    monkeypatch.setattr(library.Config, 'load', classmethod(lambda cls: Config(profile_id=101, player_name='Tester')))
    monkeypatch.setattr(stats.Config, 'load', classmethod(lambda cls: Config(profile_id=101, player_name='Tester')))
    monkeypatch.setattr('aom_coach.report.Config.load', classmethod(lambda cls: Config(profile_id=101, player_name='Tester')))

    with gzip.open(tmp_path / 'leaderboard_dump.csv.gz', 'wt', encoding='utf-8') as f:
        f.write('profile_id,alias\n101,Tester\n102,Ally\n201,OppA\n202,OppB\n')
    (tmp_path / 'manifest.json').write_text(json.dumps({'leaderboard_dump.csv.gz': {'checksum': 'lb', 'fetched': time.time()}}))

    store = aomstats.MatchStore()
    for i, (god, m_name, win, dur) in enumerate([
        ('Zeus', 'rm_marsh', True, 1200),
        ('Zeus', 'rm_anatolia', False, 1500),
        ('Hades', 'rm_marsh', True, 1100),
        ('Hades', 'rm_giza', False, 1800),
    ], start=1):
        mid = 200000 + i
        ct = 1700000000 + i * 3600
        rows = [
            dict(match_id=mid, leaderboard_id=2, mapname=m_name, duration=dur, patch='19.0', startgametime=ct - dur,
                 completiontime=ct, profile_id=101, alias='Tester', god=god, team=1, win=win, old_elo=1100, elo=1115 if win else 1085,
                 replay_file=None, counters='{"score_Total": 40000, "stat_UnitsKilled": 50, "stat_UnitsLost": 30}'),
            dict(match_id=mid, leaderboard_id=2, mapname=m_name, duration=dur, patch='19.0', startgametime=ct - dur,
                 completiontime=ct, profile_id=102, alias='Ally', god='Odin', team=1, win=win, old_elo=1100, elo=1115 if win else 1085,
                 replay_file=None, counters='{"score_Total": 38000, "stat_UnitsKilled": 40, "stat_UnitsLost": 35}'),
            dict(match_id=mid, leaderboard_id=2, mapname=m_name, duration=dur, patch='19.0', startgametime=ct - dur,
                 completiontime=ct, profile_id=201, alias='OppA', god='Ra', team=2, win=not win, old_elo=1100, elo=1085 if win else 1115,
                 replay_file=None, counters='{"score_Total": 35000, "stat_UnitsKilled": 30, "stat_UnitsLost": 50}'),
            dict(match_id=mid, leaderboard_id=2, mapname=m_name, duration=dur, patch='19.0', startgametime=ct - dur,
                 completiontime=ct, profile_id=202, alias='OppB', god='Thor', team=2, win=not win, old_elo=1100, elo=1085 if win else 1115,
                 replay_file=None, counters='{"score_Total": 34000, "stat_UnitsKilled": 25, "stat_UnitsLost": 45}'),
        ]
        store.add_rows(rows)
    store.save()

    g = library.GameRef('200001', store.matches['200001'], None)
    rep = build_report(g)
    assert rep['game']['sources'] == ['aomstats'] and rep['game']['result'] == 'win'
    assert 'team_checkpoints' not in rep

    d = digest.build_digest(g)
    assert set(d) >= {'game', 'teams', 'lobby', 'missing_sources', 'aomstats_credit'}
    assert 'areas' not in d

    trends = stats.my_trends('god', min_games=1)
    assert trends['games'] == 4 and len(trends['groups']) == 2
    wl = stats.wins_vs_losses()
    assert wl['wins']['games'] == 2 and wl['losses']['games'] == 2


def test_cross_game_aggregators_flag_habits_benchmarks_and_play_style(monkeypatch):
    def make_game(idx, won, classical, inf_pop, archers_pop, banked):
        key = f'replay:g{idx}'
        g = library.GameRef(key, None, Path(f'{key}.mythrec'))
        lobby = [
            {'kind': 'you', 'team': 1, 'god': 'Zeus'},
            {'kind': 'ally', 'team': 1, 'god': 'Odin'},
            {'kind': 'enemy', 'team': 2, 'god': 'Ra'},
            {'kind': 'enemy', 'team': 2, 'god': 'Thor'},
        ]
        rep_you = {
            'god_picks': [{'age': 'Classical', 'research_started_at': classical}],
            'first_military_trained_at': '4:30',
            'resigned_at': None,
            'villagers_made_per_window': [6, 8, 8, 8, 6, 4],
            'military_pop_trained_per_window': [0, 4, 12, 20, 20, 15],
            'resources_spent_per_window': [400, 900, 1500, 2000, 2200, 2000],
            'army_pop_trained_by_class': {'infantry': inf_pop, 'archer': archers_pop},
            'orders_per_window': [20, 30, 40, 50, 40, 30],
            'orders_near_enemy_bases_per_window': [0, 5, 15, 25, 20, 10] if won else [0, 0, 2, 4, 2, 0],
            'town_centers_ordered_at': ['10:00'] if won else [],
            'god_powers_cast': 3 if won else 1,
            'tribute_sent': {'Ally': {'Gold': 200}} if won else {},
            'orders_per_min': 14.0 if won else 9.0,
            'naval': {},
        }
        rep_other = {
            'god_picks': [{'age': 'Classical', 'research_started_at': '4:00'}],
            'first_military_trained_at': '5:00',
            'resigned_at': None,
            'villagers_made_per_window': [5, 7, 7, 7, 5, 4],
            'military_pop_trained_per_window': [0, 2, 8, 14, 15, 12],
            'resources_spent_per_window': [350, 800, 1200, 1600, 1800, 1600],
            'army_pop_trained_by_class': {'infantry': 10, 'archer': 20},
            'orders_per_window': [20, 25, 30, 35, 30, 25],
            'orders_near_enemy_bases_per_window': [0, 2, 5, 8, 5, 2],
            'town_centers_ordered_at': [],
            'god_powers_cast': 2,
            'tribute_sent': {},
            'orders_per_min': 10.0,
            'naval': {},
        }
        rep = {
            'game': {'key': key, 'duration': '18:00', 'result': 'win' if won else 'loss'},
            'teams': [{'team': 1, 'result': 'won' if won else 'lost'}, {'team': 2, 'result': 'lost' if won else 'won'}],
            'players': [
                {'kind': 'you', 'team': 1, 'god': 'Zeus', 'replay': rep_you},
                {'kind': 'ally', 'team': 1, 'god': 'Odin', 'replay': rep_other},
                {'kind': 'enemy', 'team': 2, 'god': 'Ra', 'replay': rep_other},
                {'kind': 'enemy', 'team': 2, 'god': 'Thor', 'replay': rep_other},
            ],
        }
        dig = {
            'game': {'key': key, 'duration': '18:00', 'result': 'win' if won else 'loss'},
            'lobby': lobby,
            'areas': {
                'economy_and_production': {
                    'flags': {
                        'economy': {'banked_resources': [{'cost_est': 600}] if banked else []},
                    }
                },
                'raiding_and_defending': {
                    'flags': {'slow_raid_response': [{'cost_est': 200}] if won else []}
                },
            },
        }
        return g, rep, dig

    items = [
        make_game(1, True, '3:15', 40, 5, False),
        make_game(2, True, '3:20', 38, 6, False),
        make_game(3, False, '3:25', 42, 4, True),
        make_game(4, False, '3:30', 36, 8, True),
    ]
    games = [x[0] for x in items]
    reps = {x[0].key: x[1] for x in items}
    digs = {x[0].key: x[2] for x in items}

    monkeypatch.setattr(habits, 'replay_games', lambda god=None: games)
    monkeypatch.setattr(habits, 'own_digest', lambda g: digs[g.key])
    monkeypatch.setattr(replay_benchmarks, 'replay_games', lambda god=None: games)
    monkeypatch.setattr(replay_benchmarks, 'get_report', lambda g: reps[g.key])

    fh = habits.flag_habits()
    assert fh['wins'] == 2 and fh['losses'] == 2
    assert fh['flags'][0]['flag'] == 'economy.banked_resources'
    assert fh['flags'][0]['in_losses'] == '2/2' and fh['flags'][0]['in_wins'] == '0/2'
    assert fh['flags'][0]['rate_per_10m_losses'] > fh['flags'][0]['rate_per_10m_wins']

    rb = replay_benchmarks.replay_benchmarks()
    assert rb['metrics']['classical_clicked_at']['you_in_wins']['median'] == '3:17'
    assert rb['metrics']['classical_clicked_at']['winners']['median'] == '4:00'

    ps = play_style.play_style()
    assert ps['games'] == 4 and ps['your_games'] == 4
    assert any(t['metric'] == 'army_share_infantry_pct' for t in ps['tendencies'])


def test_cancel_matching_and_autoqueue_reenable():
    data = SimpleNamespace(
        proto=lambda pid: SimpleNamespace(name='Hoplite') if pid == 1 else SimpleNamespace(name='VillagerGreek'),
        tech=lambda tid: SimpleNamespace(name='CopperWeapons', is_age_up=False, techtype='Military'),
    )
    # Cancelling a whole queue of 3 trains cancels all 3 regardless of order
    c1 = Command(turn=100, player=1, type=T.TRAIN, units=(5,), proto_id=1)
    c2 = Command(turn=110, player=1, type=T.TRAIN, units=(5,), proto_id=1)
    c3 = Command(turn=120, player=1, type=T.TRAIN, units=(5,), proto_id=1)
    x1 = Command(turn=130, player=1, type=T.CANCEL, units=(5,), item=12)
    x2 = Command(turn=131, player=1, type=T.CANCEL, units=(5,), item=11)
    x3 = Command(turn=132, player=1, type=T.CANCEL, units=(5,), item=10)
    assert cancels.cancelled_orders([c1, c2, c3, x1, x2, x3], data) == {id(c1), id(c2), id(c3)}

    # Autoqueue cancel followed quickly by re-enable does not cancel the earlier manual villager click
    aq_on = Command(turn=20, player=1, type=T.AUTOQUEUE, units=(9,), proto_id=2)
    manual_v = Command(turn=50, player=1, type=T.TRAIN, units=(9,), proto_id=2)
    cancel_aq = Command(turn=100, player=1, type=T.CANCEL, units=(9,), item=1)
    aq_reenable = Command(turn=120, player=1, type=T.AUTOQUEUE, units=(9,), proto_id=2)
    assert id(manual_v) not in cancels.cancelled_orders([aq_on, manual_v, cancel_aq, aq_reenable], data)

    # Research at an auto-queue building only counts as cancelled if clicked again later
    aq_b = Command(turn=10, player=1, type=T.AUTOQUEUE, units=(7,), proto_id=1)
    res_once = Command(turn=50, player=1, type=T.RESEARCH, units=(7,), tech_id=10)
    res_cancel = Command(turn=60, player=1, type=T.CANCEL, units=(7,), item=1)
    assert id(res_once) not in cancels.cancelled_orders([aq_b, res_once, res_cancel], data)
    res_again = Command(turn=150, player=1, type=T.RESEARCH, units=(7,), tech_id=10)
    assert id(res_once) in cancels.cancelled_orders([aq_b, res_once, res_cancel, res_again], data)


def test_losing_resignation_near_end_stops_judging_winners():
    players = [SimpleNamespace(id=1, team=1), SimpleNamespace(id=2, team=2)]
    cmds = [Command(turn=int(600 * 20), player=2, type=T.RESIGN, subject=2)]
    r = SimpleNamespace(duration_seconds=720.0, players=players, commands=cmds, me=players[0], file_hash='x',
                      player=lambda pid: next((p for p in players if p.id == pid), None))
    assert analysis.decided_at(r) == (1, 600.0)
    assert analysis.end_of_play(r, 1) == 600.0
    assert analysis.end_of_play(r, 2) == 600.0


def test_replay_date_parsed_from_filename():
    g1 = library.GameRef('replay:a', None, Path('2026-10-13_2045_nile-shallows_6p_deadbeef01.mythrec'))
    assert g1.played_at == datetime(2026, 10, 13, 20, 45)
    g2 = library.GameRef('replay:b', None, Path('player-replay-2026-09-02-22-55-29z-rm-elysium.mythrec'))
    assert isinstance(g2.played_at, datetime) and g2.played_at.year == 2026
