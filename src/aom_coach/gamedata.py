"""Typed views over the game data tables embedded in a replay."""
from __future__ import annotations

import unicodedata
from collections import defaultdict
from dataclasses import dataclass, field
from functools import cached_property, lru_cache

from .xmldata import XNode, gd_chunk_offsets, gd_offsets_by_tag, parse_gd

# Order of the 'gd' chunks inside the snapshot (stable across replays seen so far).
GD_PROTOS, GD_TECHS, GD_CIVS = 0, 1, 2

AGE_TECHTYPES = ('ClassicalAge', 'HeroicAge', 'MythicAge', 'WonderAge')
_CLASS_TAGS = frozenset(('Hero', 'MythUnit', 'AbstractInfantry', 'AbstractCavalry', 'AbstractArcher',
                         'AbstractSiegeWeapon', 'Ship', 'Building', 'AbstractVillager', 'HumanSoldier'))
NORMAL_ATTACKS = ('HandAttack', 'RangedAttack')
# used on certain targets or on dying, rather than on a recharge
_TARGETED_ATTACKS = frozenset(('AntiWallAttack', 'AntiBuildingAttack', 'BuildingAttack', 'RangedAttackFlying', 'RangedAttackMyth',
                               'FlyingUnitAttack', 'FlyingUnitChainAttack', 'LandHandAttack', 'SelfDestructAttack'))


@lru_cache(maxsize=1024)  # the benchmarks ask for the same few names hundreds of thousands of times
def god_key(name: str) -> str:
    """Source-independent god name: 'Inari Ōkami', 'InariOkami' and 'inariokami' all give 'inariokami'."""
    s = unicodedata.normalize('NFKD', name)
    return ''.join(ch for ch in s if ch.isalnum() and not unicodedata.combining(ch)).lower()


def minor_god(tech_name: str) -> str:
    """'HeroicAgeApollo' -> 'Apollo'."""
    for prefix in ('ArchaicAge', *AGE_TECHTYPES):
        if tech_name.startswith(prefix):
            return tech_name[len(prefix):] or tech_name
    return tech_name


def tech_effects(tech: 'Tech') -> list[XNode]:
    if isinstance(tech, Tech):
        return tech.effects
    eff = tech.node.find('effects') if tech.node is not None else None
    return [e for e in eff.findall('effect') if e.attrs.get('type') != 'TextOutput'] if eff is not None else []


def _float(s: str | None, default: float = 0.0) -> float:
    try:
        return float(s) if s is not None else default
    except ValueError:
        return default


def apply_relative(op: str, current: float, base: float, amount: float) -> float:
    """A tech effect on a number: "BasePercent" adds a share of the base value, "Percent" multiplies."""
    if op == 'BasePercent':
        return current + base * (amount - 1)
    if op == 'Percent':
        return current * amount
    if op in ('Assign', 'Override'):
        return amount
    return current + amount


# Attributes that say what an effect changes, written after its subtype ('WorkRate Gather AbstractFarm').
_QUALIFIERS = ('resource', 'action', 'unittype', 'armortype', 'damagetype', 'effecttype', 'modifytype', 'power')
_SAID_ELSEWHERE = frozenset(('type', 'subtype', 'relativity', 'amount', 'hidetooltip', 'tooltipid', 'allactions', 'status',
                             *_QUALIFIERS))
_TECH_STATUS = {'obtainable': 'can research', 'active': 'applies', 'unobtainable': 'can no longer research'}
_COSMETIC = frozenset(('TextOutput', 'SetName'))  # messages and new names: nothing about what the tech does
EFFECTS_HOW_TO_READ = (
    'Each effect reads "what: change -> targets". "+10% of base" adds a share of the base value (these stack by adding), '
    '"x0.8" multiplies the current value, "+2" adds, "set to 8" replaces. "Pierce damage taken -15%" is armor. '
    'Effects that differ only in their targets are listed once.')


def _number_text(x: float) -> str:
    return f'{round(x, 4):g}'


