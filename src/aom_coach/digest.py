"""One compact coaching digest per game: a headline, the lobby compared, the player's game by window, and what the
data shows for each area of advisement, with its automatic flags. See docs/DESIGN-digest-layout.md.

It is the one game report a review reads: it carries the cached report (report.py) for the game and the player asked
about, with everything else worked out from the replay's orders, so a review can start from one result instead of
many tool calls. The flags point at likely coaching moments; they are rebuilt from orders (not
outcomes), so they are prompts to check, not verdicts.

Places are named after bases and buildings, never coordinates, because players cannot see coordinates.

Digests are cached in data/digests/ and rebuilt when their report's inputs or DIGEST_VERSION change.
"""
from __future__ import annotations

import math
import re
import statistics
from collections import Counter, defaultdict

from . import stats
from .analysis import end_of_play, fmt_span, fmt_time, parse_time
from .battlefield import (MIN_GROUP, MIN_RAID, ARMY_R, REACH, SAMPLE_S, Battlefield, attacks_on, battlefield_for, missed_raids,
                          open_stretches, vulnerability)
from .combat import AGE_PREFIXES, badly_matched
from .commands import CommandType as T
from .config import data_dir
from .facts import player_facts
from .favor import Favor
from .gamedata import tech_effects
from .economy import Economy
from .economy_review import economy_review
from .gathering import Gathering, gathering_for
from .god_techs import NOTE as GOD_TECHS_NOTE, god_techs
from .library import GameRef, find_game
from .losses import loss_review
from .mapdata import destroyed_starts, scouting_review, settlement_claims
from .places import Places
from .power_moments import god_power_moments
from .powers import god_power_review, unused_free_god_powers
from .raid_response import raid_response_review, raids_made
from .walls import wall_review
from .relics import find_relics
from .team_coord import team_coordination_review
from .trade import REFERENCE_CARAVANS, lobby_trade
from .replay import Replay, load_replay
from .report import CAVEATS, MILITARY, cached_json, game_signature, get_report
from .strength import (army_strength, attacked_while_weaker, auto_queued_military, stronger_without_attacking,
                       strength_timeline)
from .training import LOW_USE, MIN_IDLE_BUILDINGS, MIN_IDLE_WINDOWS, training_items
from .unit_choices import choices_at_fights
from .upgrades import missed_upgrades

DIGEST_VERSION = 60
STALL_S = 90            # seconds without a train/research/build order that count as a production stall
LATE_ECO_S = 180        # seconds behind the lobby median for an eco upgrade to count as late
ARMY_MIN = 10           # army units in one order for it to count as an army movement
RESPONSE_S = 180        # how long after an attack starts to look for the army being sent to the site
EARLY_MIN = 15          # minutes: the lobby table splits orders here
OWNED_TYPES = ('AbstractVillager', 'AbstractTownCenter')  # owned without any order showing it
MIN_RAID_ORDERS = 3     # orders in a small raid for it to count as a raid, not a passing scout
EXTRA_PRAYING = 3       # villagers praying beyond what favor spending needed, to flag
BANKED_FAVOR = 100      # estimated favor left at the end, to flag
RECOVER_S = 30          # villagers at an attacked site gather nothing until this long after the last attack order
RAID_VILLAGERS = 5       # enemy villagers gathering at an undefended site for a raid on it to be worth flagging
MAX_RAIDS = 3
RAIDS_FROM_S = 360       # before this nobody has a raiding force to send
LONG_OPEN_MIN = 5        # minutes an enemy site stood open to a raid for it to count as a standing chance
RALLY_FIGHT_S = 60       # a unit finished this close to one of the player's fights counts as trained during it
RALLY_MIN_UNITS = 5      # units trained with a far rally point in one stretch, to flag
MAX_COSTLIEST = 8
SUBJECT_KEYS = ('tech', 'unit', 'when', 'windows', 'resource')  # what a flag's row is about
# what each flag's cost_est means (see docs/DESIGN-flag-costs.md)
COST_BASIS = {
    'production_stalls_while_fighting': 'resources that would have gone into production: the spending rate of the 3 minutes '
                                        'before the stall, over its length, but no more than the low end of the bank '
                                        'estimate then (a stall with nothing in the bank could not be helped)',
    'techs_that_benefit_nothing_built': 'what the tech cost',
    'god_techs_not_researched': 'the extra army the same strength gain would have taken at that fight (strength grows with '
                                'the square of army size), less what the tech costs; 0 when the bank could not pay',
    'own_economy_hit_with_little_defense': 'gathering stopped: villagers working at the site, at their gather rate, from the '
                                           f'first attack order to {RECOVER_S} seconds after the last. Villagers killed are not counted',
    'small_raids_on_own_economy': 'gathering stopped, as for own_economy_hit_with_little_defense',
    'units_badly_matched': 'the share of what the units cost that the better unit would have made up, by value per resource',
    'eco_upgrades_vs_lobby.late': "extra resources the upgrade would have gathered between the lobby's median time and yours",
    'eco_upgrades_vs_lobby.missing': "extra resources the upgrade would have gathered from the lobby's median time to the end, "
                                     'less what it costs',
    'economy.unassigned_villagers': "what the unassigned villagers would have gathered at the average gatherer's income "
                                    '(those never given another order count as likely dead, and are left out)',
    'economy.banked_resources': 'the most that sat unspent, at the low end of the bank estimate',
    'economy.gold_without_trade': f'what {REFERENCE_CARAVANS} caravans would have brought in from then to the end, at the '
                                  'middle trade estimate, less what they cost',
    'economy.trade_route_cut': 'the gold the caravans on the route stopped bringing in, from the cut to the end (the most it '
                               'could be: some may have died with the town center)',
    'heavy_market_use': 'about 15% of total market trade volume lost to buy/sell spread (30% spread on balanced swaps)',
}

