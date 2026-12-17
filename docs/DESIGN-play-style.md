# Play style

`play_style` (`play_style.py`) describes how the player plays, so a guide can match gods and plans to it. It answers
"what kind of player am I?" where `flag_habits` answers "what mistakes do I repeat?" and `replay_benchmarks` answers
"are my timings where they should be?".

It uses replays alone, read from each game's cached report, so it needs no aomstats data.

## What it measures

Each player in each game with a replay gives one value per metric (`style_metrics`):

| Metric | Meaning |
|---|---|
| the `replay_benchmarks` metrics | age-up clicks, first military unit, villagers, military population and spending by fixed times |
| `army_share_<class>_pct` | share of military population trained in each class: infantry, archer, cavalry, siege, myth, hero, ship |
| `orders_near_enemy_pct`, `orders_near_enemy_by_12m_pct` | share of orders aimed near an enemy base, over the game and before 12 minutes |
| `town_centers_by_15m` | town centers ordered by 15 minutes (games that lasted that long) |
| `god_power_casts_per_10m` | god power casts per 10 minutes played |
| `tribute_sent` | resources tributed to allies |
| `orders_per_min` | orders a minute |

Army classes come from the report's `army_pop_trained_by_class`: heroes, myth units and ships by their category, other
military units by unit type in the order siege, archer, cavalry, infantry. Mounted archers count as archers, since
range decides more of what counters them than being mounted. Fishing ships are left out. Shares are of population, not
unit count, so a cheap unit trained in large numbers does not outweigh a few that take more population.

## How it compares

The values are grouped as in `replay_benchmarks` (`metric_values`, shared by both): the player's own in wins and losses,
and the other players in the same games by result. The other players were matched against the player, so they are a
reference at the player's level. With `god`, the player's own values come only from games with that god, while the
other players' come from all the games, as in `replay_benchmarks`.

For each metric the player gets (optionally filtered by `god`, `ladder` `'team'`/`'1v1'`/`'any'`, `map_type` `'any'`/`'land'`/`'water'`, and `last_n`, with `compare_recent` to highlight recent shifts):

- medians: `you`, `you_in_wins`, `you_in_losses`, `winners`, `losers` and `others` (winners and losers together);
- `percentile`: the share of the other players below the player's median, ties counted as half. For a time, a low
  percentile is earlier.

## Tendencies

A metric becomes a tendency when the player's median is in the top or bottom third of the other players (percentile
at least 67 or at most 33), with at least 3 of the player's games and 10 other players behind it. Each metric has
words for both sides in `TENDENCIES` ("early to Classical", "infantry-heavy army"). Having little siege or few ships
is not a tendency, since most players train neither. Tendencies are sorted by how far the percentile is from 50.

A tendency is a description, not a verdict: an infantry-heavy army is neither good nor bad by itself. Whether it works
for the player shows in `you_in_wins` against `you_in_losses`, and the coaching guide asks for that comparison.

## Limits

- Few replays. With 20 games, a percentile moves a lot when one game changes; treat tendencies as hints, and with
  `god` most gods have too few replays to give any.
- Orders, not outcomes. Orders near enemy bases show intent to raid or attack, not success. Units count as trained
  when their building's queue would have finished them, and deaths are unknown.
- The thresholds (thirds, 3 games, 10 players) are judgement calls, set to keep the list short. `TOP_THIRD`,
  `BOTTOM_THIRD`, `FEW_YOURS` and `FEW_OTHERS` hold them.
- Naval play is only counted as an army share. `map_type='water'` or `'land'` filters games by whether the map has usable water, while `naval_review` covers per-game water play.
