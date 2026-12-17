"""The best moment for each god power: what a cast would have worked out to at each of the player's big fights, next to
what their real casts did. See docs/DESIGN-god-power-math.md."""
from __future__ import annotations

from .analysis import fmt_time
from .battlefield import Battlefield
from .combat import Matchup, fight, with_techs
from .facts import player_facts
from .gamedata import Power
from .places import Places
from .power_math import (COMBAT_SUBTYPES, OWN_ARMY_COVERED, PLACED_ON_OWN_ARMY, area_radius, as_tech, damage_sources,
                         healing)
from .powers import category, granted_powers, power_named
from .replay import Replay
from .unit_choices import big_fights

ANSWERED_S = 90     # a cast this close to a big fight was used on it
MEASURES = {'strength': "percent added to your army's strength ratio against the enemy army then",
            'caught': 'enemy army units inside its area while it was active, from their last orders (groups spread out)',
            'buildings': 'enemy buildings it affects inside its area',
            'healed': 'the most health it could restore to the army you had then'}
NOTE = ('For each god power whose effect on a fight can be worked out: value at the player\'s real casts and at each of their '
        'biggest fights after they had it, in the measure named. best_fight_x_best_cast above 1 means a fight offered more '
        'than any cast got; never_cast means it was not used at all. The first cast of a god power is free and later ones '
        'cost favor, which is not checked here. Fights are only the player\'s own, enemy positions come from orders they could '
        'not see, and god powers that summon, help the economy or hit one target are not here: see god_power_review. '
        'god_power_impact(game, god_power, at_min) has the detail for a moment.')


def _measure(replay: Replay, power: Power) -> str | None:
    """Which of MEASURES fits a god power, if any."""
    tech = as_tech(power)
    subtypes = {(e.attrs.get('subtype') or '').lower() for e in tech.node.find('effects').children} if tech else set()
    if subtypes & COMBAT_SUBTYPES:
        return 'strength'
    kind = category(power.details())
    if kind.startswith('offensive') or (kind == 'summon' and area_radius(power, damage_sources(replay.data, power))):
        if not _radius(replay, power):
            return None  # it hits one target, such as Bolt
        return 'buildings' if kind == 'offensive (buildings)' else 'caught'
    return 'healed' if power.node is not None and power.node.findtext('healspeed') else None


def _radius(replay: Replay, power: Power) -> float | None:
    return power.details().get('radius') or area_radius(power, damage_sources(replay.data, power))


def _value(replay: Replay, bf: Battlefield, player, power: Power, measure: str, t: float, xz) -> float | None:
    """What a cast at a time and place works out to, in the god power's measure. None where it cannot be told."""
    if measure in ('caught', 'buildings'):
        if not xz:
            return None
        foes = [pid for pid in bf.players if bf.team[pid] != player.team]
        if measure == 'caught':
            return round(bf.army_in_area(foes, xz, t, _radius(replay, power), power.details().get('active_s') or 0))
        hits = power.details().get('hits') or []
        return sum(1 for b in bf.buildings_near(foes, xz, t, _radius(replay, power))
                   if (p := replay.data.find(b.name)) and (not hits or any(h in p.unittypes or h == p.name for h in hits)))
    m = Matchup(replay, player, t)
    before = m.baseline(set())
    if measure == 'healed':
        return healing(power, before).get('your_army', {}).get('most_restored')
    if not before or not m.enemy:
        return None
    base = fight(before, m.enemy)['strength_ratio']
    if not base:
        return None
    covered = OWN_ARMY_COVERED if power.name in PLACED_ON_OWN_ARMY else 1.0
    after = [(n * covered, s) for n, s in with_techs(before, [as_tech(power)])[0]] + [(n * (1 - covered), s) for n, s in before]
    return round((fight(after, m.enemy)['strength_ratio'] / base - 1) * 100)


def god_power_moments(replay: Replay, bf: Battlefield, places: Places, player) -> dict:
    fights = big_fights(bf, player)
    casts: dict[str, list] = {}
    for seconds, cast, xz in player_facts(replay)[player.id].casts:
        casts.setdefault(cast.name, []).append((seconds, xz))
    rows = []
    for name, granted_at in granted_powers(replay, player).items():
        power = power_named(replay.data, name)
        if power is None or (measure := _measure(replay, power)) is None:
            continue
        row = lambda t, xz: {'at': fmt_time(t), 'where': places.name(xz, t) if xz else 'cast on a unit',
                             'value': _value(replay, bf, player, power, measure, t, xz)}
        cast_rows = [row(t, xz) for t, xz in casts.get(name, [])]
        fight_rows = [row(t, xz) | {'cast_then': any(abs(t - cast_t) <= ANSWERED_S for cast_t, _ in casts.get(name, []))}
                      for t, _, _, xz in fights if t >= granted_at]
        best_cast = max((r['value'] or 0 for r in cast_rows), default=0)
        best_fight = max((r['value'] or 0 for r in fight_rows), default=0)
        if not max(best_cast, best_fight):
            continue
        out = {'god_power': name, 'measure': MEASURES[measure], 'your_casts': cast_rows, 'at_big_fights': fight_rows}
        if not cast_rows:
            out['never_cast'] = True
        elif best_cast and best_fight:
            out['best_fight_x_best_cast'] = round(best_fight / best_cast, 1)
        rows.append(out)
    return {'god_powers': rows, 'note': NOTE}
