"""Minor-god choices in context.

For one major god, lists every minor god it can pick in each age and describes what that pick gives,
straight from the game data: god power, units it enables (with their counters) and techs grouped by
domain (naval, economy, military, myth, hero). With a game, map or enemy gods it adds what matters for
that situation: whether the map has naval play, which of your units a pick upgrades, and which enemy
units its units counter or are countered by. Population win rates come last, as a secondary signal.
"""
from __future__ import annotations

import math
import statistics
from collections import Counter, defaultdict

from mcp.server.mcpserver.exceptions import ToolError

from . import combat, economy, stats
from .analysis import fmt_time
from .commands import CommandType as T
from .gamedata import EFFECTS_HOW_TO_READ, GameData, Proto, Tech, god_key, tech_effects
from .gametext import description
from .library import all_games, canonical_god, latest_game_data
from .mapdata import game_map_for
from .replay import Replay
from .report import get_report
from .training import research_finished

AGES = (('classical', 'ArchaicAge', 'ClassicalAge'), ('heroic', 'ClassicalAge', 'HeroicAge'),
        ('mythic', 'HeroicAge', 'MythicAge'))
ECO_SUBTYPES = frozenset(('WorkRate', 'CarryCapacity', 'GatherRate', 'ResourceReturn', 'ResourceTrickleRate',
                          'BuildingWorkRate', 'BuildRate', 'Cost', 'CostBuildingTechs', 'ResearchRate', 'Market'))
COMBAT = ('military', 'myth', 'hero', 'ship')
MIN_UNITS = 3           # an army needs at least this many of a unit for counters to be worth naming
BROAD_TARGET = 200       # a tech affecting more unit types than this is a general bonus, not a unit upgrade
MAX_LINES = 6            # counter lines per pick
NEAR_WATER = 90          # map tiles: a dock this close to a player's base means they had usable water
NEAR_FISH = 120          # map tiles: fish this close too (in your replays: 93 or less with a shore, 199+ without)
WARSHIPS_FOR_NAVAL = 10  # warships trained per game (all players) before a map counts as having naval fights


# --- what a pick gives -----------------------------------------------------------------------

def options(data: GameData, major: str) -> dict[str, list[Tech]]:
    """age -> the minor-god age-up techs this major god can choose from."""
    out = {}
    for age, source_prefix, techtype in AGES:
        source = data.tech_named(f'{source_prefix}{major}')
        names = data.obtainable(source) if source else []
        out[age] = [t for n in names if (t := data.tech_named(n)) and t.techtype == techtype and t.is_age_up]
    return out


def bonuses(p: Proto) -> dict[str, float]:
    """Unit class -> best damage multiplier this unit has against it."""
    if (cached := p.__dict__.get('_bonuses')) is None:
        best = {}
        for atk in p.details().get('attacks', []):
            for cls, mult in atk.get('damage_multiplier_vs', {}).items():
                if mult > 1:
                    best[cls] = max(best.get(cls, 0), mult)
        p.__dict__['_bonuses'] = cached = best
    return cached


def _domain(p: Proto) -> str:
    if 'Ship' in p.unittypes or 'AbstractDock' in p.unittypes:
        return 'naval'
    if 'AbstractVillager' in p.unittypes or 'EconomicUnit' in p.unittypes:
        return 'economy'
    return {'building': 'buildings'}.get(p.category, p.category)


def tech_domains(data: GameData, tech: Tech) -> tuple[list[str], set[str], list[str]]:
    """(domains, names of affected units, targets as written) for one tech.

    A domain counts when it covers at least a quarter of the affected units, so a tech for all heroes is not
    'naval' just because a few heroes are ships. Techs that touch almost everything are 'general'."""
    affected, targets, subtypes = {}, [], set()
    for e in tech_effects(tech):
        subtypes.add(e.attrs.get('subtype'))
        for t in e.findall('target'):
            if t.text and t.text not in targets:
                targets.append(t.text)
                affected.update((p.name, p) for p in data.protos_matching(t.text))
    if len(affected) > BROAD_TARGET:
        return ['general'], set(), targets
    shares = Counter(_domain(p) for p in affected.values())
    if len(shares) > 1:
        shares.pop('other', None)  # projectiles and helper objects
    doms = {d for d, n in shares.items() if n >= sum(shares.values()) / 4}
    if subtypes & ECO_SUBTYPES:
        doms.add('economy')
    naval_only = bool(shares) and shares['naval'] == sum(shares.values())
    return sorted(doms) + (['naval_only'] if naval_only else []), set(affected), targets


