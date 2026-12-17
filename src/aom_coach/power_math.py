"""God power numbers and what they work out to in a real game. See docs/DESIGN-god-power-math.md."""
from __future__ import annotations

import math
import re
from collections import Counter

from .battlefield import battlefield_for
from .combat import Matchup, Stats, apply_tech, hit_damage, researched, unit_stats
from .commands import CommandType as T
from .economy import Economy
from .favor import power_cast_cost
from .gamedata import AGE_TECHTYPES, GameData, Power, Proto, Tech, describe_effects, tech_effects
from .replay import Replay
from .training import research_items
from .xmldata import XNode

AGES_IN_ORDER = ('ArchaicAge', *AGE_TECHTYPES)
HANDLED = frozenset(('effect', 'armor', 'unitmodify', 'ageadjustment', 'ageinfo', 'maxfood', 'createunit',
                     'createagespecificunit', 'abstracttype'))
IN_DETAILS = frozenset(('cost', 'repeatcost', 'radius', 'activetime'))  # lookup already shows these
# how a god power looks or moves things around, which no calculation needs
VISUAL = re.compile(r'treebend|throw|velocity|fade|drift|orbit|shear|sphere|spiral|debris|funnel|deform|strike(height|min|max)'
                    r'|rangeindicator|terrain|reveallos|minimap|scale|height|lighting|snowpercent|acceleration|pull|unitfloat'
                    r'|camera|placement|builduptime', re.I)
SOURCE_OF_DAMAGE = re.compile(r'proto(unit)?$|^stampede$', re.I)
BOOKKEEPING = frozenset(('TechActivate', 'UpdateVisuals'))
COMBAT_SUBTYPES = frozenset(('damage', 'armorvulnerability', 'hitpoints', 'maximumvelocity'))
AURA_FIELDS = ('maxrange', 'modifytype', 'modifymultiplier', 'modifyamount', 'modifydamagetype')
NOT_AURAS = frozenset(('AutoConvert', 'Gather', 'Hunting', 'Build', 'Repair'))  # ordinary work, such as summoned villagers'
MAX_ARMY_TARGETS, MAX_BUILDING_TARGETS = 4, 3
DEFAULT_RADIUS = 20       # for god powers placed on a unit or without a radius
NEARBY_R = 80             # enemy army this close to a cast counts as the army it could have caught
# (radius under, share of that army caught): rounded means from 23 multiplayer casts of damage god powers, traps left out
TYPICAL_ARMY_SHARE = ((15, 0.15), (22, 0.40), (math.inf, 0.50))
SCATTER_LANDING = 0.5     # a judgement, not a measurement, since replays do not record hits
# aimed at the player's own units, who position them for it, so they cover nearly the whole army: the player's own estimate
PLACED_ON_OWN_ARMY = frozenset(('Bronze', 'Restoration', 'Tailwind', 'Vanish', 'ShiftingSands'))
OWN_ARMY_COVERED = 0.95
SLOW_HEALING = frozenset(('Building', 'AbstractSiegeWeapon', 'Ship'))  # what the game's text says Restoration repairs
MAX_HEALED_UNITS = 6

ASSUMPTIONS = [
    'A cast is valued as if its effects were a tech added for its duration. economy gives the gain per villager and an '
    'estimate for the player: farmers are counted from farms standing then (one gatherer each, an upper bound since most '
    'lost farms are not visible); other resources are estimated from what the player spent around the cast, a rougher guide '
    'that spending sprees inflate. Rates include the walk to a drop-off, so they rise by less than the raw multiplier, which '
    'adds a share of the base rate. Effects on trade and fishing are in numbers but not in the gain.',
    'combat is the existing fight math at that moment, so it assumes the whole fight falls inside the god power\'s duration. '
    'God powers players place on their own army, such as Bronze and Restoration, count as covering 95% of it, since players '
    'position their units for them; your_team_army_in_radius shows what a real cast\'s orders suggest.',
    'per_hit and hits_to_kill are the most one hit can do: a target at full health, after armor, with every matching damage '
    'multiplier applied. For area god powers, quote the expected figures instead: expected_per_hit allows for scattered '
    'strikes and damage falling with distance, and reach.expected_vs_max_on_army also allows for how little of an army one '
    'cast catches. These are estimates, not results: replays do not record hits.',
    'Bronze\'s vulnerabilitypercentdelta is read as a percent change in vulnerability, like Eclipse\'s; the game does not '
    'document these fields, so unusual numbers are worth checking in a test game.',
    'healing reads Restoration\'s healspeed as hit points per second for each unit, slower on buildings, siege weapons and '
    'ships. most_restored is a ceiling: it needs units hurt by at least that much and alive for the whole duration, and '
    'replays do not show how hurt they were.',
]


