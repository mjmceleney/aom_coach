"""Compact per-game reports ("fact sheets") for coaching.

A report merges up to three sources and says which ones it used:
  * replay       - what every player ordered and when (not what happened); units count as trained when their
                   building's queue would have finished them (see training.py)
  * aomstats    - ratings, minor gods, final score / kills / losses (ranked games)
  * postgame     - stats transcribed from the post-game screen (resources, villagers killed, real age times)

Reports are cached in data/reports/ and rebuilt when their inputs or REPORT_VERSION change.
"""
from __future__ import annotations

import json
import math
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

from .analysis import WINDOW_S as WINDOW, detect_outcome, end_of_play, fmt_time
from .aomstats import CREDIT
from .commands import CommandType as T
from .config import Config, data_dir
from .facts import PlayerFacts, player_facts
from .gamedata import Tech, god_key, minor_god
from .library import LADDERS, GameRef, all_games, canonical_god, find_game, postgame_stats
from .mapdata import game_map_for, player_bases
from .replay import COLOR_NAMES, Replay, load_replay
from .training import ASSUMPTIONS as TRAINING_ASSUMPTIONS, production_review, research_items, training_items
from .villagers import CHECK_AT_S, FEW_BY_CHECK, auto_queued

REPORT_VERSION = 31
BASE_RADIUS = 45        # map units: an order this close to a base counts as "at" that base
CHECKPOINTS = (300, 600, 900, 1200)
MILITARY = ('military', 'myth', 'hero', 'ship')
# army classes in the order they are checked: ranged before mounted, so mounted archers count as archers
ARMY_CLASSES = {'AbstractSiegeWeapon': 'siege', 'AbstractArcher': 'archer', 'AbstractCavalry': 'cavalry',
                'AbstractInfantry': 'infantry'}

# what each source can and cannot show, the same for every game: coaching_guide() gives them
CAVEATS = {
    'replay': [
        'Replay data are ORDERS, not outcomes: queued units/techs may never have been afforded or finished, and resources '
        'spent is the cost of what was queued (resources gathered is only in post-game stats).',
        *TRAINING_ASSUMPTIONS,
        'Age-up times from the replay are when the age-up was clicked (often pre-queued minutes early); '
        'prefer postgame "technology" times when present.',
        'Villagers made and their cost in resources spent are estimates from auto-queue clicks: one at a time while it is on, '
        'pausing for research. Population cap and running out of food are not visible, so early counts are the reliable ones '
        'and later ones are the most it could have been. Other auto-queued units are not counted.',
        '"Orders near enemy/own bases" counts move/attack orders aimed at a map point within ~45 tiles of a base; '
        'orders that target a unit directly carry no point and are not counted.',
        'God powers are casts as ordered (matched the post-game count exactly where checked); repeated '
        'TitanGate entries are placement attempts, not separate titans.',
        '"god_picks" lists what each chosen god unlocks (from this replay\'s game data) and which of those the player '
        'trained or researched. "est_reached_at" = age-up click + research time; the real time is later if the age-up waited for '
        'resources or a queue. "cooldown_s" is the god power\'s cooldown in the game data.',
        'Market trades are 100-resource lots of food/wood bought or sold for GOLD, as ordered (a trade fails if '
        'unaffordable). The gold price varies: base 130 to buy / 70 to sell per 100, improved by Tax Collectors '
        'and Ambassadors (0.075 each) and Poseidon (0.1), and moved by every player\'s trades; exact gold '
        'amounts are not modeled yet.',
    ],
    'aomstats': [f'{CREDIT}. Credit it, with the link, wherever you show its data.',
                 'aomstats final stats come from the game service; score_Kills/Military/Economic are end-of-game totals.'],
}


# --- replay features -------------------------------------------------------------------------