def _change(a: dict[str, str]) -> str:
    """What an effect does to its number, in the terms of apply_relative (combat reads armor the same way)."""
    op, amount = a.get('relativity', 'Absolute'), _float(a.get('amount'))
    if a.get('subtype') == 'ArmorVulnerability' and op == 'Percent':
        return f'{round(amount * 100, 2):+g}%'
    if op == 'BasePercent':
        return f'{round((amount - 1) * 100, 2):+g}% of base'
    if op == 'Percent':
        return f'x{_number_text(amount)}'
    if op in ('Assign', 'Override'):
        return f'set to {_number_text(amount)}'
    return f'{amount:+g}'


_COSMETIC_ON_HIT = frozenset(('Attach', 'ShadingFade', 'Shading', 'ProgShading', 'AnimOverride', 'TreeFlatten'))
_ON_HIT_NAMES = {'DamageOverTime': 'poison'}


def _value_text(v: str) -> str:
    try:
        return _number_text(float(v))
    except ValueError:
        return v


def on_hit_text(oh: XNode) -> str:
    """An attack's on-hit effect: 'poison: 0.2 Divine per second for 3 s, on Unit, not AbstractSiegeWeapon'."""
    a, kind = oh.attrs, oh.attrs.get('type')
    parts = [f'{_number_text(_float(d.text))} {d.attrs.get("type")}' + (' per second' if kind == 'DamageOverTime' else '')
             for d in oh.findall('damage')]
    parts += [' '.join(x for x in (m.attrs.get('type'), m.attrs.get('dmgtype'), f'x{_value_text(m.text)}') if x)
              for m in oh.findall('modify')]
    parts += [f'{m.attrs.get("type")} x{_value_text(m.attrs.get("init", "?"))} to x{_value_text(m.attrs.get("final", "?"))}'
              for m in oh.findall('modifyramp')]
    parts += [f'vs {v}' if k == 'targetunittype' else f'{k} {_value_text(v)}'
              for k, v in a.items() if k not in ('type', 'active', 'duration', 'attachbone')]
    text = f'{_ON_HIT_NAMES.get(kind, kind)}: {", ".join(parts)}'.rstrip(': ')
    if a.get('duration'):
        text += f' for {_value_text(a["duration"])} s'
    targets = [f'on {t.attrs["attacktype"]}' if 'attacktype' in t.attrs else f'not {t.attrs.get("ignoretype")}'
               for t in oh.findall('target')]
    return ', '.join((text, *targets))


def _turned_on(data: 'GameData', e: XNode, target: str) -> str | None:
    """A tech effect that switches on a unit's on-hit effect, with that effect's numbers."""
    a = e.attrs
    if a.get('subtype') != 'OnHitEffectActive' or _float(a.get('amount')) <= 0:
        return None
    for p in data.protos_matching(target):
        for act in p.node.findall('protoaction') if p.node is not None else ():
            if a.get('action') in (None, act.findtext('name')):
                for oh in act.findall('onhiteffect'):
                    if oh.attrs.get('type') == a.get('effecttype'):
                        return f'turns on {act.findtext("name")} {on_hit_text(oh)}'
    return None


def _effect_text(e: XNode) -> str:
    """One effect without its targets: 'Cost Wood: -35% of base', 'Pierce damage taken: -15%', 'can research: Plow'."""
    a = e.attrs
    if a.get('type') == 'TechStatus':
        return f'{_TECH_STATUS.get(a.get("status"), a.get("status"))}: {e.text}'
    if a.get('type') != 'Data':  # rare kinds (CreateUnit, SetAge...): every attribute as it stands
        return ' '.join(x for x in (a.get('type'), *(f'{k}={v}' for k, v in a.items() if k not in ('type', 'hidetooltip')),
                                    e.text) if x)
    extra = ' '.join(f'{k}={v}' for k, v in a.items() if k not in _SAID_ELSEWHERE)
    if a.get('subtype') == 'ArmorVulnerability':
        what = f'{a.get("armortype")} damage taken'
    else:
        what = ' '.join(x for x in (a.get('subtype'), *(a.get(k) for k in _QUALIFIERS)) if x)
    return f'{what}{f" ({extra})" if extra else ""}: {_change(a)}'