def _number(text: str | None) -> float | None:
    try:
        return float(text) if text else None
    except ValueError:
        return None


def _numeric_attrs(node: XNode) -> dict[str, float]:
    return {k: v for k, raw in node.attrs.items() if (v := _number(raw)) is not None}


def _exact_proto(data: GameData, name: str | None) -> Proto | None:
    """One unit by name. Case varies in the game's files, which ignore it (GullinBurstiArchaic)."""
    key = (name or '').lower()
    return next((p for p in data.protos if p.name.lower() == key), None)


def _auras(p: Proto) -> dict[str, dict]:
    """A summon's lasting effects, such as Communal Hearth's faster gathering and Plenty Vault's income."""
    out = {}
    for a in p.node.findall('protoaction'):
        name = a.findtext('name')
        if a.findall('damage') or name in NOT_AURAS:
            continue
        fields = {f: (a.findtext(f) if _number(a.findtext(f)) is None else _number(a.findtext(f)))
                  for f in AURA_FIELDS if a.findtext(f)}
        rates = {r.attrs.get('type'): _number(r.text) for r in a.findall('rate')}
        if set(fields) - {'maxrange'} or rates:
            out[name] = fields | ({'rate': rates} if rates else {})
    return out


def _unit_numbers(p: Proto) -> dict:
    d = p.details()
    out = {k: d[k] for k in ('hp', 'attacks') if d.get(k)}
    if lifespan := _number(p.node.findtext('lifespan')):
        out['lifespan_s'] = lifespan
    if auras := _auras(p):
        out['auras'] = auras
    return out


def damage_sources(data: GameData, power: Power) -> list[Proto]:
    """The invisible units that deal a god power's damage (Meteor's strikes), as opposed to units it summons to fight."""
    if power.node is None:
        return []
    names = dict.fromkeys(c.text for c in power.node.children
                          if c.text and (SOURCE_OF_DAMAGE.search(c.tag) or c.tag == 'createunit'))
    found = [p for n in names if (p := _exact_proto(data, n))]
    return [p for p in found if not p.node.findtext('maxhitpoints') and p.details().get('attacks')]


def _summons(data: GameData, power: Power) -> dict[str, dict]:
    """Units and buildings a god power creates: how many in total, or per age, and their stats."""
    out = {}
    sources = {p.name for p in damage_sources(data, power)}
    for c in power.node.children:
        if c.tag == 'createunit' or c.tag == 'createagespecificunit':
            p = _exact_proto(data, c.text)
            if p is None or p.name in sources:
                continue
            stats = _unit_numbers(p)
            if not set(stats) - {'lifespan_s'}:  # a visual effect
                continue
            row = out.setdefault(p.name, {'count': 0, **stats})
            row['count'] += int(_number(c.attrs.get('quantity')) or 1)
            if c.tag == 'createagespecificunit':
                row['age'] = c.attrs.get('age')
    return out


def _by_age(power: Power) -> dict[str, dict]:
    """Values that change with the caster's age. The game names ages or numbers them from 1."""
    if power.node is None:
        return {}
    out: dict[str, dict] = {}

    def age_name(raw: str | None) -> str | None:
        n = _number(raw)
        return AGES_IN_ORDER[int(n) - 1] if n and 1 <= n <= len(AGES_IN_ORDER) else raw

    for c in power.node.children:
        if c.tag in ('ageadjustment', 'ageinfo'):
            out.setdefault(age_name(c.text), {}).update(_numeric_attrs(c))
        elif c.tag == 'maxfood':
            out.setdefault(age_name(c.attrs.get('age')), {})['maxfood'] = _number(c.text)
        elif c.tag == 'unitmodify' and c.attrs.get('age'):
            out.setdefault(age_name(c.attrs['age']), {})[c.text] = _number(c.attrs.get('amount'))
    return out


