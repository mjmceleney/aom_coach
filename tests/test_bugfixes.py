"""Regression tests for logic errors and crash edge cases across core modules."""
from __future__ import annotations

import math
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

from aom_coach import cancels, combat, construction, favor, gathering, power_moments, powers, training
from aom_coach.commands import Command, CommandType as T
from aom_coach.xmldata import XNode


def _xnode(tag: str, attrs=None, text: str = '', children=()):
    return XNode(tag, text, dict(attrs or {}), list(children))


def test_gathering_windows_preserves_negative_market_and_tribute_spending():
    fake = SimpleNamespace(
        end=180.0,
        samples=lambda: [],
        spending=lambda: [
            (10.0, Counter({'Food': -100, 'Gold': 130})),  # market buy: gain 100 Food, spend 130 Gold
            (20.0, Counter({'Wood': -200})),               # received tribute: gain 200 Wood
            (30.0, Counter({'Food': 40})),                 # spend 40 Food -> net -60 Food
        ],
        starting_resources=lambda: Counter({'Food': 100, 'Wood': 100, 'Gold': 200}),
    )
    rows = gathering._windows(fake, window_s=180)
    assert len(rows) == 1
    row = rows[0]
    assert row['spent']['Food'] == -60
    assert row['spent']['Wood'] == -200
    assert row['spent']['Gold'] == 130
    assert row['bank_lo']['Food'] == 160
    assert row['bank_lo']['Wood'] == 300
    assert row['bank_lo']['Gold'] == 70


def test_builder_rate_ignores_non_build_workrate_techs():
    vil_node = _xnode('unit', children=[
        _xnode('protoaction', children=[
            _xnode('name', text='Build'),
            _xnode('rate', {'type': 'Building'}, '1.0'),
        ])
    ])
    villager = SimpleNamespace(name='VillagerGreek', unittypes=frozenset({'AbstractVillager'}), node=vil_node)
    farm = SimpleNamespace(name='Farm', unittypes=frozenset({'Building', 'AbstractFarm'}))
    data = SimpleNamespace(find=lambda name: villager if name == 'VillagerGreek' else None)

    gather_tech = SimpleNamespace(node=_xnode('tech', children=[
        _xnode('effects', children=[
            _xnode('effect', {'type': 'Data', 'subtype': 'WorkRate', 'action': 'Gather',
                              'unittype': 'AbstractFarm', 'relativity': 'Percent', 'amount': '1.5'},
                   children=[_xnode('target', text='AbstractVillager')])
        ])
    ]))
    build_tech = SimpleNamespace(node=_xnode('tech', children=[
        _xnode('effects', children=[
            _xnode('effect', {'type': 'Data', 'subtype': 'WorkRate', 'action': 'Build',
                              'unittype': 'Building', 'relativity': 'Percent', 'amount': '1.25'},
                   children=[_xnode('target', text='AbstractVillager')])
        ])
    ]))

    assert construction.builder_rate(data, 'Greek', farm, [(10.0, gather_tech)], 20.0) == 1.0
    assert construction.builder_rate(data, 'Greek', farm, [(10.0, gather_tech), (15.0, build_tech)], 20.0) == 1.25


def test_powers_category_dual_army_and_building():
    assert powers.category({'power': 'Meteor', 'affects': 'Enemy', 'hits': ['LogicalTypeAffectedByMeteor', 'MilitaryUnit', 'Building']}) == 'offensive'
    assert powers.category({'power': 'OnlyBuildings', 'affects': 'Enemy', 'hits': ['Building']}) == 'offensive (buildings)'
    assert powers.category({'power': 'OnlyArmy', 'affects': 'Enemy', 'hits': ['MilitaryUnit']}) == 'offensive (army)'


def test_unit_value_invulnerable_unit_has_infinite_die():
    attacker = combat.Stats(
        name='Flyer', category='myth', hp=100, cost={'Food': 100}, pop=2, speed=4.0,
        unittypes=frozenset({'AbstractFlyingUnit'}), armor={},
        attacks={'RangedAttack': combat.Attack(damage={'Pierce': 10}, rof=1.0, bonus={}, range=12.0)},
    )
    zero_enemy = combat.Stats(
        name='Harmless', category='military', hp=100, cost={'Food': 50}, pop=2, speed=4.0,
        unittypes=frozenset({'AbstractInfantry'}), armor={}, attacks={},
    )
    val = combat.unit_value(attacker, [(5, zero_enemy)], own_n=5)
    assert val is not None
    assert math.isinf(val['die'])
    assert math.isinf(val['per_resource'])


