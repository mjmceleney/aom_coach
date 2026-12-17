"""Which land units a player could train at a moment, ranked by what they would add to the army. See docs/DESIGN-fight-math.md."""
from __future__ import annotations

import math

from .analysis import end_of_play, fmt_time
from .battlefield import MIN_GROUP, Battlefield
from .combat import (ASSUMPTIONS as FIGHT_ASSUMPTIONS, Matchup, Stats, apply_tech, attack_dps,
                     fight, merge_armies, normal_attacks, pct_change, unit_stats, unit_value)
from .commands import CommandType as T
from .places import Places
from .replay import Replay
from .techtree import Unlocks, collect_unlocks
from .training import training_items

LAND_COMBAT = ('military', 'myth', 'hero')
MAX_CHOICES = 15
ADDED_RESOURCES = 1000
ADDED_POPULATION = 20
FIGHT_UNITS = 10    # army units in one order, with enemy army next to it, for it to count as a big fight
FIGHT_GAP_S = 180   # big fights are at least this far apart
GARBAGE_TIME_S = 60  # ignore fights in the final minute before resignation
MAX_FIGHTS = 3
MAX_SHOWN = 4       # unit types shown per side of a fight
BUILDINGS_R = 25    # enemy buildings this close to a fight are what the army could also have been hitting
BUILDINGS_WEIGHT = 0.2  # share of a unit's score that is its damage to those buildings; the rest is the fight against the army
FIGHTS_NOTE = (f'The player\'s biggest fights ({FIGHT_UNITS}+ army units ordered next to {MIN_GROUP}+ enemy army units). added_strength is how '
               f'much {ADDED_RESOURCES} more resources of a unit would have raised the fight math\'s strength ratio at that moment, and '
               f'damage_to_buildings_per_s what those {ADDED_RESOURCES} resources of it would do to the enemy buildings there. score is each '
               'as a share of the best unit they could train: added_strength alone, or next to enemy buildings '
               f'{1 - BUILDINGS_WEIGHT:.0%} added_strength and {BUILDINGS_WEIGHT:.0%} damage to buildings. best_choice has the highest score, '
               'and best_scores_x_most_trained compares it with the unit they trained most (near 1: their choice was fine). Units '
               'that cannot hurt the whole enemy army, such as rams, are not among the choices. The enemy mix comes from orders the '
               'player could not see: recommend a unit only against enemies they could have scouted. unit_choices(game, at_min) '
               'has the full ranking against the army.')
FAVOR_WORTH = 8.0   # resources one favor is worth: a Greek villager gathers about 0.85 gold or 0.1 favor per second
ASSUMPTIONS = [
    f'Each unit is scored by adding it to the player\'s real army and rerunning the fight math: {ADDED_RESOURCES} resources of it '
    f'(strength_with_{ADDED_RESOURCES}_resources), and {ADDED_POPULATION} population of it (strength_with_{ADDED_POPULATION}_population), '
    f'which matters more near the population cap. One favor counts as {FAVOR_WORTH:g} resources, since it is gathered far more slowly. '
    'The fight math does not protect ranged units behind a front line, so read this as a guide to matchups, not a full plan.',
    'Land units only, against the enemy\'s land units. Heroes are included (unique heroes show their build_limit and '
    'are not picked as mass-trainable best_choice). Choices come from the '
    'player\'s techs and age by then. building_ordered false means they would have had to build what trains it first.',
    'The enemy mix comes from orders the player could not see. Recommend a unit only for enemies they could have scouted.',
    'seconds_to_die_to_one_enemy is against one attacker with the mix\'s average damage, with attackers weighted up by their '
    'damage multiplier against it, since players aim counters there. Many attackers kill it far sooner.',
]


def _is_land_combat(p) -> bool:
    return p.category in LAND_COMBAT and p.node.findtext('movementtype') != 'water'


