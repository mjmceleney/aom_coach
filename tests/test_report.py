"""Reports, cross-game stats and MCP tool functions against the local data (skipped when absent)."""
from __future__ import annotations

import pytest

import csv
import gzip
import json
import math
import re
import statistics
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

from mcp.server.mcpserver.exceptions import ToolError

from aom_coach import (analysis, battlefield, coaching_guide, combat, construction, digest, economy, facts, favor, gamefiles, gametext, gathering, gods, habits, library, losses, mapdata, mcp_server, minutes,
                       naval, play_style, power_math, power_moments, powers, prepare, raid_response, relics, replay_benchmarks, report, snapshot, stats, strength, terrain, unit_choices, upgrades, techtree, training, unit_choices, villagers, walls)
from aom_coach.analysis import Outcome, end_of_play, resigned_at, summarize_player
from aom_coach.god_power_notes import GOD_POWER_NOTES
from aom_coach.aomstats import MatchStore
from aom_coach.cancels import cancelled_orders
from aom_coach.commands import Command, CommandType
from aom_coach.gamedata import Tech, god_key
from aom_coach.library import canonical_god, find_game, latest_game_data
from aom_coach.places import Places
from aom_coach.replay import Replay, load_replay
from aom_coach.xmldata import XNode
from aom_coach.report import build_report, player_bases


def test_god_names_match_across_sources():
    assert god_key('Inari Ōkami') == god_key('InariOkami') == 'inariokami'
    assert god_key('Ame-no-Uzume') == god_key('AmeNoUzume')
    if latest_game_data() is None:
        pytest.skip('no replays')
    assert canonical_god('ares') == 'Ares' and canonical_god('fūjin') == 'Fujin'
    assert canonical_god('tsukuyomi') == 'Tsukuyomi' and canonical_god('not a god') == 'not a god'


def test_pick_stats_ignore_games_that_never_reached_the_age():
    rows = ([{'mythic_god': 'Artemis', 'win': w, 'duration_min': 30} for w in [True] * 6 + [False] * 4]
            + [{'mythic_god': 'Hephaestus', 'win': w, 'duration_min': 30} for w in [True] * 5 + [False] * 5]
            + [{'mythic_god': None, 'win': False, 'duration_min': 10}] * 20)
    s = stats._pick_stats(rows, 'mythic_god')
    assert s['reached'] == 20 and s['win_pct_when_not_reached'] == 0
    art, heph = s['picks']
    assert (art['pick'], art['win_pct'], heph['win_pct']) == ('Artemis', 60.0, 50.0)
    lo, hi = art['win_pct_95ci']
    assert lo < 60 < hi and lo <= heph['win_pct']  # 10 games each: not distinguishable


def test_god_option_tree_and_domains():
    data = latest_game_data()
    if data is None:
        pytest.skip('no replays')
    tree = gods.options(data, 'Hades')
    assert [{gods.describe_pick(data, t)['god'] for t in ts} for ts in tree.values()] == [
        {'Athena', 'Ares'}, {'Apollo', 'Aphrodite'}, {'Hephaestus', 'Artemis'}]
    aphrodite = gods.describe_pick(data, data.tech_named('HeroicAgeAphrodite'))
    assert aphrodite['naval_only_techs'] == ['Argonauts']
    apollo = {t['tech']: t['domains'] for t in gods.describe_pick(data, data.tech_named('HeroicAgeApollo'))['techs']}
    assert apollo['Oracle'] == ['general'] and apollo['Anastrophe'] == ['naval', 'naval_only']
    artemis = {t['tech']: t['domains'] for t in gods.describe_pick(data, data.tech_named('MythicAgeArtemis'))['techs']}
    assert artemis['BeastSlayer'] == ['hero']  # not naval just because a few heroes are ships


def test_combat_math_layers_upgrades():
    data = latest_game_data()
    if data is None:
        pytest.skip('no replays')
    g = combat.unit_stats(data.find('Gastraphetoros'))
    assert g.attacks['RangedAttack'].damage == {'Pierce': 12.0} and not g.attacks['RangedAttack'].dot_on
    for name in ('MediumArchers', 'HeavyArchers'):  # +10% and +15% of BASE damage: additive
        combat.apply_tech(g, data.tech_named(name))
    assert g.attacks['RangedAttack'].damage['Pierce'] == pytest.approx(12 * 1.25)
    combat.apply_tech(g, data.tech_named('ShaftsOfPlague'))
    atk = g.attacks['RangedAttack']
    assert atk.damage['Pierce'] == pytest.approx(12 * 1.35) and atk.dot_on and atk.dot == 0.25
    combat.apply_tech(g, data.tech_named('CopperShields'))  # 10% less pierce damage taken
    assert g.armor['Pierce'] == pytest.approx(1 - 0.85 * 0.9)
    combat.apply_tech(g, data.tech_named('OlympianWeapons'))  # +1 multiplier vs myth units
    assert atk.bonus['MythUnit'] == pytest.approx(2.0)
    hoplite = combat.unit_stats(data.find('Hoplite'))
    direct, poison = combat.dps(g, hoplite)
    assert direct == pytest.approx(12 * 1.55 * (1 - 0.1) / 2.1) and poison == 0.25


def test_villager_gather_math():
    data = latest_game_data()
    if data is None:
        pytest.skip('no replays')
    v = economy.villager(data, 'Greek')
    assert v.rates['WoodResource'] == 1.0 and v.carry['Wood'] == 10.0
    vt = frozenset(data.find('VillagerGreek').unittypes | {'VillagerGreek'})
    before = economy.effective_rate(v, 'wood', walk_s=6)
    assert before == pytest.approx(10 / (10 / 1.0 + 6))
    economy.apply_eco(v, data.tech_named('HandAxe'), vt)  # +10% base rate, +5 carry
    assert v.rates['WoodResource'] == pytest.approx(1.1) and v.carry['Wood'] == 15
    assert economy.effective_rate(v, 'wood', walk_s=6) == pytest.approx(15 / (15 / 1.1 + 6))
    assert economy.effective_rate(v, 'temple favor') == pytest.approx(0.1)  # praying: no drop-off walk


def test_power_categories_from_game_data():
    data = latest_game_data()
    if data is None:
        pytest.skip('no replays')
    cat = lambda n: powers.category(next(p for p in data.powers if p.name == n).details())
    assert cat('Pestilence') == 'offensive (buildings)' and cat('Frost') == 'offensive (army)'
    assert cat('Sentinel') == 'summon' and cat('Restoration') == 'support'
    assert cat('GreatHunt') == 'economy' and cat('UnderworldPassage') == 'utility'
    pest = next(p for p in data.powers if p.name == 'Pestilence').details()
    assert pest['radius'] == 50 and pest['affects'] == 'Enemy' and pest['favor_cost'] == 50
    assert cat('ForestFire') == 'offensive (buildings)' and cat('Inferno') == 'offensive'  # from god_power_notes


def test_strategy_note_names_exist_in_game_data():
    data = latest_game_data()
    if data is None:
        pytest.skip('no replays')
    names = {p.name for p in data.powers}
    assert set(GOD_POWER_NOTES) <= names
    assert powers.strategy_note('Frost') == GOD_POWER_NOTES['Frost']['note']
    assert powers.strategy_note('Restoration') == GOD_POWER_NOTES['Restoration']['note']
    assert powers.strategy_note('__unnoted__') == powers.NO_NOTE
    assert mcp_server.lookup('Frost')['strategy_note'] == GOD_POWER_NOTES['Frost']['note']
    assert mcp_server.lookup('ForestFire')['god_power']['strategy_note'] == GOD_POWER_NOTES['ForestFire']['note']  # also a unit
    assert 'strategy_note' not in mcp_server.lookup('Hoplite') and 'god_power' not in mcp_server.lookup('Hoplite')


def test_prayer_curve_and_power_costs():
    assert favor.prayer_per_min(1) == 6 and favor.prayer_per_min(13) == 41
    assert favor.prayer_per_min(13, 0.02) == pytest.approx(41 + 13 * 1.2)  # Golden Apples: flat per villager
    assert favor.villagers_for(41) == 13 and favor.villagers_for(0) == 0
    d = {'favor_cost': 60, 'repeat_cost': 10}
    assert [favor.power_cast_cost(d, k) for k in range(3)] == [0, 60, 70]  # first cast free