def describe_pick(data: GameData, tech: Tech) -> dict:
    u = data.god_unlocks(tech)
    units = []
    for name in u.units:
        p = data.protos_matching(name)
        if not p or p[0].category not in COMBAT:
            continue
        p = p[0]
        units.append({'unit': p.name, 'category': p.category, 'cost': p.cost, 'population': p.population,
                      'bonus_vs': bonuses(p)})
    techs = []
    for name in u.techs:
        t = data.tech_named(name)
        if t is None:
            continue
        doms, _, targets = tech_domains(data, t)
        techs.append({'tech': t.name, 'cost': t.cost, 'domains': doms, 'targets': targets,
                      'effects': t.details(data).get('effects', [])})
    domain_counts = Counter(d for t in techs for d in t['domains'] if d != 'naval_only')
    god_powers = [{'power': p, 'cooldown_s': round(c),
                   'description': description(power) if (power := data.find_power(p)) else None} for p, c in u.god_powers]
    return {'god': u.god, 'god_powers': god_powers,
            'units': units, 'techs': techs, 'tech_domains': dict(domain_counts.most_common()),
            'naval_only_techs': [t['tech'] for t in techs if 'naval_only' in t['domains']]}


# --- context ---------------------------------------------------------------------------------

def map_water(map_name: str) -> dict:
    """Whether this map has water (fish or starting ships on its map, or docks built) and how much naval play it has
    had in your replays (docks, warships per game). Some water maps have no fish, so docks still count."""
    per_game = []
    seen_water = 0
    for g in all_games(include_ai=True):
        if not g.replay:
            continue
        rep = get_report(g)
        if rep is None or rep['game']['map'] != map_name:
            continue
        nav = [p['replay'].get('naval') for p in rep['players'] if p.get('replay')]
        if not nav or any(n is None for n in nav):
            continue
        objects = rep['game'].get('map_objects', {})
        seen_water = max(seen_water, objects.get('fish', 0) + objects.get('starting_ships', 0))
        per_game.append({k: sum(n[k] for n in nav) for k in ('docks_built', 'warships_trained',
                                                             'fishing_ships_trained')})
    if not per_game:
        return {'map': map_name, 'water': 'unknown', 'games_seen': 0}
    mean = {k: round(statistics.mean(g[k] for g in per_game), 1) for k in per_game[0]}
    if not any(g['docks_built'] for g in per_game) and not seen_water:
        label = 'land'
    elif mean['warships_trained'] >= WARSHIPS_FOR_NAVAL:
        label = 'naval combat'
    else:
        label = 'water (fishing/transport, little naval combat)'
    return {'map': map_name, 'water': label, 'games_seen': len(per_game),
            **{f'{k}_per_game': v for k, v in mean.items()}}