# The areas of advisement (coaching_guide.py) the digest is laid out by, in its order: what the data cannot show for
# each, and the tools with more detail. See docs/DESIGN-digest-layout.md.
AREAS = {
    'attack_timing_and_targets': ('Army strength counts units trained, not units alive, so treat it as approximate.',
                                  ['tech_impact', 'player_orders']),
    'minor_god_selection': ('God techs are valued on the land army trained, not units alive, and on what the player '
                            'gathered, built and trained; myth units and god powers a pick gives are not in '
                            'god_techs_for_your_army, nor are the techs it lists under techs_not_valued.',
                            ['god_options', 'tech_impact', 'benchmarks']),
    'upgrade_timing': ('Replays do not show resources: whether an upgrade was affordable comes from the estimated bank '
                       '(economy_and_production.economy_review).', ['tech_impact', 'player_orders']),
    'god_powers_and_favor': ('Favor income is an estimate, and is not worked out for Chinese and Aztec players.',
                             ['god_power_impact', 'favor_review', 'god_power_review']),
    'age_up_time': ('Times are when the age-up was clicked and the earliest it could finish; post-game stats, when saved, '
                    'have the real times.', ['player_orders']),
    'raiding_and_defending': ('Replays do not show kills: villagers killed are only in post-game stats, and '
                              'raids_made.villagers_likely_killed_est is a low estimate. Raid response times start at an '
                              'estimated arrival (raid_response.note).',
                              ['vulnerability', 'player_orders']),
    'team_coordination': ('The digest follows one player. tribute_sent (what was paid) and tribute_received (what '
                          'arrived, after the tribute tax) are by ally. attack_timing_and_targets.army_movements shows '
                          'where every army was, and raiding_and_defending.vulnerability the attacks on every ally.',
                          ['player_orders']),
    'army_composition': ('From units trained: what the player could see of the enemy army is not known.',
                         ['unit_choices', 'lookup', 'god_options']),
    'economy_and_production': ('Villagers made is an estimate from auto-queue clicks and counts replacements, so it is not '
                               'villagers alive.', ['trade', 'tech_impact', 'player_orders']),
    'scouting_and_map_control': ('Replays do not show what a player could see, and claims are orders: a town center may '
                                 'not have finished.', ['settlements', 'relics']),
    'naval_play': ('Only matters on maps with usable water.', ['naval_review', 'god_options']),
}

# what the flags can and cannot show, beyond the report's caveats for each source; coaching_guide() gives both
NOTES = [
    'Deaths are not visible; army positions are last-ordered points, and lost buildings are inferred (gone, likely or '
    'possible) and incomplete.',
    'Flags are prompts to check, not verdicts. A stall can be pop cap instead of a lapse, and a tech can be cancelled unseen '
    'after it was ordered.',
    'costliest_flags ranks the flags by cost_est, what each is estimated to have cost in resources; its basis says how each '
    'was priced.',
]


# --- army movements ----------------------------------------------------------------------------

def _segments(rows: list[tuple[float, int, str]]) -> list[dict]:
    """Merge (time, units, place) rows that stay at one place into stretches."""
    out: list[dict] = []
    for t, n, place in rows:
        if out and out[-1]['place'] == place:
            out[-1]['end'] = t
            out[-1]['units'] = max(out[-1]['units'], n)
        else:
            out.append({'start': t, 'end': t, 'units': n, 'place': place})
    return out


