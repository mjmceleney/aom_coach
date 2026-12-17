"""How the player plays, from replays alone: timings, army mix, aggression, expansion, god power use and team support,
each set against the other players in their games, with the tendencies that stand out. See docs/DESIGN-play-style.md."""
from __future__ import annotations

import statistics

from .analysis import parse_time
from .replay_benchmarks import metric_values, player_metrics, show

ARMY_CLASSES = ('infantry', 'archer', 'cavalry', 'siege', 'myth', 'hero', 'ship')
EARLY_WINDOWS = 4               # the 3-minute windows up to 12 minutes
EXPANSION_BY_S = 15 * 60
TOP_THIRD, BOTTOM_THIRD = 67, 33
FEW_YOURS, FEW_OTHERS = 3, 10   # fewer of your games, or other players, than this give no tendency
# metric -> (words when you are in the top third of the other players, words when in the bottom third)
TENDENCIES = {
    'classical_clicked_at': ('late to Classical', 'early to Classical'),
    'heroic_clicked_at': ('late to Heroic', 'early to Heroic'),
    'mythic_clicked_at': ('late to Mythic', 'early to Mythic'),
    'first_military_trained_at': ('late first military unit', 'early first military unit'),
    'military_pop_trained_by_9m': ('big army early (by 9 minutes)', 'small army early (by 9 minutes)'),
    'villagers_made_by_12m': ('many villagers by 12 minutes', 'few villagers by 12 minutes'),
    'resources_spent_by_15m': ('much spent by 15 minutes (a strong economy)', 'little spent by 15 minutes'),
    'orders_near_enemy_pct': ('aggressive: much of your play near enemy bases', 'little of your play near enemy bases'),
    'orders_near_enemy_by_12m_pct': ('early aggression (before 12 minutes)', 'quiet early game (before 12 minutes)'),
    'town_centers_by_15m': ('early expansion (town centers by 15 minutes)', 'few town centers by 15 minutes'),
    'god_power_casts_per_10m': ('frequent god power use', 'sparing god power use'),
    'tribute_sent': ('much tribute sent to allies', 'little tribute sent to allies'),
    'orders_per_min': ('many orders a minute', 'few orders a minute'),
    # most players train no siege or ships, so having little of them says nothing
    **{f'army_share_{c}_pct': (f'{c}-heavy army', None if c in ('siege', 'ship') else f'little {c} in your army')
       for c in ARMY_CLASSES},
}
NOTE = ('Your medians (overall, in wins, in losses) against the other players in your games with replays, who are close to '
        'your level. percentile is the share of those players below your median: for a time ("_at"), a low percentile '
        'is earlier. Tendencies list where you sit in their top or bottom third. army_share is of military population '
        'trained (fishing ships left out). orders_near_enemy is the share of orders aimed near an enemy base, a sign of '
        'raids and attacks, not of fights won. These describe how you play, not whether it works: compare you_in_wins '
        'with you_in_losses for that. With few games, treat tendencies as hints.')


def style_metrics(replay: dict, duration_s: int) -> dict[str, float]:
    """One player's play-style numbers from a report's replay features: player_metrics and the ones below."""
    out = player_metrics(replay, duration_s)
    played_s = min(duration_s, parse_time(replay['resigned_at'])) if replay.get('resigned_at') else duration_s
    army = replay['army_pop_trained_by_class']
    if total := sum(army.values()):
        out |= {f'army_share_{c}_pct': 100 * army.get(c, 0) / total for c in ARMY_CLASSES}
    orders, near = replay['orders_per_window'], replay['orders_near_enemy_bases_per_window']
    if sum(orders):
        out['orders_near_enemy_pct'] = 100 * sum(near) / sum(orders)
    if sum(orders[:EARLY_WINDOWS]):
        out['orders_near_enemy_by_12m_pct'] = 100 * sum(near[:EARLY_WINDOWS]) / sum(orders[:EARLY_WINDOWS])
    if played_s >= EXPANSION_BY_S:
        out['town_centers_by_15m'] = sum(parse_time(t) <= EXPANSION_BY_S for t in replay['town_centers_ordered_at'])
    out['god_power_casts_per_10m'] = 600 * replay['god_powers_cast'] / max(played_s, 1)
    out['tribute_sent'] = sum(sum(sent.values()) for sent in replay['tribute_sent'].values())
    out['orders_per_min'] = replay['orders_per_min']
    return out


def _percentile(value: float, others: list[float]) -> int:
    """Share of `others` below `value`, counting ties as half."""
    return round(100 * sum((o < value) + (o == value) / 2 for o in others) / len(others))


def play_style(last_n: int | None = None, god: str | None = None,
               ladder: str = 'any', map_type: str = 'any', compare_recent: int | None = None) -> dict:
    """Each style metric for you against the other players in your games, and the tendencies that stand out."""
    games, values = metric_values(style_metrics, last_n, god, ladder, map_type)
    metrics, tendencies = {}, []
    for name, by_group in values.items():
        yours = by_group['you_in_wins'] + by_group['you_in_losses']
        others = by_group['winners'] + by_group['losers']
        row = {group: {'median': show(name, statistics.median(found)), 'players': len(found)}
               for group, found in {'you': yours, **by_group, 'others': others}.items() if found}
        if yours and others:
            row['percentile'] = _percentile(statistics.median(yours), others)
            high, low = TENDENCIES.get(name, (None, None))
            words = high if row['percentile'] >= TOP_THIRD else low if row['percentile'] <= BOTTOM_THIRD else None
            if words and len(yours) >= FEW_YOURS and len(others) >= FEW_OTHERS:
                tendencies.append({'tendency': words, 'metric': name, 'you': row['you']['median'],
                                   'others': show(name, statistics.median(others)), 'percentile': row['percentile']})
        metrics[name] = row
    tendencies.sort(key=lambda t: -abs(t['percentile'] - 50))
    your_games = metrics.get('orders_per_min', {}).get('you', {}).get('players', 0)  # every player has this metric
    out = {'games': games, 'god': god, 'ladder': ladder, 'map_type': map_type,
           'your_games': your_games, 'tendencies': tendencies, 'metrics': metrics, 'note': NOTE}
    if compare_recent and your_games > compare_recent:
        _, recent_vals = metric_values(style_metrics, compare_recent, god, ladder, map_type)
        shifts = []
        for name, bg in recent_vals.items():
            ry = bg['you_in_wins'] + bg['you_in_losses']
            oy = values.get(name, {}).get('you_in_wins', []) + values.get(name, {}).get('you_in_losses', [])
            if len(ry) >= 2 and len(oy) > len(ry):
                shifts.append({'metric': name, 'recent': show(name, statistics.median(ry)),
                               'overall': show(name, statistics.median(oy))})
        if shifts:
            out['recent_shifts'] = shifts[:10]
    return out