def water_access(replay: Replay) -> dict[int, dict]:
    """Per player: could they use the water? Judged from docks they built, how far the nearest dock (anyone's)
    was from their base, and how far the nearest fish was. A map can have naval fights while some bases have no shore."""
    data = replay.data
    gm = game_map_for(replay)
    bases = gm.homes
    docks = [(c.player, (c.pos[0], c.pos[2])) for c in replay.commands
             if c.type == T.BUILD and c.pos and (pr := data.proto(c.proto_id)) and 'AbstractDock' in pr.unittypes]
    warships = Counter(c.player for c in replay.commands
                       if c.type == T.TRAIN and id(c) not in replay.cancelled and (pr := data.proto(c.proto_id))
                       and 'AbstractWarship' in pr.unittypes)
    out = {}
    for p in replay.players:
        if p.id not in bases:
            continue
        own = [math.dist(bases[p.id], xz) for pid, xz in docks if pid == p.id]
        near = min((math.dist(bases[p.id], xz) for _, xz in docks), default=None)
        fish = gm.fish_distance(bases[p.id])
        if own:
            access = 'yes' if min(own) <= NEAR_WATER else 'distant (own docks far from base)'
        elif (near is not None and near <= NEAR_WATER) or (fish is not None and fish <= NEAR_FISH):
            access = 'nearby but unused'
        else:
            access = 'none near base'
        out[p.id] = {'player': p.name, 'access': access, 'docks_built': len(own), 'warships_trained': warships[p.id],
                     'nearest_dock_tiles': round(near) if near is not None else None,
                     'nearest_fish_tiles': round(fish) if fish is not None else None}
    return out


def _naval_value(water: dict | None, access: str | None) -> str:
    if access is not None and access not in ('yes', 'nearby but unused'):
        return 'little value for this player: no usable water near their base (teammates may have it)'
    if water is None or water['water'] == 'unknown':
        return 'unknown: map water not seen in your replays'
    if water['water'] == 'land':
        return 'no value: land map'
    if water['water'] == 'naval combat':
        return 'high if this player fights on water' + ('' if access else ' (their water access is unknown)')
    return 'low: map water is mostly fishing/transport'


def _units_by_god(gods: list[str]) -> Counter:
    """Units players of these gods trained in your replays (top units per player per game)."""
    keys = {god_key(g) for g in gods}
    out = Counter()
    for g in all_games(include_ai=True):
        if not g.replay or (rep := get_report(g)) is None:
            continue
        for p in rep['players']:
            if god_key(p['god'] or '') in keys and p.get('replay'):
                out.update(p['replay']['top_units_trained'])
    return out


def _armies(replay: Replay, player) -> tuple[Counter, Counter, list[str]]:
    """(your units, enemy units, enemy gods) trained in one game."""
    mine, enemy, gods = Counter(), Counter(), []
    for p in replay.players:
        if p.team != player.team:
            gods.append(p.civ)
    for c in replay.commands:
        if c.type != T.TRAIN or id(c) in replay.cancelled or (pr := replay.data.proto(c.proto_id)) is None:
            continue
        if pr.category not in COMBAT:
            continue
        owner = next((p for p in replay.players if p.id == c.player), None)
        if owner is None:
            continue
        if owner.id == player.id:
            mine[pr.name] += 1
        elif owner.team != player.team:
            enemy[pr.name] += 1
    return mine, enemy, gods