def test_devotion_burst_and_trickle_match_wiki():
    # wiki: 18, 17.14, 16.31 ... 7.07 for the 20th Settler (game data: 18 shrinking to 0.2x by 300 favor earned)
    earned, bursts = 0.0, []
    for _ in range(20):
        bursts.append(18 * favor.devotion_scale(earned, 0, 300, 0.2))
        earned += bursts[-1]
    assert [round(b, 2) for b in bursts[:3]] == [18, 17.14, 16.31] and round(bursts[-1], 2) == 7.07
    assert favor.devotion_scale(300, 0, 300, 0.2) == pytest.approx(0.2)  # floor: 3.6 favor
    assert favor.devotion_trickle_per_min(1) == pytest.approx(3.0)
    assert favor.devotion_trickle_per_min(15) == favor.devotion_trickle_per_min(40) == pytest.approx(0.374 * 60)


def test_norse_combat_favor_matches_wiki():
    # wiki Favor/Formulae: 100 favor at 8,000 damage, 300 at 30,182, 1,000 at 142,182 (Odin: 113,745)
    assert favor.combat_favor(8000, 'Thor') == pytest.approx(100)
    assert favor.combat_favor(30182, 'Thor') == pytest.approx(300, abs=0.5)
    assert favor.combat_favor(142182, 'Thor') == pytest.approx(1000, abs=0.5)
    assert favor.combat_favor(113745, 'Odin') == pytest.approx(1000, abs=0.5)
    assert favor.damage_for_combat_favor(300, 'Thor') == pytest.approx(30182, rel=1e-3)


def test_segments_merge_stretches_at_one_place():
    rows = [(60, 12, 'home'), (120, 30, 'home'), (180, 20, 'front'), (240, 15, 'home')]
    assert digest._segments(rows) == [{'start': 60, 'end': 120, 'units': 30, 'place': 'home'},
                                      {'start': 180, 'end': 180, 'units': 20, 'place': 'front'},
                                      {'start': 240, 'end': 240, 'units': 15, 'place': 'home'}]


def test_town_bell_clicks_toggle_ring_and_all_clear():
    bell = lambda t, tc: SimpleNamespace(type=CommandType.TOWN_BELL, units=(tc,), seconds=t)
    clicks = [bell(10, 1), bell(30, 1), bell(40, 2), bell(50, 1)]
    assert raid_response._bell_rings(clicks) == [(10, 30), (40, math.inf), (50, math.inf)]


def _loss_replay(commands, resign=None):
    players = [SimpleNamespace(id=1, team=1, name='a'), SimpleNamespace(id=2, team=2, name='b')]
    commands = sorted(commands, key=lambda c: c.turn)
    if resign:
        commands.append(Command(turn=resign * 20, player=1, type=CommandType.RESIGN, subject=1))
    return SimpleNamespace(players=players, commands=commands, world=[], duration_seconds=2000, data=None,
                           commands_for=lambda pid: [c for c in commands if c.player == pid])


def _attack(t, target, n=3, point=None):
    return Command(turn=t * 20, player=2, type=CommandType.TASK, units=tuple(range(5000, 5000 + n)), target_unit=target,
                   points=(point,) if point else ())


def _train(t, building):
    return Command(turn=t * 20, player=1, type=CommandType.TRAIN, units=(building,))


def test_loss_signals():
    slot = 700
    old, new = (1 << 18) | slot, (2 << 18) | slot
    used = lambda t, i: Command(turn=t * 20, player=2, type=CommandType.TASK, units=(i,))
    find = lambda *cmds, **kw: {x.id: x for x in losses.find_losses(_loss_replay(list(cmds), **kw), [])}
    # a newer id in the slot: gone, with no attack needed
    x = find(_train(100, old), used(500, new))[old]
    assert (x.confidence, x.gone_by, x.lost_at) == ('gone', 500, 500)
    # the old id named well after the newer id disproves the reuse
    assert old not in find(_train(600, old), used(500, new))
    # a slot reused after the owner resigned says nothing: their buildings go anyway
    assert old not in find(_train(100, old), used(500, new), resign=400)
    # attacked and never used again: likely, or only possible with few attackers or near the end of its owner's game
    assert find(_train(100, old), _attack(500, old, n=10))[old].confidence == 'likely'
    assert find(_train(100, old), _attack(500, old, n=9))[old].confidence == 'possible'
    assert find(_train(100, old), _attack(1900, old, n=10))[old].confidence == 'possible'
    assert find(_train(100, old), _attack(300, old, n=10), resign=400)[old].confidence == 'possible'
    # used after the attack, or attacked by too few units: not lost
    assert old not in find(_train(600, old), _attack(500, old, n=10))
    assert old not in find(_train(100, old), _attack(500, old, n=2))


def test_a_delete_order_shows_its_owner_removed_the_building():
    delete = lambda t, i, player=1: Command(turn=t * 20, player=player, type=CommandType.DELETE, units=(i,))
    find = lambda *cmds, bs=(): {x.id: x for x in losses.find_losses(_loss_replay(list(cmds)), list(bs))}
    # a building known by its id, even after an attack
    x = find(_train(100, 9000), _attack(200, 9000, n=10), delete(300, 9000))[9000]
    assert (x.confidence, x.gone_by, x.lost_at, x.last_attack) == ('deleted', 300, 300, 200)
    # someone else's delete means nothing
    assert 9000 not in find(_train(100, 9000), delete(300, 9000, player=2))
    # a foundation no other order names: its id is younger than the next higher id to be named, here at 110
    foundation = battlefield.Building(1, 'House', 'other', (50.0, 60.0), at=100.0)
    older = battlefield.Building(1, 'House', 'other', (70.0, 60.0), at=20.0)
    named = Command(turn=110 * 20, player=1, type=CommandType.TASK, units=(9001,))
    x = find(named, delete(115, 9000), bs=(older, foundation))[9000]
    assert x.building is foundation and x.confidence == 'deleted' and foundation.lost_at == 115 and math.isinf(older.lost_at)
    # with no build order just before it, it was a unit
    assert not find(delete(500, 9000), bs=(battlefield.Building(1, 'House', 'other', (50.0, 60.0), at=100.0),))


def test_orders_link_ids_to_buildings_by_exact_position():
    b = battlefield.Building(1, 'Barracks', 'military', (50.0, 60.0), at=100.0)
    decoy = battlefield.Building(1, 'Barracks', 'military', (50.5, 60.0), at=100.0)
    replay = _loss_replay([_attack(500, 9000, n=10, point=(50.0, 1.0, 60.0))])
    [x] = losses.find_losses(replay, [decoy, b])
    assert x.building is b and b.id == 9000 and b.lost_at == 500 and math.isinf(decoy.lost_at)
    # not linked to a building ordered later, and an unlinked target is an unknown unit, not a loss
    later = battlefield.Building(1, 'Barracks', 'military', (50.0, 60.0), at=600.0)
    assert losses.find_losses(_loss_replay([_attack(500, 9000, point=(50.0, 1.0, 60.0))]), [later]) == []


def test_a_new_building_on_the_same_spot_shows_the_old_one_went():
    building = lambda name, at, owner=1, xz=(50.0, 60.0): battlefield.Building(owner, name, 'military', xz, at=at)
    find = lambda *bs: {id(x.building): x for x in losses.find_losses(_loss_replay([]), list(bs))}
    old, new = building('Barracks', 100.0), building('Barracks', 400.0)
    x = find(old, new)[id(old)]
    assert x.confidence == 'gone' and x.gone_by == 400 and x.id is None and old.lost_at == 400
    assert old.standing(400) and not old.standing(401) and new.standing(401) and id(new) not in find(old, new)
    # a quick repeat is a retry, and walls get redrawn
    assert not find(building('Barracks', 100.0), building('Barracks', 130.0))
    assert not find(building('WallLong', 100.0), building('WallLong', 400.0))
    # an overlapping one counts, another spot says nothing, and a different owner's building on the spot does
    near = building('Barracks', 100.0)
    assert find(near, building('Barracks', 400.0, xz=(50.0, 60.7)))[id(near)].gone_by == 400
    assert not find(building('Barracks', 100.0), building('Barracks', 400.0, xz=(53.0, 60.0)))
    other = building('TownCenter', 100.0)
    assert find(other, building('TownCenter', 400.0, owner=2))[id(other)].gone_by == 400
    # retries of the same building both go when it is rebuilt
    first, retry, rebuild = building('House', 100.0), building('House', 110.0), building('House', 500.0)
    assert {id(first), id(retry)} <= set(find(first, retry, rebuild))
    # nothing built by a player who has resigned counts: their buildings go anyway
    late = building('Barracks', 100.0)
    assert not losses.find_losses(_loss_replay([], resign=300), [late, building('Barracks', 400.0, owner=2)])