def _god_picks(data, civ: str, ages: list[tuple[float, Tech]], casts: dict[str, list[float]],
               units: Counter, tech_times: dict[str, float], finished: dict[str, float],
               prequeued: set[str]) -> list[dict]:
    """Each god the player chose, what it unlocked, and which of those unlocks they trained or researched."""
    picks = []
    if (archaic := data.find(f'ArchaicAge{civ}')) is not None and archaic.name == f'ArchaicAge{civ}':
        picks.append(('Archaic', 0.0, 0.0, archaic))
    last = {t.techtype: (s, t) for s, t in ages}  # an age clicked twice: the first was likely cancelled
    picks += [(tt.removesuffix('Age'), s, finished.get(t.name, s + t.research_seconds), t) for tt, (s, t) in last.items()]
    out = []
    for age, clicked, reached, tech in picks:
        u = data.god_unlocks(tech)
        entry = {'age': age, 'god': u.god}
        if others := [minor_god(t.name) for _, t in ages if t.techtype == tech.techtype and t is not tech]:
            entry['also_clicked'] = others
        if age != 'Archaic':
            entry['research_started_at'] = fmt_time(clicked)
            entry['est_reached_at'] = fmt_time(reached)
            if tech.name in prequeued:
                entry['pre_queued'] = 'est_reached_at is the earliest possible; research started once affordable'
        powers = []
        for name, cooldown in u.god_powers:
            times = casts.get(name, [])
            powers.append({'power': name, 'cooldown_s': round(cooldown), 'casts': [fmt_time(s) for s in times],
                           'first_cast_after_reached': fmt_time(times[0] - reached) if times else None})
        entry['god_powers'] = powers
        entry['units_trained'] = {n: units.get(n, 0) for n in u.units}
        researched = [n for n in u.techs if n in tech_times]
        entry['techs_researched'] = [f'{n} {fmt_time(tech_times[n])}' for n in researched]
        entry['techs_not_researched'] = [n for n in u.techs if n not in tech_times]
        out.append(entry)
    return out


def _upgrades(facts: PlayerFacts, finished: dict[str, float], end: float) -> list[str]:
    """Every upgrade the player researched (economic, military and myth techs; age-ups and hidden techs left out),
    with when it was ordered and when its building's queue would have finished it."""
    out = []
    for s, t in facts.researched:
        if t.is_age_up or not {'CountsTowardEconomicScore', 'CountsTowardMilitaryScore'} & t.flags:
            continue
        done = finished.get(t.name)
        when = 'not done by the end' if done is None or done > end else f'done ~{fmt_time(done)}'
        out.append(f'{t.name} {fmt_time(s)}, {when}' + (' (pre-queued: earliest possible)' if t.name in facts.pre_queued else ''))
    return out