def movements_for(bf: Battlefield, places: Places, pid: int, min_units: int = ARMY_MIN, groups: list | None = None) -> list[str]:
    """The player's biggest army order each minute (or of `groups`, such as bf.boat_groups), as stretches at named places."""
    biggest: dict[int, tuple[int, float, tuple[float, float]]] = {}
    for t, owner, n, xz in bf.groups if groups is None else groups:
        if owner == pid and n >= min_units:
            minute = int(t // 60)
            if minute not in biggest or (n, t) >= biggest[minute][:2]:
                biggest[minute] = (n, t, xz)
    rows = [(t, n, places.name(xz, t)) for _, (n, t, xz) in sorted(biggest.items())]
    return [(fmt_span(s['start'], s['end']) if s['end'] > s['start'] else fmt_time(s['start']))
            + f' up to {s["units"]} units: {s["place"]}' for s in _segments(rows)]


def army_movements(replay: Replay, player=None, min_units: int = ARMY_MIN) -> dict:
    """Army movements for one player, or everyone in the game when `player` is None."""
    bf = battlefield_for(replay)
    viewer = player.id if player else (replay.me.id if replay.me else None)
    places = Places(bf, viewer)
    chosen = [player] if player else replay.players
    return {
        'assumption': (f'Each line is the biggest group ({min_units}+ army units) a player ordered each minute, merged '
                       'while it stayed at one place. Smaller groups and orders aimed directly at a unit are not '
                       'shown, and deaths are not known.'),
        'players': [{'player': p.name, 'team': p.team, 'god': p.civ,
                     'movements': movements_for(bf, places, p.id, min_units)} for p in chosen],
    }


# --- flags -------------------------------------------------------------------------------------

def _order_cost(replay: Replay, c) -> float:
    data = replay.data
    if c.type in (T.TRAIN, T.BUILD) and (pr := data.proto(c.proto_id)):
        return sum(pr.cost.values())
    if c.type in (T.RESEARCH, T.RESEARCH_QUEUED) and (tech := data.tech(c.tech_id)):
        return sum(tech.cost.values())
    return 0.0


def _production_stalls(replay: Replay, bf: Battlefield, places: Places, player, g: Gathering) -> list[dict]:
    """Stretches with nothing trained, researched or built while the player's army was fighting."""
    cmds = replay.orders_for(player.id)
    end = end_of_play(replay, player.id)
    production =(T.TRAIN, T.BUILD, T.RESEARCH, T.RESEARCH_QUEUED)
    orders = [c for c in cmds if c.type in production and c.seconds <= end]
    autoqueued = any(pr.category in MILITARY and 'AbstractFishingShip' not in pr.unittypes
                     for _, pr in player_facts(replay)[player.id].auto_queue_toggles)
    foes = [pid for pid in bf.players if bf.team[pid] != player.team]
    times = [c.seconds for c in orders] + [end]
    out = []
    for a, b in zip(times, times[1:]):
        if b - a < STALL_S:
            continue
        fights = [(n, t, xz) for t, pid, n, xz in bf.groups
                  if pid == player.id and a < t < b and n >= MIN_GROUP and bf.army_near(foes, xz, t) >= MIN_GROUP]
        if not fights:
            continue
        n, t, xz = max(fights)
        before = sum(_order_cost(replay, c) for c in orders if a - 180 < c.seconds <= a)
        on_hand = sum(max(v, 0) for v in g.row_at((a + b) / 2)['bank_lo'].values())
        row = {'when': fmt_span(a, b), 'length': fmt_time(b - a), 'cost_est': int(round(min(before / 180 * (b - a), on_hand), -1)),
               'fighting': f'{n} units at {places.name(xz, t)}',
               'resources_spent_next_3_min': round(sum(_order_cost(replay, c) for c in orders
                                                         if b <= c.seconds < b + 180))}
        if autoqueued:
            row['note'] = 'Military auto-queue was toggled this game, so production may have continued.'
        out.append(row)
    return out


def _rally_far_from_fights(replay: Replay, bf: Battlefield, places: Places, player) -> list[dict]:
    """Stretches when the player trained land army at buildings whose rally point was more than REACH from where their
    army was fighting, so the new units had to be walked over by hand or sat out the fight."""
    pid = player.id
    known = {b.id: b for b in bf.buildings if b.owner == pid and b.id is not None and b.kind != 'dock'}
    rally = defaultdict(list)  # building -> (when set, point): an order with the building selected sets it
    for c in replay.commands_for(pid):
        pt = c.points[0] if c.points else c.pos
        if c.type in (T.TASK, T.SET_GATHER_POINT) and c.units and c.units[0] in known and pt:
            for b in c.units:
                if b in known:
                    rally[b].append((c.seconds, (pt[0], pt[2])))
    foes = [p for p in bf.players if bf.team[p] != player.team]
    fights = [(t, xz) for t, p, n, xz in bf.groups if p == pid and n >= MIN_GROUP and bf.army_near(foes, xz, t) >= MIN_GROUP]
    far = []
    for item in training_items(replay)[pid]:
        if item.proto.category not in ('military', 'myth', 'hero') or item.building not in known:
            continue
        t = item.finished
        near = [(abs(ft - t), xz) for ft, xz in fights if abs(ft - t) <= RALLY_FIGHT_S]
        if not near:
            continue
        fight = min(near)[1]
        point = next((xz for at, xz in reversed(rally[item.building]) if at <= t), known[item.building].xz)
        if math.dist(point, fight) > REACH:
            far.append({'t': t, 'unit': item.proto.name, 'fight': fight,
                        'rally': f'{known[item.building].name}: {places.name(point, t)}'})
    far.sort(key=lambda f: f['t'])
    stretches = []
    for f in far:
        if stretches and f['t'] - stretches[-1][-1]['t'] <= STALL_S:
            stretches[-1].append(f)
        else:
            stretches.append([f])
    return [{'when': fmt_span(s[0]['t'], s[-1]['t']), 'fighting_at': places.name(s[0]['fight'], s[0]['t']),
             'units_trained': dict(Counter(f['unit'] for f in s).most_common(3)), 'of_units': len(s),
             'rally_points': sorted({f['rally'] for f in s})}
            for s in stretches if len(s) >= RALLY_MIN_UNITS]


def _owned_protos(replay: Replay, player) -> set[str]:
    data = replay.data
    owned = {p.name for p in data.protos if any(t in p.unittypes for t in OWNED_TYPES)}
    # what they started with, e.g. the sentry towers that make tower upgrades worthwhile without building any
    owned |= {pr.name for e in replay.world if e.owner == player.id and (pr := data.proto(e.proto_id))}
    facts = player_facts(replay)[player.id]
    return owned | {pr.name for _, pr in [*facts.trained, *facts.built, *facts.auto_queue_toggles]}


def _benefits_nothing(replay: Replay, tech, owned: set[str], ordered: dict[str, float]) -> bool:
    """Whether every effect of the tech targets only units or buildings the player never had, and it was not a step
    toward a tech that did help them (Watch Tower is required for Boiling Oil, which improves fortresses).

    Effects without a target, or with one the game data cannot resolve, might help in a way this cannot see, so a
    tech with any such effect is never reported."""
    data = replay.data
    for name in ordered:
        later = data.tech_named(name)
        if later and tech.name in data.prerequisites(later) and not _benefits_nothing(replay, later, owned, ordered):
            return False
    effects = [e for e in tech_effects(tech) if e.attrs.get('type') != 'SetName']  # renames change nothing
    if not effects:
        return False
    for e in effects:
        targets = [t.text for t in e.findall('target') if t.text]
        if not targets:
            return False
        for target in targets:
            protos = replay.data.protos_matching(target)
            if not protos or any(p.name in owned for p in protos):
                return False
    return True


def _unused_techs(replay: Replay, player) -> list[dict]:
    """Techs the player researched whose effects only touch things they never made."""
    owned = _owned_protos(replay, player)
    ordered = player_facts(replay)[player.id].researched_at
    out = []
    for name, at in ordered.items():
        tech = replay.data.tech_named(name)
        if tech and not tech.is_age_up and _benefits_nothing(replay, tech, owned, ordered):
            affects = {t.text for e in tech_effects(tech) for t in e.findall('target') if t.text}
            out.append({'tech': name, 'researched_at': fmt_time(at),
                        'cost': {k: round(v) for k, v in tech.cost.items()}, 'only_affects': sorted(affects)[:4],
                        'cost_est': round(sum(v for k, v in tech.cost.items() if k != 'Favor'))})
    return out


def _hit_while_away(bf: Battlefield, places: Places, player, g: Gathering, limit: int = 5) -> list[dict]:
    """Enemy attacks on the player's own economy with little defense, and where the player's army was."""
    end = end_of_play(bf.replay, player.id)
    attacks = [a for a in attacks_on(bf, player.team)
               if a['site_obj'].owner == player.id and a['t'] < end - RECOVER_S and a['undefended_orders']
               and a['value'] >= MIN_GROUP and a['enemy_units_peak'] >= MIN_GROUP]
    attacks.sort(key=lambda a: -a['value'] * a['enemy_units_peak'])
    out = []
    for a in sorted(attacks[:limit], key=lambda a: a['t']):
        t, site = a['t'], a['site_obj']
        groups = bf.army_groups(player.id, t)
        response = next((gt for gt, pid, n, xz in sorted(bf.groups)
                         if pid == player.id and t < gt <= t + RESPONSE_S and n >= MIN_GROUP
                         and site.distance(xz, gt) <= ARMY_R), None)
        out.append({'when': fmt_span(t, a['t_end']), 'site': places.name(site.centre(t), t),
                    'attacker': a['attacker'], 'enemy_units_peak': a['enemy_units_peak'],
                    'cost_est': int(round(g.gathering_stopped(site, t, min(a['t_end'] + RECOVER_S, end)), -1)),
                    'your_largest_army': (f'{groups[0][0]} units at {places.name(groups[0][1], t)}'
                                          if groups else 'no army orders in the last 4 minutes'),
                    'army_sent_to_site_at': fmt_time(response) if response is not None else None})
    return out


def _small_raids(bf: Battlefield, places: Places, player, g: Gathering, limit: int = 3) -> list[dict]:
    """Repeated small enemy groups in the player's economy: too small for hit_while_away, but they kill villagers."""
    end = end_of_play(bf.replay, player.id)
    attacks = [a for a in attacks_on(bf, player.team)
               if a['site_obj'].owner == player.id and a['t'] < end - RECOVER_S and a['value'] >= MIN_GROUP
               and MIN_RAID <= a['enemy_units_peak'] < MIN_GROUP and a['orders'] >= MIN_RAID_ORDERS and a['undefended_orders']]
    attacks.sort(key=lambda a: -a['value'] * a['orders'])
    return [{'when': fmt_span(a['t'], a['t_end']), 'site': places.name(a['site_obj'].centre(a['t']), a['t']),
             'attacker': a['attacker'], 'enemy_units_peak': a['enemy_units_peak'],
             'cost_est': int(round(g.gathering_stopped(a['site_obj'], a['t'], min(a['t_end'] + RECOVER_S, end)), -1)),
             'undefended_orders': f'{a["undefended_orders"]}/{a["orders"]}'} for a in sorted(attacks[:limit], key=lambda a: a['t'])]


def _raids_not_taken(replay: Replay, bf: Battlefield, places: Places, player) -> dict | None:
    """Raids the player could have made: undefended enemy sites with villagers gathering there, first those their own free
    army had in reach, then those that stood open longest wherever their army was."""
    enough = lambda w: sum(w['villagers'].values()) >= RAID_VILLAGERS
    minutes = lambda w: range(int(w['t']), int(min(w['t_end'], end)) + 1, SAMPLE_S)
    end = end_of_play(replay, player.id)
    windows = [w for w in missed_raids(replay, player.team) if w['raider'] == player.name and enough(w) and w['t'] < end]
    stretches = [w for w in open_stretches(replay, player, RAID_VILLAGERS, RAIDS_FROM_S)
                 if w['orders'] >= LONG_OPEN_MIN and w['t'] < end]
    if not windows and not stretches:
        return None
    found = lambda w: {'when': fmt_span(w['t'], w['t_end']), 'target': places.name(w['site'].centre(w['t']), w['t']),
                       'villagers_there_est': dict(w['villagers'].most_common()),
                       'their_income_per_min_est': int(round(w['income'], -1))}
    in_reach = lambda w, t: any(size >= 2 * MIN_GROUP and w['site'].distance(xz, t) <= REACH
                                and bf.walk(w['site'], t, xz, player.id, within=REACH) is not None
                                for size, xz in bf.army_groups(player.id, t))
    return {'minutes_with_a_raid_open': len({t for w in windows for t in minutes(w)}),
            'of_minutes': int(end // SAMPLE_S) - 2,
            'best': [found(w) | {'your_free_army': w['enemy_units_peak'], 'army_distance_tiles': w['distance']}
                     for w in windows[:MAX_RAIDS]],
            'open_longest': [found(w) | {'minutes_open': w['orders'], 'path': w['path'],
                                         'minutes_your_army_was_in_reach': sum(in_reach(w, t) for t in minutes(w))}
                             for w in stretches[:MAX_RAIDS]],
            'note': f'best: minutes when a group of 10+ of your army units was not fighting and an undefended enemy site with '
                    f'{RAID_VILLAGERS}+ villagers gathering was in reach, ranked by villagers, less the further the army had to '
                    'walk (army_distance_tiles, the walk around cliffs, water, forests, buildings and walls; the '
                    'walk costs army time and leaves your base open), times the minutes open. open_longest: enemy sites that '
                    f'stood undefended with {RAID_VILLAGERS}+ villagers for {LONG_OPEN_MIN}+ minutes from {RAIDS_FROM_S // 60}:00 on, '
                    'wherever your army was, '
                    'ranked by villagers times minutes: scouting would have found these, and a small raiding force could '
                    'have been worth its cost. A site with towers or a fortress covering it, an army at it, or walls closing '
                    'every land route from your base (from your army, for best) is not listed, and villagers within arrow '
                    'range of a town center are not counted until you reach the Mythic Age. path is the walk there from your '
                    'base at your army\'s speed, around cliffs, water, forests, buildings and walls, or says only boats '
                    'could get there. Enemy '
                    'villagers are estimated from their orders, which you could not see. Tile distances are for your '
                    'analysis only.'}


def _unused_favor(replay: Replay, player, match: dict | None) -> dict | None:
    """Greek only: more villagers praying than favor spending needed, with a lot of favor left at the end."""
    if player.culture != 'Greek':
        return None
    timeline = Favor(replay, player, match).timeline()
    praying = max((r['sources'].get('praying villagers', 0) for r in timeline), default=0)
    needed = max((r.get('villagers_needed_for_this_spending', 0) for r in timeline), default=0)
    left = timeline[-1]['balance_est'] if timeline else 0
    if praying - needed < EXTRA_PRAYING or left < BANKED_FAVOR:
        return None
    return {'villagers_praying_est': praying, 'villagers_needed_est': needed, 'favor_left_est': left,
            'note': 'Estimated from orders. Check whether the favor was being saved for a god power or myth units.'}


def _banked_favor(replay: Replay, player, match: dict | None) -> dict | None:
    """Non-Greek cultures with favor income: flag large unspent favor banked at the end with little recent spending."""
    from .favor import INCOME_CULTURES
    if player.culture == 'Greek' or player.culture not in INCOME_CULTURES:
        return None
    timeline = Favor(replay, player, match).timeline()
    if not timeline:
        return None
    left = timeline[-1]['balance_est']
    spent_recent = sum(r.get('favor_spent', 0) for r in timeline[-2:])
    if left < BANKED_FAVOR or spent_recent >= 50:
        return None
    return {'favor_left_est': round(left), 'spent_last_6m': round(spent_recent),
            'note': 'Estimated from orders: consider myth units, favor techs, or god-power recasts.'}


def _idle_production(rep_player: dict) -> list[str]:
    """Windows where a player with several military buildings kept most of them idle, when that is a pattern. Idle time
    is normal, so this only catches the extreme; the last window is left out because the game ends during it."""
    windows = (rep_player.get('replay') or {}).get('military_production', {}).get('windows', [])[:-1]
    idle = [f'{w["window"]} min: {w["buildings"]} buildings, in use {w["in_use_share"]:.0%}' for w in windows
            if w['buildings'] >= MIN_IDLE_BUILDINGS and w['in_use_share'] is not None and w['in_use_share'] < LOW_USE]
    return idle if len(idle) >= MIN_IDLE_WINDOWS else []


def _eco_times(replay: Replay) -> dict[int, dict[str, float]]:
    """Player id -> eco upgrade -> when they first researched it."""
    return {pid: {tech.name: s for s, tech in facts.researched
                  if 'CountsTowardEconomicScore' in tech.flags and not tech.is_age_up}
            for pid, facts in player_facts(replay).items()}


def researchable(replay: Replay, player) -> set[str]:
    """Techs the player's god and culture can reach through the game's tech tree, with the gods they actually picked."""
    data = replay.data
    seeds = [data.tech_named(f'{age}{suffix}') for age in AGE_PREFIXES for suffix in ('General', player.culture, player.civ)]
    seeds += [tech for _, tech in player_facts(replay)[player.id].researched]
    todo = [t for t in seeds if t]
    seen = {t.name for t in todo}
    while todo:
        for name in data.obtainable(todo.pop()):
            t = data.tech_named(name)
            if t and name not in seen and not t.is_age_up:  # other gods' age-ups lead to techs this player cannot get
                seen.add(name)
                todo.append(t)
    return seen


def _late_eco_upgrades(replay: Replay, player) -> dict:
    """Eco upgrades researched well after the rest of the lobby, or that most of the lobby got and the player did not."""
    times = _eco_times(replay)
    mine = times[player.id]
    others = [p for p in replay.players if p.id != player.id]
    owned = _owned_protos(replay, player)
    ordered = player_facts(replay)[player.id].researched_at
    names = {name for p in others for name in times[p.id]}
    available = researchable(replay, player)
    eco = Economy(replay, player)

    def gain(name: str, from_s: float, until: float | None = None) -> float:
        """Extra resources the upgrade would have gathered over a stretch the player went without it."""
        return sum(eco._extra([replay.data.tech_named(name)], from_s, {name}, until=until).values()) if eco.base else 0.0
    late, missing = [], []
    for name in sorted(names):
        theirs = [(times[p.id][name], p.name) for p in others if name in times[p.id]]
        if len(theirs) < min(2, len(others)) or name not in available:  # one player's choice, or not open to this player
            continue
        median = statistics.median(t for t, _ in theirs)
        first_t, first_name = min(theirs)
        if name in mine:
            if mine[name] - median >= LATE_ECO_S:
                late.append({'tech': name, 'you': fmt_time(mine[name]), 'lobby_median': fmt_time(median),
                             'earliest': f'{first_name} {fmt_time(first_t)}',
                             'cost_est': int(round(gain(name, median, mine[name]), -1))})
        elif len(theirs) * 2 >= len(others) and median < end_of_play(replay, player.id) - LATE_ECO_S:
            tech = replay.data.tech_named(name)
            if tech and not _benefits_nothing(replay, tech, owned, ordered):
                price = sum(v for k, v in tech.cost.items() if k != 'Favor')
                missing.append({'tech': name, 'lobby_median': fmt_time(median),
                                'earliest': f'{first_name} {fmt_time(first_t)}',
                                'cost_est': int(round(max(gain(name, median) - price, 0), -1))})
    out = {'late': late, 'missing': missing}
    if len(others) == 1:
        out['comparison'] = '1v1_opponent'
    return out


def _opening_summary(replay: Replay, player) -> dict:
    """Earliest house, drop-site and temple build orders, plus distinct control groups used."""
    facts = player_facts(replay)[player.id]
    out: dict = {}
    for key, utypes in (('first_house', ('House', 'Manor')), ('first_drop_site', ('Dropsite',)), ('first_temple', ('AbstractTemple',))):
        t = next((s for s, pr in facts.built if any(u in pr.unittypes or u == pr.name for u in utypes)), None)
        if t is not None:
            out[key] = fmt_time(t)
    groups = sorted({c.command_id for c in replay.commands_for(player.id)
                     if c.type == T.CHANGE_CONTROL_GROUP and c.command_id is not None})
    if groups:
        out['control_groups_used'] = groups
    return out


def _heavy_market_use(replay: Replay, player) -> dict | None:
    """Flag heavy market trading (>= 1500 total volume) as a sign of villager allocation imbalance."""
    end = end_of_play(replay, player.id)
    bought, sold = Counter(), Counter()
    for c in replay.commands_for(player.id):
        if c.type == T.MARKET and c.seconds <= end and c.resource and c.amount:
            if c.amount > 0:
                bought[c.resource] += round(c.amount)
            else:
                sold[c.resource] += round(-c.amount)
    total = sum(bought.values()) + sum(sold.values())
    if total < 1500:
        return None
    return {'bought': dict(bought), 'sold': dict(sold), 'total_volume': total,
            'cost_est': int(round(total * 0.15, -1))}


def priced_flags(name: str, value):
    """Every row under a flag that carries a cost, with what it is about."""
    if isinstance(value, list):
        for row in value:
            yield from priced_flags(name, row)
    elif isinstance(value, dict):
        if value.get('cost_est'):
            yield {'flag': name, **{k: value[k] for k in SUBJECT_KEYS if k in value}, 'cost_est': value['cost_est']}
        for key, inner in value.items():
            yield from priced_flags(f'{name}.{key}', inner)


def costliest_flags(flags: dict) -> dict:
    """The flags' rows ranked by what each is estimated to have cost in resources, so a review can lead with the biggest."""
    priced = sorted((row for name, value in flags.items() for row in priced_flags(name, value)), key=lambda row: -row['cost_est'])
    ranked = priced[:MAX_COSTLIEST]
    return {'ranked': ranked, 'basis': {name: COST_BASIS[name] for name in dict.fromkeys(row['flag'] for row in ranked)},
            'not_priced': [name for name, value in flags.items() if value and not any(priced_flags(name, value))],
            'note': 'Estimates from orders, for ranking: check a flag before leading with it. Costs overlap (banked resources '
                    'include what a stall left unspent), so do not add them up.'}


# --- map control -------------------------------------------------------------------------------

def _map_control(replay: Replay, places: Places, player) -> dict:
    """Settlements and relics: how many the map had, who got them, and what happened to the ones nearest the player."""
    gm = places.map
    team = {p.id: p.team for p in replay.players}
    names = {p.id: p.name for p in replay.players}
    who = lambda t, pid: f'{names[pid]} {fmt_time(t)}'
    claims = settlement_claims(replay, gm)
    claimed = [c[0] for c in claims.values() if c]
    found = find_relics(replay)
    held = list(found['owner'].values())
    out = {'settlements': {'on_map': len(gm.settlements),
                           'first_claimed_by_your_team': sum(team[pid] == player.team for _, pid in claimed),
                           'first_claimed_by_enemy': sum(team[pid] != player.team for _, pid in claimed),
                           'your_orders': [fmt_time(t) for t in sorted(t for c in claims.values() for t, pid in c
                                                                       if pid == player.id)],
                           'nearest_you': {places.map.settlement_name(e, places._owner): (who(*claims[e.id][0]) if claims[e.id]
                                                                                           else 'never claimed')
                                           for e in gm.settlements if gm.nearest_home((e.x, e.z))[0] == player.id}},
           'relics': {'on_map': len(gm.relics),
                      'your_team': sum(team[pid] == player.team for pid, _ in held),
                      'enemy': sum(team[pid] != player.team for pid, _ in held),
                      'yours_at': [fmt_time(t) for t in sorted(t for pid, t in held if pid == player.id)]}}
    if lost := destroyed_starts(replay, gm):
        out['starting_town_centers_likely_destroyed'] = [
            f'{places._owner(d["owner"])}: new one ordered by {who(d["t"], d["ordered_by"])}' for d in lost]
    return out


# --- digest ------------------------------------------------------------------------------------

def _ages(p: dict) -> str | None:
    picks = {g['age']: g.get('research_started_at') for g in p.get('replay', {}).get('god_picks', [])}
    return '/'.join(picks.get(a) or '-' for a in ('Classical', 'Heroic', 'Mythic')) if p.get('replay') else None


def _lobby(rep: dict) -> dict:
    n_early = EARLY_MIN // 3
    columns = ['player', 'team', 'color', 'god', 'rating', 'minor_gods', 'score', 'eco', 'military', 'kills', 'lost', 'razed', 'eapm',
               f'villagers_made_by_{EARLY_MIN}m_est', f'military_pop_by_{EARLY_MIN}m', f'spent_by_{EARLY_MIN}m', f'spent_after_{EARLY_MIN}m',
               'ages_clicked_c/h/m', 'town_centers', 'resigned']
    rows = []
    for p in sorted(rep['players'], key=lambda p: (p['team'], -(p.get('aomstats', {}).get('score_total') or 0))):
        a, r = p.get('aomstats', {}), p.get('replay') or {}
        spent = r.get('resources_spent_per_window', [])
        rows.append([p['name'] + (' (you)' if p['kind'] == 'you' else ''), p['team'], p.get('color'), p['god'], a.get('rating_before'),
                     '/'.join(a.get('minor_gods', [])) or None, a.get('score_total'), a.get('score_economic'),
                     a.get('score_military'), a.get('units_killed'), a.get('units_lost'), a.get('buildings_razed'),
                     a.get('eapm'), sum(r.get('villagers_made_per_window', [])[:n_early]) if r else None,
                     sum(r.get('military_pop_trained_per_window', [])[:n_early]) if r else None,
                     sum(spent[:n_early]) if r else None, sum(spent[n_early:]) if r else None, _ages(p),
                     1 + len(r.get('town_centers_ordered_at', [])) if r else None, r.get('resigned_at')])
    return [{column: value for column, value in zip(columns, row) if value is not None} for row in rows]


def _by_window(rep: dict, focus: dict) -> list[dict]:
    """The player's game in 3-minute windows, one row each, against the median of the other players."""
    others = [p['replay'] for p in rep['players'] if p is not focus and p.get('replay')]
    r = focus['replay']
    in_use = [w['in_use_share'] for w in r['military_production']['windows']]

    def compare(key: str, i: int) -> dict:
        yours = {'you': r[key][i]}
        return yours | {'others_median': round(statistics.median(o[key][i] for o in others))} if others else yours
    return [{'window': window, 'military_pop_trained': compare('military_pop_trained_per_window', i),
             'resources_spent': compare('resources_spent_per_window', i),
             'villagers_made_est': compare('villagers_made_per_window', i), 'orders': r['orders_per_window'][i],
             'orders_near_enemy_bases': r['orders_near_enemy_bases_per_window'][i],
             'orders_near_own_team_bases': r['orders_near_own_team_bases_per_window'][i],
             'military_buildings_in_use_share': in_use[i] if i < len(in_use) else None}
            for i, window in enumerate(rep['timeline_windows'])]


def all_flags(digest: dict) -> dict:
    """Every flag of a digest by name, whichever area it is filed under."""
    return {name: value for area in digest.get('areas', {}).values() for name, value in area.get('flags', {}).items()}


def _areas(replay: Replay, game: GameRef, rep: dict, focus: dict, subject) -> tuple[dict, list[dict]]:
    """What the digest has for each area of advisement, and the game's turning points."""
    bf = battlefield_for(replay)
    places = Places(bf, subject.id)
    r = focus['replay']
    have = lambda *keys: {k: r[k] for k in keys if r[k] not in (None, [], {})}
    g = gathering_for(replay, subject)
    # the drill-down tools every review used to call, without what coaching_guide() gives once (assumptions) or what
    # the digest has elsewhere; sites are named by place, not coordinates
    eco = economy_review(replay, subject, g)
    gods_cast = god_power_review(replay, subject, game.match, places.name)
    exposed = vulnerability(replay, subject, place=places.name)
    strength_rows = strength_timeline(replay, subject)
    judged_rows = [row for row in strength_rows if row['t'] <= end_of_play(replay, subject.id)]
    strength = army_strength(strength_rows, auto_queued_military(replay))
    timing = ('research_started_at', 'est_reached_at', 'pre_queued')
    unit_choices = choices_at_fights(replay, bf, places, subject, g=g)
    rec_units = {f['best_choice']['unit'] for f in unit_choices.get('fights', [])
                 if not f.get('near_end') and f.get('best_scores_x_most_trained', 0) >= 1.5 and f.get('best_choice')}
    moments = god_power_moments(replay, bf, places, subject)
    god_tech_ages, god_techs_missed = god_techs(replay, bf, subject, g, recommended_units=rec_units, power_moments=moments)
    raid_response, slow_raid_response = raid_response_review(replay, places, subject)
    from .naval import untouched_enemy_water
    god_power_rev = {k: v for k, v in gods_cast.items() if k not in ('player', 'assumptions', 'descriptions', 'numbers')}
    if len(idle := god_power_rev.get('idle_during_attacks') or []) > 5:
        god_power_rev['idle_during_attacks'] = idle[:5]
        god_power_rev['more_idle_during_attacks'] = len(idle) - 5
    raids_made_rev = raids_made(replay, places, subject)
    if len(rm_list := raids_made_rev.get('raids') or []) > 5:
        raids_made_rev['raids'] = sorted(rm_list, key=lambda x: -x.get('resources_lost_est', 0))[:5]
        raids_made_rev['more_not_shown'] = len(rm_list) - 5
    areas = {
        'attack_timing_and_targets': {
            'army_strength': strength,
            'army_movements': {p.name: movements_for(bf, places, p.id) for p in replay.players},
            'flags': {'attacked_while_weaker': attacked_while_weaker(judged_rows, bf, places, subject),
                      'stronger_without_attacking': stronger_without_attacking(judged_rows, bf, subject)}},
        'minor_god_selection': {
            'god_picks': [{k: v for k, v in pick.items() if k not in timing} for pick in r['god_picks']],
            'god_techs_for_your_army': {'ages': god_tech_ages, 'note': GOD_TECHS_NOTE},
            'flags': {'god_techs_not_researched': god_techs_missed}},
        'upgrade_timing': {
            **have('upgrades_researched'), 'missed_upgrades': missed_upgrades(replay, bf, subject, g),
            'flags': {'techs_that_benefit_nothing_built': _unused_techs(replay, subject),
                      'eco_upgrades_vs_lobby': _late_eco_upgrades(replay, subject)}},
        'god_powers_and_favor': {
            **have('god_powers', 'unit_abilities_used'), 'god_power_moments': moments,
            'god_power_review': god_power_rev,
            'flags': {'free_god_powers_never_cast': unused_free_god_powers(replay, subject),
                      'more_villagers_praying_than_needed': _unused_favor(replay, subject, game.match),
                      'banked_favor': _banked_favor(replay, subject, game.match)}},
        'age_up_time': {
            'ages': [{k: pick[k] for k in ('age', *timing) if k in pick} for pick in r['god_picks'] if pick['age'] != 'Archaic'],
            **({'postgame_ages': {a: pg[f'{a}_at'] for a in ('classical', 'heroic', 'mythic') if pg.get(f'{a}_at')}}
               if (pg := focus.get('postgame')) and any(pg.get(f'{a}_at') for a in ('classical', 'heroic', 'mythic')) else {})},
        'raiding_and_defending': {
            'buildings_lost': loss_review(bf.losses, bf.team, bf.names, subject.team, places.name, limit=4),
            'raid_response': raid_response, 'raids_made': raids_made_rev,
            **({'postgame_villagers_killed': pg['villagers_killed']}
               if (pg := focus.get('postgame')) and pg.get('villagers_killed') is not None else {}),
            'walls': wall_review(replay, places, subject),
            'vulnerability': {k: v for k, v in exposed.items() if k not in ('player', 'assumptions', 'buildings_lost')},
            'flags': {'own_economy_hit_with_little_defense': _hit_while_away(bf, places, subject, g),
                      'small_raids_on_own_economy': _small_raids(bf, places, subject, g),
                      'slow_raid_response': slow_raid_response,
                      'raids_not_taken': _raids_not_taken(replay, bf, places, subject)}},
        'team_coordination': {**have('tribute_sent', 'tribute_received'),
                              **team_coordination_review(replay, bf, places, subject)},
        'army_composition': {
            **have('top_units_trained', 'units_trained_by_category'),
            'unit_choices_at_fights': unit_choices,
            'flags': {'units_badly_matched': badly_matched(replay, subject)}},
        'economy_and_production': {
            **have('orders_per_min', 'first_military_trained_at', 'town_centers_ordered_at', 'villager_count_note',
                   'autoqueue_toggles', 'military_autoqueued', 'note', 'market_vs_gold', 'military_production_gaps'),
            **({'opening': opening} if (opening := _opening_summary(replay, subject)) else {}),
            'military_production': {k: v for k, v in r['military_production'].items() if k != 'windows'},
            'trade': lobby_trade(replay),
            'economy_review': {k: v for k, v in eco.items() if k not in ('player', 'god', 'assumptions', 'flags')},
            **({'postgame_resources_gathered': {k: pg[k] for k in ('food', 'wood', 'gold', 'resources_gathered') if k in pg}}
               if (pg := focus.get('postgame')) and 'resources_gathered' in pg else {}),
            'flags': {'production_stalls_while_fighting': _production_stalls(replay, bf, places, subject, g),
                      'rally_far_from_fights': _rally_far_from_fights(replay, bf, places, subject),
                      'military_buildings_mostly_idle': _idle_production(focus),
                      'heavy_market_use': _heavy_market_use(replay, subject),
                      'economy': eco['flags']}},
        'scouting_and_map_control': {
            'map_control': _map_control(replay, places, subject),
            **({'scouting': scout} if (scout := scouting_review(replay, places, subject)) else {}),
            **({'flags': {'little_early_scouting': flag}} if (flag := scout.pop('flag_little_early_scouting', None)) else {}),
        },
        'naval_play': {**have('naval'), 'flags': {'untouched_enemy_water': untouched_enemy_water(replay, subject)}},
    }
    for name, (limits, tools) in AREAS.items():
        areas[name] |= ({'limits': limits} if limits else {}) | {'drill_down': tools}
    return areas, strength.pop('turning_points')


def _in_window(t_str: str | None, start_s: float, end_s: float) -> bool:
    if not t_str:
        return False
    part = t_str.split('-')[0]
    t = parse_time(part)
    return start_s - 30 <= t <= end_s + 30


def _turning_point_events(tp: dict, replay: Replay, bf: Battlefield, places: Places, subject, areas: dict) -> list[str]:
    """Up to 5 concise events explaining what happened in a turning point's window."""
    a_str, b_str = tp['when'].split('-')
    start_s, end_s = parse_time(a_str), parse_time(b_str)
    events: list[str] = []
    for age in areas.get('age_up_time', {}).get('ages', []):
        if _in_window(age.get('est_reached_at'), start_s, end_s):
            events.append(f'reached {age["age"]} (~{age["est_reached_at"]})')
    for c in areas.get('god_powers_and_favor', {}).get('god_power_review', {}).get('casts', []):
        if _in_window(c.get('cast_at'), start_s, end_s):
            events.append(f'cast {c["god_power"]} at {c.get("where", "map")} ({c["cast_at"]})')
    for atk in areas.get('raiding_and_defending', {}).get('vulnerability', {}).get('attacks_on_your_team', []):
        if _in_window(atk.get('when'), start_s, end_s):
            events.append(f'attacked at {atk.get("site", "base")} by {atk.get("attacker", "enemy")} ({atk["when"]})')
    bl = areas.get('raiding_and_defending', {}).get('buildings_lost') or {}
    for side in ('yours', 'enemy'):
        for b in bl.get(side, []):
            if isinstance(b, dict) and _in_window(b.get('when'), start_s, end_s):
                events.append(f'{b.get("player", side)} lost {b.get("building", "building")} ({b["when"]})')
    for p in replay.players:
        hits = [(n, t, xz) for t, pid, n, xz in bf.groups
                if pid == p.id and start_s <= t <= end_s and n >= ARMY_MIN and bf._near_enemy_building(pid, xz, t)]
        if hits:
            n, t, xz = max(hits)
            events.append(f'{p.name} pushed {places.name(xz, t)} ({n} units at {fmt_time(t)})')
    return events[:5]


UNPRICED_KEY_FLAGS = (
    'free_god_powers_never_cast', 'attacked_while_weaker', 'stronger_without_attacking',
    'raids_not_taken', 'slow_raid_response', 'ally_attacked_without_help',
    'staggered_pushes', 'little_early_scouting',
)


def _unpriced_key_flags(areas: dict) -> list[dict]:
    """Non-empty unpriced high-impact flags so tactical/strategic misses are weighed alongside costliest_flags."""
    out = []
    for area_name, area in areas.items():
        for fname, val in area.get('flags', {}).items():
            if fname in UNPRICED_KEY_FLAGS and val:
                count = len(val) if isinstance(val, list) else (len(val.get('best', [])) + len(val.get('open_longest', [])) if isinstance(val, dict) and ('best' in val or 'open_longest' in val) else 1)
                out.append({'flag': fname, 'area': area_name, 'count': count})
    return out


def build_digest(game: GameRef, player: str | None = None) -> dict:
    rep = get_report(game)
    g = rep['game']
    missing_sources = []
    if 'postgame' not in g['sources']:
        missing_sources.append('post-game stats (villager peak, largest army, resources gathered, villagers killed, '
                               'real age-up times)')
    if 'replay' not in g['sources']:
        missing_sources.append('replay (timelines, flags and army movements need it)')
    replay = load_replay(game.replay) if 'replay' in g['sources'] else None
    subject = replay.find_player(player) if replay else None
    if player and replay and subject is None:
        raise ValueError(f'player {player!r} not in replay; players: {[p.name for p in replay.players]}')
    digest = {'version': DIGEST_VERSION, 'game': g}
    if subject:
        focus = next(p for p in rep['players'] if p['slot'] == subject.id)
        areas, turning_points = _areas(replay, game, rep, focus, subject)
        bf = battlefield_for(replay)
        places = Places(bf, subject.id)
        for tp in turning_points:
            if ev := _turning_point_events(tp, replay, bf, places, subject, areas):
                tp['events'] = ev
        costliest = costliest_flags({name: flag for area in areas.values() for name, flag in area.get('flags', {}).items()})
        for row in costliest['ranked']:
            row['area'] = next(name for name, area in areas.items() if row['flag'].split('.')[0] in area.get('flags', {}))
        headline = {'turning_points': turning_points, 'costliest_flags': costliest}
        if unpriced := _unpriced_key_flags(areas):
            headline['unpriced_key_flags'] = unpriced
        digest |= {'player': subject.name, 'headline': headline}
    digest |= {'teams': rep['teams'], 'lobby': _lobby(rep)}
    if postgame := {p['name']: p['postgame'] for p in rep['players'] if 'postgame' in p}:
        digest['postgame'] = postgame
    if subject:
        digest |= {'team_checkpoints': rep['team_checkpoints'], 'by_window': _by_window(rep, focus), 'areas': areas}
    digest['missing_sources'] = missing_sources
    if 'aomstats' in g['sources']:  # its terms ask for credit wherever its data is shown
        digest['aomstats_credit'] = CAVEATS['aomstats'][0]
    return digest


def cache_path(game: GameRef, player: str | None = None):
    """The game's own player's digest, or `player`'s (named as asked, made safe for a file name)."""
    suffix = '_' + re.sub(r'[^\w-]', '_', player) if player else ''
    return data_dir() / 'digests' / f'{game.key.replace(":", "_")}{suffix}.json'


def digest_signature(game: GameRef) -> str:
    return f'{DIGEST_VERSION}|{game_signature(game)}'


_digest_signature = digest_signature


def own_digest(game: GameRef) -> dict:
    """The digest for the game's own player, from the cache when it is current."""
    return cached_json(cache_path(game), digest_signature(game), lambda: build_digest(game))


def _strip_shared(digest: dict) -> dict:
    """Return a shallow-copied digest without game-wide sections already present in the primary player's digest."""
    out = {k: v for k, v in digest.items()
           if k not in ('teams', 'lobby', 'postgame', 'team_checkpoints', 'missing_sources', 'aomstats_credit')}
    if 'areas' in out:
        areas = dict(out['areas'])
        if 'attack_timing_and_targets' in areas:
            att = dict(areas['attack_timing_and_targets'])
            att.pop('army_movements', None)
            areas['attack_timing_and_targets'] = att
        if 'raiding_and_defending' in areas:
            rd = dict(areas['raiding_and_defending'])
            rd.pop('vulnerability', None)
            areas['raiding_and_defending'] = rd
        if 'economy_and_production' in areas:
            ep = dict(areas['economy_and_production'])
            ep.pop('trade', None)
            areas['economy_and_production'] = ep
        if 'scouting_and_map_control' in areas:
            sm = dict(areas['scouting_and_map_control'])
            sm.pop('map_control', None)
            areas['scouting_and_map_control'] = sm
        out['areas'] = areas
    return out


def get_digest(ref: str | int | GameRef, player: str | None = None,
               include_shared: bool = True, areas: list[str] | None = None) -> dict | None:
    """Digest for a match id / replay hash, from the cache when it is current, for any player in it."""
    game = ref if isinstance(ref, GameRef) else find_game(ref)
    if game is None:
        return None
    if player:
        digest = cached_json(cache_path(game, player), digest_signature(game), lambda: build_digest(game, player))
    else:
        digest = own_digest(game)
        if digest['game']['ladder'] in ('team', '1v1') and digest.get('player'):
            digest = {**digest, 'your_usual': _usual(digest['game']['ladder'])}
    if not include_shared:
        digest = _strip_shared(digest)
    if areas is not None and 'areas' in digest:
        wanted = set(areas)
        digest = {**digest, 'areas': {k: v for k, v in digest['areas'].items() if k in wanted}}
    return digest


def team_digest(ref: str | int | GameRef) -> dict | None:
    """One compact digest for a whole team: shared game-wide sections once, and per-teammate sections under `players`."""
    primary = get_digest(ref)
    if primary is None:
        return None
    if 'areas' not in primary:
        return primary
    pname = primary.get('player')
    team_id = next((r['team'] for r in primary.get('lobby', [])
                    if r['player'].removesuffix(' (you)') == pname), None)
    teammates = [r['player'].removesuffix(' (you)') for r in primary.get('lobby', []) if r['team'] == team_id]
    if not teammates:
        teammates = [pname] if pname else []
    shared_areas = {
        'army_movements': primary['areas'].get('attack_timing_and_targets', {}).get('army_movements'),
        'vulnerability': primary['areas'].get('raiding_and_defending', {}).get('vulnerability'),
        'trade': primary['areas'].get('economy_and_production', {}).get('trade'),
        'map_control': primary['areas'].get('scouting_and_map_control', {}).get('map_control'),
    }
    out = {
        'version': primary.get('version'),
        'game': primary.get('game'),
        'teams': primary.get('teams'),
        'lobby': primary.get('lobby'),
        **({'postgame': primary['postgame']} if 'postgame' in primary else {}),
        'team_checkpoints': primary.get('team_checkpoints'),
        'turning_points': primary.get('headline', {}).get('turning_points'),
        **{k: v for k, v in shared_areas.items() if v is not None},
        'players': {},
        'missing_sources': primary.get('missing_sources'),
        **({'aomstats_credit': primary['aomstats_credit']} if 'aomstats_credit' in primary else {}),
        **({'your_usual': primary['your_usual']} if 'your_usual' in primary else {}),
    }
    for name in teammates:
        d = primary if name == pname else get_digest(ref, player=name)
        if not d:
            continue
        stripped = _strip_shared(d)
        hl = {k: v for k, v in (stripped.get('headline') or {}).items() if k != 'turning_points'}
        out['players'][name] = {
            'headline': hl,
            'by_window': stripped.get('by_window'),
            'areas': stripped.get('areas'),
        }
    return out


def _usual(ladder: str) -> dict:
    """Your own medians in wins and losses. Not cached: they change with every new game."""
    wl = stats.wins_vs_losses(ladder)
    keys = ('median_score_total', 'median_units_killed', 'median_units_lost', 'median_kill_loss_ratio',
            'median_buildings_razed')
    return {side: {k.removeprefix('median_'): wl[side].get(k) for k in keys} for side in ('wins', 'losses') if wl.get(side)}