def _train_replay(orders, techs=(), protos=None):
    """A replay stub: orders are (seconds, building, proto id), techs are (seconds, tech id)."""
    commands = [Command(turn=round(t * 20), player=1, type=CommandType.TRAIN, units=(b,), proto_id=p) for t, b, p in orders]
    commands += [Command(turn=round(t * 20), player=1, type=CommandType.RESEARCH, tech_id=i) for t, i in techs]
    commands.sort(key=lambda c: c.turn)
    data = SimpleNamespace(civs=[], proto=lambda i: protos[i], tech=lambda i: None, tech_named=lambda n: None)
    player = SimpleNamespace(id=1, civ='x', team=1, name='a')
    return SimpleNamespace(players=[player], commands=commands, data=data, duration_seconds=1000,
                           commands_for=lambda pid: commands, orders_for=lambda pid: commands)


def _unit(seconds=10.0, category='military'):
    return SimpleNamespace(name='u', train_seconds=seconds, category=category, population=2, unittypes=frozenset())


def test_each_building_trains_its_own_queue():
    u = _unit()
    one = training.training_items(_train_replay([(100, 7, 0)] * 3, protos=[u]))[1]
    assert [i.finished for i in one] == [110, 120, 130] and [i.started for i in one] == [100, 110, 120]
    # the same orders across two buildings finish sooner
    two = training.training_items(_train_replay([(100, 7, 0), (100, 8, 0), (100, 7, 0)], protos=[u]))[1]
    assert sorted(i.finished for i in two) == [110, 110, 120]
    # an order after the queue has emptied starts at once
    late = training.training_items(_train_replay([(100, 7, 0), (500, 7, 0)], protos=[u]))[1]
    assert late[1].started == 500 and late[1].finished == 510


def _tech(name, seconds, tech_id):
    return SimpleNamespace(id=tech_id, name=name, research_seconds=seconds, is_age_up=False, techtype=None,
                           flags=frozenset(), node=None)


def _queue(events, greek=False, protos=(), techs=()):
    """A replay stub: events are (seconds, kind, what) on one building, kind being train, research or prequeue."""
    types = {'train': CommandType.TRAIN, 'research': CommandType.RESEARCH, 'prequeue': CommandType.RESEARCH_QUEUED}
    commands = [Command(turn=round(t * 20), player=1, type=types[k], units=(7,),
                        proto_id=x if k == 'train' else None, tech_id=x if k != 'train' else None) for t, k, x in events]
    data = SimpleNamespace(civs=[SimpleNamespace(name='x', culture='Greek')] if greek else [],
                           proto=lambda i: protos[i], tech=lambda i: techs[i], tech_named=lambda n: None,
                           requirements=lambda t: {})
    replay = SimpleNamespace(players=[SimpleNamespace(id=1, civ='x', team=1, name='a')], commands=commands, data=data,
                             duration_seconds=1000, commands_for=lambda pid: commands, orders_for=lambda pid: commands)
    return training.training_items(replay)[1], training.research_items(replay)[1]


def test_research_holds_up_the_units_clicked_after_it():
    # two units, a tech, two more units: in the order clicked
    units, research = _queue([(0, 'train', 0), (0, 'train', 0), (0, 'research', 0), (0, 'train', 0), (0, 'train', 0)],
                             protos=[_unit()], techs=[_tech('T', 30, 0)])
    assert [i.finished for i in units] == [10, 20, 60, 70]
    assert research[0].started == 20 and research[0].finished == 50


def test_greek_heroes_train_alongside_the_queue():
    protos = [_unit(), _unit(20, 'hero')]
    orders = [(0, 'train', 0), (0, 'train', 1), (0, 'train', 0)]
    units, _ = _queue(orders, greek=True, protos=protos)
    assert [i.finished for i in units] == [10, 20, 20]  # neither waits for the other
    units, _ = _queue(orders, greek=False, protos=protos)
    assert [i.finished for i in units] == [10, 30, 40]  # other cultures' heroes take their turn


def test_prequeued_research_jumps_the_queue_and_keeps_progress():
    # a 12s unit with 3s left is interrupted by a 30s tech, then still has only 3s left
    units, research = _queue([(0, 'train', 0), (0, 'train', 0), (9, 'prequeue', 0)],
                             protos=[_unit(12)], techs=[_tech('T', 30, 0)])
    assert research[0].started == 9 and research[0].finished == 39
    assert units[0].finished == 42 and units[1].finished == 54
    assert units[0].spans == [(0, 9), (39, 42)]
    # a normal click waits its turn instead
    units, research = _queue([(0, 'train', 0), (0, 'train', 0), (9, 'research', 0)],
                             protos=[_unit(12)], techs=[_tech('T', 30, 0)])
    assert research[0].started == 24 and units[1].finished == 24


def test_only_the_last_click_of_a_repeated_tech_counts():
    units, research = _queue([(0, 'prequeue', 0), (100, 'prequeue', 0)], techs=[_tech('T', 30, 0)])
    assert len(research) == 1 and research[0].started == 100 and research[0].finished == 130


def test_research_time_counts_in_production_use():
    units, research = _queue([(0, 'train', 0), (10, 'research', 0)], protos=[_unit()], techs=[_tech('T', 170, 0)])
    assert training.production_review(units, 180, research)['windows'][0]['in_use_share'] == 1.0
    assert training.production_review(units, 180)['windows'][0]['in_use_share'] == round(10 / 180, 2)


def test_techs_change_train_time_once_in_effect():
    u = _unit()
    effect = SimpleNamespace(attrs={'type': 'Data', 'subtype': 'TrainPoints', 'relativity': 'Percent', 'amount': '0.5'},
                             findall=lambda tag: [SimpleNamespace(text='u')])
    tech = SimpleNamespace(node=SimpleNamespace(find=lambda tag: SimpleNamespace(findall=lambda t: [effect])))
    assert training.train_seconds(u, training.SpeedTechs([(50, tech)]), 40) == 10
    assert training.train_seconds(u, training.SpeedTechs([(50, tech)]), 60) == 5


def test_production_review_shows_use_and_gaps():
    u = _unit(60)
    items = training.training_items(_train_replay([(0, 7, 0), (0, 8, 0), (600, 7, 0)], protos=[u]))[1]
    r = training.production_review(items, 720)
    assert r['military_buildings_used'] == 2
    assert r['windows'][0]['in_use_share'] == round(120 / 360, 2) and r['windows'][1]['in_use_share'] == 0
    assert r['gaps'] == ['1:00-10:00 (9:00)']
    # heroes and myth units come from buildings with other jobs, so they do not count
    hero = training.training_items(_train_replay([(0, 9, 0)], protos=[_unit(category='hero')]))[1]
    assert training.production_review(hero, 720)['military_buildings_used'] == 0


def test_lookup_finds_god_powers():
    if latest_game_data() is None:
        pytest.skip('no replay')
    assert mcp_server.lookup('CeaseFire')['active_s'] == 30
    assert mcp_server.lookup('Toxotes')['name'] == 'Toxotes'  # units still come first


def test_villagers_train_one_at_a_time_while_auto_queue_is_on():
    made = lambda clicks, busy=(), end=100: villagers.made_while_on(clicks, list(busy), end, lambda at: 10.0)
    # on until the end, and one that would finish after the end does not count
    assert made([0.0], end=35) == [10, 20, 30]
    # the one in progress finishes after the click that turns it off, and no more start
    assert made([0.0, 15.0], end=100) == [10, 20]
    # back on: it picks up from then, not during the off stretch
    assert made([0.0, 5.0, 50.0], end=70) == [10, 60, 70]
    # still finishing when turned back on, the next one waits for it
    assert made([0.0, 5.0, 6.0], end=30) == [10, 20, 30]
    # research waits for the villager in progress, then villagers resume with no new click
    assert made([0.0], busy=[(15.0, 40.0)], end=70) == [10, 20, 55, 65]
    # work before it was on changes nothing, and work still running holds it up
    assert made([50.0], busy=[(0.0, 10.0)], end=70) == [60, 70]
    assert made([50.0], busy=[(45.0, 55.0)], end=75) == [65, 75]