def describe_effects(effects: list[XNode], data: 'GameData | None' = None) -> list[str]:
    """Every effect in plain terms, one line each; effects that differ only in their targets share a line. With `data`,
    switching on an on-hit effect (Bite of the Shark's poison) gives that effect's numbers for each target."""
    targets_by_text: dict[str, list[str]] = {}
    for e in effects:
        if e.attrs.get('type') in _COSMETIC or e.attrs.get('effecttype') in _COSMETIC_ON_HIT:
            continue
        targets = [t.text for t in e.findall('target') if t.text]
        for target in targets or [None]:
            text = (data and target and _turned_on(data, e, target)) or _effect_text(e)
            listed = targets_by_text.setdefault(text, [])
            if target and target not in listed:
                listed.append(target)
    return [f'{text} -> {", ".join(targets)}' if targets else text for text, targets in targets_by_text.items()]


def _costs(node: XNode) -> dict[str, float]:
    return {c.attrs.get('resourcetype', '?'): _float(c.text) for c in node.findall('cost')}


def _count_needed(attrs: dict[str, str]) -> str:
    """A requirement on how many of a unit exist: 'Armory' for the usual one or more."""
    unit, op, count = attrs.get('unit', '?'), attrs.get('operator'), _float(attrs.get('count'))
    if (op, count) in (('gte', 1), ('gt', 0)):
        return unit
    words = {'gte': 'at least', 'gt': 'more than', 'lt': 'fewer than', 'eq': 'exactly'}
    return f'{words.get(op, op)} {count:g} {unit}'


def recharge_attack(node: XNode) -> str | None:
    """The special attack a unit's recharge time belongs to, such as a Minotaur's Gore. The data does not link them, so this
    is the first damaging attack that is neither normal nor kept for certain targets."""
    return next((a.findtext('name') for a in node.findall('protoaction')
                 if a.findall('damage') and a.findtext('active') != '0'
                 and a.findtext('name') not in NORMAL_ATTACKS and a.findtext('name') not in _TARGETED_ATTACKS), None)


def _capped(names: list[str], limit: int = 25) -> list[str]:
    """Shared buildings list every culture's units and techs: keep lookups small."""
    if len(names) <= limit:
        return names
    return names[:limit] + [f'... {len(names) - limit} more across all cultures; tech_tree(god) lists one god\'s']