def test_production_review_no_index_error_when_all_spans_after_end():
    proto = SimpleNamespace(category='military')
    item = training.Item(player=1, building=1, proto=proto, order=None, ordered=120.0, started=120.0, finished=140.0, spans=[(120.0, 140.0)])
    out = training.production_review([item], end=100.0)
    assert out == {'military_buildings_used': 0, 'gaps': [], 'windows': []}


def test_power_moments_value_zero_baseline_ratio_returns_none(monkeypatch):
    monkeypatch.setattr(power_moments, 'Matchup', lambda r, p, t: SimpleNamespace(
        baseline=lambda _: [(1, SimpleNamespace())],
        enemy=[(1, SimpleNamespace())],
    ))
    monkeypatch.setattr(power_moments, 'fight', lambda a, b: {'strength_ratio': 0.0})
    pw = SimpleNamespace(name='Bronze')
    assert power_moments._value(None, None, None, pw, 'fight', 60.0, None) is None


def test_favor_japanese_advice_with_relics_only():
    fake = SimpleNamespace(
        culture='Japanese',
        replay=SimpleNamespace(duration_seconds=600.0),
        sources=lambda t: [{'source': 'relics', 'count': 1}],
    )
    tl = [{'window': '0:00-3:00', 'favor_spent': 0, 'income_est': 10}]
    advice = favor._advice(fake, tl)
    assert any('No shrine with a Miko' in line for line in advice)


def test_favor_timeline_exact_window_multiple_no_zero_division(monkeypatch):
    monkeypatch.setattr(favor, 'end_of_play', lambda r, pid: 360.0)
    f = object.__new__(favor.Favor)
    f.replay = SimpleNamespace(duration_seconds=360.0)
    f.player = SimpleNamespace(id=1)
    f.culture = 'Greek'
    f.models_income = True
    f.start = 0.0
    f.combat = None
    f.spend = [(360.0, 20.0, 'myth', 'Minotaur')]
    f.income = lambda t0, t1: (10.0, 10.0, 10.0)
    f.sources = lambda t: []
    f.devotion_burst = lambda t0, t1: 0.0
    f.bonus_per_villager = lambda t: 0.0
    rows = f.timeline()
    assert len(rows) == 2
    assert rows[-1]['window'] == '3:00-6:00'
    assert rows[-1]['favor_spent'] == 20


def test_cancelled_orders_matches_multiple_same_turn_orders():
    # Two units queued on turn 100, then both cancelled on turn 110 with adjacent queue item IDs
    c1 = Command(turn=100, player=1, type=T.TRAIN, units=(5,), proto_id=1)
    c2 = Command(turn=100, player=1, type=T.TRAIN, units=(5,), proto_id=1)
    x1 = Command(turn=110, player=1, type=T.CANCEL, units=(5,), item=10)
    x2 = Command(turn=110, player=1, type=T.CANCEL, units=(5,), item=11)
    data = SimpleNamespace(tech=lambda tid: None)
    # _counter needs at least 2 distinct turns, so add a calibration cancel on turn 200
    c3 = Command(turn=190, player=1, type=T.TRAIN, units=(6,), proto_id=1)
    x3 = Command(turn=200, player=1, type=T.CANCEL, units=(6,), item=100)
    out = cancels.cancelled_orders([c1, c2, x1, x2, c3, x3], data)
    assert id(c1) in out and id(c2) in out


def test_review_page_hidden_css_and_log_clamp():
    html = (Path(__file__).resolve().parents[1] / 'src' / 'aom_coach' / 'review_page.html').read_text(encoding='utf-8')
    assert '[hidden] { display: none !important; }' in html
    assert 'if (!points.length) return;' in html
    assert 'Math.max(v, MIN_V)' in html


