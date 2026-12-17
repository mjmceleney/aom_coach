# Design: economy review (villager allocation and resources on hand)

Status: **implemented** in `gathering.py` (`economy_review` tool, `economy` flags in `game_digest`), 2026-11-10. Where the
build changed the plan, the section says so; results are under Calibration.

Replays hold orders, never the game state, so no tool can say what a player had banked. This design estimates it: where each
villager was gathering, what that brought in, and how it compares with what the player spent. The goal is not exact numbers.
It is to show when the economy did not match what the player was spending on, and whether a recommended action was
affordable.

Resources are not interchangeable, and the estimate must respect that:

- **Gold runs out.** Mines are finite, and late in a game gold is scarce.
- **Food changes source.** Hunting, berries and herding run out around late Classical or early Heroic, and players move to
  farms. Farms gather more slowly and cost wood to build, so food and wood are both tight at once.
- **Each resource needs its own villagers.** Spending that leans on one resource needs villagers moved onto it. A large wood
  spend with little food spent, when most villagers were on food, points to a poor allocation or banked food.

## What the replay gives

1. **Gather orders name what is gathered.** A task order on a tree, mine, hunt, berry bush or herd names that object, and
   every such object is on the starting map (`Replay.world`) with its kind and `initialresource` amount (a medium gold mine
   holds 3,000, a Savannah tree 200, a zebra 250). On Savannah, 78 of player 1's 494 task orders named a map
   resource; on Nile Shallows, 125 of 611.
2. **Orders on buildings give farms and drop sites.** Orders naming something made in the game (56 and 128 in the same two
   games) carry its exact position, and `losses._link` already matches those to build orders. A villager sent to a farm is on
   food.
3. **Each order lists the selected unit ids.** `battlefield.py` already decides which units are villagers.
4. **Rally points.** A task order whose selection is a town center sets where its new villagers go.
5. **Gather rates.** `economy.py` has each culture's villager rate per source with the player's upgrades at each moment,
   including the walk to a drop-off.
6. **Spending.** The cost of what was queued, per resource, per 3-minute window, already net of cancels and of queues lost
   with their building.
7. **Market trades.** Each trade's resource and amount is in the replay.

## What it cannot see

- **Villager deaths and garrisoning.** This is the largest gap, and it pushes income up exactly in raided games.
- **Gathering with no order.** Villagers who finish a farm farm it, and those who finish a drop site gather nearby; villagers
  move to the next tree or mine by themselves when one runs out.
- **Idle time, walking distance, travel to a far mine.**
- **Tribute.** Not in the replay (post-game stats only).

So income is reported as a **range with an upper bound**, and windows where the economy was raided are marked.

## The model

### 1. Villager roster

Each player's villagers are the starting villagers (owned entities on the starting map) plus those trained, from the existing
training estimates. A trained villager has no id until an order names it, so until then it follows its town center's rally
point, or counts as **unassigned**.

Norse dwarves and other villager types with their own rates (dwarves on gold) keep their own type.

