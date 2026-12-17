"""Army upgrades a player could have researched before their big fights and had not, ranked by the strength they add
for what they cost. See docs/DESIGN-fight-math.md."""
from __future__ import annotations

from .analysis import fmt_time
from .battlefield import Battlefield
from .combat import Army, Matchup, fight, tech_cost, with_techs
from .facts import player_facts
from .gamedata import Tech
from .gathering import Gathering
from .replay import Replay
from .training import PRE_QUEUED_SUPPRESS_S, PRE_QUEUED_UNCERTAINTY_S, pre_queued_ages
from .unit_choices import ADDED_RESOURCES, FAVOR_WORTH, big_fights

MAX_UPGRADES = 5
MIN_ADDED = 0.02    # share of the strength ratio an upgrade has to add to be listed
NOTE = ('Upgrades the player could have researched before one of their biggest fights and had not, ranked by '
        f'added_strength_per_{ADDED_RESOURCES}_resources: how much the upgrade would have raised the fight math\'s strength ratio at '
        f'that fight, for what it costs (one favor counts as {FAVOR_WORTH:g} resources). Each is shown at the fight where that was '
        'highest. bank_could_pay compares the cost with the bank estimate then, favor left out: yes if its low end covers it, '
        'maybe if only its high end does. Upgrades already ordered by the fight are left out. Compare with '
        'unit_choices_at_fights, where added_strength is for the same resources spent on units. tech_impact(game, techs, at_min) '
        'has the detail.')


def available(replay: Replay, techs: list[Tech]) -> list[Tech]:
    """Techs that `techs` make researchable and that are not among them, with every tech they need researched."""
    data = replay.data
    have = {t.name for t in techs}
    names = {name for t in techs for name in data.obtainable(t)} - have
    return [t for name in sorted(names) if (t := data.tech_named(name)) and not t.is_age_up and t.cost
            and data.researched_at(name) and all(needed in have for needed in data.prerequisites(t))]


def land_units(units: Army) -> Army:
    return [(n, s) for n, s in units if s.category != 'ship']


def bank_could_pay(bank: dict, cost: dict[str, float]) -> str:
    """'yes' if the low end of the bank estimate covers the cost, 'maybe' if only the high end does, else 'no'. Favor is
    not checked."""
    return next((answer for answer, key in (('yes', 'bank_lo'), ('maybe', 'bank_hi'))
                 if all(bank[key][r] >= v for r, v in cost.items() if r != 'Favor')), 'no')


def missed_upgrades(replay: Replay, bf: Battlefield, player, g: Gathering) -> dict:
    data = replay.data
    facts = player_facts(replay)[player.id]
    ordered = facts.researched_at
    pq_ages = pre_queued_ages(replay, player.id)
    started_with = {pr.name for e in replay.world if e.owner == player.id and (pr := data.proto(e.proto_id))}
    best: dict[str, tuple[float, dict]] = {}
    for t, *_ in big_fights(bf, player):
        m = Matchup(replay, player, t)
        mine, enemy = land_units(m.baseline(set())), land_units(m.enemy)
        now = fight(mine, enemy)['strength_ratio'] if mine and enemy else None
        if not now:
            continue
        built = started_with | {pr.name for seconds, pr in facts.built if seconds <= t}
        bank = g.row_at(t)
        suppress_ages = {name for name, fin in pq_ages.items() if t < fin + PRE_QUEUED_SUPPRESS_S}
        suppress_avail = ({x.name for x in available(replay, [x for x in m.techs if x.name not in suppress_ages])}
                          if suppress_ages else None)
        uncertain_ages = {name for name, fin in pq_ages.items()
                          if fin + PRE_QUEUED_SUPPRESS_S <= t < fin + PRE_QUEUED_UNCERTAINTY_S}
        certain_avail = ({x.name for x in available(replay, [x for x in m.techs if x.name not in uncertain_ages])}
                         if uncertain_ages else None)
        for tech in available(replay, m.techs):
            if suppress_avail is not None and tech.name not in suppress_avail:
                continue
            if ordered.get(tech.name, t + 1) <= t:
                continue
            added = fight(with_techs(mine, [tech], data)[0], enemy)['strength_ratio'] / now - 1
            cost = tech_cost(data, tech, m.techs)
            per_resources = added / (sum(v * (FAVOR_WORTH if r == 'Favor' else 1) for r, v in cost.items()) or 1) * ADDED_RESOURCES
            if added >= MIN_ADDED and per_resources > best.get(tech.name, (0,))[0]:
                row = {'tech': tech.name, 'at_fight': fmt_time(t), 'cost': cost, 'added_strength': f'{added:+.0%}',
                       f'added_strength_per_{ADDED_RESOURCES}_resources': f'{per_resources:+.0%}',
                       'bank_could_pay': bank_could_pay(bank, cost),
                       'researched_at': data.researched_at(tech.name)[:2],
                       'building_ordered': any(b in built for b in data.researched_at(tech.name))}
                if certain_avail is not None and tech.name not in certain_avail:
                    row['age_up_pre_queued'] = 'age-up was pre-queued; check whether it had finished before this fight'
                if tech.name in ordered:
                    row['ordered_later_at'] = fmt_time(ordered[tech.name])
                best[tech.name] = (per_resources, row)
    ranked = sorted(best.values(), key=lambda x: -x[0])
    return {'upgrades': [row for _, row in ranked[:MAX_UPGRADES]], 'more_not_shown': max(len(ranked) - MAX_UPGRADES, 0), 'note': NOTE}