def _effects(data: GameData, power: Power) -> list[str]:
    """In the same words as tech effects, from the tech form the fight and gather math use."""
    tech = as_tech(power)
    return describe_effects(tech_effects(tech), data) if tech else []


def _other_values(power: Power) -> dict:
    out = {}
    for c in power.node.children:
        if c.tag in HANDLED or c.tag in IN_DETAILS or VISUAL.search(c.tag):
            continue
        if (value := _number(c.text)) is not None:
            out[c.tag] = value
        elif attrs := _numeric_attrs(c):
            out.setdefault(c.tag, {})[c.text or c.tag] = attrs
        elif rows := [n for x in c.children if (n := _number(x.text)) is not None]:
            out[c.tag] = rows
    return out


def power_numbers(data: GameData, power: Power) -> dict:
    """Every number that says what a god power does, leaving out how it looks. Empty groups are left out."""
    if power.node is None:
        return {}
    modifiers = {c.text: {'apply': c.attrs.get('apply'), 'amount': _number(c.attrs.get('amount'))}
                 for c in power.node.findall('unitmodify') if not c.attrs.get('age')}
    modifiers |= {c.text: {'apply': c.attrs.get('apply'), 'amount': 'by age'}
                  for c in power.node.findall('unitmodify') if c.attrs.get('age')}
    swaps = sorted({c.attrs['swapto'] for c in power.node.findall('abstracttype') if c.attrs.get('swapto')})
    out = {'effects': _effects(data, power),'unit_modifiers': modifiers, 'by_age': _by_age(power),
           'damage_per_hit': {p.name: p.details()['attacks'] for p in damage_sources(data, power)},
           'summons': _summons(data, power),
           'transforms_into': swaps,
           'other_values': _other_values(power)}
    return {k: v for k, v in out.items() if v}


def as_tech(power: Power) -> Tech | None:
    """A god power's effects in the form techs use, so the gather and fight math can apply them. None if it has none."""
    if power.node is None:
        return None
    effects = []
    for e in power.node.findall('effect'):
        if e.attrs.get('type') not in BOOKKEEPING:
            effects.append(XNode('effect', e.text, {**e.attrs, 'type': 'Data', 'subtype': e.attrs.get('type')}, e.children))
    for armor in power.node.findall('armor'):
        target = XNode('target', armor.findtext('abstracttype') or '', {})
        for t in armor.findall('armortype'):
            attrs = {'type': 'Data', 'subtype': 'ArmorVulnerability', 'armortype': t.text, 'relativity': 'Percent',
                     'amount': t.attrs.get('vulnerabilitypercentdelta', '0')}
            effects.append(XNode('effect', '', attrs, [target]))
    if not effects:
        return None
    return Tech(-1, power.name, {}, 0.0, None, frozenset(), XNode('tech', '', {}, [XNode('effects', '', {}, effects)]))


def area_radius(power: Power, sources: list[Proto]) -> float | None:
    """How far a damage god power reaches, or None if it hits one target. A path counts as the circle of the same area."""
    if power.node is None:
        return None
    if radius := _number(power.node.findtext('radius')):
        return radius
    indicator = power.node.find('rangeindicator')
    if indicator is not None:
        length, width = _number(indicator.attrs.get('range')) or 0, _number(indicator.attrs.get('width'))
        return math.sqrt(length * width / math.pi) if width else length
    return DEFAULT_RADIUS if any(a.get('area') for p in sources for a in p.details()['attacks']) else None


def landing_factor(power: Power) -> tuple[float, str]:
    """How much of a god power's damage a target inside it should expect per hit, and why."""
    n = power.node
    if n is None:
        return 1.0, 'placed hits that land where aimed'
    zones = [(_number(n.findtext(f'{z}zoneradius')), _number(n.findtext(f'{z}zonedamageratio')))
             for z in ('epicenter', 'middle', 'outer')]
    if all(radius and ratio is not None for radius, ratio in zones):
        covered, total = 0.0, 0.0
        for radius, ratio in zones:
            total += (radius ** 2 - covered) * ratio
            covered = radius ** 2
        return round(total / covered, 2), 'damage falls with distance from the center: average across its area'
    if n.findtext('numberofstrikes') or n.findtext('sloweststriketime') or n.findtext('damageinterval'):
        accuracy = _number(n.findtext('accuracy')) or 1.0
        return round(accuracy * SCATTER_LANDING, 2), (f'scattered or wandering strikes: the game\'s accuracy {accuracy:g} '
                                                      f'times {SCATTER_LANDING:g} for units moving and strikes landing apart')
    return 1.0, 'placed hits that land where aimed'


