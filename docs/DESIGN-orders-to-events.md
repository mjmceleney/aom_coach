# From orders to events

A replay records orders, not outcomes. These modules work out what the orders led to. Each states its evidence in its
docstring; this page shows how they fit together and which choices are still uncertain.

| Question | Module | Evidence |
|---|---|---|
| Which orders were taken back? | `cancels.py` | Cancel commands, which name a queue item by number |
| When did units and techs finish? | `training.py` | Each building's queue, in click order |
| When did buildings finish? | `construction.py` | Build points and builders, using the wiki's formula |
| Which buildings went, and how? | `losses.py` | Delete commands, reused ids, rebuilds on a spot, enemy orders |
| How many villagers did auto-queue make? | `villagers.py` | Auto-queue clicks, with the training model's busy spans |

`Replay.orders_for` gives a player's commands without cancelled orders. Anything about what was really trained,
researched or paid for uses it. `commands_for` stays complete, for evidence that a building existed and for `player_orders`,
which marks cancelled orders.

## Cancels

Train orders do not carry a queue item's number, so a cancel is matched by estimate. The highest number seen so far gives
a rough clock, and a building's cancels go highest number first, each to the nearest earlier click.

- A queue cancelled whole is matched exactly. A lone cancel among clicks about a second apart is a guess: it takes the
  newest, which was wrong for a cancelled middle tech in a test game. The count stays right.
- Where auto-queue is used, research counts as cancelled only if clicked again. A cancel right after a research click is
  often the auto-queued villager in progress, because research waits for it. This misses some real cancels, which is
  better than erasing an age-up that happened: 4 of 10 age-ups were wrong without this rule.

## Lost in the queue

An order still queued when its building was lost is refunded, so `Replay.cancelled` holds these too
(`Replay.lost_in_queue`). That needs the losses, which need the training and construction estimates, which need the
cancels. So it runs twice: once with only the real cancels, to find the losses and which queued items finished after
them, and, if any did, again without those orders. The second pass does not look for more lost orders: removing an
order given before its building fell barely moves the losses.

A lost town center also makes no auto-queued villagers from its loss until its owner next names it, which allows for
one rebuilt on its settlement under the same id. "Lost" uses the estimated loss time, so a building that really fell
earlier, as player 4's docks on Anatolia probably did, keeps some of its queue.

## Buildings

`deleted` comes first because it is a direct order. It can name a foundation that no other order names, because ids rise
as things are created: the next higher id to be named shows when the foundation was made at the latest.

A delete within half the estimated build time reads "cancelled while still a foundation". Later ones read "cancelled or
deleted", because the command is the same either way.

`unfinished` comes next. Any production order naming the building (train, research, auto-queue, even one later
cancelled) proves it was finished, so it is checked first and has no false negatives. Without one, the builders are
followed: a builder leaves when it gets an order more than 50 tiles away that is not shift-queued, and joins or comes
back with an order on the spot. If all left with over half the build points to do, it was abandoned. Both limits come
from 20 replays, taking the 629 buildings that later produced something as known to be finished:

| Leaves when sent beyond | Left before | Finished buildings flagged | Others flagged |
|---|---|---|---|
| any distance | finished | 45 | 1,265 |
| 30 tiles | half built | 2 | 98 |
| 50 tiles | half built | 0 | 58 |
| 80 tiles | half built | 0 | 14 |

Nearer orders are often to the next foundation of a row, and those builders still finished the first. Most of the 58
are walls, which the loss list leaves out.

## Finish times

Builders are counted as they are sent to the spot and never as leaving. Tracking departures gave worse estimates, because
shift-queued orders look like leaving before it happens. So estimates err early for a crew pulled away, and every builder
counts as the culture's villager, because which unit is building is unknown.

The test is the auto-queue option's click on a new town center. It is a fair clock only if that option fires on
completion, which fits the data but was not timed by hand.

## Villagers

Each town center's clicks alternate on and off, starting from off. While on, villagers train one at a time, around
whatever the training model says the building was doing. It runs after that model, so research does not wait for the
villager in progress here, which is up to one villager's time.

Counts include replacements, and population cap and food are invisible, so a late count is the most it could have been.
It is checked on 6 players with post-game peaks, and against units lost for 48 ranked players, which shows long games
running high. A town center with very few villagers by 6 minutes gets a note, because a misread click looks the same as
auto-queue being off.

## Uncertain choices, for feedback

1. **Fast forward.** It seems to compress a replay's clock, and nothing found in the file records it, so single-player
   games played that way would read as faster than they were. Multiplayer games are unaffected.
2. **Buildings still count as standing from the order, not the estimated finish.** Moving this to the finish time would be
   more accurate for defenses but touches much of `battlefield.py`, so it was left alone.
3. **The 0.5 foundation share and 30-second delete link** were chosen from small samples: 92 town centers and 6 known
   deletes.
5. **Unfinished buildings are only checked against finished ones.** No replay shows a building known to be abandoned
   except Giza's, so the 58 flags are not confirmed one by one. The shift-queue bit is read from how orders bunch, not
   from a test game with known shift-clicks.
4. **Villager counts are not capped.** A cap needs living population, which needs deaths, so a late count stays an upper
   limit. Spending includes these villagers too, so late spending can run high by the same amount.
