# Trade: caravans and the gold they bring in

## Why

Gold near the base runs out in long games, and in team games caravans trading with an ally's town center are the main way
to keep gold coming. Before this, caravans were only counted as civilians. Their gold showed up in the economy review as
`of_which_inferred_from_spending`, mixed with tribute and villagers the orders miss. Nothing told a player that they
traded too little, too late, or on a route that had been cut.

## What the replay shows

Checked on every replay in the archive with caravans (13 games):

- **Caravans trained**: train orders, timed by the building queue (`training.py`). Each item names the building that
  trained it, which is the market.
- **Routes**: in every human team game, players set the market's rally point onto a town center: a task order with the
  market selected that targets a town center (their own or an ally's). Caravans trained there go and trade on their own,
  and no later order names them. Only games against the AI send caravans by direct orders.
- **Caravan ids**: no order names a caravan that is just trading, so its id, and therefore its death, cannot be seen.
- **Markets**: the market's id is often not linked to a position, because orders seldom target a market. Its position is
  then the player's market built most recently before the rally order. Entity id order does not settle it: in Anatolia
  it dated a market before either of the player's markets was ordered.

## Model

A **route** starts at a rally order on a market that targets a town center of the player's team. Every caravan finished
at that market while that rally stands joins it. A caravan stays on the route until:

- the town center at its far end is lost (`lost_at`, from `losses.py`), or
- its owner's play ends.

The rally only steers new caravans. Changing it does not move caravans already trading.

**Gold per trip** is 0.8 gold per tile of straight-line distance from the market to the town center, and 10% more when
the town center belongs to an ally (confirmed by the player). Both come from the game data's `protoaction Trade`: `rate`
for `AbstractTownCenter` (0.8) and `modifyamount` (0.1). A tile is 2 map units (`mapdata.TILE`). The trip is capped at
the caravan's gold `carrycapacity`. Techs that change the trade work rate (Lightning General, blessings) and caravan
speed (Coinage +20%, Dark Water) are applied from the player's research.

```
trip gold = rate × d / TILE × (1 + modifyamount at an ally's town center)
```

**Gold per second** for one caravan is gold per trip over the round trip:

```
gold/s = trip gold / (2 × d × path / speed) = rate × ally × speed / (2 × TILE × path)
```

For a Greek caravan (speed 3.8) that is about 36 gold a minute at the player's own town center and 40 at an ally's, at
the middle estimate; Coinage raises both by 20%.

`path` is how much longer the walk is than the straight line: 1.0 for the high estimate, 1.5 for the low one. Gold
counts from when the caravan first reaches the town center (`d × path / speed` after it is trained).

**Distance cancels out.** Under this formula a long route earns no more per second than a short one. It only takes
longer to start and gives raiders more road to hit. So the review advises on how many caravans, how early, and whether
the far end is safe, never on making a route longer. Trading with an ally pays 10% more, which is worth it only while
their town center is safer than the player's own.

### Check against this game

In a 3v3 Anatolia game, player 6 trained 13 caravans from 18:33 to 22:49. Coinage held the market's queue
from 19:31 to 22:13, and the first trip takes about a minute. Their route ran to player 2's home town center, which
fell at 26:54.

| Window | Caravans trading (middle) | Trade gold, model | Gold the economy review could not explain before |
|---|---|---|---|
| 18:00-21:00 | 0 | 30-150 | 2,640 |
| 21:00-24:00 | 10 | 970-1,630 | 3,720 |
| 24:00-27:00 | 13 | 1,560-2,350 | 1,060 (gold spending fell, so the bank rose instead) |

Trade explains under half of the unexplained gold in 21:00-24:00, and 18:00-21:00 shows 2,640 with almost no caravans
trading. So other gold is missing from the rebuild there, perhaps from Hephaestus's Plenty Vault (cast at 18:54) or from
queued units that were never afforded. That is a gap in the economy rebuild, not in the trade formula.

An earlier draft read the rate as per map unit, which doubled every figure and seemed to fit 21:00-24:00. The player
confirmed per tile with the ally bonus, and the data's `modifyamount` of 0.1 matches it.

## Where it shows up

- **`trade(game, player)`** (new tool, `trade.py`): every player's caravans, routes (market base → whose town center),
  caravans trading per 3-minute window, estimated trade gold as a range, and when each route was cut. Also the player's
  flags and advice.
- **`economy_review`**: trade gold joins income as the `trade` source, so the bank estimate and
  `of_which_inferred_from_spending` stop treating it as unexplained.
- **Economy flags** (and so `game_digest` and `flag_habits`):
  - `gold_without_trade`: gold near the base was running out (the `gold_running_out` window), and fewer than
    `MIN_CARAVANS` caravans were trading within `TRADE_GRACE_S` of it. Priced at what `REFERENCE_CARAVANS` caravans
    would have brought in from then to the end, less what they cost.
  - `trade_route_cut`: a route's town center was lost, and no new rally order on that market followed within
    `TRADE_GRACE_S`. Priced at the gold its caravans stopped bringing in, to the end (the most it could be: some
    caravans may have died with the town center).
- **`game_digest`** gains `trade`: caravans and estimated trade gold for every player, for comparing the lobby.

## Not modelled

- Caravan deaths. Without their ids, a caravan counts until its route is cut, so later trade gold is the most it could
  have been.
- Caravans sent by direct orders (AI games). They count as trained with no route seen.
- A minimum trip distance, if Retold has one: it is not in the data.
- Silk Road's ally share, and Chinese and Aztec trade differences beyond their caravans' own data.