def test_fmt_time_negative_seconds():
    from aom_coach.analysis import fmt_time
    assert fmt_time(-5) == '-0:05'
    assert fmt_time(-65) == '-1:05'
    assert fmt_time(0) == '0:00'


def test_xmldata_missing_xr_raises_value_error():
    import struct
    from aom_coach import xmldata
    blob = b'gd' + struct.pack('<I', 8) + b'\x00' * 8
    try:
        xmldata.gd_root_tag(blob, 0)
        assert False, 'expected ValueError'
    except ValueError:
        pass
    try:
        xmldata.parse_gd(blob, 0)
        assert False, 'expected ValueError'
    except ValueError:
        pass


def test_sync_same_players_empty_aliases_is_false():
    from aom_coach import sync
    match = {'players': [{'profile_id': 1, 'alias': None}, {'profile_id': 2, 'alias': None}]}
    replay = {'profile_ids': set(), 'names': {'alice', 'bob'}}
    assert not sync._same_players(match, replay)


def test_container_corrupt_zlib_raises_replay_format_error(tmp_path):
    import struct
    from aom_coach.container import ReplayFormatError, read_mythrec
    bad = tmp_path / 'bad.mythrec'
    bad.write_bytes(b'\x00\x00\x00\x00RG' + b'\x00' * 300 + b'l33t' + struct.pack('<I', 100) + b'not-zlib')
    try:
        read_mythrec(bad)
        assert False, 'expected ReplayFormatError'
    except ReplayFormatError:
        pass


def test_power_math_handles_none_node_and_negative_active_s():
    from aom_coach import power_math
    pw = SimpleNamespace(name='GhostPower', node=None, details=lambda: {'power': 'GhostPower', 'active_s': 60})
    assert power_math.damage_sources(None, pw) == []
    assert power_math._by_age(pw) == {}
    assert power_math.area_radius(pw, []) is None
    assert power_math.landing_factor(pw)[0] == 1.0
    assert power_math.healing(pw, []) == {}


def test_economy_apply_eco_base_percent_carry_and_assign():
    from aom_coach import economy
    v = economy.Villager(
        rates={'AbstractFarm': 1.0}, base_rates={'AbstractFarm': 1.0},
        carry={'Food': 10.0}, speed=4.0, base_speed=4.0, base_carry={'Food': 10.0},
    )
    tech = SimpleNamespace(node=_xnode('tech', children=[
        _xnode('effects', children=[
            _xnode('effect', {'type': 'Data', 'subtype': 'CarryCapacity', 'resource': 'Food',
                              'relativity': 'BasePercent', 'amount': '1.5'},
                   children=[_xnode('target', text='AbstractVillager')]),
            _xnode('effect', {'type': 'Data', 'subtype': 'MaximumVelocity',
                              'relativity': 'Assign', 'amount': '5.0'},
                   children=[_xnode('target', text='AbstractVillager')]),
        ])
    ]))
    economy.apply_eco(v, tech, frozenset({'AbstractVillager'}))
    assert v.carry['Food'] == 15.0
    assert v.speed == 5.0


def test_god_techs_buffs_recommended_resolves_unit_classes():
    from aom_coach import god_techs
    hippikon = SimpleNamespace(name='Hippikon', unittypes=frozenset({'AbstractCavalry', 'HumanSoldier'}))
    data = SimpleNamespace(find=lambda n: hippikon if n == 'Hippikon' else None)
    tech = SimpleNamespace(name='SpiritedCharge', node=_xnode('tech', children=[
        _xnode('effects', children=[
            _xnode('effect', {'type': 'Data', 'subtype': 'Damage'},
                   children=[_xnode('target', text='AbstractCavalry')])
        ])
    ]))
    assert god_techs._buffs_recommended(data, [tech], {'Hippikon'}) == [{'tech': 'SpiritedCharge', 'unit': 'Hippikon'}]