@dataclass
class Proto:
    id: int
    name: str
    cost: dict[str, float]
    train_seconds: float
    population: float
    unittypes: frozenset[str]
    flags: frozenset[str]
    node: XNode | None = field(default=None, repr=False)

    def details(self) -> dict:
        """Combat/economic stats for lookups (hp, armor, attacks with bonuses, ...)."""
        n = self.node
        d = {'name': self.name, 'category': self.category, 'cost': self.cost,
             'train_seconds': self.train_seconds, 'population': self.population}
        if n is None:
            return d
        for key, tag in (('hp', 'maxhitpoints'), ('speed', 'maxvelocity'), ('line_of_sight', 'los'), ('garrison', 'maxcontained'),
                         ('build_points', 'buildpoints'), ('build_limit', 'buildlimit'), ('population_added', 'populationcapaddition')):
            if (v := n.findtext(tag)) is not None:
                d[key] = _float(v)
        d['armor'] = {a.attrs.get('type'): _float(a.attrs.get('value')) for a in n.findall('armor')}
        recharge, charged = _float(n.findtext('rechargetime')), recharge_attack(n)
        attacks = []
        for a in n.findall('protoaction'):
            dmg = {x.attrs.get('type'): _float(x.text) for x in a.findall('damage')}
            if not dmg:
                continue
            atk = {'name': a.findtext('name'), 'damage': dmg}
            if (r := a.findtext('maxrange')) is not None:
                atk['range'] = _float(r)
            if (r := a.findtext('rof')) is not None:
                atk['seconds_per_attack'] = _float(r)
            if recharge and atk['name'] == charged:
                atk['recharge_s'] = recharge
            if (r := a.findtext('minrange')) is not None:
                atk['min_range'] = _float(r)
            if _float(a.findtext('numberprojectiles'), 1) > 1:
                atk['projectiles'] = _float(a.findtext('numberprojectiles'))
            if (r := a.findtext('damagearea')) is not None:
                atk['area'] = _float(r)
            bonus = {x.attrs.get('type'): _float(x.text) for x in a.findall('damagebonus')}
            if bonus:
                atk['damage_multiplier_vs'] = bonus
            on_hit = [on_hit_text(oh) + ('' if oh.attrs.get('active') != '0' else ' (off until a tech turns it on)')
                      for oh in a.findall('onhiteffect') if oh.attrs.get('type') not in _COSMETIC_ON_HIT]
            if on_hit:
                atk['on_hit'] = on_hit
            attacks.append(atk)
        d['attacks'] = attacks
        d['classes'] = sorted(t for t in self.unittypes if t in _CLASS_TAGS)
        return d | self._value(d) | self._gathering()

    def _value(self, d: dict) -> dict:
        """Health and normal attack damage for what a unit costs, before armor, multipliers and special attacks."""
        total_cost = sum(self.cost.values())
        if self.category == 'building' or not total_cost or not d.get('hp'):
            return {}
        rates = [sum(a['damage'].values()) * a.get('projectiles', 1) / a['seconds_per_attack']
                 for a in d['attacks'] if a['name'] in NORMAL_ATTACKS and a.get('seconds_per_attack')]
        per = lambda amount: {'hp': round(d['hp'] / amount, 1), 'damage_per_s': round(max(rates, default=0) / amount, 2)}
        out = {'per_100_resources': per(total_cost / 100)}
        return out | ({'per_population': per(self.population)} if self.population else {})

    def _gathering(self) -> dict:
        """What a gatherer collects per second from each source, before upgrades, and how much it carries."""
        rates = {r.attrs.get('type'): _float(r.text) for a in self.node.findall('protoaction')
                 if a.findtext('name') == 'Gather' for r in a.findall('rate') if not r.attrs.get('resource')}
        carry = {c.attrs.get('resourcetype'): _float(c.text) for c in self.node.findall('carrycapacity')}
        return ({'gather_rates': rates} if rates else {}) | ({'carry_capacity': carry} if carry and rates else {})

    @property
    def category(self) -> str:
        t = self.unittypes
        if 'AbstractVillager' in t:
            return 'villager'
        if 'Hero' in t:
            return 'hero'
        if 'MythUnit' in t:
            return 'myth'
        if 'Ship' in t:
            return 'ship'
        if 'Building' in t:
            return 'building'
        if 'MilitaryUnit' in t:
            return 'military'
        return 'other'


@dataclass
class Tech:
    id: int
    name: str
    cost: dict[str, float]
    research_seconds: float
    techtype: str | None
    flags: frozenset[str]
    node: XNode | None = field(default=None, repr=False)

    @cached_property
    def effects(self) -> list[XNode]:
        eff = self.node.find('effects') if self.node is not None else None
        return [e for e in eff.findall('effect') if e.attrs.get('type') != 'TextOutput'] if eff is not None else []

    def details(self, data: 'GameData | None' = None) -> dict:
        d = {'name': self.name, 'cost': self.cost, 'research_seconds': self.research_seconds,
             'techtype': self.techtype, 'age_up': self.is_age_up}
        if self.node is None or self.node.find('effects') is None:
            return d
        return d | {'effects': describe_effects(self.effects, data)}

    @property
    def is_age_up(self) -> bool:
        return 'AgeUpgrade' in self.flags or (self.techtype or '') in AGE_TECHTYPES


@dataclass
class GodUnlocks:
    """What choosing a god gives: from the effects of its age-up tech (ArchaicAge<Major> for the major god)."""
    god: str
    tech: str
    god_powers: list[tuple[str, float]]  # (power, cooldown seconds)
    units: list[str]                     # enabled units (myth units, plus a few god-specific units)
    techs: list[str]                     # techs made researchable