def test_the_build_formula_shares_work_among_builders():
    # the wiki's rule: the best builder in full, the second at 60%, the rest at 30%
    assert construction.unified_rate(0, 1) == 0
    assert construction.unified_rate(1, 1) == 1
    assert construction.unified_rate(2, 1) == 1.6
    assert construction.unified_rate(4, 1) == pytest.approx(2.2)
    assert construction.unified_rate(4, 0.75) == pytest.approx(1.65)
    order = Command(turn=0, player=1, type=CommandType.BUILD, units=(1, 2), pos=(50.0, 1.0, 60.0))
    assert construction._finish(order, [], 16.0, 1.0) == pytest.approx(10.0)
    # 8 points in 5 seconds, then 8 more at a rate of 2.2 with four builders; an order elsewhere changes nothing
    join = Command(turn=100, player=1, type=CommandType.TASK, units=(3, 4), points=((50.0, 1.0, 60.0),))
    away = Command(turn=120, player=1, type=CommandType.TASK, units=(5,), points=((90.0, 1.0, 60.0),))
    assert construction._finish(order, [join, away], 16.0, 1.0) == pytest.approx(5 + 8 / 2.2)
    # builders who arrive after it is finished do not count
    assert construction._finish(order, [Command(turn=400, player=1, type=CommandType.TASK, units=(3,),
                                                points=((50.0, 1.0, 60.0),))], 16.0, 1.0) == pytest.approx(10.0)


def test_a_building_whose_builders_all_left_early_was_abandoned():
    order = Command(turn=0, player=1, type=CommandType.BUILD, units=(1, 2), pos=(50.0, 1.0, 60.0))
    task = lambda t, units, x, queued=False: Command(turn=t * 20, player=1, type=CommandType.TASK, units=units,
                                                     points=((x, 1.0, 60.0),), queued=queued)
    abandoned = lambda *later: construction._abandoned(order, list(later), 160.0, 1.0)  # 100 seconds with both builders
    assert abandoned(task(10, (1, 2), 200.0)) == 10
    assert abandoned(task(10, (1,), 200.0), task(20, (2,), 200.0)) == 20
    # one builder stays, the order away was shift-queued, or it was nearby, such as the next foundation of a row
    assert abandoned(task(10, (1,), 200.0)) is None
    assert abandoned(task(10, (1, 2), 200.0, queued=True)) is None
    assert abandoned(task(10, (1, 2), 90.0)) is None
    # sent back to the spot, or left with over half of it built
    assert abandoned(task(10, (1, 2), 200.0), task(30, (3,), 50.0)) is None
    assert abandoned(task(60, (1, 2), 200.0)) is None


def test_a_building_that_produced_anything_was_finished():
    find = lambda *cmds, bs=(): {id(x.building): x for x in losses.find_losses(_loss_replay(list(cmds)), list(bs))}
    foundation = battlefield.Building(1, 'TownCenter', 'town_center', (50.0, 60.0), at=100.0, abandoned_at=115.0)
    x = find(bs=(foundation,))[id(foundation)]
    assert (x.confidence, x.lost_at) == ('unfinished', 115.0) and not foundation.standing(116)
    # an auto-queue order on it, even one later cancelled, proves it was built
    built = battlefield.Building(1, 'TownCenter', 'town_center', (50.0, 60.0), at=100.0, abandoned_at=115.0)
    rally = Command(turn=200 * 20, player=1, type=CommandType.TASK, units=(1,), target_unit=9000, points=((50.0, 1.0, 60.0),))
    auto = Command(turn=300 * 20, player=1, type=CommandType.AUTOQUEUE, units=(9000,))
    assert id(built) not in find(rally, auto, bs=(built,)) and built.standing(400)


def test_server_instructions_fit_what_clients_deliver():
    assert len(mcp_server.INSTRUCTIONS) < 4096  # Claude Code cuts them off there; the rest goes in coaching_guide
    assert 'coaching_guide()' in mcp_server.INSTRUCTIONS and 'Never give map coordinates' in mcp_server.COACHING_GUIDE
    guide = mcp_server.coaching_guide()
    assert 'Suggested workflow' in guide and 'Areas of advisement' in guide and 'Naval play' in guide
    # every caveat and digest note, once each, grouped by source
    for note in [*report.CAVEATS['replay'], *report.CAVEATS['aomstats'], *digest.NOTES]:
        assert guide.count(f'- {note}\n') == 1
    assert guide.index('### replay') < guide.index('### aomstats') < guide.index('### digest flags')


def test_coaching_guide_points_at_the_review_page():
    assert str(coaching_guide.REVIEW_PAGE) in mcp_server.coaching_guide()
    page = coaching_guide.REVIEW_PAGE.read_text(encoding='utf-8')
    assert '<title>' in page and 'id="strength-data"' in page and 'aomstats.io' in page


def test_coaching_guide_adds_user_instructions(tmp_path, monkeypatch):
    monkeypatch.setattr(mcp_server, 'USER_INSTRUCTIONS_DIR', tmp_path)
    (tmp_path / 'README.md').write_text('how this folder works')
    plain = mcp_server.COACHING_GUIDE + mcp_server.source_caveats()
    assert mcp_server.coaching_guide() == plain  # nothing but the README: the guide alone
    (tmp_path / 'style.md').write_text('Keep reviews under a page.\n')
    guide = mcp_server.coaching_guide()
    assert guide.startswith(plain) and '### style.md\n\nKeep reviews under a page.' in guide
    assert 'how this folder works' not in guide


AGE_ORDER = [label for label, _ in techtree.AGES]


def test_tech_tree_shows_a_god_age_by_age():
    tree = mcp_server.tech_tree('Zeus')
    assert list(tree['ages']) == AGE_ORDER and tree['culture'] == 'Greek'
    archaic, classical = tree['ages']['archaic'], tree['ages']['classical']
    assert archaic['god_powers'][0]['god_power'] == 'Bolt' and archaic['god_powers'][0]['cooldown_s'] == 90
    assert {g['god'] for g in archaic['minor_gods_to_reach_next_age']} == {'Athena', 'Hermes'}
    assert classical['train']['MilitaryAcademy'] == ['Hoplite'] and 'MilitaryAcademy' in classical['buildings_unlocked']
    athena = next(g for g in archaic['minor_gods_to_reach_next_age'] if g['god'] == 'Athena')
    assert athena['train'] == {'Temple': ['Minotaur']} and athena['requires'] == {'all_of': ['AbstractTemple']}
    assert list(mcp_server.tech_tree('Zeus', 'heroic')['ages']) == ['heroic']


def test_tech_tree_covers_every_major_god_and_only_them():
    data = latest_game_data()
    for civ in data.civs[1:]:
        tree = techtree.tech_tree(data, civ.name)
        assert tree and all(tree['ages'][a].get('minor_gods_to_reach_next_age') for a in AGE_ORDER[:3]), civ.name
    with pytest.raises(ToolError, match='not a major god'):
        mcp_server.tech_tree('Athena')  # a minor god


def test_tech_tree_places_techs_researched_by_units_and_with_odd_spelling():
    data = latest_game_data()
    odin = techtree.tech_tree(data, 'Odin')['ages']['archaic']
    assert 'HandAxe' in odin['research']['OxCart']
    assert data.researched_at('SunDriedMudBrick')  # the town center's list spells it SundriedMudBrick


def test_requirements_tell_any_of_from_all_of():
    data = latest_game_data()
    assert data.requirements(data.tech_named('HeroicAgeApollo')) == {'any_of': ['Armory', 'Market']}
    assert data.requirements(data.tech_named('HeavySpearmen')) == {'all_of': ['researched MediumSpearmen']}
    assert data.requirements(data.tech_named('MediumSpearmen')) == {}


def test_lookup_shows_where_things_sit_in_the_tree():
    hoplite = mcp_server.lookup('Hoplite')
    assert hoplite['trained_at'] == ['MilitaryAcademy'] and hoplite['unlocked_by'] == ['ClassicalAgeGreek']
    apollo = mcp_server.lookup('HeroicAgeApollo')
    assert apollo['requires'] == {'any_of': ['Armory', 'Market']} and 'ClassicalAgeZeus' in apollo['unlocked_by']
    assert 'ArchaicAgeZeus' in mcp_server.lookup('Bolt')['unlocked_by']
    temple = mcp_server.lookup('Temple')  # shared by every culture: must stay small
    assert 'Hoplite' not in temple['trains'] and 'tech_tree(god)' in temple['trains'][-1]