def _relevance(data: GameData, pick: dict, water: dict | None, access: str | None, mine: Counter,
               enemy: Counter) -> dict:
    rel = {}
    if mine:
        upgraded = Counter()
        for t in pick['techs']:
            _, affected, _ = tech_domains(data, data.tech_named(t['tech']))
            for name in affected & set(mine):
                upgraded[name] = mine[name]
        rel['upgrades_your_units'] = dict(upgraded.most_common())
        rel['enabled_units_you_trained'] = {u['unit']: mine[u['unit']] for u in pick['units'] if mine[u['unit']]}
    if pick['naval_only_techs']:
        rel['naval_only_techs'] = {'count': len(pick['naval_only_techs']),
                                   'map_water': water['water'] if water else 'unknown',
                                   'your_water_access': access or 'unknown', 'value': _naval_value(water, access)}
    if enemy:
        army = {n: (k, ps[0]) for n, k in enemy.items() if k >= MIN_UNITS and (ps := data.protos_matching(n))
                and ps[0].category in COMBAT and 'AbstractFishingShip' not in ps[0].unittypes}
        total = sum(k for k, _ in army.values())
        counters, countered_by = [], []
        enabled = {u['unit'] for u in pick['units']}
        names = [u['unit'] for u in pick['units']] + list(rel.get('upgrades_your_units', {}))
        hero_bonus = defaultdict(lambda: [set(), set()])  # class -> (heroes, multipliers): merged into one line
        for name in dict.fromkeys(names):
            cand = data.protos_matching(name)[0]
            tag = ' (enabled by this pick)' if name in enabled else ''
            # which enemy units this one deals bonus damage to, grouped by bonus
            for cls, mult in sorted(bonuses(cand).items(), key=lambda x: -x[1]):
                hit = sorted(((k, n) for n, (k, p) in army.items() if cls in p.unittypes), reverse=True)
                if not hit:
                    continue
                if cand.category == 'hero' and not tag:
                    hero_bonus[cls][0].add(name)
                    hero_bonus[cls][1].add(mult)
                    continue
                n_hit = sum(k for k, _ in hit)
                counters.append((n_hit, f'{name}{tag}: x{mult:g} vs {cls} -> {n_hit} enemy units trained ('
                                        + ', '.join(f'{n} {k}' for k, n in hit[:3]) + ')'))
            # which enemy units deal bonus damage to it
            threats = sorted(((k, n, max(m for c, m in bonuses(p).items() if c in cand.unittypes))
                              for n, (k, p) in army.items() if any(c in cand.unittypes for c in bonuses(p))),
                             reverse=True)
            if threats:
                n_threat = sum(k for k, _, _ in threats)
                countered_by.append((n_threat, f'{name}{tag}: {n_threat} enemy units trained with a bonus vs it ('
                                               + ', '.join(f'{n} {k} x{m:g}' for k, n, m in threats[:3]) + ')'))
        for cls, (heroes, mults) in hero_bonus.items():
            n_hit = sum(k for k, p in army.values() if cls in p.unittypes)
            counters.append((n_hit, f'your heroes upgraded by this pick ({", ".join(sorted(heroes))}): '
                                    f'x{min(mults):g}-x{max(mults):g} vs {cls} -> {n_hit} enemy units trained'))
        rel['counters_enemy_units'] = [s for _, s in sorted(counters, reverse=True)[:MAX_LINES]]
        rel['countered_by_enemy_units'] = [s for _, s in sorted(countered_by, reverse=True)[:MAX_LINES]]
        rel['enemy_army_size'] = total
    return rel


def _population(major: str) -> dict[str, dict[str, dict]]:
    """age -> god_key(pick) -> population win-rate entry at your rating band."""
    b = stats.benchmarks('team', god=major)
    out = {}
    for age, *_ in AGES:
        block = b.get(f'{god_key(major)}_{age}_god_picks') or {}
        out[age] = {god_key(p['pick']): {k: p[k] for k in ('games', 'win_pct', 'win_pct_95ci',
                                                            'length_adjusted_win_pct')}
                    for p in block.get('picks', [])}
    out['rating_band'] = b['rating_band']
    return out


def _impacts(replay: Replay, me, options_: list[Tech]) -> dict[str, dict]:
    """age-up tech -> {'combat_impact', 'economy_impact'} of that pick, from a baseline without any option."""
    data = replay.data
    names = {t.name for t in options_}
    finished = research_finished(replay, me.id)
    reached = min((finished[n] for n in names if n in finished), default=None)
    if reached is None:
        return {t.name: {'combat_impact': {'note': 'player did not reach this age'}} for t in options_}
    m = combat.Matchup(replay, me, reached + combat.WINDOW_S)
    eco = economy.Economy(replay, me)
    unlocks = {t.name: [x for n in data.god_unlocks(t).techs if (x := data.tech_named(n))] for t in options_}
    without = names | {x.name for xs in unlocks.values() for x in xs}
    out = {}
    for t in options_:
        out[t.name] = {'combat_impact': _combat_one(m, t, unlocks[t.name], without),
                       'economy_impact': eco.evaluate([t, *unlocks[t.name]], reached, without)}
    return out


