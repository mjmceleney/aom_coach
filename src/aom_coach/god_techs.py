"""God technologies against the game the player actually played: for each age they reached, what every minor-god option's
techs would have been worth in resources, to their land army at their biggest fights and to their economy, and the
chosen gods' techs that would have helped the army but were not researched. See docs/DESIGN-god-techs.md."""
from __future__ import annotations

import math

from .analysis import fmt_time
from .battlefield import Battlefield
from .combat import Matchup, fight, researched, tech_cost, with_techs
from .economy import Economy
from .facts import player_facts
from .gamedata import tech_effects
from .gathering import Gathering
from .gods import options
from .replay import Replay
from .training import PRE_QUEUED_SUPPRESS_S, PRE_QUEUED_UNCERTAINTY_S, pre_queued_techs, research_finished, training_items
from .unit_choices import FAVOR_WORTH, big_fights, worth
from .upgrades import MIN_ADDED, available, bank_could_pay, land_units

LAND_ARMY = ('military', 'myth', 'hero')
CLEAR_TECH_EDGE = 500
NOTE = ('For each age reached, every minor god the player could have picked, valued in resources on the game they '
        'actually played, from a common baseline without any of that age\'s picks or their techs. Options are best first '
        'by value_est: combat + economy + techs_cost (value_parts). combat: added_strength_by_fight is how much the god\'s '
        f'age-up and its techs that help the army (each adding at least {MIN_ADDED:.0%}) would have raised the fight math\'s '
        'strength ratio at each of their biggest fights after that age; their average, as the extra army it equals '
        '(strength grows with the square of army size), times what the player spent on land army from the age-up on. '
        'economy: faster gathering, discounts on what they bought, faster building and training, and favor (prayer, '
        f'cheaper god powers) at {FAVOR_WORTH:g} resources each, as in god_options\' economy_impact. techs_that_help gives '
        'each tech\'s own value less its cost. techs_not_valued are techs neither model put a number on, with what they '
        'do: some improve units the player did not train, others do what the models leave out (building hit points, '
        'line of sight, healing, population, unit abilities), so weigh those yourself. Myth units and god powers a pick '
        'gives are not in value_est (god_options has them), and neither are buildings or techs a tech needs.')


def _resources(cost: dict[str, float]) -> float:
    return sum(v * (FAVOR_WORTH if r == 'Favor' else 1) for r, v in cost.items())


def _gain(mine, enemy, techs, now: float, data=None) -> float:
    return fight(with_techs(mine, techs, data)[0], enemy)['strength_ratio'] / now - 1


def _army_share(gain: float) -> float:
    """The extra army a strength gain equals: strength grows with the square of army size."""
    return math.sqrt(1 + gain) - 1


def _army_spent(replay: Replay, player, from_s: float) -> float:
    """What the player spent on land army trained after `from_s`."""
    return sum(_resources(i.proto.cost) for i in training_items(replay)[player.id]
               if i.finished > from_s and i.proto.category in LAND_ARMY)


def _economy_value(row: dict) -> float:
    """Resources one tech's economic effects (an Economy.evaluate per_tech row) are worth, before its cost."""
    return (_resources(row['value_est']) + row.get('build_time_value_est', 0)
            + _resources(row.get('training_time_value_est', {})) + FAVOR_WORTH * row.get('god_power_favor_saved_est', 0))


def _economy_total(e: dict) -> float:
    """Resources a set of techs' economic effects (Economy.evaluate) are worth together, before their cost."""
    favor = e.get('favor', {})
    return (sum(e.get('extra_resources_est', {}).values()) + sum(e.get('savings_on_your_orders', {}).values())
            + e.get('build_time_value_est', 0) + sum(e.get('training_time_value_est', {}).values())
            + FAVOR_WORTH * sum(favor.get(k, 0) for k in ('extra_prayer_favor_est', 'extra_oracle_favor_est',
                                                          'god_power_favor_saved_est', 'training_time_favor_est',
                                                          'favor_saved_on_your_orders_est')))


def _buffs_recommended(data, unlocks: list, recommended_units: set[str] | None) -> list[dict]:
    if not recommended_units:
        return []
    hits, seen = [], set()
    unit_types = {}
    for u in sorted(recommended_units):
        types = {u, f'{u}Hero'}
        for name in (u, f'{u}Hero'):
            if (p := data.find(name)) is not None:
                types |= p.unittypes
        unit_types[u] = types
    for x in unlocks:
        targets = {t.text for e in tech_effects(x) for t in e.findall('target') if t.text}
        for u, types in unit_types.items():
            if (targets & types) and (x.name, u) not in seen:
                seen.add((x.name, u))
                hits.append({'tech': x.name, 'unit': u})
    return hits


