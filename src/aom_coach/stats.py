"""Cross-game statistics: your own trends (from your aomstats matches) and population
benchmarks (from the aomstats weekly data files)."""
from __future__ import annotations

import csv
import gzip
import json
import math
import sqlite3
import statistics
from collections import Counter, defaultdict
from contextlib import closing

from . import aomstats
from .analysis import median_or_none as _median
from .config import Config
from .gamedata import god_key
from .library import LADDERS, canonical_god

LADDER_IDS = {v: k for k, v in LADDERS.items()}
_SCORE_KEYS = {'score_total': 'score_Total', 'score_economic': 'score_Economic', 'score_military': 'score_Military',
               'units_killed': 'stat_UnitsKilled', 'units_lost': 'stat_UnitsLost',
               'buildings_razed': 'stat_BuildingsRazed'}


def _duration_bucket(s: int) -> str:
    m = s / 60
    return '<15 min' if m < 15 else '15-25 min' if m < 25 else '25-35 min' if m < 35 else '35+ min'


# --- your matches -----------------------------------------------------------------------------

def my_rows(ladder: str = 'team', last_n: int | None = None, god: str | None = None) -> list[dict]:
    """One flat row per match: your stats plus team context. With `god`, only the matches you played that god in."""
    cfg = Config.load()
    lb = LADDER_IDS.get(ladder)
    out = []
    for m in aomstats.MatchStore.load().matches.values():
        if lb is not None and m['leaderboard_id'] != lb:
            continue
        me = next((p for p in m['players'] if p['profile_id'] == cfg.profile_id), None)
        if me is None or (god and god_key(me['god']) != god_key(god)):
            continue
        c = me.get('counters') or {}
        mates = [p for p in m['players'] if p['team'] == me['team']]
        foes = [p for p in m['players'] if p['team'] != me['team']]
        team_score = sum((p.get('counters') or {}).get('score_Total') or 0 for p in mates)
        avg = lambda ps: statistics.mean(p['old_elo'] for p in ps) if ps and all(p.get('old_elo') for p in ps) else None
        row = {'match_id': m['match_id'], 'completiontime': m['completiontime'], 'map': m['mapname'].removeprefix('rm_'),
               'god': canonical_god(me['god']),
               # minor gods are known only for replay-enhanced matches; there, a missing one is an age not reached
               **{age: canonical_god(me.get(age)) or ('not reached' if me.get('replay_enhanced') else None)
                  for age in ('classical_god', 'heroic_god', 'mythic_god')},
               'enemy_gods': sorted({canonical_god(p['god']) for p in foes}),
               'win': bool(me['win']),
               'duration_min': round(m['duration'] / 60, 1), 'duration_bucket': _duration_bucket(m['duration']),
               'team_size': f'{len(mates)}v{len(foes)}', 'eapm': me.get('eapm'),
               'rating_before': me.get('old_elo'),
               'team_rating_minus_opponents': round(avg(mates) - avg(foes)) if avg(mates) and avg(foes) else None,
               'share_of_team_score': round(c['score_Total'] / team_score, 2) if team_score and c.get('score_Total') is not None else None}
        row.update({k: c.get(v) for k, v in _SCORE_KEYS.items()})
        if row['units_killed'] is not None and row['units_lost']:
            row['kill_loss_ratio'] = round(row['units_killed'] / row['units_lost'], 2)
        out.append(row)
    out.sort(key=lambda r: -r['completiontime'])
    return out[:last_n] if last_n else out


_AVG_FIELDS = ('duration_min', 'score_total', 'score_economic', 'score_military', 'units_killed', 'units_lost',
               'kill_loss_ratio', 'buildings_razed', 'eapm', 'share_of_team_score', 'team_rating_minus_opponents')


def my_trends(group_by: str = 'god', ladder: str = 'team', last_n: int | None = None, min_games: int = 2,
              god: str | None = None) -> dict:
    rows = my_rows(ladder, last_n, god)
    groups = defaultdict(list)
    for r in rows:
        for key in (r['enemy_gods'] if group_by == 'enemy_god' else [r.get(group_by)]):
            groups['unknown' if key is None or key == '' else key].append(r)
    table = []
    for k, rs in groups.items():
        if len(rs) < min_games:
            continue
        wins = sum(r['win'] for r in rs)
        table.append({group_by: k, 'games': len(rs), 'wins': wins, 'win_pct': round(100 * wins / len(rs)),
                      'median_score': _median(r['score_total'] for r in rs),
                      'median_kill_loss_ratio': _median(r.get('kill_loss_ratio') for r in rs),
                      'median_duration_min': _median(r['duration_min'] for r in rs)})
    table.sort(key=lambda t: (-t['games'], -t['win_pct']))
    wins = sum(r['win'] for r in rows)
    out = {'source': aomstats.CREDIT, 'ladder': ladder, 'god': god, 'games': len(rows), 'wins': wins,
           'win_pct': round(100 * wins / len(rows)) if rows else None, 'group_by': group_by, 'groups': table}
    if group_by == 'enemy_god':
        out['note'] = 'A game counts once under each god on the enemy team, so the groups add up to more than the games.'
    return out


