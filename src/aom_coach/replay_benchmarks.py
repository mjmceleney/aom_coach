"""Benchmarks from replays alone: what the other players in the player's games did by fixed times, winners against
losers, next to the player's own numbers. See docs/DESIGN-replay-benchmarks.md."""
from __future__ import annotations

import statistics

from .analysis import fmt_time, parse_time
from .gamedata import god_key
from .report import get_report, replay_games

WINDOW_MIN = 3                  # the reports' timeline windows
VILLAGER_MINUTES = (6, 9, 12, 15)
MILITARY_MINUTES = (9, 15)
SPENT_MINUTES = (9, 15)
GROUPS = ('winners', 'losers', 'you_in_wins', 'you_in_losses')
NOTE = ('Medians across the other players in your games with replays (so close to your level), split by whether their team '
        'won, with your own medians in your wins and losses; players is how many each median is over. Ages are when the '
        'age-up was clicked, which can be minutes before it started if it was pre-queued. Villagers made are estimates from '
        'auto-queue clicks, reliable early. A number by a minute leaves out games shorter than that and players who had '
        'resigned by then. With few games, treat differences as hints.')


def player_metrics(replay: dict, duration_s: int) -> dict[str, float]:
    """One player's numbers from a report's replay features. A metric is left out where it did not happen or cannot be told."""
    out = {f'{pick["age"].lower()}_clicked_at': parse_time(pick['research_started_at'])
           for pick in replay['god_picks'] if pick.get('research_started_at')}
    if replay.get('first_military_trained_at'):
        out['first_military_trained_at'] = parse_time(replay['first_military_trained_at'])
    played_s = min(duration_s, parse_time(replay['resigned_at'])) if replay.get('resigned_at') else duration_s
    for name, key, minutes in (('villagers_made_by', 'villagers_made_per_window', VILLAGER_MINUTES),
                               ('military_pop_trained_by', 'military_pop_trained_per_window', MILITARY_MINUTES),
                               ('resources_spent_by', 'resources_spent_per_window', SPENT_MINUTES)):
        for minute in minutes:
            if played_s >= minute * 60:
                out[f'{name}_{minute}m'] = sum(replay[key][:minute // WINDOW_MIN])
    return out


def metric_values(metrics, last_n: int | None = None, god: str | None = None,
                  ladder: str = 'any', map_type: str = 'any') -> tuple[int, dict[str, dict[str, list[float]]]]:
    """`metrics(replay_features, duration_s)` for every player in the newest `last_n` games with replays (all by default),
    as metric -> group (GROUPS) -> values, with how many games they come from. With `god`, your own values come only from
    the games you played that god in; the other players' come from all the games."""
    values: dict[str, dict[str, list[float]]] = {}
    games = 0
    for game in replay_games()[:last_n]:
        rep = get_report(game)
        n_players = len(rep['players'])
        if ladder == '1v1' and n_players != 2:
            continue
        if ladder == 'team' and n_players <= 2:
            continue
        is_water = any((p.get('replay') or {}).get('naval') for p in rep['players'])
        if map_type == 'water' and not is_water:
            continue
        if map_type == 'land' and is_water:
            continue
        won = {t['team']: t.get('result') == 'won' for t in rep['teams'] if t.get('result') in ('won', 'lost')}
        if not won:
            continue
        games += 1
        for p in rep['players']:
            if not p.get('replay') or p['team'] not in won:
                continue
            if p['kind'] == 'you' and god and god_key(p['god'] or '') != god_key(god):
                continue
            group = ('you_in_wins', 'you_in_losses') if p['kind'] == 'you' else ('winners', 'losers')
            for name, value in metrics(p['replay'], parse_time(rep['game']['duration'])).items():
                values.setdefault(name, {g: [] for g in GROUPS})[group[not won[p['team']]]].append(value)
    return games, values


def show(name: str, value: float):
    return fmt_time(value) if name.endswith('_at') else round(value)


def replay_benchmarks(last_n: int | None = None, god: str | None = None,
                      ladder: str = 'any', map_type: str = 'any') -> dict:
    """Medians of `player_metrics` by GROUPS (see metric_values)."""
    games, values = metric_values(player_metrics, last_n, god, ladder, map_type)
    return {'games': games, 'god': god, 'ladder': ladder, 'map_type': map_type,
            'metrics': {name: {group: {'median': show(name, statistics.median(found)), 'players': len(found)}
                               for group, found in by_group.items() if found} for name, by_group in values.items()},
            'note': NOTE}