def test_string_table_is_read_from_a_bar_archive(tmp_path, monkeypatch):
    table = 'ID = "STR_A"   ;   Str = "Say \\"hi\\"\\nnow <icon=\\"x\\">"\r\nID = "STR_B" ; Str = "Starts with ${SOME_VALUE} Favor.\r\n• More." ; Symbol = "c"\r\n'.encode()
    name = gametext._STRING_TABLE.encode('utf-16le')
    root_name = 'game\\data\\'.encode('utf-16le')
    directory_offset = 304 + len(table)
    header = b'ESPN' + bytes(284) + directory_offset.to_bytes(8, 'little') + bytes(8)
    entry = (304).to_bytes(8, 'little') + len(table).to_bytes(4, 'little') * 3
    directory = (len(root_name) // 2).to_bytes(4, 'little') + root_name + (1).to_bytes(4, 'little') + entry \
        + (len(name) // 2).to_bytes(4, 'little') + name + bytes(4)
    (tmp_path / 'data').mkdir()
    (tmp_path / 'data' / 'Data.bar').write_bytes(header + table + directory)
    monkeypatch.setenv('AOM_COACH_GAME_DIR', str(tmp_path))
    gametext.strings.cache_clear()
    try:
        assert gametext.strings() == {'STR_A': 'Say "hi" now', 'STR_B': 'Starts with X Favor. • More.'}
    finally:
        gametext.strings.cache_clear()


def test_compressed_bar_files_are_read():
    block = bytes([0x32]) + b'abc' + (3).to_bytes(2, 'little')  # 3 literals, then copy 6 bytes from 3 back
    assert gamefiles._lz4_block(block) == b'abcabcabc'


def test_effects_are_all_shown_in_plain_terms():
    effects = mcp_server.lookup('ArchaicAgeGaia')['effects']
    assert not any('more' in e for e in effects)  # no cut-off
    assert 'Cost Food: x0.65 -> HandAxe, BowSaw, Carpenters, Pickaxe, ShaftMine, Quarry' in effects  # same change, one line
    assert 'Cost Favor: -25% of base -> VillagerAtlanteanToHero' in effects
    assert 'can research: Channels' in effects
    assert 'Pierce damage taken: -15% -> HumanSoldier, Hero, LogicalTypeShipNotHero' in mcp_server.lookup('VolcanicForge')['effects']
    leto = next(p for p in mcp_server.god_options(god='Gaia', age='classical')['ages']['classical'] if p['god'] == 'Leto')
    assert len(next(t for t in leto['techs'] if t['tech'] == 'VolcanicForge')['effects']) == 2


def test_on_hit_effects_show_their_numbers():
    poison = 'poison: 0.2 Divine per second for 3 s, on Unit, not AbstractSiegeWeapon'
    murmillo = mcp_server.lookup('Murmillo')
    assert next(a for a in murmillo['attacks'] if a['name'] == 'HandAttack')['on_hit'] == [
        poison + ' (off until a tech turns it on)']  # the bleed visual is left out
    assert murmillo['on_hit_turned_on_by'] == ['BiteOfTheShark']
    effects = mcp_server.lookup('BiteOfTheShark')['effects']
    assert f'turns on HandAttack {poison} -> Murmillo, MurmilloHero' in effects
    assert not any('Attach' in e for e in effects)


def test_lookup_spells_out_favor_per_cast():
    carnivora = mcp_server.lookup('Carnivora')['god_power']
    assert carnivora['favor_per_cast'] == {'first': 0.0, 'second': 20.0, 'third': 25.0, 'each_later_adds': 5.0}
    assert 'favor_cost' not in carnivora and 'repeat_cost' not in carnivora


def test_tech_tree_gives_the_start():
    gaia = mcp_server.tech_tree('Gaia', age='archaic')
    assert gaia['starting_units'] == {'Oracle': 3, 'VillagerAtlanteanHero': 2}
    assert gaia['starting_resources'] == {'Food': 275.0, 'Wood': 250.0, 'Gold': 75.0}


def test_game_text_is_optional(tmp_path, monkeypatch):
    monkeypatch.setenv('AOM_COACH_GAME_DIR', str(tmp_path))
    gametext.strings.cache_clear()
    try:
        assert gametext.strings() == {}
        hoplite = mcp_server.lookup('Hoplite')
        assert hoplite['display_name'] == 'Hoplite' and 'description' not in hoplite
        assert mcp_server.tech_tree('Zeus')['ages']['classical']['train']['MilitaryAcademy'] == ['Hoplite']
    finally:
        gametext.strings.cache_clear()


needs_game_text = pytest.mark.skipif(not gametext.strings(), reason='the game is not installed here')


@needs_game_text
def test_lookup_takes_in_game_names_and_gives_descriptions():
    assert mcp_server.lookup('Survival Equipment')['name'] == 'HuntingEquipment'
    assert mcp_server.lookup("Yinglong's Wrath")['power'] == 'YinglongsWrath'
    assert mcp_server.lookup('Toxotes')['name'] == 'Toxotes' and mcp_server.lookup('Tox')['name'] == 'Toxotes'
    assert 'bolt of lightning' in mcp_server.lookup('Bolt')['description']


@needs_game_text
def test_god_options_describe_god_powers():
    data = latest_game_data()
    pick = gods.describe_pick(data, data.tech_named('ClassicalAgeAthena'))
    assert pick['god_powers'][0]['power'] == 'Restoration' and 'heal' in pick['god_powers'][0]['description']


def _power(data, name):
    return next(p for p in data.powers if p.name == name)


def test_power_numbers_give_what_a_god_power_does_and_not_how_it_looks():
    data = latest_game_data()
    numbers = lambda name: power_math.power_numbers(data, _power(data, name))
    assert 'WorkRate Gather AbstractFarm (altamount=1.00): +150% of base -> EconomicUpgraded' in numbers('Rain')['effects']
    assert 'Hack damage taken: -35% -> HumanSoldier, AbstractWarship, LogicalTypeMythUnitNotTitan' in numbers('Bronze')['effects']
    assert numbers('Meteor')['damage_per_hit']['Meteor'][0]['damage'] == {'Crush': 580.0, 'Divine': 40.0}
    assert numbers('Meteor')['damage_per_hit']['Meteor'][0]['area'] == 8 and numbers('Meteor')['other_values']['numberofstrikes'] == 12
    assert numbers('DwarvenMine')['by_age']['HeroicAge'] == {'goldamount': 3000.01, 'gatherratemultiplier': 1.25}
    assert numbers('Lure')['by_age']['ArchaicAge'] == {'maxfood': 1200, 'numspawns': 3}  # numbered from 1 in the data
    assert numbers('BloodPact')['by_age']['MythicAge'] == {'GatherRate': 20, 'Damage': 3, 'MaxHP': 3}
    assert numbers('Tailwind')['unit_modifiers']['Speed'] == {'apply': 'Multiply', 'amount': 1.5}
    assert numbers('PlagueOfSerpents')['summons']['Serpent']['count'] == 14
    assert numbers('PlentyVault')['summons']['PlentyVault']['auras']['AutoGather']['rate']['Gold'] == 3.5
    assert numbers('CommunalHearth')['summons']['CommunalHearth']['auras']['GatherBonus']['modifymultiplier'] == 1.15
    boars = numbers('Gullinbursti')['summons']  # spelled GullinBursti in the god power, Gullinbursti on the unit
    assert len(boars) == 4 and boars['GullinburstiHeroic']['age'] == 'HeroicAge'
    assert 'CitadelCenter' in numbers('Citadel')['transforms_into']
    assert 'Gather' not in numbers('Creation')['summons']['VillagerChineseClay'].get('auras', {})  # ordinary villager work
    everything = json.dumps([numbers(p.name) for p in data.powers if p.is_god_power and not p.name.startswith(('AOTG', 'Gauntlet'))])
    assert not {'treebend', 'camerashake', 'throwdistance'} & set(re.findall(r'[a-z]+', everything))


def test_god_power_effects_work_in_the_tech_math():
    data = latest_game_data()
    villager = economy.villager(data, 'Greek')
    economy.apply_eco(villager, power_math.as_tech(_power(data, 'Rain')), data.find('VillagerGreek').unittypes)
    assert villager.rates['AbstractFarm'] == pytest.approx(0.7 + 0.7 * 1.5)

    hoplite = combat.unit_stats(data.find('Hoplite'))
    combat.apply_tech(hoplite, power_math.as_tech(_power(data, 'FlamingWeapons')))
    assert hoplite.attacks['HandAttack'].damage == pytest.approx({
        k: v * 1.6 for k, v in combat.unit_stats(data.find('Hoplite')).attacks['HandAttack'].damage.items()})

    hoplite = combat.unit_stats(data.find('Hoplite'))
    combat.apply_tech(hoplite, power_math.as_tech(_power(data, 'Bronze')))
    assert hoplite.armor['Hack'] == pytest.approx(1 - 0.6 * 0.65) and hoplite.armor['Crush'] == pytest.approx(0.99)
    assert power_math.as_tech(_power(data, 'Bolt')) is None


def test_one_hit_counts_armor_and_multipliers_that_reduce_damage():
    data = latest_game_data()
    attack = combat.unit_stats(data.find('Meteor')).attacks['HandAttack']
    assert combat.hit_damage(attack, combat.unit_stats(data.find('Hoplite'))) == pytest.approx(580 * 0.01 + 40)
    farm = combat.unit_stats(data.find('Farm'))
    no_bonus = sum(d * (1 - farm.armor.get(kind, 0)) for kind, d in attack.damage.items())
    assert combat.hit_damage(attack, farm) == pytest.approx(no_bonus * 0.1)


def _attack_with(bonus: dict) -> combat.Attack:
    return combat.Attack({'Hack': 10.0}, 2.0, 0.5, bonus)


def _target(*unittypes: str) -> combat.Stats:
    return combat.Stats('Target', frozenset(unittypes), 'military', 100.0, {'Hack': 0.5}, 4.0, {})


def test_damage_multipliers_apply_both_ways_and_multiply():
    assert combat.attack_dps(_attack_with({'Hero': 0.5}), _target('Hero')) == pytest.approx(10 * 0.5 * 0.5 / 2)  # used to ignore this
    assert combat.attack_dps(_attack_with({'Hero': 0.5}), _target('Ship')) == pytest.approx(10 * 0.5 / 2)
    both = {'AbstractCavalry': 2.0, 'AbstractArcher': 1.25}
    assert combat.attack_dps(_attack_with(both), _target('AbstractCavalry', 'AbstractArcher')) == pytest.approx(10 * 0.5 * 2.5 / 2)
    assert combat.attack_dps(_attack_with({'Hero': 0.5, 'AbstractCavalry': 1.5}), _target('Hero', 'AbstractCavalry')) \
        == pytest.approx(10 * 0.5 * 0.75 / 2)
    assert combat.attack_dps(combat.Attack({'Hack': 10.0}, 0.0, 0.5, {}), _target('Hero')) == 0


def test_survival_uses_average_damage_with_counters_weighted_up():
    def attacker(bonus=None):
        return combat.Stats('Attacker', frozenset(), 'military', 100.0, {'Hack': 0.5}, 4.0, {'HandAttack': _attack_with(bonus or {})})
    myth_unit = combat.Stats('MythUnit', frozenset({'AbstractMyth'}), 'myth', 100.0, {'Hack': 0.5}, 4.0, {'HandAttack': _attack_with({})})
    weak, counter = attacker(), attacker({'AbstractMyth': 6.0})
    # 4 weak attackers do 2.5 per second, 1 counter does 15: separate duels would average about 33 seconds
    counter_weight = 1 + combat.TARGETING_EFFICIENCY * 5  # the size of the multiplier sets the weight
    weighted = (4 * 2.5 + counter_weight * 15) / (4 + counter_weight)
    assert combat.unit_value(myth_unit, [(4, weak), (1, counter)], 1)['die'] == pytest.approx(100 / weighted)
    assert combat.unit_value(myth_unit, [(5, weak)], 1)['die'] == pytest.approx(100 / 2.5)  # no counters, plain average


def test_targeting_efficiency_blends_no_aiming_and_ideal_aiming(monkeypatch):
    def unit(name, types, bonus):
        return combat.Stats(name, frozenset(types), 'military', 100.0, {}, 4.0, {'HandAttack': combat.Attack({'Hack': 10.0}, 1.0, 0.5, bonus)})
    # each side's first attacker does 40 to the first target and 10 to the second, and its second the reverse
    anti_a, anti_b = unit('AntiA', {'B'}, {'A': 4.0}), unit('AntiB', {'A'}, {'B': 4.0})
    a, b = unit('TargetA', {'A'}, {}), unit('TargetB', {'B'}, {})
    attackers, targets = [(1, anti_a), (1, anti_b)], [(1, a), (1, b)]
    expected = {0.0: 100 / 50 + 100 / 50, 1.0: 100 / 40, 0.3: 0.7 * 4 + 0.3 * 2.5}  # at 1.0 both types die together
    for efficiency, seconds in expected.items():
        monkeypatch.setattr(combat, 'TARGETING_EFFICIENCY', efficiency)
        assert combat.fight(attackers, targets)['time_to_kill_enemy_s'] == pytest.approx(seconds)
    assert combat._seconds_with_ideal_aiming([[10.0, 0.0]], [100.0, 100.0]) == float('inf')  # nothing can hurt the second


def test_real_units_do_less_to_targets_they_are_weak_against():
    data = latest_game_data()
    minion, villager = combat.unit_stats(data.find('Minion')), combat.unit_stats(data.find('VillagerGreek'))
    no_bonus = sum(d * (1 - villager.armor.get(kind, 0)) for kind, d in minion.attacks['HandAttack'].damage.items())
    assert combat.dps(minion, villager)[0] == pytest.approx(no_bonus * 0.5 / minion.attacks['HandAttack'].rof)


def test_area_god_powers_expect_less_than_their_most():
    data = latest_game_data()
    landing = lambda name: power_math.landing_factor(_power(data, name))[0]
    radius = lambda name: power_math.area_radius(_power(data, name), power_math.damage_sources(data, _power(data, name)))
    # Earthquake: the area-weighted average of its zones
    assert landing('Earthquake') == pytest.approx(round((10 ** 2 * 1 + (20 ** 2 - 10 ** 2) * 0.5 + (35 ** 2 - 20 ** 2) * 0.2) / 35 ** 2, 2))
    assert landing('Earthquake') == 0.34
    assert landing('Meteor') == power_math.SCATTER_LANDING and landing('Tempest') == pytest.approx(0.75 * power_math.SCATTER_LANDING, abs=0.01)
    assert landing('Tornado') == power_math.SCATTER_LANDING  # wanders, with no accuracy of its own
    assert landing('DivineSlash') == 1.0  # lands where aimed
    assert radius('Meteor') == 25 and radius('Kusanagi') == 5
    assert radius('DivineSlash') == pytest.approx(math.sqrt(32 * 10 / math.pi))  # a path, as a circle of the same area
    assert radius('Bolt') is None and radius('ForestFire') == power_math.DEFAULT_RADIUS


def test_special_attacks_count_once_per_recharge():
    data = latest_game_data()
    minotaur, hoplite = combat.unit_stats(data.find('Minotaur')), combat.unit_stats(data.find('Hoplite'))
    normal = 17 * 0.6 / 1.1
    # 15 seconds of normal attacks, then one Gore of 30 taking a second
    assert combat.dps(minotaur, hoplite)[0] == pytest.approx((normal * 15 + 30) / 16)
    # the Gore also reaches the enemies in its 170 degree cone, and normal attacks have no splash
    gore_hits = 1 + 0.1 * math.pi * 3 ** 2 * 170 / 360
    assert combat.units_hit(minotaur.attacks['Gore'], 10) == pytest.approx(gore_hits)
    assert combat.dps(minotaur, hoplite, 10)[0] == pytest.approx((normal * 15 + 30 * gore_hits) / 16)
    # a unit with no recharge never uses its special attack in this math
    assert combat.unit_stats(data.find('Colossus')).charged is None
    assert combat.unit_stats(data.find('Lampades')).charged is None  # dying is not a recharge
    assert combat.unit_stats(data.find('MountainGiant')).charged == 'ChargedHandAttack'


def test_projectiles_and_splash_multiply_an_attack():
    data = latest_game_data()
    petrobolos, hoplite = combat.unit_stats(data.find('Petrobolos')), combat.unit_stats(data.find('Hoplite'))
    assert combat.dps(petrobolos, hoplite)[0] == pytest.approx((45 * 0.01 + 10 * 0.9) * 3 / 4)
    splash = combat.Attack({'Hack': 10.0}, 1.0, 1.0, {}, area=5.0)
    assert combat.units_hit(splash, 1) == 1 and combat.units_hit(splash, 3) == 3  # only as many as there are
    assert combat.units_hit(_attack_with({}), 50) == 1


def test_techs_change_projectiles_splash_recharge_and_cost():
    data = latest_game_data()
    onmoraki = combat.unit_stats(data.find('Onmoraki'))
    combat.apply_tech(onmoraki, data.tech_named('RestlessArmy'))
    assert onmoraki.attacks['ChargedRangedAttack'].projectiles == 9
    cyclops = combat.unit_stats(data.find('Cyclops'))
    combat.apply_tech(cyclops, data.tech_named('WillOfKronos'))
    assert cyclops.attacks['HandAttack'].area == 1.5 and cyclops.attacks['Throw'].area == 4.5
    pentekonter = combat.unit_stats(data.find('Pentekonter'))
    combat.apply_tech(pentekonter, data.tech_named('Anastrophe'))
    assert pentekonter.recharge == 5
    target = XNode('target', 'Hoplite', {})
    half_gold = XNode('effect', '', {'type': 'Data', 'subtype': 'Cost', 'resource': 'Gold', 'amount': '0.5', 'relativity': 'BasePercent'}, [target])
    tech = Tech(-1, 'Test', {}, 0.0, None, frozenset(), XNode('tech', '', {}, [XNode('effects', '', {}, [half_gold])]))
    hoplite = combat.unit_stats(data.find('Hoplite'))
    combat.apply_tech(hoplite, tech)
    assert hoplite.cost == {'Food': 50, 'Gold': 20} and data.find('Hoplite').cost['Gold'] == 40


def test_shorter_ranged_units_lose_the_time_they_walk_in():
    unit = lambda reach, speed: combat.Stats('Unit', frozenset(), 'military', 100.0, {}, speed,
                                             {'HandAttack': combat.Attack({'Hack': 10.0}, 1.0, reach, {})})
    archer, melee = unit(16.0, 4.0), unit(1.0, 4.0)
    assert combat._walk_in_s(melee, [(10, archer)]) == 3.75 and combat._walk_in_s(archer, [(10, melee)]) == 0
    assert combat._walk_in_s(unit(1.0, 0.0), [(10, archer)]) == 0  # cannot walk at all
    result = combat.fight([(10, archer)], [(10, melee)])
    # each would take 10 seconds; the melee units spend 3.75 more walking
    assert result['time_to_kill_enemy_s'] == 10 and result['time_to_kill_you_s'] == pytest.approx(13.75)
    assert result['strength_ratio'] == pytest.approx(1.375)
    assert combat.fight([(10, melee)], [(10, melee)])['strength_ratio'] == 1


def test_lookup_shows_what_the_fight_math_uses():
    gore = next(a for a in mcp_server.lookup('Minotaur')['attacks'] if a['name'] == 'Gore')
    assert gore['recharge_s'] == 15 and gore['area'] == 3
    ranged = next(a for a in mcp_server.lookup('Petrobolos')['attacks'] if a['name'] == 'RangedAttack')
    assert ranged['min_range'] == 10 and ranged['projectiles'] == 3 and 'recharge_s' not in ranged
    hoplite = mcp_server.lookup('Hoplite')
    assert hoplite['per_100_resources'] == {'hp': 127.8, 'damage_per_s': 8.89}  # 115 hp and 8 damage for 90 resources
    assert hoplite['per_population'] == {'hp': 57.5, 'damage_per_s': 4.0}
    center = mcp_server.lookup('TownCenter')
    assert (center['garrison'], center['build_limit'], center['population_added']) == (25, 1, 15) and 'per_100_resources' not in center
    villager = mcp_server.lookup('VillagerGreek')
    assert villager['gather_rates']['WoodResource'] == 1 and villager['carry_capacity']['Food'] == 15


def test_restoration_heals_up_to_each_units_health_and_slower_on_ships():
    data = latest_game_data()
    stats = lambda name: combat.unit_stats(data.find(name))
    result = power_math.healing(_power(data, 'Restoration'), [(10, stats('Hoplite')), (1, stats('Colossus')), (2, stats('Trireme'))])
    assert result['hp_per_second'] == 50 and result['most_per_unit'] == 300  # 50 per second for 6 seconds
    assert result['buildings_siege_ships_hp_per_second'] == 25 and result['buildings_siege_ships_most_per_unit'] == 150
    army = result['your_army']
    # Hoplite 115 of its 115, Colossus 300 of 1300, Trireme 150 of 305 at the slower rate
    assert [u['most_per_unit'] for u in army['units']] == [115, 150, 300]
    assert army['most_restored'] == round((1150 + 300 + 300) * 0.95)  # 1662.5 of 3060 health
    assert army['share_of_army_health'] == 0.54
    assert power_math.healing(_power(data, 'Bronze'), []) == {}


def test_god_powers_only_hit_what_they_can_target():
    data = latest_game_data()
    stats = lambda name: combat.unit_stats(data.find(name))
    assert not power_math._can_hit(_power(data, 'Earthquake'), stats('Farm'))
    assert power_math._can_hit(_power(data, 'Earthquake'), stats('House'))
    assert not power_math._can_hit(_power(data, 'Bolt'), stats('House'))


def test_lookup_gives_god_power_numbers_only_for_god_powers():
    assert 'effects' in mcp_server.lookup('Rain')['numbers']
    assert 'numbers' not in mcp_server.lookup('Hoplite')
    assert mcp_server.lookup('Meteor')['god_power']['numbers']['damage_per_hit']  # also a unit: lookup gives both


def test_atlantean_villagers_gather_with_no_drop_off_walk():
    data = latest_game_data()
    if data is None:
        pytest.skip('no replays')
    v = economy.villager(data, 'Atlantean')
    assert not v.drop_off and v.carry['Wood'] == 1.0  # LogicalTypeGatherNoDropsite: the tiny carry never walks
    assert economy.effective_rate(v, 'wood') == v.rates['WoodResource']
    assert economy.villager(data, 'Greek').drop_off


def test_two_villager_types_on_auto_queue_take_turns():
    data = latest_game_data()
    if data is None:
        pytest.skip('no replays')
    gatherer, dwarf = data.find('VillagerNorse'), data.find('VillagerDwarf')
    on_off, periods = villagers._types_on([(0, gatherer, False), (100, dwarf, False), (200, gatherer, False), (300, dwarf, False)])
    assert on_off == [0, 300]  # making villagers from the first type on until the last one off
    seconds, made_as = villagers._alternating(periods, training.SpeedTechs([]))
    made = villagers.made_while_on(on_off, [], 400, seconds)
    started = [(t - training.train_seconds(p, training.SpeedTechs([]), 0), p.name) for t, p in zip(made, made_as)]
    assert {k for s, k in started if s < 100} == {'VillagerNorse'}
    both = [k for s, k in started if 100 <= s < 200]  # one of each in turn
    assert len(both) >= 2 and all(a != b for a, b in zip(both, both[1:]))
    assert {k for s, k in started if 200 <= s < 300} == {'VillagerDwarf'}  # gatherers switched off at 200


def test_a_cache_file_cut_short_is_built_again(tmp_path):
    path = tmp_path / 'report.json'
    path.write_text('{"game": {"key"')
    assert report.cached_json(path, 'signature', lambda: {'built': True}) == {'built': True}
    assert report.read_cache(path, 'signature') == {'built': True}


def test_an_ai_resignation_sent_by_the_host_ends_its_play():
    resign = Command(turn=400, player=1, type=CommandType.RESIGN, subject=2)
    replay = SimpleNamespace(commands=[resign], duration_seconds=100.0)
    assert resigned_at(replay, 2) == 20.0 and resigned_at(replay, 1) == 100.0


def _weekly_file(path, ratings):
    columns = ('match_id', 'leaderboard_id', 'old_elo', 'god', 'win', 'mapname', 'duration', 'classical_god', 'heroic_god',
               'mythic_god', 'eapm', 'patch', 'counters')
    with gzip.open(path, 'wt', encoding='utf-8', newline='') as f:
        writer = csv.DictWriter(f, columns)
        writer.writeheader()
        for n, rating in enumerate(ratings):
            writer.writerow(dict(match_id=n, leaderboard_id=2, old_elo=rating, god='Zeus', win=n % 2 == 0, mapname='rm_marsh',
                                 duration=600, classical_god='Athena', heroic_god='', mythic_god='', eapm=50, patch='1',
                                 counters='{"mapID": 1, "score_Total": 900}'))


def test_benchmarks_read_only_the_rating_band_and_follow_the_weekly_files(tmp_path, monkeypatch):
    monkeypatch.setattr(stats.aomstats, 'stats_dir', lambda: tmp_path)
    _weekly_file(tmp_path / '2026-01-01_2026-01-07.csv.gz', [900, 1000, 1100])
    rows = stats._population('team', 950, 1150, 'rm_marsh')
    assert [r['rating'] for r in rows] == [1000, 1100] and rows[0]['score_total'] == 900 and rows[0]['heroic_god'] is None
    assert stats._population('1v1', None, None, None) == []
    _weekly_file(tmp_path / '2026-01-08_2026-01-14.csv.gz', [1050])  # a new weekly file: the cache is built again
    assert len(stats._population('team', 950, 1150, None)) == 3


def test_flags_are_ranked_by_what_they_cost():
    flags = {'techs_that_benefit_nothing_built': [{'tech': 'A', 'cost_est': 300}, {'tech': 'B', 'cost_est': 0}],
             'eco_upgrades_vs_lobby': {'late': [{'tech': 'C', 'you': '9:00', 'cost_est': 900}], 'missing': []},
             'military_buildings_mostly_idle': ['3-6 min: 4 buildings, in use 5%'], 'units_badly_matched': []}
    ranked = digest.costliest_flags(flags)
    assert ranked['ranked'] == [{'flag': 'eco_upgrades_vs_lobby.late', 'tech': 'C', 'cost_est': 900},
                                {'flag': 'techs_that_benefit_nothing_built', 'tech': 'A', 'cost_est': 300}]
    assert set(ranked['basis']) == {'eco_upgrades_vs_lobby.late', 'techs_that_benefit_nothing_built'}
    assert ranked['not_priced'] == ['military_buildings_mostly_idle']


def test_turning_points_put_changes_in_who_is_favored_first():
    rows = [{'t': 180 * (i + 1), 'yours': None, 'team': team} for i, team in enumerate([0.05, 0.2, 0.6, 1.3, 1.4, None, 0.5])]
    points = strength.turning_points(rows)
    assert [p['when'] for p in points] == ['3:00-6:00', '6:00-9:00', '9:00-12:00']  # in time order; a None breaks the chain
    assert [p['who_is_favored_changed'] for p in points] == [False, False, True]
    assert points[2]['swing'] == 'up' and points[2]['team_strength'] == '0.6 -> 1.3'
    assert len(strength.turning_points(rows[2:5])) == 1  # 1.3 -> 1.4 is no swing


def test_big_fights_are_the_biggest_and_spaced_apart():
    class Field:
        players, team = [1, 2], {1: 1, 2: 2}
        groups = [(100, 1, 12, (0, 0)), (150, 1, 30, (0, 0)), (400, 1, 9, (0, 0)), (500, 1, 15, (9, 9)), (600, 2, 40, (0, 0)),
                  (900, 1, 20, (0, 0)), (1300, 1, 11, (0, 0)), (1700, 1, 10, (0, 0))]

        def army_near(self, pids, xz, t):
            return 0 if xz == (9, 9) else 6

    class Player:
        id, team = 1, 1
    fights = unit_choices.big_fights(Field(), Player())
    # 100 is the same fight as 150; 400 is too few units, 500 has no enemy near, 600 is another player's; 1700 is a fourth
    assert [(t, n, near) for t, n, near, _ in fights] == [(150, 30, 6), (900, 20, 6), (1300, 11, 6)]


def test_flags_raised_splits_groups_and_sums_costs():
    d = {'areas': {'any': {'flags': {'production_stalls_while_fighting': [{'when': '1:00-3:00', 'cost_est': 300}, {'when': '5:00-7:00', 'cost_est': 200}],
                   'units_badly_matched': [], 'more_villagers_praying_than_needed': None,
                   'free_god_powers_never_cast': ['Bolt'],
                   'eco_upgrades_vs_lobby': {'late': [{'tech': 'HandAxe', 'cost_est': 150}], 'missing': []},
                   'economy': {'banked_resources': [{'resource': 'Food', 'cost_est': 900}]}}}}}
    assert habits.flags_raised(d) == {'production_stalls_while_fighting': 500, 'free_god_powers_never_cast': 0,
                                      'eco_upgrades_vs_lobby.late': 150, 'economy.banked_resources': 900}


def test_player_metrics_from_a_report():
    features = {'god_picks': [{'age': 'Archaic', 'god': 'Zeus'}, {'age': 'Classical', 'research_started_at': '3:41'},
                              {'age': 'Heroic', 'research_started_at': '10:56'}],
                'first_military_trained_at': '4:30', 'resigned_at': '13:10',
                'villagers_made_per_window': [10, 9, 8, 7, 6], 'military_pop_trained_per_window': [0, 4, 10, 12, 3],
                'resources_spent_per_window': [1000, 2000, 3000, 4000, 500]}
    m = replay_benchmarks.player_metrics(features, 20 * 60)
    assert m['classical_clicked_at'] == 221 and m['heroic_clicked_at'] == 656 and 'mythic_clicked_at' not in m
    assert m['first_military_trained_at'] == 270
    assert (m['villagers_made_by_6m'], m['villagers_made_by_9m'], m['villagers_made_by_12m']) == (19, 27, 34)
    assert m['military_pop_trained_by_9m'] == 14 and m['resources_spent_by_9m'] == 6000
    assert not any(name.endswith('_15m') for name in m)  # resigned at 13:10
    assert 'villagers_made_by_15m' in replay_benchmarks.player_metrics(features | {'resigned_at': None}, 20 * 60)
    assert 'villagers_made_by_15m' not in replay_benchmarks.player_metrics(features | {'resigned_at': None}, 14 * 60)


def test_style_metrics_from_report_features():
    features = {'god_picks': [], 'first_military_trained_at': None, 'resigned_at': None,
                'villagers_made_per_window': [10] * 6, 'military_pop_trained_per_window': [0] * 6,
                'resources_spent_per_window': [0] * 6, 'army_pop_trained_by_class': {'infantry': 30, 'archer': 10},
                'orders_per_window': [40, 40, 40, 40, 100, 100], 'orders_near_enemy_bases_per_window': [0, 0, 8, 0, 50, 50],
                'town_centers_ordered_at': ['8:00', '16:00'], 'god_powers_cast': 3, 'orders_per_min': 40.0,
                'tribute_sent': {'ally': {'gold': 300, 'wood': 200}}}
    m = play_style.style_metrics(features, 18 * 60)
    assert m['army_share_infantry_pct'] == 75 and m['army_share_cavalry_pct'] == 0
    assert m['orders_near_enemy_by_12m_pct'] == 5 and round(m['orders_near_enemy_pct']) == 30
    assert m['town_centers_by_15m'] == 1 and m['god_power_casts_per_10m'] == 600 * 3 / (18 * 60)
    assert m['tribute_sent'] == 500
    assert 'town_centers_by_15m' not in play_style.style_metrics(features, 14 * 60)
    assert play_style._percentile(5, [1, 5, 9, 9]) == 38


def test_army_in_area_spreads_groups_and_watches_the_active_time():
    share = battlefield.disc_share_inside
    assert share(0, 17, 5) == 1 and share(30, 17, 5) == 0 and share(0, 2, 4) == pytest.approx(0.25)
    assert 0.3 < share(18, 17, 5.55) < 0.4  # a group centred just outside the edge is partly in
    bf = battlefield.Battlefield.__new__(battlefield.Battlefield)
    bf.moves, bf._army_cache = {7: [(0.0, u, (18.0, 0.0)) for u in range(43)]}, {}
    assert bf.army_near([7], (0, 0), 1.0, 17) == 0  # as points, all 43 miss
    assert 14 < bf.army_in_area([7], (0, 0), 1.0, 17) < 17
    bf.moves[7] += [(10.0, u, (5.0, 0.0)) for u in range(22)]  # half of them walk in while it is active
    assert bf.army_in_area([7], (0, 0), 1.0, 17) < 17 < bf.army_in_area([7], (0, 0), 1.0, 17, active_s=16) <= 43


def test_routes_cannot_slip_between_corners():
    map_ = terrain.Terrain.__new__(terrain.Terrain)
    map_.width = map_.depth = 5
    map_.tile_size = 2.0
    grid = bytearray(25)
    for i in range(5):
        grid[i * 5 + (4 - i)] = 1  # a diagonal line of trees, touching only at the corners
    assert map_.route(grid, (1, 1), (9, 9)) is None
    grid[2 * 5 + 2] = 0  # a one-tile gap
    length, tiles = map_.route(grid, (1, 1), (9, 9))
    assert 2 * 5 + 2 in tiles and length == pytest.approx(4 * 2 * math.sqrt(2))