def _share_caught(replay: Replay, player, radius: float, at_xz, at_s: float, active_s: float = 0) -> tuple[float, str]:
    """Share of the enemy army a god power catches: estimated at a real cast's spot, else what real casts typically catch."""
    if at_xz is None:
        share = next(s for under, s in TYPICAL_ARMY_SHARE if radius < under)
        return share, f'typical of real casts this size: {share:.0%} of the enemy army nearby'
    bf = battlefield_for(replay)
    foes = [p for p in bf.players if p not in bf.team_ids(player.team)]
    nearby = bf.army_near(foes, at_xz, at_s, NEARBY_R)
    inside = min(round(bf.army_in_area(foes, at_xz, at_s, radius, active_s)), nearby)
    return (inside / nearby if nearby else 0.0), (f'this cast: about {inside} of {nearby} enemy army units nearby were inside '
                                                  'it while it was active, from their last orders')


def _can_hit(power: Power, target: Stats) -> bool:
    if power.node is None:
        return True
    allowed = [c.text for c in power.node.findall('abstractattacktargettype') if c.text]
    barred = {c.text for c in power.node.findall('explicitlyrestrictedattacktargettype')}
    return (not allowed or any(t in target.unittypes for t in allowed)) and not barred & target.unittypes


def _enemy_buildings(replay: Replay, player, at_s: float) -> list[Stats]:
    """The building types the enemy team had ordered most by then, with their upgrades."""
    out = []
    for foe in (p for p in replay.players if p.team != player.team):
        built = Counter(p.name for c in replay.orders_for(foe.id)
                        if c.type == T.BUILD and c.seconds <= at_s and (p := replay.data.proto(c.proto_id)) and p.category == 'building')
        for name, _ in built.most_common(MAX_BUILDING_TARGETS):
            s = unit_stats(replay.data.find(name))
            for tech in researched(replay, foe, at_s):
                apply_tech(s, tech)
            out.append(s)
    return out


def _hits(replay: Replay, player, power: Power, sources: list[Proto], enemy_army: list[tuple[float, Stats]], at_s: float,
          landing: float | None) -> dict:
    """One hit against the enemy's main targets. For area god powers (`landing` set), also what to expect per hit."""
    counts = Counter()
    units = {}
    for n, s in enemy_army:
        counts[s.name] += n
        units.setdefault(s.name, s)
    targets = [units[name] for name, _ in counts.most_common(MAX_ARMY_TARGETS)]
    buildings = {s.name: s for s in _enemy_buildings(replay, player, at_s)}
    targets += list(buildings.values())[:MAX_BUILDING_TARGETS]
    targets = [t for t in targets if _can_hit(power, t)]
    out = {}
    for source in sources:
        attacks = {}
        for name, attack in unit_stats(source).attacks.items():
            raw = {t.name: h for t in targets if (h := hit_damage(attack, t)) > 0}
            rows = {t.name: {'per_hit': round(raw[t.name], 1), 'hits_to_kill': math.ceil(t.hp / raw[t.name]) if t.hp else None}
                    for t in targets if t.name in raw}
            if landing is not None:
                for t in targets:
                    if t.name in rows:
                        expected = raw[t.name] * landing
                        rows[t.name] |= {'expected_per_hit': round(expected, 1),
                                         'expected_hits_to_kill': math.ceil(t.hp / expected) if t.hp and expected else None}
            if rows and rows not in attacks.values():
                attacks[name] = rows
        if attacks:
            out[source.name] = attacks
    return out