def test_techtree_collect_does_not_skip_active_agetech_after_obtainable():
    from aom_coach import techtree
    t_age = SimpleNamespace(name='SharedAgeTech', is_age_up=False, flags=frozenset({'AgeTech'}), node=_xnode('tech', children=[
        _xnode('effects', children=[
            _xnode('effect', {'type': 'Data', 'subtype': 'Enable', 'amount': '1'},
                   children=[_xnode('target', text='SpecialUnit')])
        ])
    ]))
    root = SimpleNamespace(name='Root', is_age_up=False, flags=frozenset(), node=_xnode('tech', children=[
        _xnode('effects', children=[
            _xnode('effect', {'type': 'TechStatus', 'status': 'obtainable'}, text='SharedAgeTech'),
            _xnode('effect', {'type': 'TechStatus', 'status': 'active'}, text='SharedAgeTech'),
        ])
    ]))
    data = SimpleNamespace(tech_named=lambda n: t_age if n == 'SharedAgeTech' else None)
    found = techtree._Unlocks()
    techtree._collect(data, root, found, {'Root'})
    assert 'SpecialUnit' in found.enabled


def test_minutes_write_csv_empty_rows(tmp_path):
    from aom_coach import minutes
    p = tmp_path / 'empty.csv'
    assert minutes.write_csv([], p) == []
    assert p.exists()


def test_battlefield_disc_share_inside_boundary_precision():
    from aom_coach.battlefield import disc_share_inside
    # Values right at floating-point boundary should not raise math domain error
    val = disc_share_inside(10.0 - 1e-15, 5.0, 5.0)
    assert 0.0 <= val <= 1.0


def test_training_production_review_exact_window_multiple():
    proto = SimpleNamespace(category='military')
    item = training.Item(player=1, building=1, proto=proto, order=None, ordered=10.0, started=10.0, finished=30.0, spans=[(10.0, 30.0)])
    out = training.production_review([item], end=360.0)
    assert len(out['windows']) == 2


def test_combat_base_percent_stacks_additively():
    s = combat.Stats(
        name='Archer', unittypes=frozenset({'Archer'}), category='military', hp=100, armor={'Hack': 0.1},
        speed=4.0, attacks={'RangedAttack': combat.Attack({'Pierce': 10}, 1.0, 10.0, {})},
        base={'hp': 100, 'speed': 4.0, 'damage': {'RangedAttack': {'Pierce': 10}}, 'recharge': 0.0,
              'cost': {}, 'pop': 1.0, 'armor': {'Hack': 0.1}, 'bonus': {'RangedAttack': {}},
              'rof': {'RangedAttack': 1.0}, 'range': {'RangedAttack': 10.0},
              'projectiles': {'RangedAttack': 1.0}, 'area': {'RangedAttack': 0.0}},
    )
    t = SimpleNamespace(node=_xnode('tech', children=[
        _xnode('effects', children=[
            _xnode('effect', {'type': 'Data', 'subtype': 'MaximumRange', 'relativity': 'BasePercent', 'amount': '1.2'},
                   children=[_xnode('target', text='Archer')])
        ])
    ]))
    combat.apply_tech(s, t)
    combat.apply_tech(s, t)
    assert abs(s.attacks['RangedAttack'].range - 14.0) < 1e-9


def test_power_math_landing_factor_zero_outer_ratio():
    from aom_coach import power_math
    node = _xnode('power', children=[
        _xnode('epicenterzoneradius', text='5'),
        _xnode('epicenterzonedamageratio', text='1.0'),
        _xnode('middlezoneradius', text='10'),
        _xnode('middlezonedamageratio', text='0.5'),
        _xnode('outerzoneradius', text='20'),
        _xnode('outerzonedamageratio', text='0.0'),
    ])
    factor, _ = power_math.landing_factor(SimpleNamespace(name='Test', node=node))
    assert factor < 1.0


def test_autoqueue_cancels_ignores_prior_same_turn_click():
    aq = Command(turn=100, player=1, type=T.AUTOQUEUE, units=(5,), proto_id=1)
    cancel = Command(turn=100, player=1, type=T.CANCEL, units=(5,), item=1)
    assert cancels.autoqueue_cancels([aq, cancel]) == {}


