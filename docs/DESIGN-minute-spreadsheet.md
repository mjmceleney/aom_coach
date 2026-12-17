# Minute spreadsheet and its calibration

`minute_spreadsheet(game)` (`minutes.py`) writes `data/reports/<game>_minutes.csv`: one row per player for the end of
each full minute, gathering the estimates the other tools make into one table. It is cached beside the CSV
(`<game>_minutes.json`) under the digests' signature, so it is rebuilt when they are: bump `DIGEST_VERSION` after
changing either. `sync` prepares it for the newest 20 games (`prepare.py`). This document covers what each column
comes from and the calibrations that were added after checking the estimates against real numbers.

## Ground truth

Replays hold orders, not game state, so every column is an estimate. Two sources were used to check them:

- **Post-game screen stats** (`data/postgame/<hash>/stats.json`, 2 games, 12 players): resources gathered per
  resource including favor, villager peak, largest army, villagers killed and buildings razed. One game also has the
  Timeline tab's civilian units every 3 minutes, and the other the real age-up times.
- **aomstats** (ranked games, 17 with replays): each player's units lost, units killed and buildings razed at the end
  of the game. `library.match_counters(replay)` gives them by player id, matching players by profile id.

Two games is thin. More post-game screenshots, the Timeline tab's graphs most of all, would show which of these
calibrations hold.

## Columns

| Column | Source |
|---|---|
| `age`, `techs_researched` | Research finish times from `training.py`'s queue simulation. |
| `food`, `wood`, `gold` | `gathering.py`'s bank, blended with spending (below). |
| `favor` | `favor.py`'s balance. Blank for Chinese. |
| `villagers`, `villagers_on_*`, `fishing_ships` | `gathering.py`'s civilians and their jobs. |
| `income_*`, `spent_*` | That minute's income (blended) and spending. |
| `army` | `strength.army_size`. |
| `military_rating`, `team_military_rating` | `strength.strength_timeline` every minute. |
| `buildings: X` | Battlefield buildings finished and not yet lost. |
| `units created: X` | Units trained, all villagers made, and auto-queued soldiers (below). |

## Calibrations

### Army size (shared: military rating in the spreadsheet and the digest)

**Before:** an army was the combat units trained in the 6 minutes before a moment. Against the post-game largest
army it was off by 39 units on average, and often 2 to 4 times too high. It also missed auto-queued armies completely.

**Now:** every order names the units it moves, so a unit ordered both before and after a moment was alive then.
`army_size` counts those, plus units trained in the 3 minutes before that no order had named yet (at the rally point).
The fight math keeps the unit types trained in the last 6 minutes (or the soldier types auto-queued), scaled to that
size.

**Result:** off by 14 units on average. The weak spot is players who leave units idle: one player peaked at 21 against
a real 45.

Rejected alternatives:
- Counting only units seen alive: off by 16.
- Adding units trained in the last 6 minutes rather than 3: off by 15.5.

### Auto-queued soldiers in `units created` (spreadsheet only)

Army units first ordered beyond the units trained are counted as auto-queued. Each one goes to a soldier type
switched on at that time, taking turns among the types on, and to the last type clicked when none are on. Each
auto-queue click switches its type on or off. One player who auto-queued everything comes out at 78 of their most
common unit, against the post-game "favorite unit" count of 67.

### Favor never below zero (shared: favor_review, god power review, spreadsheet)

The favor income estimate is low for most cultures: for example, 75 against 716 gathered, and Norse combat favor.
For 4 of 12 players, spending was above estimated income, so the balance went negative and stayed wrong after that.
Favor spent beyond the balance is now counted as income (`of_which_inferred_from_spending` in favor_review's
timeline), which economy_review already does for food, wood and gold. favor_review's "goes negative" advice became
advice naming how much income was inferred.

### Villager deaths from aomstats (shared: economy_review, digest, spreadsheet; ranked games only)

The replay shows some villager deaths (an entity slot taken by a newer id). aomstats' units lost counts every unit
lost, so units lost minus every other unit the player made is the fewest villagers they can have lost. "Every other
unit made" is the larger of non-villager units trained and non-villager unit ids named by orders, plus starting
non-villager units. Deaths beyond those seen are added:
- at the enemy attacks on the player's sites,
- weighted by how many of the player's villagers worked there times how long the attack lasted,
- by attackers when no villagers worked at any attacked site, and evenly over the game when there were no attacks.

`tasks_at` takes the missing villagers evenly from every resource, so income and the bank drop too.

**Result:** in the one game with a civilian timeline, one heavily raided player's error dropped from 23.7 to 18.9
villagers. Their real count fell to 35 while the old estimate showed 102. The other 5 players were unchanged, because
their floor was below the deaths already seen. Most of the remaining error is timing: the attack orders put the big
raids later than the real drop. The floor only binds when a player lost many more units than they made army.

### Buildings razed from aomstats (shared: vulnerability, digest, spreadsheet; ranked games only)

For each team, aomstats gives the buildings its enemies razed. `losses._match_razed` makes the uncertain confidence
levels agree with it:
- While gone + likely is below the count, the most-attacked "possible" losses become likely (and stop standing).
- While gone + likely is above it, the least-attacked "likely" losses become possible (and keep standing).

"gone" (hard evidence) and "deleted" or "unfinished" (not razed) are left alone. When even promoting every possible
loss falls short, the spreadsheet's notes say how many razed buildings the orders cannot place. These are mostly
houses, farms and walls, and they keep counting as standing. In heavy-loss teams the orders find about half to
three quarters of the razed count.

### Resources blended with spending (spreadsheet only)

Per resource, the gathering estimate was off by a median 14% (mean 28%) from the real total gathered, and spending
alone by 15% (mean 26%). Averaging the two cut the mean to 23%. In the spreadsheet, income is halfway between the
estimate and that minute's spending, so the bank is the starting resources plus half the estimated drift. Against the
real end-of-game bank (real gathered minus spending), the mean error dropped from 3,963 to 3,323. economy_review keeps
its own ranges.

## Tried and dropped

- **aomstats' economic score as a stand-in for resources gathered:** its ratio to the real total ranged from 0.26 to
  0.54.
- **Starting pre-queued age-ups once the estimated bank covers them:** worse for 3 of 6 players and better for none.
  The bank estimate is too noisy at those moments.