def healing(power: Power, own_army: list[tuple[float, Stats]]) -> dict:
    """How much a healing god power gives back per unit, and at most across the player's army. Empty if it does not heal."""
    if power.node is None:
        return {}
    rate, active_s = _number(power.node.findtext('healspeed')), power.details().get('active_s')
    if not rate or not active_s:
        return {}
    slower_rate = rate * (_number(power.node.findtext('slowhealmultiplier')) or 1)
    out = {'hp_per_second': rate, 'most_per_unit': rate * active_s, 'buildings_siege_ships_hp_per_second': slower_rate,
           'buildings_siege_ships_most_per_unit': slower_rate * active_s}
    healed = sorted(((n, s) for n, s in own_army if _can_hit(power, s)), key=lambda row: -row[0])
    if not healed:
        return out
    most = [min(s.hp, (slower_rate if SLOW_HEALING & s.unittypes else rate) * active_s) for _, s in healed]
    restored = sum(n * m for (n, _), m in zip(healed, most)) * OWN_ARMY_COVERED
    total_hp = sum(n * s.hp for n, s in healed)
    return out | {'your_army': {
        'most_restored': round(restored),
        'share_of_army_health': round(restored / total_hp, 2) if total_hp else 0.0,
        'units': [{'unit': s.name, 'count': round(n, 1), 'hp': s.hp, 'most_per_unit': m}
                  for (n, s), m in list(zip(healed, most))[:MAX_HEALED_UNITS]]}}


def _age_at(replay: Replay, player, at_s: float) -> str:
    reached = {r.tech.techtype for r in research_items(replay)[player.id] if r.tech.is_age_up and r.finished <= at_s}
    return max(reached & set(AGES_IN_ORDER), key=AGES_IN_ORDER.index, default='ArchaicAge')


def impact(replay: Replay, player, power: Power, at_s: float, earlier_casts: int = 0, at_xz=None) -> dict:
    """What casting this god power at this moment works out to, at the spot `at_xz` for a real cast. Empty when nothing
    here can be calculated."""
    out = {}
    details = power.details()
    tech = as_tech(power)
    matchup = None
    if tech is not None:
        active_s = max(min(details.get('active_s') or 0, replay.duration_seconds - at_s), 0)
        if gain := Economy(replay, player).cast_gain(tech, at_s, active_s):
            out['economy'] = gain
            if cost := power_cast_cost(details, earlier_casts):
                for row in gain:
                    row['per_favor_spent'] = round(row['gain_est'] / cost, 1)
    subtypes = {(e.attrs.get('subtype') or '').lower() for e in tech.node.find('effects').children} if tech else set()
    if subtypes & COMBAT_SUBTYPES:
        matchup = Matchup(replay, player, at_s)
        result = matchup.evaluate([tech], covered=OWN_ARMY_COVERED if power.name in PLACED_ON_OWN_ARMY else 1.0)
        if result.get('units_changed'):
            out['combat'] = {k: result[k] for k in ('army', 'not_modeled')} | {'units_changed': result['units_changed'][:6]}
        else:
            out['combat'] = {'note': result.get('error', 'changes none of the units in the army at that moment')}
    if sources := damage_sources(replay.data, power):
        matchup = matchup or Matchup(replay, player, at_s)
        radius = area_radius(power, sources)
        landing, landing_from = landing_factor(power) if radius else (None, None)
        if hits := _hits(replay, player, power, sources, matchup.enemy, at_s, landing):
            out['hits'] = hits
            if radius:
                share, share_from = _share_caught(replay, player, radius, at_xz, at_s, details.get('active_s') or 0)
                out['reach'] = {'share_of_enemy_army_caught': round(share, 2), 'share_from': share_from,
                                'landing_factor': landing, 'landing_from': landing_from,
                                'expected_vs_max_on_army': round(share * landing, 2)}
    if power.node is not None and power.node.findtext('healspeed'):
        out['healing'] = healing(power, (matchup or Matchup(replay, player, at_s)).baseline(set()))
    if power.name in PLACED_ON_OWN_ARMY:
        out['reach_on_own_army'] = {'share_covered': OWN_ARMY_COVERED,
                                    'share_from': 'placed by the player on units they position for it'}
    age = _age_at(replay, player, at_s)
    if age_values := _by_age(power).get(age):
        out['at_this_age'] = {age: age_values}
    return out