def _combat_one(m: combat.Matchup, t: Tech, unlocks: list[Tech], without: set[str]) -> dict:
    whole = m.evaluate([t, *unlocks], without)
    if 'error' in whole:
        return whole
    per_tech, idle = {}, []
    for x in unlocks:
        r = m.evaluate([x], without)
        if r.get('units_changed'):
            per_tech[x.name] = {'strength_ratio': r['army']['strength_ratio'], 'cost': r['cost'][0]}
        else:
            idle.append(x.name)
    return {'evaluated_at': fmt_time(m.at_s), 'army_window': m.summary()['army_window'],
            'army': whole['army'], 'units_changed': whole['units_changed'][:6],
            'per_tech': per_tech, 'no_effect_on_this_army': idle, 'not_modeled': whole['not_modeled']}


# --- entry point -----------------------------------------------------------------------------

def god_options(god: str | None = None, replay: Replay | None = None, me=None,
                map: str | None = None, enemy_gods: list[str] | None = None, age: str = 'all',
                has_water: bool | None = None) -> dict:
    """With `replay` and `me` (review) the god, map and armies come from that game; without them, from the arguments."""
    mine = enemy = Counter()
    context = {}
    access = None if has_water is None else ('yes' if has_water else 'none near base')
    data = replay.data if replay else latest_game_data()  # a replay's own patch, or the current one
    if replay:
        mine, enemy, foes = _armies(replay, me)
        god = god or me.civ
        map = map or replay.map_name
        enemy_gods = enemy_gods or foes
        context.update({'player': me.name, 'your_units_trained': dict(mine.most_common(10)),
                        'enemy_units_trained': dict(enemy.most_common(10))})
        wa = water_access(replay)
        if me.id in wa and access is None:
            access = wa[me.id]['access']
        context['water_access_by_player'] = [
            {**v, 'team': 'yours' if p.team == me.team else 'enemy'}
            for p in replay.players if (v := wa.get(p.id))]
    elif enemy_gods:
        enemy = _units_by_god(enemy_gods)
        context['enemy_units_seen_in_your_replays'] = dict(enemy.most_common(12))
    if data is None:
        raise ToolError('no replay available to read game data from')
    if not god:
        raise ToolError('pass god (major god) or game')
    major = canonical_god(god)
    tree = options(data, major)
    if not any(tree.values()):
        raise ToolError(f'no minor-god options found for {god!r}')
    water = map_water(map.lower().removeprefix('rm_')) if map else None
    context.update({'god': major, 'map_water': water, 'your_water_access': access or 'unknown',
                    'enemy_gods': [canonical_god(g) for g in enemy_gods or []]})
    pop = _population(major)
    out = {'context': context, 'ages': {}}
    for a, techs in tree.items():
        if age != 'all' and a != age:
            continue
        impact = _impacts(replay, me, techs) if replay else {}
        picks = []
        for t in techs:
            pick = describe_pick(data, t)
            pick['relevance'] = _relevance(data, pick, water, access, mine, enemy)
            pick.update(impact.get(t.name, {}))
            pick['population_win_rate'] = pop[a].get(god_key(pick['god']))
            picks.append(pick)
        out['ages'][a] = picks
    if replay:
        out['combat_assumptions'] = combat.ASSUMPTIONS
        out['economy_assumptions'] = economy.ASSUMPTIONS
    out['population_rating_band'] = pop['rating_band']
    out['how_to_use'] = (
        'Decide from relevance first: naval-only techs are worth nothing on land maps or to a player without '
        'water near their base (on mixed maps, leave naval picks to teammates who have the shore), and a lot on '
        'naval-combat maps; upgrades to units you actually build and units that counter the enemy\'s main units matter more '
        'than small win-rate gaps. combat_impact puts numbers on that: each pick\'s techs added to the player\'s '
        'real upgrades, against the real enemy army, from a common baseline without any of that age\'s picks. Population win rates mix every map and matchup; treat overlapping 95% '
        'intervals as equal.')
    out['effects_how_to_read'] = EFFECTS_HOW_TO_READ
    return out