def wins_vs_losses(ladder: str = 'team', last_n: int | None = None, god: str | None = None) -> dict:
    rows = my_rows(ladder, last_n, god)
    res = {'source': aomstats.CREDIT, 'ladder': ladder, 'god': god, 'games': len(rows)}
    for label, rs in (('wins', [r for r in rows if r['win']]), ('losses', [r for r in rows if not r['win']])):
        res[label] = {'games': len(rs), **{f'median_{f}': _median(r.get(f) for r in rs) for f in _AVG_FIELDS}}
    return res


# --- population benchmarks ------------------------------------------------------------------

_COLUMNS = ('match_id', 'ladder', 'rating', 'god', 'win', 'map', 'duration_min', 'classical_god', 'heroic_god', 'mythic_god',
            'eapm', 'patch', *_SCORE_KEYS)


def _population_db() -> sqlite3.Connection:
    """Everyone's ranked games from the weekly files, one row per player, in a SQLite file that is rebuilt when the
    files change. A question reads only the rows it needs: all of them in memory take over 400 MB."""
    d = aomstats.stats_dir()
    files = sorted(p for p in d.glob('20*.csv.gz'))
    manifest = json.loads((d / 'manifest.json').read_text()) if (d / 'manifest.json').exists() else {}
    key = json.dumps([(p.name, manifest.get(p.name, {}).get('checksum')) for p in files])
    db = sqlite3.connect(d / 'benchmark_cache.sqlite')
    db.row_factory = sqlite3.Row
    db.execute('CREATE TABLE IF NOT EXISTS built_from (key)')
    built_from = db.execute('SELECT key FROM built_from').fetchone()
    if built_from and built_from['key'] == key:
        return db
    db.execute('DROP TABLE IF EXISTS players')
    db.execute(f'CREATE TABLE players ({", ".join(_COLUMNS)})')
    for p in files:
        with gzip.open(p, 'rt', encoding='utf-8', newline='') as f:
            db.executemany(f'INSERT INTO players VALUES ({", ".join("?" * len(_COLUMNS))})', _population_rows(f))
    db.execute('CREATE INDEX players_by_rating ON players (ladder, rating)')
    db.execute('DELETE FROM built_from')
    db.execute('INSERT INTO built_from VALUES (?)', (key,))
    db.commit()
    return db


def _population_rows(weekly_file):
    """One weekly file's ranked players with a rating, as rows of _COLUMNS."""
    for r in csv.DictReader(weekly_file):
        if r['leaderboard_id'] not in ('1', '2') or not r['old_elo']:
            continue
        c = json.loads(r['counters']) if r['counters'].startswith('{"mapID') else {}
        yield (r['match_id'], LADDERS[int(r['leaderboard_id'])], int(float(r['old_elo'])), r['god'], r['win'] == 'True',
               r['mapname'].removeprefix('rm_'), float(r['duration']) / 60, r['classical_god'] or None,
               r['heroic_god'] or None, r['mythic_god'] or None, float(r['eapm']) if r['eapm'] else None, r['patch'],
               *(c.get(v) for v in _SCORE_KEYS.values()))


def _population(ladder: str, rating_min: int | None, rating_max: int | None, map: str | None) -> list[dict]:
    """The players on a ladder, within a rating band and on a map where those are given."""
    where = {'ladder = ?': ladder, 'rating >= ?': rating_min, 'rating <= ?': rating_max,
             'map = ?': map and map.lower().removeprefix('rm_')}
    where = {condition: value for condition, value in where.items() if value is not None}
    with closing(_population_db()) as db:
        return [dict(r) for r in db.execute(f'SELECT * FROM players WHERE {" AND ".join(where)}', list(where.values()))]


def current_rating(ladder: str = 'team') -> int | None:
    rows = my_rows(ladder, 1)
    m = rows[0] if rows else None
    if not m:
        return None
    store = aomstats.MatchStore.load().matches[str(m['match_id'])]
    me = next(p for p in store['players'] if p['profile_id'] == Config.load().profile_id)
    return me.get('elo')