def test_gathering_caps_farmers_at_standing_farms():
    g = object.__new__(gathering.Gathering)
    g.player = SimpleNamespace(id=1)
    g.villager_ids = [10, 11, 12, 13]
    g._times = {u: [0.0] for u in g.villager_ids}
    g.gone = {}
    g.jobs = {u: [gathering.Job(10.0, 'farm', (100.0, 100.0))] for u in g.villager_ids}
    g._arrived = [0.0, 0.0, 0.0, 0.0]
    g.deaths = []
    g.bf = SimpleNamespace(buildings=[
        SimpleNamespace(owner=1, kind='farm', xz=(100.0, 100.0), standing=lambda t: True),
        SimpleNamespace(owner=1, kind='farm', xz=(100.4, 100.2), standing=lambda t: True),  # duplicate spot
        SimpleNamespace(owner=1, kind='farm', xz=(106.0, 100.0), standing=lambda t: True),
    ])
    tasks, _ = g.tasks_at(20.0)
    assert g.standing_farms_at(20.0) == 2
    assert tasks['farm'] == 2
    assert tasks['farm_overflow'] == 2


def test_raid_responses_ignores_arrival_too_close_to_end(monkeypatch):
    from aom_coach import raid_response
    player = SimpleNamespace(id=1, team=1)
    site = SimpleNamespace(owner=1)
    replay = SimpleNamespace(players=[player])
    monkeypatch.setattr(raid_response, 'battlefield_for', lambda r: SimpleNamespace())
    monkeypatch.setattr(raid_response, 'gathering_for', lambda r, p: SimpleNamespace())
    monkeypatch.setattr(raid_response, 'end_of_play', lambda r, pid: 1409.0)
    attacks = [
        {'site_obj': site, 't': 1408.0, 'arrived': 1426.0, 'first_response_s': None},  # arrived after end
        {'site_obj': site, 't': 1380.0, 'arrived': 1395.0, 'first_response_s': None},  # arrived + 20s >= 1409
        {'site_obj': site, 't': 1200.0, 'arrived': 1210.0, 'first_response_s': None},  # measurable
        {'site_obj': site, 't': 1380.0, 'arrived': 1395.0, 'first_response_s': 5},     # responded before end
    ]
    monkeypatch.setattr(raid_response, 'attacks_on', lambda bf, team: attacks)
    monkeypatch.setattr(raid_response, 'response', lambda r, bf, g, a: {
        'attack': a, 'arrived': a['arrived'], 'first_response_s': a['first_response_s'],
    })
    out = raid_response.raid_responses(replay, player)
    assert [r['arrived'] for r in out] == [1210.0, 1395.0]


def test_unit_choices_filters_garbage_time_and_reports_pop_and_role(monkeypatch):
    from aom_coach import unit_choices
    player = SimpleNamespace(id=1, team=1, name='P1')
    foe = SimpleNamespace(id=2, team=2, name='Foe')
    bf = SimpleNamespace(
        replay=SimpleNamespace(players=[player, foe]),
        players={1: player, 2: foe},
        team={1: 1, 2: 2},
        groups=[(600.0, 1, 15, (10.0, 10.0)), (1390.0, 1, 15, (10.0, 10.0))],  # 23:10 is garbage time for end=1410
        army_near=lambda foes, xz, t: 10,
        buildings_near=lambda foes, xz, t, r: [],
    )
    monkeypatch.setattr(unit_choices, 'end_of_play', lambda r, pid: 1410.0)
    fights = unit_choices.big_fights(bf, player)
    assert [t for t, *_ in fights] == [600.0, 1390.0]

    ranged_stats = combat.Stats('Arcus', frozenset(), 'military', 70, {}, 4.0,
                                {'RangedAttack': combat.Attack({'Pierce': 10}, 1.0, 14.0, {})})
    melee_stats = combat.Stats('Murmillo', frozenset(), 'military', 110, {}, 4.3,
                               {'HandAttack': combat.Attack({'Hack': 10}, 1.0, 1.0, {})})
    myth_stats = combat.Stats('Centimanus', frozenset(), 'myth', 600, {}, 4.0,
                              {'HandAttack': combat.Attack({'Hack': 40}, 1.0, 2.0, {})})
    fake_choices = {
        'now': 1.0,
        'enemy_army_share': {'Spearman': 10},
        'units': [
            {'unit': 'Murmillo', 'cost': {'Food': 55, 'Gold': 30}, 'trained_in_window': 2,
             'building_ordered': True, '_score': 1.5, '_pop_score': 1.3, '_stats': melee_stats},
            {'unit': 'Arcus', 'cost': {'Wood': 60, 'Gold': 35}, 'trained_in_window': 10,
             'building_ordered': True, '_score': 1.2, '_pop_score': 1.1, '_stats': ranged_stats},
            {'unit': 'Centimanus', 'cost': {'Gold': 300, 'Favor': 25}, 'trained_in_window': 0,
             'building_ordered': True, '_score': 1.3, '_pop_score': 2.5, '_stats': myth_stats},
        ],
    }
    monkeypatch.setattr(unit_choices, '_choices', lambda r, p, t: fake_choices)
    places = SimpleNamespace(name=lambda xz, t: 'mid')
    fake_g = SimpleNamespace(row_at=lambda t: {
        'bank_lo': {'Food': 0, 'Wood': 200, 'Gold': 200},
        'bank_hi': {'Food': 100, 'Wood': 300, 'Gold': 300},
    })
    res = unit_choices.choices_at_fights(bf.replay, bf, places, player, g=fake_g)
    f = res['fights'][0]
    assert 'near_end' not in f
    assert 'near_end' in res['fights'][1]
    assert f['best_choice']['unit'] == 'Murmillo'
    assert f['best_choice']['bank_could_pay'] == 'maybe'
    assert f['best_choice']['resource_shift'] == 'Wood -> Food'
    assert 'ranged -> melee' in f['best_choice']['role_swap']
    assert f['best_per_pop']['unit'] == 'Centimanus'