def trainable(replay: Replay, techs: list) -> dict[str, list[str]]:
    """Land combat units these techs give access to -> what would train them. Units with no trainer are god power summons."""
    data = replay.data
    found = Unlocks()
    seen: set[str] = set()
    for tech in techs:
        collect_unlocks(data, tech, found, seen)
    makers = {p.name for n in found.enabled for p in data.protos_matching(n)}
    out = {}
    for name in found.enabled:
        for p in data.protos_matching(name):
            where = [m for m in data.trained_at(p.name) if m in makers]
            if _is_land_combat(p) and p.train_seconds and p.cost and where:
                out[p.name] = where
    return out


def _stats_with(replay: Replay, name: str, techs: list) -> Stats:
    s = unit_stats(replay.data.find(name))
    for tech in techs:
        apply_tech(s, tech, replay.data)
    return s


def worth(s: Stats) -> float:
    """What a unit costs in resources, with favor priced at what it takes to gather."""
    return sum(amount * (FAVOR_WORTH if resource == 'Favor' else 1) for resource, amount in s.cost.items()) or 1


def unit_choices(replay: Replay, player, at_s: float) -> dict:
    out = _choices(replay, player, at_s)
    out.pop('now', None)
    for row in out.get('units', []):
        del row['_score'], row['_pop_score'], row['_stats']
    return out


def _choices(replay: Replay, player, at_s: float) -> dict:
    """`unit_choices`, with each unit's '_stats' and '_score': the strength ratio with ADDED_RESOURCES of it added. 'now' is
    the ratio without."""
    m = Matchup(replay, player, at_s)
    head = {'player': player.name, 'at': fmt_time(m.at_s)}
    enemy = [(n, s) for n, s in m.enemy if s.category != 'ship']
    if not enemy:
        return head | {'note': 'no enemy land army had been trained in the window before this moment'}
    mine = [(n, s) for n, s in m.baseline(set()) if s.category != 'ship']
    own_n = sum(n for n, _ in mine) or 1
    now = fight(mine, enemy)['strength_ratio'] if mine else None
    started = {p.name for e in replay.world if e.owner == player.id and (p := replay.data.proto(e.proto_id))}
    built = started | {p.name for c in replay.orders_for(player.id)
                       if c.type == T.BUILD and c.seconds <= m.at_s and (p := replay.data.proto(c.proto_id))}
    # anything they did train was clearly open to them, even if it came some other way
    earlier = {i.proto.name for i in training_items(replay)[player.id] if i.finished <= m.at_s and _is_land_combat(i.proto)}
    options = {name: replay.data.trained_at(name) for name in earlier} | trainable(replay, m.techs)

    rows, cannot_hurt = [], []
    for name, where in options.items():
        proto = replay.data.find(name)
        build_limit = int(float(proto.node.findtext('buildlimit') or 0)) if proto and proto.node is not None else 0
        if 0 < build_limit < 5:
            continue
        s = _stats_with(replay, name, m.techs)
        value = unit_value(s, enemy, own_n)
        if value is None:
            cannot_hurt.append(name)
            continue
        population = s.pop or replay.data.find(name).population or 1
        by_resources = fight(mine + [(ADDED_RESOURCES / worth(s), s)], enemy)['strength_ratio']
        by_population = fight(mine + [(ADDED_POPULATION / population, s)], enemy)['strength_ratio']
        row = {'unit': name, 'cost': {k: round(v) for k, v in s.cost.items()}, 'population': population,
               f'strength_with_{ADDED_RESOURCES}_resources': pct_change(now, by_resources),
               f'strength_with_{ADDED_POPULATION}_population': pct_change(now, by_population),
               'seconds_to_kill_one_enemy': round(value['kill'], 1),
               'seconds_to_die_to_one_enemy': None if math.isinf(value['die']) else round(value['die'], 1),
               'trained_in_window': next((round(n, 1) for n, u in mine if u.name == name), 0),
               'trained_at': where[:3], 'building_ordered': any(b in built for b in where),
               '_score': by_resources or 0, '_pop_score': by_population or 0, '_stats': s}
        rows.append(row)
    if not rows:
        return head | {'note': 'nothing they could train can hurt this whole enemy army'}
    rows.sort(key=lambda r: -r['_score'])
    shown = rows[:MAX_CHOICES] + [r for r in rows[MAX_CHOICES:] if r['trained_in_window']]
    return head | {'now': now, 'your_army': merge_armies(mine), 'enemy_army_share': merge_armies(enemy), 'units': shown,
                   'more_not_shown': len(rows) - len(shown), 'cannot_hurt_this_enemy_army': sorted(cannot_hurt),
                   'assumptions': ASSUMPTIONS + FIGHT_ASSUMPTIONS}