@dataclass
class Civ:
    id: int
    name: str
    culture: str
    node: XNode | None = field(default=None, repr=False)


@dataclass
class Power:
    id: int
    name: str
    is_god_power: bool  # False for unit abilities and passives
    node: XNode | None = field(default=None, repr=False)

    def details(self) -> dict:
        """Mechanics from the game data: type, who it affects, radius, duration, favor cost, what it hits."""
        n = self.node
        if n is None:
            return {'power': self.name}
        num = lambda tag: _float(n.findtext(tag), None) if n.findtext(tag) is not None else None
        return {'power': self.name, 'type': n.attrs.get('type'), 'affects': n.findtext('powerplayerrelation'),
                'radius': num('radius'), 'active_s': num('activetime'), 'favor_cost': num('cost'),
                'repeat_cost': num('repeatcost'),
                'hits': [c.text for c in n.findall('abstractattacktargettype') if c.text],
                'creates': [c.text for c in n.findall('createunit') if c.text],
                'placement': n.findtext('placement')}


@dataclass
class GameData:
    protos: list[Proto]
    techs: list[Tech]
    civs: list[Civ] = field(default_factory=list)
    powers: list[Power] = field(default_factory=list)
    unit_commands: list[str] = field(default_factory=list)
    stances: list[str] = field(default_factory=list)
    _techs_by_name: dict | None = field(default=None, repr=False)
    _protos_by_name: dict | None = field(default=None, repr=False)
    _protos_by_type: dict | None = field(default=None, repr=False)

    def proto(self, i: int | None) -> Proto | None:
        return self.protos[i] if i is not None and 0 <= i < len(self.protos) else None

    def tech(self, i: int | None) -> Tech | None:
        return self.techs[i] if i is not None and 0 <= i < len(self.techs) else None

    @cached_property
    def _by_lowercase_name(self) -> dict[str, Proto | Tech]:
        """Lowercase name -> unit or tech; a unit comes before a tech of the same name."""
        out = {}
        for x in (*self.protos, *self.techs):
            out.setdefault(x.name.lower(), x)
        return out

    def find(self, name: str) -> Proto | Tech | None:
        """Exact (case-insensitive) unit or tech name, else the shortest name containing it."""
        key = name.lower().replace(' ', '')
        if exact := self._by_lowercase_name.get(key):
            return exact
        partial = [x for lowercase, x in self._by_lowercase_name.items() if key in lowercase]
        return min(partial, key=lambda x: len(x.name)) if partial else None

    def find_power(self, name: str) -> Power | None:
        """Exact (case-insensitive) god power or ability name, else the shortest name containing it."""
        key = name.lower().replace(' ', '')
        exact = [p for p in self.powers if p.name.lower() == key]
        partial = [p for p in self.powers if key in p.name.lower()]
        return exact[0] if exact else min(partial, key=lambda p: len(p.name)) if partial else None

    def god_unlocks(self, tech: Tech) -> GodUnlocks:
        powers, units = [], []
        for e in tech_effects(tech):
            a = e.attrs
            if a.get('subtype') == 'GodPower' and a.get('power'):
                powers.append((a['power'], _float(a.get('cooldown'))))
            elif a.get('subtype') == 'Enable' and _float(a.get('amount')) > 0:
                units += [t.text for t in e.findall('target') if t.text]
        return GodUnlocks(minor_god(tech.name), tech.name, powers, units,
                          [n for n in self.obtainable(tech) if (t := self.tech_named(n)) is None or self._god_specific(t)])

    def obtainable(self, tech: Tech) -> list[str]:
        """Techs this tech makes researchable (including next-age options and hidden techs)."""
        return [e.text for e in tech_effects(tech)
                if e.attrs.get('type') == 'TechStatus' and e.attrs.get('status') == 'obtainable' and e.text]

    def prerequisites(self, tech: Tech) -> list[str]:
        """Techs that must be researched before this one."""
        prereqs = tech.node.find('prereqs') if tech.node is not None else None
        if prereqs is None:
            return []
        return [t.text for t in prereqs.findall('techstatus') if t.attrs.get('status') == 'Active' and t.text]

    def requirements(self, tech: Tech) -> dict[str, list[str]]:
        """Everything the game checks before this tech: {'all_of': [...]}, or {'any_of': [...]} when one is enough."""
        prereqs = tech.node.find('prereqs') if tech.node is not None else None
        if prereqs is None:
            return {}
        needs = []
        for c in prereqs.children:
            if c.tag == 'specificage':
                needs.append(c.text)
            elif c.tag == 'techstatus':
                needs.append(f'researched {c.text}')
            elif c.tag == 'typecount':
                needs.append(_count_needed(c.attrs))
        return {'any_of' if 'OrPrereqs' in tech.flags else 'all_of': needs} if needs else {}

    @cached_property
    def _makers(self) -> dict[tuple[str, str], list[str]]:
        """('train' or 'tech', lowercase name) -> the units and buildings that list it. The game ignores case here, and
        its files need that: the town center lists SundriedMudBrick, whose tech is SunDriedMudBrick."""
        out = defaultdict(list)
        for p in self.protos:
            for c in p.node.children if p.node is not None else ():
                if c.tag in ('train', 'tech') and c.text:
                    out[c.tag, c.text.lower()].append(p.name)
        return out

    def trained_at(self, name: str) -> list[str]:
        """Every unit or building that can make this unit or building (villagers for buildings), for any culture."""
        return self._makers.get(('train', name.lower()), [])

    def researched_at(self, name: str) -> list[str]:
        return self._makers.get(('tech', name.lower()), [])

    @cached_property
    def _unlockers(self) -> dict[tuple[str, str], list[str]]:
        """('unit', 'tech' or 'god_power', name) -> techs that enable it, make it researchable or grant it."""
        out = defaultdict(list)
        for t in self.techs:
            for e in tech_effects(t):
                a = e.attrs
                if a.get('subtype') == 'Enable' and _float(a.get('amount')) > 0:
                    for target in e.findall('target'):
                        if target.text:
                            out['unit', target.text.lower()].append(t.name)
                elif a.get('subtype') == 'GodPower' and a.get('power'):
                    out['god_power', a['power'].lower()].append(t.name)
                elif a.get('type') == 'TechStatus' and a.get('status') == 'obtainable' and e.text:
                    out['tech', e.text.lower()].append(t.name)
        return out

    def unlocked_by(self, kind: str, name: str) -> list[str]:
        return self._unlockers.get((kind, name.lower()), [])

    @cached_property
    def _on_hit_switches(self) -> dict[str, list[str]]:
        """Unit name -> techs that switch on one of its on-hit effects (Bite of the Shark for the Murmillo's poison)."""
        out = defaultdict(list)
        for t in self.techs:
            for e in tech_effects(t):
                a = e.attrs
                if (a.get('subtype') == 'OnHitEffectActive' and _float(a.get('amount')) > 0
                        and a.get('effecttype') not in _COSMETIC_ON_HIT):
                    for p in (p for target in e.findall('target') for p in self.protos_matching(target.text)):
                        if t.name not in out[p.name]:
                            out[p.name].append(t.name)
        return out

    def links(self, item: 'Proto | Tech | Power') -> dict:
        """Where an item sits in the tech tree, for lookups. Buildings are shared between cultures, so their lists mix
        them; techtree.tech_tree gives one god's."""
        if isinstance(item, Tech):
            d = {'researched_at': self.researched_at(item.name), 'unlocked_by': self.unlocked_by('tech', item.name),
                 'requires': self.requirements(item)}
        elif isinstance(item, Power):
            d = {'unlocked_by': self.unlocked_by('god_power', item.name)}
        else:
            node = item.node
            d = {'built_by' if item.category == 'building' else 'trained_at': _capped(self.trained_at(item.name)),
                 'unlocked_by': self.unlocked_by('unit', item.name),
                 'on_hit_turned_on_by': self._on_hit_switches.get(item.name, [])}
            if node is not None and item.category == 'building':
                d['trains'] = _capped([c.text for c in node.findall('train') if c.text])
                d['researches'] = _capped([c.text for c in node.findall('tech') if c.text])
        return {k: v for k, v in d.items() if v}

    def tech_named(self, name: str) -> Tech | None:
        if self._techs_by_name is None:
            self._techs_by_name = {t.name.lower(): t for t in self.techs}
        return self._techs_by_name.get(name.lower())

    def protos_matching(self, target: str) -> list[Proto]:
        """An effect target: one unit by name, or every unit of that unit type (class)."""
        if self._protos_by_name is None:
            self._protos_by_name = {p.name: p for p in self.protos}
            self._protos_by_type = {}
            for p in self.protos:
                for t in p.unittypes:
                    self._protos_by_type.setdefault(t, []).append(p)
        if target in self._protos_by_name:
            return [self._protos_by_name[target]]
        return self._protos_by_type.get(target, [])

    @staticmethod
    def _god_specific(t: Tech) -> bool:
        """Drop next-age options, hidden bookkeeping techs and the generic armory line from a god's unlocks."""
        if t.is_age_up or t.flags & {'HideFromDialogs', 'HideAllNotifications'}:
            return False
        return t.techtype != 'ArmoryTechnology' or 'MythTech' in t.flags

    def god_names(self) -> dict[str, str]:
        """god_key -> display name, for major gods (civs) and minor gods (age-up techs)."""
        names = {god_key(t.name[len(t.techtype):]): t.name[len(t.techtype):]
                 for t in self.techs if t.techtype in AGE_TECHTYPES and t.name.startswith(t.techtype)}
        names.update({god_key(c.name): c.name for c in self.civs[1:]})
        names.pop('', None)
        return names

    def civ(self, i: int) -> Civ | None:
        return self.civs[i] if 0 <= i < len(self.civs) else None

    def power(self, i: int | None) -> Power | None:
        return self.powers[i] if i is not None and 0 <= i < len(self.powers) else None

    def unit_command(self, i: int | None) -> str | None:
        return self.unit_commands[i] if i is not None and 0 <= i < len(self.unit_commands) else None

    def stance(self, i: int | None) -> str | None:
        return self.stances[i] if i is not None and 0 <= i < len(self.stances) else None

    @classmethod
    def from_snapshot(cls, snapshot: bytes) -> 'GameData':
        by_tag = gd_offsets_by_tag(snapshot)
        offs = gd_chunk_offsets(snapshot)
        table = lambda tag, fallback: parse_gd(snapshot, by_tag.get(tag, offs[fallback]))
        protos = [
            Proto(i, n.attrs.get('name', '?'), _costs(n), _float(n.findtext('trainpoints')),
                  _float(n.findtext('populationcount')),
                  frozenset(c.text for c in n.findall('unittype')),
                  frozenset(c.text for c in n.findall('flag')), n)
            for i, n in enumerate(table('proto', GD_PROTOS).children)
        ]
        techs = [
            Tech(i, n.attrs.get('name', '?'), _costs(n), _float(n.findtext('researchpoints')),
                 n.findtext('techtype'), frozenset(c.text for c in n.findall('flag')), n)
            for i, n in enumerate(table('techtree', GD_TECHS).children)
        ]
        civ_nodes = table('civs', GD_CIVS).findall('civ')
        civs = [Civ(0, 'Nature', 'Nature')] + [
            Civ(i, n.findtext('name', '?'), n.findtext('culture', '?'), n)
            for i, n in enumerate(civ_nodes, start=1)
        ]
        optional = lambda tag: parse_gd(snapshot, by_tag[tag]).children if tag in by_tag else []
        powers = [Power(i, n.attrs.get('name', '?'), 'godpower' in n.attrs, n)
                  for i, n in enumerate(optional('powers'))]
        unit_commands = [n.findtext('name') or n.attrs.get('name', '?') for n in optional('protounitcommands')]
        stances = [n.findtext('aistance') or '?' for n in optional('stancedata')]
        return cls(protos, techs, civs, powers, unit_commands, stances)
