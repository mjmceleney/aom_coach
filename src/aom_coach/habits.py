"""Habits across games: how often each digest flag is raised in the player's wins and in their losses.

Built from replays alone: the flags and the result both come from each game's digest. See docs/DESIGN-habits.md."""
from __future__ import annotations

import statistics
from collections import defaultdict

from .analysis import fmt_time, parse_time
from .digest import all_flags, own_digest, priced_flags
from .report import replay_games

GROUPS = ('economy', 'eco_upgrades_vs_lobby')  # flags that hold several flags of their own
FEW_GAMES = 5   # wins or losses under this many say little yet
NOTE = ('How many of the wins, and of the losses, raised each flag of game_digest, with the flags raised more in losses first. '
        'median_cost_est is across the games that raised it. A flag raised as often in wins is a habit that is not deciding '
        'games; one raised mostly in losses is where to look. This shows what goes with losing, not what causes it: check the '
        'flag in a game or two (game_digest) before coaching on it.')


def flags_raised(digest: dict) -> dict[str, int]:
    """Each flag with anything in it -> what its rows are estimated to have cost together (0 where it has no cost)."""
    flags = {}
    for name, value in all_flags(digest).items():
        flags |= {f'{name}.{k}': v for k, v in value.items()} if name in GROUPS else {name: value}
    return {name: sum(row['cost_est'] for row in priced_flags(name, value)) for name, value in flags.items() if value}


def flag_habits(last_n: int | None = None, god: str | None = None, ladder: str = 'any',
                min_duration_min: float | None = None, max_duration_min: float | None = None,
                compare_recent: int | None = None) -> dict:
    """Flags by how often the newest `last_n` games with replays (all of them by default) raised them, wins against losses.
    With `god`, only the games you played that god in. `ladder` ('team', '1v1', 'any') and duration bounds filter games;
    `compare_recent` compares the newest N games against earlier ones."""
    results: dict[str, int] = {'win': 0, 'loss': 0}
    durations: dict[str, list[float]] = {'win': [], 'loss': []}
    raised = defaultdict(lambda: {'win': [], 'loss': []})
    game_records: list[tuple[str, set[str]]] = []
    left_out = 0
    for game in replay_games(god)[:last_n]:
        digest = own_digest(game)
        result = digest['game']['result']
        if 'areas' not in digest or result not in results:
            left_out += 1
            continue
        n_players = len(digest.get('lobby', []))
        if ladder == '1v1' and n_players != 2:
            continue
        if ladder == 'team' and n_players <= 2:
            continue
        dur_s = parse_time(digest['game'].get('duration') or '0:00')
        if min_duration_min is not None and dur_s < min_duration_min * 60:
            continue
        if max_duration_min is not None and dur_s > max_duration_min * 60:
            continue
        results[result] += 1
        durations[result].append(dur_s)
        raised_here = flags_raised(digest)
        game_records.append((result, set(raised_here)))
        for name, cost in raised_here.items():
            raised[name][result].append((digest['game']['key'], cost))
    wins, losses = results['win'], results['loss']
    win_mins = sum(durations['win']) / 60 or 1.0
    loss_mins = sum(durations['loss']) / 60 or 1.0
    rows = []
    for name, by_result in raised.items():
        costs = [cost for games in by_result.values() for _, cost in games if cost]
        rows.append({'flag': name, 'in_wins': f"{len(by_result['win'])}/{wins}", 'in_losses': f"{len(by_result['loss'])}/{losses}",
                     'rate_per_10m_wins': round(len(by_result['win']) / win_mins * 10, 2) if wins else 0.0,
                     'rate_per_10m_losses': round(len(by_result['loss']) / loss_mins * 10, 2) if losses else 0.0,
                     'median_cost_est': round(statistics.median(costs)) if costs else None,
                     'losses_with_it': [key for key, _ in by_result['loss']],
                     '_more_in_losses': len(by_result['loss']) / (losses or 1) - len(by_result['win']) / (wins or 1)})
    rows.sort(key=lambda row: -row.pop('_more_in_losses'))
    out: dict = {'god': god, 'ladder': ladder, 'wins': wins, 'losses': losses, 'games_left_out': left_out,
                 'median_duration_wins': fmt_time(statistics.median(durations['win'])) if durations['win'] else None,
                 'median_duration_losses': fmt_time(statistics.median(durations['loss'])) if durations['loss'] else None,
                 'flags': rows, 'note': NOTE}
    if durations['win'] and durations['loss']:
        diff = abs(statistics.median(durations['win']) - statistics.median(durations['loss']))
        if diff >= 300:
            out['duration_warning'] = (f'Median win ({out["median_duration_wins"]}) and loss ({out["median_duration_losses"]}) '
                                       'durations differ by 5+ min: check rate_per_10m_wins vs rate_per_10m_losses.')
    if compare_recent and len(game_records) > compare_recent:
        recent, earlier = game_records[:compare_recent], game_records[compare_recent:]
        shifts = []
        for row in rows[:8]:
            fname = row['flag']
            r_rate = sum(fname in fs for _, fs in recent) / len(recent)
            e_rate = sum(fname in fs for _, fs in earlier) / len(earlier)
            shifts.append({'flag': fname, 'recent_rate': round(r_rate, 2), 'earlier_rate': round(e_rate, 2),
                           'change': round(r_rate - e_rate, 2)})
        out['recent_vs_earlier'] = {'recent_games': len(recent), 'earlier_games': len(earlier), 'flags': shifts}
    if min(wins, losses) < FEW_GAMES:
        out['few_games'] = f'Under {FEW_GAMES} wins or losses with replays: treat these as hints until there are more.'
    return out
