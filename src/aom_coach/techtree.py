"""What one major god can get, age by age, by following the same tech links the game does. See docs/DESIGN-tech-tree.md."""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field

from .gamedata import GameData, Tech, god_key, minor_god, tech_effects
from .gamefiles import TERRAIN_HOW_TO_READ, terrain_effects
from .gametext import description, display_name, strings
from .xmldata import XNode

AGES = (('archaic', 'ArchaicAge'), ('classical', 'ClassicalAge'), ('heroic', 'HeroicAge'), ('mythic', 'MythicAge'))
_HIDDEN = frozenset(('HideFromDialogs', 'HideAllNotifications'))  # applied by the game itself, never researched by clicking
OTHER = 'not_at_a_building'


@dataclass
class Unlocks:
    god_powers: dict[str, float] = field(default_factory=dict)  # name -> cooldown seconds
    enabled: list[str] = field(default_factory=list)            # units and buildings
    techs: list[str] = field(default_factory=list)              # researchable by the player
    age_ups: list[Tech] = field(default_factory=list)           # minor-god choices


_Unlocks = Unlocks


def collect_unlocks(data: GameData, tech: Tech, found: Unlocks, seen: set[str]) -> None:
    """Everything a tech leads to within its age. Hidden techs apply by themselves, so what they unlock counts too.
    Each later age is walked on its own, from its own hidden age tech."""
    for e in tech_effects(tech):
        a = e.attrs
        if a.get('subtype') == 'GodPower' and a.get('power'):
            found.god_powers[a['power']] = float(a.get('cooldown') or 0)
        elif a.get('subtype') == 'Enable' and float(a.get('amount') or 0) > 0:
            found.enabled += [t.text for t in e.findall('target') if t.text and t.text not in found.enabled]
        elif a.get('type') == 'TechStatus' and a.get('status') in ('active', 'obtainable'):
            linked = data.tech_named(e.text)
            if linked is None or linked.name in seen:
                continue
            if linked.is_age_up:
                seen.add(linked.name)
                found.age_ups.append(linked)
            elif a['status'] == 'active' or 'AgeTech' not in linked.flags:
                seen.add(linked.name)
                if a['status'] == 'obtainable' and not linked.flags & _HIDDEN:
                    found.techs.append(linked.name)
                collect_unlocks(data, linked, found, seen)


_collect = collect_unlocks


def _by_maker(names: list[str], makers_of, makers: set[str]) -> dict[str, list[str]]:
    """Group names by which of this god's buildings or units make them. Places that make the same thing share one key
    ('TownCenter, VillageCenter'); a name none of them makes goes under OTHER."""
    out: dict[str, list[str]] = {}
    for name in names:
        out.setdefault(', '.join(m for m in makers_of(name) if m in makers) or OTHER, []).append(name)
    return out


def _describe(data: GameData, found: Unlocks, makers: set[str]) -> dict:
    protos = {n: ps[0] for n in found.enabled if (ps := data.protos_matching(n))}
    out = {
        'god_powers': [{'god_power': name, 'cooldown_s': round(cooldown),
                        'description': description(power) if (power := data.find_power(name)) else None}
                       for name, cooldown in found.god_powers.items()],
        'buildings_unlocked': [n for n, p in protos.items() if p.category == 'building'],
        'train': _by_maker([n for n, p in protos.items() if p.category != 'building'], data.trained_at, makers),
        'research': _by_maker(found.techs, data.researched_at, makers),
    }
    return {k: v for k, v in out.items() if v}


def tech_tree(data: GameData, major: str, age: str = 'all') -> dict | None:
    """Per age: god powers, new buildings, units by where they are trained, techs by where they are researched, and each
    minor god on offer with what it adds. None if `major` is not a major god."""
    seen: set[str] = set()
    base: dict[str, Unlocks] = {}
    for label, prefix in AGES:
        if seed := data.tech_named(f'{prefix}{major}'):
            seen.add(seed.name)
            collect_unlocks(data, seed, base.setdefault(label, Unlocks()), seen)
    if 'archaic' not in base:
        return None

    picks: dict[str, Unlocks] = {}
    for found in base.values():
        for tech in found.age_ups:
            collect_unlocks(data, tech, picks.setdefault(tech.name, Unlocks()), set(seen))

    everything = [*base.values(), *picks.values()]
    enabled = {n for found in everything for n in found.enabled}
    makers = {p.name for n in enabled for p in data.protos_matching(n)}  # units too: Norse Ox Carts research, villagers build

    ages = {}
    for label, found in base.items():
        if age not in ('all', label):
            continue
        ages[label] = _describe(data, found, makers)
        if found.age_ups:
            ages[label]['minor_gods_to_reach_next_age'] = [
                {'god': minor_god(t.name), 'tech': t.name, 'description': description(t), 'cost': t.cost,
                 'research_seconds': t.research_seconds, 'requires': data.requirements(t),
                 **_describe(data, picks[t.name], makers)}
                for t in found.age_ups]

    named = [*enabled, *(n for found in everything for n in found.techs), *(n for found in everything for n in found.god_powers)]
    civ = next((c for c in data.civs if c.name == major), None)
    return {'god': major, 'culture': civ.culture if civ else None,
            'description': strings().get(civ.node.findtext('rollovernameid') or '') if civ and civ.node else None,
            **(_start(civ.node) if civ and civ.node else {}),
            'ages': ages, 'display_names': _display_names(data, named),
            'how_to_read': (
                'Each age lists only what it adds; everything from earlier ages stays available, and something listed '
                'under a building from a later age arrives with that building. Names are internal '
                'names for lookup(); display_names gives the in-game wording where it differs. minor_gods_to_reach_next_age '
                'are the choices made while in that age: the player gets one, and what it lists arrives with the next '
                f'age. {OTHER} means nothing this god has makes it directly (given by a god power, a tech or the game). '
                f'An X in a description is a number the game fills in: lookup("ArchaicAge{major}") shows the god\'s bonuses '
                'as effects. lookup(name) gives cost, requirements and stats.')}


def _start(civ: XNode) -> dict:
    """A standard game's starting units and resources (the deathmatch ones carry a mode), and the god's own creep."""
    standard = lambda tag: next((n for n in civ.findall(tag) if not n.attrs.get('mode')), None)
    units, resources = standard('startingunits'), standard('startingresources')
    starting_units = Counter()
    for u in units.findall('unit') if units is not None else []:  # the same unit can be listed more than once
        starting_units[u.text] += int(float(u.attrs.get('count') or 1))
    out = {'starting_units': dict(starting_units),
           'starting_resources': {r.tag.capitalize(): float(r.text) for r in resources.children}
           if resources is not None else {}}
    creeps = civ.find('terraincreeps')
    for c in creeps.findall('terraincreep') if creeps is not None else []:
        name = c.attrs.get('creep')
        out.setdefault('terrain', []).append({
            'creep': name, 'max_radius': float(c.attrs.get('maxradius') or 0),
            'effects': [{k: v for k, v in e.items() if k != 'creep'} for e in terrain_effects() if e.get('creep') == name]})
    if 'terrain' in out:
        out['terrain_how_to_read'] = TERRAIN_HOW_TO_READ
    return {k: v for k, v in out.items() if v}


def _display_names(data: GameData, names: list[str]) -> dict[str, str]:
    out = {}
    for name in names:
        item = next(iter(data.protos_matching(name)), None) or data.tech_named(name) or data.find_power(name)
        if item is not None and god_key(display_name(item)) != god_key(name):
            out[name] = display_name(item)
    return out