def _window(seconds: float, n_windows: int) -> int:
    return min(int(seconds // WINDOW), n_windows - 1)


def _tally_orders(replay: Replay, p, facts: PlayerFacts, bases: dict, team: dict, n_windows: int) -> SimpleNamespace:
    """What one player's orders add up to by window. Cancelled orders cost nothing, but still count in `orders`."""
    data = replay.data
    near_enemy = [0] * n_windows
    near_enemy_at = []  # when each of those orders was given, for the checkpoints
    near_own = [0] * n_windows
    orders = [0] * n_windows
    spent = [0.0] * n_windows
    abilities = Counter()
    market = {'sold': Counter(), 'bought': Counter()}
    name = lambda pid: (pl.name if (pl := replay.player(pid)) else f'player {pid}')
    tribute = {'sent': {}, 'received': {}}  # player name -> resource -> amount (received: after the tax)
    for c in replay.commands:
        if c.type == T.TRIBUTE and c.amount and p.id in (c.player, c.subject):
            kind, other, n = (('sent', c.subject, c.amount) if c.player == p.id else
                              ('received', c.player, c.amount - c.tax))
            tribute[kind].setdefault(name(other), Counter())[c.resource] += round(n)
    resigned = next((fmt_time(c.seconds) for c in replay.commands if c.type == T.RESIGN and c.subject == p.id), None)
    for c in replay.commands_for(p.id):
        w = _window(c.seconds, n_windows)
        orders[w] += 1
        if c.type == T.USE_POWER and not c.is_god_power and (pw := data.power(c.power_id)):
            abilities[pw.name] += 1
        elif c.type == T.MARKET and c.amount:
            market['sold' if c.amount < 0 else 'bought'][c.resource] += abs(round(c.amount))
        elif c.type == T.TASK and c.points and bases:
            x, _, z = c.points[0]
            nb = min(bases, key=lambda pid: math.dist((x, z), bases[pid]))
            if math.dist((x, z), bases[nb]) < BASE_RADIUS:
                if team[nb] == team[p.id]:
                    near_own[w] += 1
                else:
                    near_enemy[w] += 1
                    near_enemy_at.append(c.seconds)
    ages = [(s, t) for s, t in facts.researched if t.is_age_up]
    last_age = {t.techtype: t for _, t in ages}
    for s, item in [*facts.trained, *facts.built, *facts.researched]:
        spent[_window(s, n_windows)] += sum(item.cost.values())
    # an age clicked twice (a different god): the earlier click was cancelled, and its cost came back
    for s, t in ages:
        if t is not last_age[t.techtype]:
            spent[_window(s, n_windows)] -= sum(t.cost.values())
    return SimpleNamespace(orders=orders, spent=spent, near_enemy=near_enemy, near_enemy_at=near_enemy_at, near_own=near_own,
                           abilities=abilities, market=market, tribute=tribute, ages=ages, resigned=resigned)


def _naval(facts: PlayerFacts) -> dict:
    is_a = lambda pr, unittype: unittype in pr.unittypes
    return {'docks_built': sum(is_a(pr, 'AbstractDock') for _, pr in facts.built),
            'warships_trained': sum(is_a(pr, 'AbstractWarship') for _, pr in facts.trained),
            'fishing_ships_trained': sum(is_a(pr, 'AbstractFishingShip') and not is_a(pr, 'AbstractWarship')
                                         for _, pr in facts.trained),
            'fishing_autoqueued': any(is_a(pr, 'AbstractFishingShip') for _, pr in facts.auto_queue_toggles)}


def _army_class(pr) -> str:
    """hero, myth or ship by category; other military units by ARMY_CLASSES, else 'other'."""
    if pr.category != 'military':
        return pr.category
    return next((name for tag, name in ARMY_CLASSES.items() if tag in pr.unittypes), 'other')


def _player_features(replay: Replay, p, facts: PlayerFacts, tally: SimpleNamespace, trained: list, researched: list,
                     n_windows: int) -> dict:
    data = replay.data
    spent = tally.spent
    units = Counter(pr.name for _, pr in facts.trained)
    autoq_mil = {pr.name for _, pr in facts.auto_queue_toggles
                 if pr.category in MILITARY and 'AbstractFishingShip' not in pr.unittypes}
    villagers = [0] * n_windows
    auto = auto_queued(replay, p)
    for t, pr in auto:
        w = _window(t, n_windows)
        villagers[w] += 1
        spent[w] += sum(pr.cost.values())
    for i in trained:
        if 'AbstractVillager' in i.proto.unittypes and i.finished <= replay.duration_seconds:
            villagers[_window(i.finished, n_windows)] += 1
    mine = [i for i in trained if i.proto.category in MILITARY]
    mil_pop = [0.0] * n_windows
    for i in mine:
        if i.finished <= replay.duration_seconds:
            mil_pop[_window(i.finished, n_windows)] += i.proto.population or 1
    production = production_review(trained, end_of_play(replay, p.id), researched)
    army_pop = Counter()
    for i in mine:
        if i.finished <= replay.duration_seconds and 'AbstractFishingShip' not in i.proto.unittypes:
            army_pop[_army_class(i.proto)] += i.proto.population or 1
    cat = Counter()
    for name, n in units.items():
        pr = data.find(name)
        cat[pr.category if pr else 'other'] += n
    minutes = max(replay.duration_seconds / 60, 1e-9)
    powers = [f'{pw.name} {fmt_time(s)}' for s, pw, _ in facts.casts]
    power_counts = Counter(pw.name for _, pw, _ in facts.casts)
    return {
        'orders_per_min': round(sum(tally.orders) / minutes, 1),
        'orders_per_window': tally.orders,
        'god_picks': _god_picks(data, p.civ, tally.ages, {name: facts.cast_times(name) for name in power_counts},
                                units + Counter(pr.name for _, pr in facts.built), facts.researched_at,
                                {r.tech.name: r.finished for r in researched}, facts.pre_queued),
        'town_centers_ordered_at': [fmt_time(s) for s, pr in facts.built if 'TownCenter' in pr.name],
        'upgrades_researched': _upgrades(facts, {r.tech.name: r.finished for r in researched}, end_of_play(replay, p.id)),
        'first_military_trained_at': fmt_time(min(i.finished for i in mine)) if mine else None,
        'military_pop_trained_per_window': [round(v) for v in mil_pop],
        'resources_spent_per_window': [round(v) for v in spent],
        'villagers_made_per_window': villagers,
        'villager_count_note': ('Very few villagers by 6 minutes: the auto-queue clicks may be misread, or it really was off.'
                                if replay.duration_seconds >= CHECK_AT_S and sum(t <= CHECK_AT_S for t, _ in auto) < FEW_BY_CHECK
                                and sum(i.finished <= CHECK_AT_S for i in trained if 'AbstractVillager' in i.proto.unittypes) < FEW_BY_CHECK
                                else None),
        'units_trained_by_category': dict(cat.most_common()),
        'top_units_trained': dict(units.most_common(8)),
        'army_pop_trained_by_class': {k: round(v) for k, v in army_pop.most_common()},
        'military_production_gaps': production.pop('gaps'),
        'military_production': production,
        'autoqueue_toggles': [f'{pr.name} {fmt_time(s)}' for s, pr in facts.auto_queue_toggles[:10]],
        'military_autoqueued': sorted(autoq_mil),
        'note': ('Military was (partly) auto-queued, so military trained counts and gaps understate production.'
                 if autoq_mil else None),
        'god_powers_cast': len(powers),
        'god_powers': (powers if len(powers) <= 20 else
                       [f'{n} x{k}' for n, k in power_counts.most_common()]),
        'unit_abilities_used': dict(tally.abilities.most_common()),
        'market_vs_gold': {k: dict(v) for k, v in tally.market.items() if v},
        'tribute_sent': {k: dict(v) for k, v in tally.tribute['sent'].items()},
        'tribute_received': {k: dict(v) for k, v in tally.tribute['received'].items()},
        'naval': _naval(facts),
        'orders_near_enemy_bases_per_window': tally.near_enemy,
        'orders_near_own_team_bases_per_window': tally.near_own,
        'resigned_at': tally.resigned,
    }


def replay_features(replay: Replay) -> dict:
    n_windows = int(replay.duration_seconds // WINDOW) + 1
    windows = [f'{i * WINDOW // 60}-{(i + 1) * WINDOW // 60}' for i in range(n_windows)]
    bases = player_bases(replay)
    team = {p.id: p.team for p in replay.players}
    trained, researched = training_items(replay), research_items(replay)
    facts = player_facts(replay)
    tallies = {p.id: _tally_orders(replay, p, facts[p.id], bases, team, n_windows) for p in replay.players}
    out = {p.id: _player_features(replay, p, facts[p.id], tallies[p.id], trained[p.id], researched[p.id], n_windows)
           for p in replay.players}
    return {'windows': windows, 'players': out, 'checkpoints': _checkpoints(replay, facts, tallies, trained)}


def _checkpoints(replay: Replay, facts: dict[int, PlayerFacts], tallies: dict, trained: dict) -> dict:
    """Team totals at fixed times (cumulative), from replay orders."""
    res = {}
    teams = sorted({p.team for p in replay.players})
    for cp in CHECKPOINTS:
        if cp > replay.duration_seconds:
            break
        row = {}
        for tm in teams:
            ids = [p.id for p in replay.players if p.team == tm]
            mil = sum(i.proto.population or 1 for pid in ids for i in trained[pid]
                      if i.proto.category in MILITARY and i.finished <= cp)
            tcs = sum(s <= cp and 'TownCenter' in pr.name for pid in ids for s, pr in facts[pid].built)
            enemy = sum(t <= cp for pid in ids for t in tallies[pid].near_enemy_at)
            row[f'team {tm}'] = {'military_pop_trained': round(mil), 'town_centers_ordered': tcs,
                                 'orders_near_enemy_bases': enemy}
        res[fmt_time(cp)] = row
    return res


# --- report assembly --------------------------------------------------------------------------

_POSTGAME_COLS = {
    'economy': ['food', 'wood', 'gold', 'favor', 'tribute_sent', 'villager_peak', 'fishing_ship_peak'],
    'military': ['largest_army', 'units_killed', 'villagers_killed', 'buildings_razed', 'favorite_unit_count'],
    'technology': ['classical_at', 'heroic_at', 'mythic_at', 'techs_researched'],
    'mythology': ['relics', 'settlements', 'favorite_myth_unit_count', 'favorite_hero_unit_count', 'god_powers_used'],
}


def _postgame_by_name(pg: dict | None) -> dict[str, dict]:
    if not pg:
        return {}
    out = {}
    for row in pg['players'].values():
        flat = {}
        for section, cols in _POSTGAME_COLS.items():
            flat.update(zip(cols, row.get(section, [])))
        flat.pop('favorite_unit_count', None)
        if all(k in flat for k in ('food', 'wood', 'gold')):
            flat['resources_gathered'] = flat['food'] + flat['wood'] + flat['gold']
        out[row['name'].lower()] = flat
    return out


def _aomstats_player(row: dict) -> dict:
    c = row.get('counters') or {}
    d = {'rating_before': row.get('old_elo'), 'rating_after': row.get('elo'), 'eapm': row.get('eapm'),
         'minor_gods': [canonical_god(g) for g in (row.get('classical_god'), row.get('heroic_god'),
                                                   row.get('mythic_god')) if g],
         'score_total': c.get('score_Total'), 'score_economic': c.get('score_Economic'),
         'score_military': c.get('score_Military'), 'score_kills': c.get('score_Kills'),
         'units_killed': c.get('stat_UnitsKilled'), 'units_lost': c.get('stat_UnitsLost'),
         'buildings_razed': c.get('stat_BuildingsRazed'),
         'awards': [k.removeprefix('postGameAward_') for k, v in c.items() if k.startswith('postGameAward') and v]}
    return {k: v for k, v in d.items() if v not in (None, [])}


def build_report(game: GameRef) -> dict:
    cfg = Config.load()
    m = game.match
    replay = load_replay(game.replay) if game.replay else None
    pg = postgame_stats(game.replay_hash)
    pg_by_name = _postgame_by_name(pg)
    sources = [s for s, ok in (('replay', replay), ('aomstats', m), ('postgame', pg)) if ok]

    players: list[dict] = []
    if replay:
        feats = replay_features(replay)
        aom_players = m['players'] if m else []
        by_id = {int(r['profile_id']): r for r in aom_players if r.get('profile_id') is not None}
        rows = {r['alias'].lower(): r for r in aom_players if r.get('alias')}
        for p in replay.players:
            entry = {'name': p.name, 'slot': p.id, 'team': p.team, 'god': p.civ, 'color': COLOR_NAMES.get(p.color),
                     'kind': 'you' if p is replay.me else ('human' if p.is_human else f'AI ({p.ai_personality})')}
            if (row := (by_id.get(p.profile_id) if p.profile_id is not None else None) or rows.get(p.name.lower())):
                entry['aomstats'] = _aomstats_player(row)
            if (pgs := pg_by_name.get(p.name.lower())):
                entry['postgame'] = pgs
            entry['replay'] = feats['players'][p.id]
            players.append(entry)
        out = detect_outcome(replay)
        winning_team = out.winning_team
        me_team = replay.me.team if replay.me else None
    else:
        feats = None
        for r in m['players']:
            mine = r['profile_id'] == cfg.profile_id
            players.append({'name': r.get('alias') or (mine and cfg.player_name) or f'profile {r["profile_id"]}',
                            'team': r['team'], 'god': r['god'], 'kind': 'you' if mine else 'human',
                            'won': r['win'], 'aomstats': _aomstats_player(r)})
        winners = {r['team'] for r in m['players'] if r['win']}
        winning_team = winners.pop() if len(winners) == 1 else None
        me_team = next((r['team'] for r in m['players'] if r['profile_id'] == cfg.profile_id), None)
    if m and winning_team is None:  # replay could not tell; aomstats knows
        me_row = next((r for r in m['players'] if r['profile_id'] == cfg.profile_id), None)
        if me_row and replay and replay.me:
            others = {p.team for p in replay.players if p.team != replay.me.team}
            winning_team = replay.me.team if me_row['win'] else others.pop() if len(others) == 1 else None

    teams = []
    for tm in sorted({p['team'] for p in players}):
        members = [p for p in players if p['team'] == tm]
        t = {'team': tm, 'players': [p['name'] for p in members],
             'result': None if winning_team is None else ('won' if tm == winning_team else 'lost')}
        for src, keys in (('aomstats', ('score_total', 'score_economic', 'score_military', 'units_killed',
                                        'units_lost', 'buildings_razed')),
                          ('postgame', ('resources_gathered', 'units_killed', 'villagers_killed',
                                        'buildings_razed', 'settlements'))):
            vals = {k: sum(p[src][k] for p in members if isinstance(p.get(src, {}).get(k), (int, float)))
                    for k in keys if any(k in p.get(src, {}) for p in members)}
            if vals:
                t[f'{src}_totals'] = vals
        teams.append(t)

    me = next((p for p in players if p['kind'] == 'you'), None)
    game_info = {
        'key': game.key, 'played_at': game.played_at.strftime('%Y-%m-%d %H:%M'),
        'map': (m['mapname'].removeprefix('rm_') if m else replay.map_name),
        'ladder': LADDERS.get(m['leaderboard_id'], str(m['leaderboard_id'])) if m else 'unranked',
        'mode': replay.game_mode if replay else None,
        'duration': fmt_time(replay.duration_seconds if replay else m['duration']),
        'patch': m['patch'] if m else replay.build,
        'you': me['name'] if me else None, 'your_team': me_team,
        'result': None if winning_team is None or me_team is None else ('win' if me_team == winning_team else 'loss'),
        'sources': sources,
    }
    if replay:
        gm = game_map_for(replay)
        game_info['map_objects'] = {'settlements': len(gm.settlements), 'relics': len(gm.relics), 'gold_mines': len(gm.gold),
                                    'fish': len(gm.fish), 'starting_ships': gm.starting_ships}
    if me and 'aomstats' in me:
        a = me['aomstats']
        if 'rating_before' in a and 'rating_after' in a:
            game_info['rating_change'] = f'{a["rating_before"]} -> {a["rating_after"]}'
    report = {'version': REPORT_VERSION, 'game': game_info, 'teams': teams, 'players': players}
    if feats:
        report['timeline_windows'] = feats['windows']
        report['team_checkpoints'] = feats['checkpoints']
    return report


def game_signature(game: GameRef) -> str:
    parts = [str(REPORT_VERSION), game.key]
    if game.replay:
        parts.append(f'{game.replay.name}:{game.replay.stat().st_mtime_ns}')
    pg = data_dir() / 'postgame' / (game.replay_hash or '-') / 'stats.json'
    if pg.exists():
        parts.append(str(pg.stat().st_mtime_ns))
    if game.match:  # names removed under aomstats' terms must leave cached reports too
        parts.append(f'{len(game.match["players"])}:{sum(bool(r.get("alias")) for r in game.match["players"])}')
    return '|'.join(parts)


def read_cache(path: Path, signature: str) -> dict | None:
    """A cached JSON result, if it was saved with this signature."""
    if path.exists():
        try:
            cached = json.loads(path.read_text(encoding='utf-8'))
        except ValueError:  # cut short by a crash, or by another process writing it: build it again
            return None
        if cached.pop('_signature', None) == signature:
            return cached
    return None


def cached_json(path: Path, signature: str, build) -> dict:
    """The cached result at `path`, or a new one from `build()`, saved for next time."""
    cached = read_cache(path, signature)
    if cached is not None:
        return cached
    result = build()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({**result, '_signature': signature}, ensure_ascii=False), encoding='utf-8')
    return result


def get_report(ref: str | int) -> dict | None:
    """Cached report for a match id / replay hash / replay path."""
    game = ref if isinstance(ref, GameRef) else find_game(ref)
    if game is None:
        return None
    path = data_dir() / 'reports' / f'{game.key.replace(":", "_")}.json'
    return cached_json(path, game_signature(game), lambda: build_report(game))


def replay_games(god: str | None = None) -> list[GameRef]:
    """Games with replays, newest first (games against AI left out), only those you played `god` in when given."""
    return [g for g in all_games() if g.replay and (not god or any(
        p['kind'] == 'you' and god_key(p['god']) == god_key(god) for p in get_report(g)['players']))]