def big_fights(bf: Battlefield, player) -> list[tuple[float, int, int, tuple[float, float]]]:
    """(when, units sent, enemy units there, where) of the player's biggest fights, in the order they happened."""
    foes = [pid for pid in bf.players if bf.team[pid] != player.team]
    found = [(n + near, t, n, near, xz) for t, pid, n, xz in bf.groups
             if pid == player.id and n >= FIGHT_UNITS and (near := bf.army_near(foes, xz, t)) >= MIN_GROUP]
    picked = []
    for _, t, n, near, xz in sorted(found, reverse=True):
        if len(picked) < MAX_FIGHTS and all(abs(t - other[0]) >= FIGHT_GAP_S for other in picked):
            picked.append((t, n, near, xz))
    return sorted(picked)


def _building_damage(s: Stats, buildings: list[Stats]) -> float:
    """Damage per second to these buildings, on average, from ADDED_RESOURCES of a unit using its best normal attack."""
    per_unit = sum(max((attack_dps(a, b) for a in normal_attacks(s).values()), default=0.0) for b in buildings) / len(buildings)
    return ADDED_RESOURCES / worth(s) * per_unit


def _is_ranged(s: Stats) -> bool:
    return any(a.range > 3 for a in s.attacks.values())


def _bank_could_pay(bank: dict, cost: dict[str, float]) -> str:
    return next((ans for ans, key in (('yes', 'bank_lo'), ('maybe', 'bank_hi'))
                 if all(bank[key][r] >= v for r, v in cost.items() if r != 'Favor')), 'no')


def _resource_shift(from_cost: dict, to_cost: dict) -> str | None:
    res = ('Food', 'Wood', 'Gold')
    f_res = [r for r in res if from_cost.get(r, 0) > 0]
    t_res = [r for r in res if to_cost.get(r, 0) > 0]
    dropped = [r for r in f_res if r not in t_res]
    added = [r for r in t_res if r not in f_res]
    if added:
        return f'{"/".join(dropped or f_res)} -> {"/".join(added)}'
    return None