def test_pre_queued_uncertainty_across_powers_god_techs_and_upgrades(monkeypatch):
    from aom_coach import god_techs, upgrades
    player = SimpleNamespace(id=1, team=1, civ='Oranos', culture='Atlantean', name='P1')
    age_tech = SimpleNamespace(name='MythicAgeHelios', is_age_up=True)
    power = SimpleNamespace(name='Chaos', details=lambda: {'power': 'Chaos', 'radius': 10.0, 'active_s': 10.0, 'hits': ['MilitaryUnit'], 'creates': []})
    data = SimpleNamespace(
        tech_named=lambda n: age_tech if n == 'MythicAgeHelios' else None,
        god_unlocks=lambda t: SimpleNamespace(god='Helios', god_powers=[('Chaos', 1)], techs=[], units=[]),
        powers=[power],
    )
    replay = SimpleNamespace(data=data, players=[player], duration_seconds=1200.0)
    r_item = training.Research(player=1, tech=age_tech, building=1, ordered=800.0, order=1,
                               started=800.0, finished=940.0, pre_queued=True)
    monkeypatch.setattr(training, 'research_items', lambda r: {1: [r_item]})
    monkeypatch.setattr(powers, 'research_items', lambda r: {1: [r_item]})
    assert training.pre_queued_ages(replay, 1) == {'MythicAgeHelios': 940.0}
    assert powers._granted_info(replay, player)['Chaos'] == (940.0, True)

    monkeypatch.setattr(powers, 'battlefield_for', lambda r: SimpleNamespace(
        players={1: player}, team_ids=lambda t: [1], nearest_base=lambda xz, t: (None, 999)))
    monkeypatch.setattr(powers, 'Favor', lambda r, p, m: SimpleNamespace(culture='Atlantean', balance_at=lambda t: 50))
    monkeypatch.setattr(powers, 'player_facts', lambda r: {1: SimpleNamespace(
        casts=[(950.0, power, None)], cast_times=lambda n: [950.0] if n == 'Chaos' else [])})
    monkeypatch.setattr(powers, 'attacks_on', lambda bf, team, place=None: [
        {'t': 960.0, 't_end': 980.0, 'enemy_units_peak': 20, 'value': 10, 'attacker': 'Foe', 'site': 'base'}
    ])
    monkeypatch.setattr(powers, 'impact', lambda *a: None)
    monkeypatch.setattr(powers, 'description', lambda pw: '')
    monkeypatch.setattr(powers, 'power_numbers', lambda d, pw: {})
    review = powers.god_power_review(replay, player)
    assert review['casts'][0]['held_before_cast'] == 'at most 0:10 (pre-queued age-up)'
    assert review['idle_during_attacks'] == []  # 960 < 940 + 180, suppressed due to pre-queue uncertainty

    # Upgrades: skip tech unlocked only by uncertain pre-queued age
    assert upgrades.pre_queued_ages(replay, 1) == {'MythicAgeHelios': 940.0}
    # god_techs: exposes pre_queued=True and power cast impact
    t_bragi = SimpleNamespace(name='HeroicAgeBragi', is_age_up=True, cost={})
    t_njord = SimpleNamespace(name='HeroicAgeNjord', is_age_up=True, cost={})
    monkeypatch.setattr(god_techs, 'options', lambda d, civ: {'heroic': [t_bragi, t_njord]})
    monkeypatch.setattr(god_techs, 'big_fights', lambda bf, p: [])
    monkeypatch.setattr(god_techs, 'research_finished', lambda r, pid: {'HeroicAgeBragi': 870.0})
    monkeypatch.setattr(god_techs, 'pre_queued_techs', lambda r, pid: {'HeroicAgeBragi'})
    monkeypatch.setattr(god_techs, 'player_facts', lambda r: {1: SimpleNamespace(researched_at={})})
    monkeypatch.setattr(god_techs, 'researched', lambda r, p, t: [])
    monkeypatch.setattr(god_techs, 'Economy', lambda r, p: SimpleNamespace(
        evaluate=lambda *a, **kw: {'per_tech': {}}))
    monkeypatch.setattr(god_techs, '_army_spent', lambda r, p, t: 0.0)
    monkeypatch.setattr(god_techs, 'tech_effects', lambda t: [])
    data.god_unlocks = lambda t: SimpleNamespace(
        god='Bragi' if t is t_bragi else 'Njord',
        god_powers=[('FlamingWeapons', 1)] if t is t_bragi else [('WalkingWoods', 1)],
        techs=[],
        units=['BattleBoar'] if t is t_bragi else ['Kraken'],
    )
    moments = {'god_powers': [{'god_power': 'FlamingWeapons', 'measure': 'percent added', 'your_casts': [{'value': 56}]}]}
    ages, _ = god_techs.god_techs(replay, SimpleNamespace(), player, SimpleNamespace(), power_moments=moments)
    assert ages[0]['pre_queued'] is True
    bragi_opt = next(o for o in ages[0]['options'] if o['god'] == 'Bragi')
    assert bragi_opt['god_powers'] == ['FlamingWeapons']
    assert bragi_opt['god_power_cast_best'] == {'FlamingWeapons': '+56%'}
    assert bragi_opt['myth_units'] == ['BattleBoar']