def _power_cast_best(power_moments: dict | None, power_names: list[str]) -> dict[str, str | float | int]:
    if not power_moments or not power_names:
        return {}
    by_name = {row['god_power']: row for row in power_moments.get('god_powers', [])}
    out = {}
    for name in power_names:
        row = by_name.get(name)
        if not row or not row.get('your_casts'):
            continue
        vals = [c['value'] for c in row['your_casts'] if c.get('value') is not None]
        if not vals:
            continue
        best = max(vals)
        out[name] = f'+{best}%' if (row.get('measure') or '').startswith('percent') else best
    return out


def _option(data, pick, is_chosen: bool, unlocks: list, fights: list[tuple], alone: dict[str, dict], eco: Economy,
            reached: float, without: set[str], spent: float, owned: list, ordered: dict[str, float],
            recommended_units: set[str] | None = None, power_moments: dict | None = None) -> dict:
    """One minor god of an age in resources: its age-up and the techs that pay for themselves, their gain at the fights
    priced on the land army spent, plus their economy, less those techs' cost."""
    per_eco = {name: v for name, r in eco.evaluate([pick, *unlocks], reached, without).get('per_tech', {}).items()
               if (v := _economy_value(r)) > 0}
    techs, worth_it = [], []
    for x in unlocks:
        if x.name not in alone and x.name not in per_eco:
            continue
        c = tech_cost(data, x, owned)
        value, tech = per_eco.get(x.name, 0.0), {'tech': x.name}
        if gains := alone.get(x.name):
            tech['added_strength'] = f'{max(gains.values()):+.0%}'
            value += _army_share(sum(gains.values()) / len(fights)) * spent
        tech |= {'value_est': round(value - _resources(c)), 'cost': c}
        if is_chosen and x.name in ordered:
            tech['researched_at'] = fmt_time(ordered[x.name])
        techs.append(tech)
        if tech['value_est'] > 0:
            worth_it.append(x)
    by_fight = {t: _gain(mine, enemy, [pick, *[x for x in worth_it if t in alone.get(x.name, {})]], now, data)
                for t, mine, enemy, now in fights}
    combat = _army_share(sum(by_fight.values()) / len(fights)) * spent if fights else 0.0
    economy = eco.evaluate([pick, *[x for x in worth_it if x.name in per_eco]], reached, without)
    parts = {'combat': round(combat), 'economy': round(_economy_total(economy)),
             'techs_cost': -round(sum(_resources(tech_cost(data, x, owned)) for x in worth_it))}
    buffs = _buffs_recommended(data, unlocks, recommended_units)
    free_units = []
    for e in tech_effects(pick):
        if e.attrs.get('type') == 'CreateUnit' and (pr := data.find(e.attrs.get('unit') or '')):
            free_units.append({'unit': pr.name, 'cost': {k: round(v) for k, v in pr.cost.items()}})
    unlock = data.god_unlocks(pick)
    god_powers = [p for p, _ in unlock.god_powers]
    myth_units = list(unlock.units)
    cast_best = _power_cast_best(power_moments, god_powers) if is_chosen else {}
    return {'god': unlock.god, **({'chosen': True} if is_chosen else {}),
            'value_est': sum(parts.values()), 'value_parts': parts,
            **({'god_powers': god_powers} if god_powers else {}),
            **({'god_power_cast_best': cast_best} if cast_best else {}),
            **({'myth_units': myth_units} if myth_units else {}),
            **({'free_myth_unit': free_units[0] if len(free_units) == 1 else free_units} if free_units else {}),
            'added_strength_by_fight': {fmt_time(t): f'{v:+.0%}' for t, v in by_fight.items()},
            'techs_that_help': sorted(techs, key=lambda r: -r['value_est']),
            **({'buffs_recommended_counter': buffs} if buffs else {}),
            'techs_not_valued': [{'tech': x.name, 'effects': x.details(data).get('effects', [])}
                                 for x in unlocks if x.name not in alone and x.name not in per_eco]}