def choices_at_fights(replay: Replay, bf: Battlefield, places: Places, player, g=None) -> dict:
    """At each big fight: the units the player had trained for it, and the unit that scores best to have added. The score
    is the strength a unit adds against the enemy army and, next to enemy buildings, its damage to them (BUILDINGS_WEIGHT)."""
    foes = [pid for pid in bf.players if bf.team[pid] != player.team]
    end = end_of_play(replay, player.id)
    fights = []
    for t, n, near, xz in big_fights(bf, player):
        choices = _choices(replay, player, t)
        row = {'when': fmt_time(t), 'where': places.name(xz, t), 'units_sent': n, 'enemy_units_there': near}
        if end > GARBAGE_TIME_S * 2 and t >= end - GARBAGE_TIME_S:
            row['near_end'] = 'within 60s of end of play: check whether the game was already decided before leading with this swap'
        now, units = choices.get('now'), choices.get('units', [])
        trained = sorted((u for u in units if u['trained_in_window']), key=lambda u: -u['trained_in_window'])[:MAX_SHOWN]
        if not now or not trained:
            fights.append(row | {'note': choices.get('note', 'no land army of their own had been trained in the window before it')})
            continue
        buildings = [unit_stats(p) for b in bf.buildings_near(foes, xz, t, BUILDINGS_R) if (p := replay.data.find(b.name))]
        added = {u['unit']: u['_score'] / now - 1 for u in units}
        damage = {u['unit']: _building_damage(u['_stats'], buildings) for u in units} if buildings else {}
        most_added, most_damage = max(added.values()), max(damage.values(), default=0)

        def score(u: dict) -> float:
            army = added[u['unit']] / most_added if most_added > 0 else 0.0
            if not most_damage:
                return army
            return (1 - BUILDINGS_WEIGHT) * army + BUILDINGS_WEIGHT * damage[u['unit']] / most_damage

        def shown(u: dict) -> dict:
            out = {'added_strength': f"{added[u['unit']]:+.0%}", 'score': round(score(u), 2)}
            return out | ({'damage_to_buildings_per_s': round(damage[u['unit']])} if buildings else {})
        mass_candidates = [u for u in units if u.get('build_limit', 0) == 0 or u['build_limit'] >= 5] or units
        best = max(mass_candidates, key=score)
        best_choice = {'unit': best['unit']} | shown(best) | {'building_ordered': best['building_ordered']}
        if best['unit'] != trained[0]['unit']:
            if g is not None:
                best_choice['bank_could_pay'] = _bank_could_pay(g.row_at(t), best['cost'])
            if shift := _resource_shift(trained[0]['cost'], best['cost']):
                best_choice['resource_shift'] = shift
            t_ranged, b_ranged = _is_ranged(trained[0]['_stats']), _is_ranged(best['_stats'])
            if t_ranged and not b_ranged:
                best_choice['role_swap'] = 'ranged -> melee (add frontline, not pure melee)'
            elif not t_ranged and b_ranged:
                best_choice['role_swap'] = 'melee -> ranged'
        row |= {'enemy_buildings_there': len(buildings),
                'enemy_army_share': dict(list(choices['enemy_army_share'].items())[:MAX_SHOWN]),
                'you_trained': {u['unit']: {'trained': u['trained_in_window']} | shown(u) for u in trained},
                'best_choice': best_choice}
        best_pop = max(units, key=lambda u: u['_pop_score'])
        if best_pop['unit'] != best['unit'] and best_pop['_pop_score'] > now:
            row['best_per_pop'] = {
                'unit': best_pop['unit'],
                f'added_strength_{ADDED_POPULATION}_pop': f"{best_pop['_pop_score'] / now - 1:+.0%}",
                'cost': best_pop['cost'],
                'building_ordered': best_pop['building_ordered'],
            }
        if score(trained[0]) > 0:
            row['best_scores_x_most_trained'] = round(score(best) / score(trained[0]), 1)
        if buildings and choices.get('cannot_hurt_this_enemy_army'):
            siege_opts = []
            for sname in choices['cannot_hurt_this_enemy_army']:
                sp = replay.data.find(sname)
                if sp and 'AbstractSiegeWeapon' in sp.unittypes:
                    ss = _stats_with(replay, sname, Matchup(replay, player, t).techs)
                    sdmg = _building_damage(ss, buildings)
                    siege_opts.append((sdmg, sname, ss))
            if siege_opts:
                sdmg, sname, ss = max(siege_opts)
                if sdmg >= 1.5 * damage.get(best['unit'], 0) and sdmg > 0:
                    built_at_t = ({p.name for e in replay.world if e.owner == player.id and (p := replay.data.proto(e.proto_id))}
                                  | {p.name for c in replay.orders_for(player.id) if c.type == T.BUILD and c.seconds <= t and (p := replay.data.proto(c.proto_id))})
                    row['best_anti_building_siege'] = {
                        'unit': sname, 'damage_to_buildings_per_s': round(sdmg),
                        'cost': {k: round(v) for k, v in ss.cost.items()},
                        'building_ordered': any(b in built_at_t for b in (replay.data.trained_at(sname) or [])),
                    }
        fights.append(row)
    return {'fights': fights, 'enemy_mix_source': 'enemy_team_trained_in_window (check what was scouted)', 'note': FIGHTS_NOTE}