def test_naval_untouched_enemy_water(monkeypatch):
    from aom_coach import naval
    ally = SimpleNamespace(id=1, team=1, name='Ally')
    enemy = SimpleNamespace(id=2, team=2, name='Enemy')
    replay = SimpleNamespace(players=[ally, enemy], duration_seconds=900.0)
    warship = SimpleNamespace(category='ship', unittypes=frozenset({'AbstractWarship'}))
    monkeypatch.setattr(naval, 'training_items', lambda r: {
        1: [SimpleNamespace(proto=warship, finished=600.0) for _ in range(4)],
        2: [],
    })
    monkeypatch.setattr(naval, '_team_navy', lambda r, ps, t: [(4, SimpleNamespace(category='ship'))] if ps[0].team == 1 else [])
    bf = SimpleNamespace(
        buildings=[
            SimpleNamespace(owner=1, kind='dock', xz=(10.0, 10.0), lost_at=math.inf),
            SimpleNamespace(owner=2, kind='dock', xz=(200.0, 200.0), lost_at=math.inf),
        ],
        fishing={1: set(), 2: {1, 2, 3, 4, 5, 6}},
        boat_groups=[(700.0, 1, 4, (20.0, 20.0))],  # nowhere near enemy dock
    )
    monkeypatch.setattr(naval, 'battlefield_for', lambda r: bf)
    monkeypatch.setattr(naval, 'attacks_on', lambda bf_, team: [])
    assert naval.untouched_enemy_water(replay, ally) == [
        {'enemy': 'Enemy', 'standing_docks': 1, 'fishing_ships': 6}
    ]