def benchmarks(ladder: str = 'team', rating_min: int | None = None, rating_max: int | None = None,
               god: str | None = None, map: str | None = None, min_games: int = 30) -> dict:
    """Population stats for a rating band (default: your current rating ±75)."""
    if rating_min is None and rating_max is None and (r := current_rating(ladder)):
        rating_min, rating_max = r - 75, r + 75
    rows = _population(ladder, rating_min, rating_max, map)
    if god:
        god_rows = [r for r in rows if god_key(r['god']) == god_key(god)]
    res = {'source': aomstats.CREDIT, 'ladder': ladder, 'rating_band': [rating_min, rating_max], 'map': map,
           'matches': len({r['match_id'] for r in rows}), 'player_rows': len(rows),
           'patches': sorted({r['patch'] for r in rows}),
           'median_duration_min': _median(r['duration_min'] for r in rows)}
    sel = god_rows if god else rows
    for label, rs in (('winners', [r for r in sel if r['win']]), ('losers', [r for r in sel if not r['win']])):
        res[f'{label}{"_" + god.lower() if god else ""}'] = {
            'n': len(rs), **{f'median_{k}': _median(r.get(k) for r in rs)
                             for k in ('eapm', 'score_total', 'score_economic', 'score_military',
                                       'units_killed', 'units_lost', 'buildings_razed')}}
    by_god = defaultdict(lambda: [0, 0])
    for r in rows:
        by_god[canonical_god(r['god'])][0] += r['win']
        by_god[canonical_god(r['god'])][1] += 1
    gods = sorted(({'god': g, 'games': n, 'win_pct': round(100 * w / n, 1)} for g, (w, n) in by_god.items()
                   if n >= min_games), key=lambda x: (-x['win_pct'], x['god']))
    res['god_win_rates'] = gods
    if god:
        known = [r for r in god_rows if r['eapm'] is not None]  # minor gods are only known for replay-enhanced rows
        for age in ('classical_god', 'heroic_god', 'mythic_god'):
            res[f'{god_key(god)}_{age}_picks'] = _pick_stats(known, age)
        res['note'] = ('Picks are compared only among games that reached that age, so early losses do not make '
                       'later picks look strong. length_adjusted_win_pct reweights each pick to the same mix of game '
                       'lengths. Treat picks whose 95% intervals overlap as indistinguishable. These are still '
                       'correlations: stronger players may favor some picks.')
    return res


def _wilson(wins: int, n: int, z: float = 1.96) -> list[float]:
    """95% confidence interval for a win rate, in percent."""
    p = wins / n
    centre = (p + z * z / (2 * n)) / (1 + z * z / n)
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / (1 + z * z / n)
    return [round(100 * (centre - half), 1), round(100 * (centre + half), 1)]


def _pick_stats(rows: list[dict], age: str, min_games: int = 5) -> dict:
    reached = [r for r in rows if r[age]]
    if not reached:
        return {'games': len(rows), 'reached': 0, 'picks': []}
    buckets = Counter(_duration_bucket(r['duration_min'] * 60) for r in reached)
    by_pick = defaultdict(list)
    for r in reached:
        by_pick[canonical_god(r[age])].append(r)
    picks = []
    for pick, rs in by_pick.items():
        if len(rs) < min_games:
            continue
        wins = sum(r['win'] for r in rs)
        # direct standardization: this pick's win rate per game-length bucket, weighted by all picks' bucket mix
        per_bucket = defaultdict(list)
        for r in rs:
            per_bucket[_duration_bucket(r['duration_min'] * 60)].append(r['win'])
        usable = {b: ws for b, ws in per_bucket.items() if len(ws) >= min_games}
        weight = sum(buckets[b] for b in usable)
        adjusted = (sum(buckets[b] * statistics.mean(ws) for b, ws in usable.items()) / weight) if weight else None
        picks.append({'pick': pick, 'games': len(rs), 'pick_pct': round(100 * len(rs) / len(reached)),
                      'win_pct': round(100 * wins / len(rs), 1), 'win_pct_95ci': _wilson(wins, len(rs)),
                      'length_adjusted_win_pct': round(100 * adjusted, 1) if adjusted is not None else None})
    return {'games': len(rows), 'reached': len(reached), 'reached_pct': round(100 * len(reached) / len(rows)),
            'win_pct_when_not_reached': (round(100 * statistics.mean(r['win'] for r in rows if not r[age]), 1)
                                         if len(reached) < len(rows) else None),
            'picks': sorted(picks, key=lambda x: -x['games'])}