Civilians the estimate must count (see the third calibration check): starting units from the civilization's
`startingunits`, villagers auto-queued and trained by hand, fishing ships, Ox Carts and caravans, and villagers created by
techs (`CreateUnit` effects, such as Thor's dwarf for each armory tech).

**Caps.** The game data gives each unit's `buildlimit`: 100 for every villager type except the Atlantean villager (50),
50 fishing ships, 60 caravans. Auto-queue makes nothing while the player is at the cap, so the estimate stops there too.
Alive is not known (deaths are not visible), so the cap applies to `made − estimated deaths`; with no death estimate it
still stops a player making more than 100 villagers plus however many they lost. Dwarves have no `buildlimit` of their
own but count towards the Norse cap of 100, however they were made (from the user). The one way over it: a villager
created by a tech (Thor's dwarf per armory tech) still arrives when the player is already at the cap. Those villagers count
towards the cap like any other, so the player makes no more until they are back under 100.

### 2. Each villager's job

A villager's job is the resource of the **last order that told it what to gather**:

| Order | Job |
|---|---|
| Names a tree, mine, hunt, berries or herd | that resource and source (e.g. food from hunt) |
| Names the player's farm | food from farm |
| Builds a farm | building, then food from farm once it is finished (`construction.finish_times`) |
| Builds a drop site | building, then the nearest map resource that drop site accepts |
| Builds anything else | building, then unassigned (villagers go idle after a house) |
| Names the player's town center or a tower (garrison) | not gathering until its next order |
| Moves to a point on the ground | keeps its job if the point is within a short distance of that resource, otherwise unassigned |
| Attacks something | not gathering until its next order |

**Decided:** a click on the ground within 4 tiles of a resource is a gather order on it. Such clicks land spread out, not on
the resource's exact position, so they are moves the villager then gathers from, not hidden gather orders.

Found while building it:

- **Which units are villagers.** A unit is a villager once an order sends it to gather (a resource, a farm, or the ground
  near one) or to build a farm, **and** at least half of all its orders gather or build. Without the second rule, scouts
  and cavalry sent onto a hunt became "villagers", and their army moves counted as idle villagers. Every order counts
  for this, even those after play stops being judged (see below), so where judging stops cannot change who is a villager.
- **Norse soldiers build.** Norse gatherers build only farms, houses and ox cart buildings (`construction.villager_builds`
  reads each culture's villager build action). An order to build anything else is no evidence of a villager, and a unit
  given one is a soldier. Counted as economic orders, they made Norse infantry into "villagers" that stood unassigned
  between buildings: in a 3v3 Alfheim game player 2's 9 idle villagers at 6:00-9:00 were infantry, and 10 of
  their 13 likely dead villagers at 15:00. Only a mixed selection of gatherers and infantry given a build order could make
  a gatherer read as a soldier. On Anatolia, player 3's wood estimate went from 26,619-42,065 to 36,122-59,203 against
  36,909 gathered: the low bound, which the bank uses, now matches, as the villagers the soldiers stood in for are back at
  the rally point.
- **Pulled from a raid.** A villager sent off a site during an attack on it (raid_response.py, `pulled_until`) and left
  without a job counts as `pulled_from_raid` until the raid ends (the later of the raiders' arrival and their last order
  there), not as unassigned: that is the right play. Afterwards it counts as unassigned again (from the user). Each
  window shows one moment, its middle, so this changes a flag only when that moment falls inside a raid.
- **End of judged play.** Everything here stops at `analysis.end_of_play`: the player's resignation, or, for the winners,
  when the game was decided (a losing player's resignation within 4 minutes of the end, `analysis.decided_at`). Players
  ease off once it is decided, so food banked after that is not a habit to fix (from the user).
- **Rally points** come from town centers only. A barracks' rally point is for its army.
- **Villagers no order names.** The civilian estimate can be above the villagers the orders track. Early on those are
  new villagers at the rally point; late in the game they are mostly villagers that died without their slot being reused.
  Without a town center rally point on a resource, they count as `no_orders_seen`, gather nothing, and are left out of
  the idle-villager flag.
- Fishing ships gather fish at their own rate with the player's upgrades (`fish` in `economy.SOURCES`).

### 3. Deaths (partly visible)

Entity ids are `(reuse counter << SLOT_BITS) | slot`, and the game reuses a slot only after its occupant is gone
(`losses.py`). If a newer id appears in a villager's slot, that villager was gone by then. This should catch some raid
losses, not all, since it depends on new things being created and named.

During windows when `vulnerability` shows an attack on a site, villagers last sent there are counted as **at risk**: the
upper bound keeps them, the lower bound drops them.

### 4. Income

For each window and resource: villagers on each source × that source's rate with the player's upgrades. Low and high bounds
come from:

- the walk to a drop-off, half to double the assumed round trip (`economy.WALK_RANGE`);
- villagers at risk in raided windows, as above;
- **an idle share**, a constant tuned against post-game stats (see Calibration).

Starting resources are added once. Market trades move resources between types as ordered.

### 5. Estimated bank

```
bank(resource, t) = starting + income so far − spent so far ± market trades
```

Shown as a range. A large positive bank means the player banked it, **or** villagers died unseen; the review must say both.

**Changed in the build:** a bank whose high bound goes **negative** is evidence, not just an unreliable window. What was
spent had to be gathered (or traded for, or sent as tribute), so the shortfall is added to that window's income, shown as
`of_which_inferred_from_spending`, and the bank starts the next window from zero. This replaced the plan to cap the
villager estimate (the cap at 100 now does that job). It moved the calibration from 27 to 31 of 36 totals within 20% (32 after later fixes), and
it covers caravan gold, which is not modelled directly. The `allocation_vs_spending` flag ignores a resource in a window
where its income had to be inferred, since its gatherers existed but the orders do not show them.

### 6. Resource pools

From the starting map, the gold, hunt, berries and herds nearest each base (`mapdata.GameMap.nearest_home`), with their
amounts. Each villager's gathering is charged to the pool it was sent to, which gives a **projected run-out time** at the
current rate. Trees are left out: they rarely run out, though the walk grows.

### 7. Food phase and the farm switch

A player's food phase in each window is the share of food villagers on farms. The switch is the window where it passes half.
Around it, the review counts the wood the farms cost (75 each on Nile Shallows, from the game data) against the villagers on
wood.

## Outputs

A new tool, `economy_review(game, player)`:

- per window: villagers on food (by source), wood and gold, unassigned and at risk; estimated income range; spending; bank
  range;
- resource pools near the player's base with projected run-out times;
- when the food switch to farms happened, and the wood it took;
- flags (below), and `assumptions`.

`game_digest` gets the flags only. `coaching_guide` gets a step saying to check affordability with this tool before
recommending a purchase, and how to word the uncertainty.

### Flags

| Flag | Fires when | Suggestion it supports |
|---|---|---|
| `allocation_vs_spending` | one resource's share of spending is well above its share of gatherers while another's is well below, for two windows running | move about N villagers from one resource to the other |
| `gold_running_out` | the projected run-out of the player's nearest gold is within 5 minutes and no other mine has been ordered | claim more gold early: an expansion, a market, gold-light units |
| `farm_switch_squeeze` | hunt and berries near the base are projected empty while under half of food villagers farm, or the switch window spends more wood than the wood villagers brought in | start farms earlier and put more villagers on wood ahead of it |
| `unassigned_villagers` | over 20% of villagers have no known job for a window (the likely dead left out) | queue idle villagers, set a rally point on a resource |
| `banked_resources` | the lower bound of the bank stays above 600 of a resource for a whole window | spend it: production, upgrades |

The thresholds (2 windows, 5 minutes, 20%, 600) are first guesses kept from the draft; the allocation gap is 20 points of
share. Flagged windows in a row are merged into one entry. Fishing ships count as food gatherers in the shares, and the
farm switch squeeze is not raised for a player with 5 or more fishing ships. To tune as games come in.

## Calibration

Post-game Economy tab totals (food, wood and gold gathered, in `data/postgame/<hash>/stats.json`) are the only real
numbers. For each player in those games, compare the estimated total gathered per resource with the real total, then tune
the idle share and the walk assumption.

- Nile Shallows, 6 players, 22:28, all four tabs.
- Anatolia, 6 players, 32:03, Economy and Military tabs, and the Timeline civilian units graph.

Target: within ±20% of the real total for most players.

### First check: spending against real gathering

Before any income model, the existing spending estimate was compared with the real totals gathered (food + wood + gold):

| Game | Player | Gathered | Spent (estimate) | Ratio |
|---|---|---|---|---|
| Anatolia | player 1 | 76,437 | 84,412 | 1.10 |
| Anatolia | player 2 | 41,614 | 39,420 | 0.95 |
| Anatolia | player 3 | 86,561 | 79,633 | 0.92 |
| Anatolia | player 4 | 75,456 | 80,630 | 1.07 |
| Anatolia | player 5 | 73,755 | 78,746 | 1.07 |
| Anatolia | player 6 | 98,959 | 79,328 | 0.80 |
| Nile Shallows | player 1 | 32,020 | 18,581 | 0.58 |
| Nile Shallows | player 2 | 58,231 | 52,074 | 0.89 |
| Nile Shallows | player 3 | 57,518 | 38,013 | 0.66 |
| Nile Shallows | player 4 | 18,473 | 18,993 | 1.03 |
| Nile Shallows | player 5 | 29,222 | 32,345 | 1.11 |
| Nile Shallows | player 6 | 35,946 | 36,390 | 1.01 |

Five of twelve players are estimated to have spent more than they gathered, by up to 11%. Starting resources cover only a
little of that, so **the spending estimate itself runs high** for them, most likely from auto-queued villagers counted as
made when population cap or food stopped them (estimated villagers made is well above the villager peak for several
players, e.g. Anatolia's player 3, 268 made against a peak of 166, though some of that is replacements). Others spent far less than
they gathered (Nile Shallows' players 1 at 0.58 and 3 at 0.66): banked resources, or spending the estimate misses.

### Second check: villagers made against peak and losses

Villagers alive at the end are at most the peak, so for a team:
`villagers made ≤ sum of villager peaks + villagers lost − starting villagers`. Villagers lost are the enemy team's
"villagers killed" (Military tab).

| Game | Team | Made (estimate) | Peaks | Lost | Most possible (before starting villagers) | Estimate over by at least |
|---|---|---|---|---|---|---|
| Anatolia | players 1, 3, 5 (won) | 582 | 421 | 70 | 491 | 91 (19%) |
| Anatolia | players 2, 4, 6 (lost) | 544 | 301 | 146 | 447 | 97 (22%) |
| Nile Shallows | players 1, 3, 5 (won) | 187 | 173 | 4 | 177 | 10 (6%) |
| Nile Shallows | players 2, 4, 6 (lost) | 229 | 195 | 31 | 226 | 3 (1%) |

This check uses "Villager Peak", which the third check shows does not match the civilian graph (it is too high for two
players), so it is only a rough bound; the graph replaces it where available. The real gap is larger by the starting
villagers. The estimate runs high in all four teams, and much more in the longer
game (32 minutes against 22), as expected if auto-queue keeps "making" villagers at the population cap. This is a target
for the villager estimate: no team may come out above this bound, and the excess should be taken off late windows first.

Losses were large on the losing Anatolia team: 146 villagers against a combined peak of 301. Income there will be
overestimated badly unless deaths are modelled, so this game is the test case for the death estimate.

### Third check: civilians alive over time (Anatolia)

The Timeline tab's "Civilian Units" graph gives each player's count through the game. It was read off the screenshot by
line colour (about ±3, gaps where lines overlap) and saved in `stats.json` as `timeline_civilian_units`. Against the
estimate of civilians made so far.

The graph counts **all civilians**, not only villagers, so the estimate has to as well:

- **starting units**, which are not on the replay's starting map (they spawn when the game starts) and come from the
  civilization's `startingunits` (`favor.starting_units`): 3 villagers and an Ox Cart for Norse, 3 villagers for Japanese,
  4 for Greek;
- **villagers**, auto-queued (`villagers.auto_queued`) and trained by hand (already in `villagers_made_per_window`);
- **fishing ships**, counted when first sent to fish (`battlefield.fishing`), since auto-queued ones are not in training;
- **Ox Carts and caravans** trained;
- **free villagers from techs** (`CreateUnit` effects): Thor's armory techs each create a dwarf (`ThorDwarfSpawn`), 8 for
  player 3 in this game. Not yet added below.

| Minute | 3 | 6 | 9 | 12 | 15 | 18 | 24 | 30 |
|---|---|---|---|---|---|---|---|---|
| Player 4, graph / estimate | 19 / 16 | 34 / 27 | 45 / 42 | 50 / 49 | 59 / 59 | 56 / 74 | 92 / 126 | – / 173 |
| Player 5, graph / estimate | 17 / 16 | 35 / 27 | 47 / 40 | 66 / 58 | 76 / 72 | 101 / 97 | 124 / 157 | 138 / 219 |
| Player 6, graph / estimate | 14 / 14 | – / 21 | 40 / 40 | 62 / 65 | – / 96 | 99 / 124 | 112 / 190 | – / 253 |

At 9 and 12 minutes the estimate is within 8 of the graph for every player (within 4 in 8 of the 12 readings), and at 3 minutes
within 3. At 6 minutes it is 5 to 12 low for all four players whose line is visible (to look into: an estimate that finishes units too late, or a
reading error). After that, made runs ahead of alive: deaths, plus auto-queue counted at the population cap. By 30
minutes the gap is 50 to 150 per player. This matches the first two checks.

Unexplained: player 3's Economy tab villager peak is 166, but the graph never goes above about 125 (the 8 free dwarves are
in both); player 1's peak is 110 against about 103. Both are above the 100-villager cap. **The graph is trusted over
"Villager Peak"**, which is not used for calibration.

**Use in the model:** the civilian roster is the base of every income number, so it is fixed first against this graph:
count starting units, fishing ships, carts and caravans and free villagers from techs, then stop auto-queue at the
population cap. What is left between made and alive is deaths, which the Military tab's villagers killed bounds for each
team. Only then is income worth calibrating.

This changes the design: the bank is income minus spending, so **errors on both sides add up**. Calibration has to tune
the spending side too, at least the auto-queued villagers (now held at the cap, and costed as the civilian estimate makes
them). End-of-game totals cannot show when in the game the estimate drifts, so per-window results stay ranges.

### Results of the implementation

With the cap, the death estimate and the changes above, the civilian estimate matches the Anatolia graph within 8 for
every player at 3, 9 and 12 minutes (a test). Late in the game it stays close for most players: player 6 at 112 against
112 at 24 minutes, player 3 at 121 against 123 at 30.

Estimated gathering for the 12 players (food, wood and gold, 36 totals) against the post-game Economy tab:

| Step | Inside the range | Within 20% of it | Real / range midpoint (median) |
|---|---|---|---|
| Model as above, with Atlantean villagers fixed (below) and army units no longer counted as villagers | 15 | 26 | – |
| Rally points from town centers only | 16 | 27 | 1.18 |
| Spending shortfalls counted as income | 20 | 31 | 1.02 |
| Auto-queued villagers take the type of the click in effect (below) | 19 | 30 | 1.02 |
| Each villager type has its own auto-queue toggle; with two on, they take turns (below) | 20 | 32 | 1.00 |

(The first version, before those fixes, was not scored, but it had Nile Shallows' player 1's food at 1.5 to 5.3k against 14.4k.)

The idle share was left at 15%: 5% and 25% only moved the low bound (the second made more totals "inside" by widening
it), not the midpoint's fit. A test fails if fewer than 31 of the 36 are within 20%.

The 4 misses, and what may explain them:

- Player 3 (Shennong) on Nile Shallows, gold, 30% low: few of their orders name a mine.
- Player 4 (Set) on Nile Shallows, wood high (0.8k real against 2.3 to 4.8k): small amounts.
- Players 2 (Odin) and 5 (Demeter) on Anatolia, gold 20 to 30% high: likely villagers that died at the mines
  without the replay showing it.

Also found: **auto-queue has one toggle per villager type** (from the user). A town center with two types on (Norse
gatherers and dwarves, Chinese villagers and Kuafu) makes one of each in turn, indefinitely. The code had read every
click on a town center as one on/off toggle and labelled all its villagers with the type of its last click, so
player 1 on Savannah had 24 auto-queued "dwarves", paid in gold, and a dwarf click while gatherers were on
read as switching auto-queue off. Now `villagers.auto_queued` tracks each type's toggle, makes villagers while any is on,
and alternates between those on. On Savannah that gives 25 gatherers and 2 dwarves; on Nile Shallows, player 3's Kuafu and villager
queues now run together (28 Kuafu and 100 villagers), which brought their food and wood into range.

Also found: **Atlantean villagers have no drop-off walk** (`LogicalTypeGatherNoDropsite`, carry capacity 1). The economy
math had applied one to every villager, putting Atlantean gather rates at a quarter to a third of the real ones in every
tool that values gathering. Fixed in `economy.py`.

## Decided

1. **Ground moves:** within 4 tiles of a resource is a gather order (see the villager job table).
2. **Bank numbers or bands:** numbers with a range in the tool; written reviews describe them as estimates, in bands where
   that reads better ("enough for about 6 Hirdmen").
3. **Thresholds:** the draft's guesses, to tune.

## Known gaps

- **Trade and resource trickles** (caravans, relics) are not modelled; spending shortfalls cover them in the bank, but not
  in the villager allocation.
- **Players whose orders rarely name a resource** (player 3's gold on Nile Shallows) leave most of their income to be inferred from
  spending.
- **Villagers that die unseen** still gather in the estimate. The Military tab's villagers killed bounds each team's
  losses, but it is not yet used, since the replay cannot say which villagers died.
- **Hunt decay, travel to far mines and lost farms** are not modelled.
- **Mines shared with other players** run out only by the player's own mining: each player's estimate is built alone.

## Gold mines run out (2026-12-07)

Every mine is on the starting map with its gold (large 6,000, medium 3,000, small 1,500). Mines within 14 map units of
each other (a villager's line of sight; the game files hold no search radius, that is in tactics files we do not read)
form one pool, since miners who empty one move on to the next by themselves. Each minute, the gold estimate is shared
among the pools in proportion to the villagers whose orders tie them to one (`Gathering.miners_at`: a mine named by an
order, a ground click near it, or the mine nearest a mining camp they built), and a pool gives no more than it has left,
separately for the low and high bound. Miners on an empty pool bring in nothing until their next order. Gold from
miners no order ties to a mine (at the rally point) is not capped.

Against post-game gold gathered (12 players, 2 games), the mean error of the range midpoint fell from 20.3% to 15.7%
(median 11.3% to 11.8%). The 32-minute game's two big overestimates came down: player 2 (Odin) from +64% to +3%,
player 5 (Demeter) from +63% to +43%. Player 4 (Freyr) went from +8% to +25%: their mined gold fell, and
counted spending (26.0k gold against 19.9k really gathered) filled the gap as income inferred from spending, which rose
from 0.7k to 10.0k. Counted spending runs high for most players: the post-game favorite unit count is 4 to 48% below the
units the train orders count. Whether the game records orders it refuses (unaffordable, or past the queue limit) is
still to be tested.

## Likely dead villagers

Replays do not record deaths, and late in a lost game many villagers showed as unassigned: on Anatolia, 38 of the
player's villagers at 27 minutes. The post-game Civilian Units graph showed 113 civilians alive then against an
estimate of 113, so the count was right and the unassigned ones were not extra idle villagers: they had most likely
died and been replaced by auto-queue.

So a villager whose job is unassigned and who is never given another order counts as `likely_dead` from the moment it
became unassigned. It shows under that name in each window's `villagers`, is left out of the `unassigned_villagers`
flag and its cost, and gathers nothing, as before. Some of them did stand idle to the end; the replay cannot tell which.

It still counts as a tracked villager, so no replacement is put to work at the rally point in its place. Putting one
there is the more literal reading, but it fitted post-game resources gathered slightly worse (31 of 36 totals within
20% of the range, against 32).


## Enemy villagers at a raid target

`vulnerability` uses the same rebuild for each enemy, to say what a missed raid would have found. `Gathering.working_at`
counts a player's villagers whose current job is gathering within 25 tiles of one of a site's buildings, by what they
gather.

For each missed raid window (a free army group of 10 or more units, an undefended enemy site within reach):

- the target is the site in reach with the most villagers after a discount for distance, then the most buildings;
- `villagers_there_est` is the most villagers gathering there at any minute of the window;
- `their_income_per_min_est` is those villagers at the owner's average income per gatherer then;
- windows are ranked by villagers, discounted for distance, times how long the window stayed open.

**Distance.** A raid far from the army costs the walk there and back, time the army could spend elsewhere, and leaves
its own base open meanwhile. So villagers count in full next to the army and fall in a straight line to nothing at
the edge of reach (a 150-unit walk): 10 villagers a 75-unit walk away count as 5. The falloff is a judgement. The walk
is the route on the map (terrain.py, docs/DESIGN-map.md) around cliffs, deep water, forests, mines, buildings and the
target team's walls; sites more than 150 away in a straight line are not searched.

**Length of exposure.** A site left open for a long time is a chance that scouting should have found, or that a
small raiding force would have paid for, even if the army never came near. `open_stretches` lists every stretch in
which an enemy site stood open with enough villagers gathering, wherever the team's army was, ranked by villagers
times minutes open. The digest keeps stretches of 5 minutes or more, counted from 6:00 (before that nobody has a
raiding force), and says for how many of those minutes the player's own army was in reach.

**What counts as open** (`Battlefield.open_to_raid`): the site is not defended (no armed tower or fortress covering
half its value, fewer than 5 army units of its team within 40 tiles) and it is not walled off from where the raid
would set out.

- **Walls.** A site counts as walled off when its team's walls close every land route to it from where the raid would
  set out: the free army for a missed raid (no route within reach), the player's base for a long-open stretch. Walls
  that only make the walk longer leave it open, at the longer walk. The raider's own team's walls have gates. Gates in
  the target team's walls, and wall pieces broken without an order naming them, are not known.
- **Town centers.** Villagers within arrow range of one of their team's finished town centers are not counted as raid
  targets (`_exposed`): it shoots for them and they can shelter in it. This holds until the raider reaches the Mythic
  Age, when an army can take a town center on. So farms around a town center stop reading as a raid before then,
  while a gold mine or wood line out of its range still does.
- **A viable path.** For a long-open stretch, `path` is the land route from the player's base at the stretch's start,
  in seconds at the player's median army speed. With no land route at all (water too deep to wade, or cliffs, in
  between) the site counts for half (`PATH_UNSEEN`), and the row says only boats could get there. Shallows can be
  waded, so on Nile Shallows every site is a walk away; before routes, the shallows read as water and those sites
  counted half.

**In the digest.** The flag `raids_not_taken` keeps the windows where the player's own army was the free one and
the site had 5 or more villagers. It gives `minutes_with_a_raid_open` out of the minutes sampled (from 3:00 on), which
shows how often a raid was available, and the best 3 windows, then `open_longest`, the 3 best long stretches. It has
no cost: what a raid would have won is the
enemy's loss, not resources the player lost.

Limits: the count comes from the enemy's orders, so villagers who died unseen or were moved without an order are
still counted, and villagers gathering further than 25 tiles from any building (a distant gold mine) belong to no
site. It costs one economy rebuild per enemy, about 1.4 seconds on a 31-minute 3v3, in `vulnerability` and in a
fresh digest.

## Per-TC rally locking, finite food pools, Hero Citizens, shift-queueing and housing cap (2026-12-15)

- **Per-TC spawn-locked rallies:** `villagers.auto_queued_with_buildings` preserves the town center id for each
  auto-queued villager, and `Gathering._jobs` records rally points per town center (including expansion TCs seen in
  auto-queue or villager training). Each villager locks onto its own TC's rally `Job` at spawn time (falling back to
  the latest global TC rally at spawn time if that TC had none yet), so changing a rally point later never teleports
  already-spawned untracked villagers onto a new resource.
- **Finite food pools:** `Gathering._resource_pools` generalizes gold-mine depletion to all four finite map resources
  (`gold` within 14 map units; `hunt`, `herd` and `berries` within 20 map units). Both tracked villagers and
  spawn-locked rally villagers draw from their pool and stop generating income once it empties.
- **Atlantean Hero Citizens:** `Valor` casts targeting a villager id (and manual Atlantean `UNIT_COMMAND` villager
  promotions) promote that villager into `VillagerAtlanteanHero` in `_rates()`, applying Hero Citizen base rates and
  `TheftOfFire`, and manual promotions are costed in `spending()`.
- **Shift-queued builds and tasks:** `c.queued` `BUILD` and `TASK` orders chain after an active `'building'` job's
  estimated finish time instead of overwriting it at click time.
- **Housing pop-cap bound:** `_roster()` tracks population cap from starting buildings and non-cancelled
  `populationcapaddition` builds (houses, manors, town centers) and holds non-free villagers when civilian population
  alone would exceed the cap.
- **Inferred-income reconciliation:** when `of_which_inferred_from_spending` adds income on one resource, up to that
  amount is offset against untracked rally income on other resources with positive banks in the same window to avoid
  double-counting untracked villagers.