def god_techs(replay: Replay, bf: Battlefield, player, g: Gathering,
              recommended_units: set[str] | None = None, power_moments: dict | None = None) -> tuple[list[dict], list[dict]]:
    """(each age's minor-god options valued on the player's game, the chosen gods' helpful techs not researched)."""
    data = replay.data
    fights = [t for t, *_ in big_fights(bf, player)]
    finished = research_finished(replay, player.id)
    pq = pre_queued_techs(replay, player.id)
    ordered = player_facts(replay)[player.id].researched_at
    owned = researched(replay, player, replay.duration_seconds)
    eco = Economy(replay, player)
    ages, missed = [], {}
    for age, picks in options(data, player.civ).items():
        chosen = next((t for t in picks if t.name in finished), None)
        if chosen is None:
            continue
        reached = finished[chosen.name]
        is_pq = chosen.name in pq
        unlocks = {t.name: [x for n in data.god_unlocks(t).techs if (x := data.tech_named(n))] for t in picks}
        without = {t.name for t in picks} | {x.name for xs in unlocks.values() for x in xs}
        armies = []                            # (fight, the player's army without any pick, the enemy's, strength ratio)
        alone = {t.name: {} for t in picks}    # pick -> helpful tech -> fight -> strength it adds alone
        for t in [t for t in fights if t > reached]:
            m = Matchup(replay, player, t)
            enemy, mine = land_units(m.enemy), land_units(m.baseline(without))
            now = fight(mine, enemy)['strength_ratio'] if mine and enemy else None
            if not now:
                continue
            armies.append((t, mine, enemy, now))
            for pick in picks:
                for x in unlocks[pick.name]:
                    if (added := _gain(mine, enemy, [x], now, data)) >= MIN_ADDED:
                        alone[pick.name].setdefault(x.name, {})[t] = added
            # the chosen god's techs, added to the army as it really was
            if is_pq and t < reached + PRE_QUEUED_SUPPRESS_S:
                continue
            real = land_units(m.baseline(set()))
            real_now = fight(real, enemy)['strength_ratio'] if real else None
            if not real_now:
                continue
            value = sum(n * worth(s) for n, s in real)
            chosen_techs = {x.name for x in unlocks[chosen.name]}
            for x in available(replay, m.techs):
                if x.name not in chosen_techs or ordered.get(x.name, t + 1) <= t:
                    continue
                added = _gain(real, enemy, [x], real_now, data)
                if added < MIN_ADDED:
                    continue
                row = missed.setdefault(x.name, {'tech': x.name, 'god': data.god_unlocks(chosen).god,
                                                 'cost': tech_cost(data, x, m.techs), 'missing_at_fights': {},
                                                 '_army_saved': 0.0, '_added': 0.0})
                row['missing_at_fights'][fmt_time(t)] = f'{added:+.0%}'
                if is_pq and t < reached + PRE_QUEUED_UNCERTAINTY_S:
                    row['age_up_pre_queued'] = 'age-up was pre-queued; check whether it had finished before this fight'
                row['_added'] = max(row['_added'], added)
                if 'bank_could_pay_from' not in row and bank_could_pay(g.row_at(t), row['cost']) != 'no':
                    row['bank_could_pay_from'] = fmt_time(t)
                if 'bank_could_pay_from' in row:
                    row['_army_saved'] += value * _army_share(added)
                if x.name in ordered:
                    row['ordered_later_at'] = fmt_time(ordered[x.name])
        row = {'age': age.capitalize(), 'reached_at': fmt_time(reached), 'chosen': data.god_unlocks(chosen).god}
        if is_pq:
            row['pre_queued'] = True
        if not armies:
            row['note'] = 'no big fight with a land army on both sides after this age was reached, so combat is 0'
        spent = _army_spent(replay, player, reached)
        row['options'] = sorted((_option(data, pick, pick is chosen, unlocks[pick.name], armies, alone[pick.name], eco,
                                         reached, without, spent, owned, ordered, recommended_units, power_moments)
                                 for pick in picks),
                                key=lambda o: -o['value_est'])
        chosen_opt = next((o for o in row['options'] if o.get('chosen')), None)
        if row['options'] and chosen_opt and row['options'][0] is not chosen_opt \
                and row['options'][0]['value_est'] - chosen_opt['value_est'] < CLEAR_TECH_EDGE:
            row['tech_advantage_note'] = (f'small tech edge (<{CLEAR_TECH_EDGE} resources): weigh god powers and myth '
                                          'units before calling this a better pick')
        ages.append(row)
    for row in missed.values():
        row['cost_est'] = max(round(row['_army_saved'] - _resources(row['cost'])), 0)
    rows = sorted(missed.values(), key=lambda r: (-r['cost_est'], -r['_added']))
    return ages, [{k: v for k, v in r.items() if not k.startswith('_')} for r in rows]
