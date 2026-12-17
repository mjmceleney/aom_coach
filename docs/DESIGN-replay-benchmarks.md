# Benchmarks from replays

`replay_benchmarks` (`replay_benchmarks.py`) gives the player timings to compare against that come from replays
alone. A replay holds every player's orders, so each game with a replay is also a record of what its other players did.
Those players were matched against the player, so they are close to the player's level without any rating data.

This is the replay-only counterpart of `benchmarks`, which reads aomstats' weekly files. aomstats has far more games
but only end-of-game totals; replays have few games but everything by minute.

## What it reports

Each player in each game with a replay gives one value per metric, read from the cached game report:

| Metric | From the report |
|---|---|
| `classical_clicked_at`, `heroic_clicked_at`, `mythic_clicked_at` | when the age-up was clicked |
| `first_military_trained_at` | when their first military unit finished training |
| `villagers_made_by_6m`, `_9m`, `_12m`, `_15m` | villagers made, summed over the 3-minute windows |
| `military_pop_trained_by_9m`, `_15m` | population of military units trained |
| `resources_spent_by_9m`, `_15m` | cost of everything queued |

Values are grouped four ways and the median of each group is shown with how many players it is over:

- `winners`, `losers`: the other players, by whether their team won;
- `you_in_wins`, `you_in_losses`: the player's own games.

With `god`, `ladder` (`'team'`/`'1v1'`/`'any'`), or `map_type` (`'any'`/`'land'`/`'water'`), the player's own groups are filtered accordingly (while `winners` and `losers` stay across all games when filtering by `god`, since other players are compared as a level to reach and filtering them to one god would leave too few to say anything).

## Rules

- Games against AI are never included, and a game with no known result is skipped.
- A "by minute M" metric leaves out games shorter than M minutes and players who had resigned by then: their totals
  stopped growing for a reason other than how they played.
- An age never clicked, or no military unit trained, leaves that player out of that metric.

## Limits

- Sample size. With few replays, a difference of a few seconds or villagers between winners and losers is noisy. `players` on each median is there to judge it.
- Ages are click times. A pre-queued age-up is clicked minutes before it starts, so these run early for players who
  pre-queue.
- Villagers made is the auto-queue estimate: reliable early, an upper bound later.
- Individual maps and minor gods are pooled (filtering is by `god`, `ladder`, and `map_type`). Splitting further needs many more games.
- Winners and losers differ for many reasons; this shows what went with winning, not what caused it.
