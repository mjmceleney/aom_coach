# Design: naval review

`naval_review(game)` (`naval.py`) answers "who held the water, and what did it cost?". Like everything else here, it
works from orders, so it knows what was trained and where boats were sent, not what sank.

## Finding water

The replay's terrain has a water map, one byte per 2-unit tile (see `FORMAT.md`). `mapdata.tiles_from_shore` gives each
point's distance in tiles out to sea (positive) or inland (negative), worked out once per replay. Shallows count as water,
and nothing in the replay says which water land units can walk through.

`Places` now names any point on water "the water nearest X's home base", where before only points near fish were.

## Finding boats

Orders name units by id, not type, so boats are inferred:

- **Fishing ships:** units sent to gather a fish. This is exact, and includes those made by auto-queue. They no longer
  count as army anywhere: on Anatolia, player 1 had 41. Army movements there did not change, and `vulnerability`
  gained one raid opportunity.
- **Other boats:** for a player who built a dock, units sent at least 3 tiles out to sea (`OFFSHORE_TILES`) and never
  more than 15 tiles inland (`INLAND_TILES`), minus villagers. Warships still count as army.

The dock rule keeps land armies out on maps with shallows. On Nile Shallows, players with no dock and no ships sent up to
71 units mostly onto water. The inland rule removes land units sent onto water once: on Anatolia, 18 each for players
4 and 5 had also been sent 40+ tiles inland.

Buildings are left out: a task order naming a dock sets its rally point, which would make the dock a boat.

Boats are undercounted. On Anatolia, player 4 trained 34 warships and 13 are found, at any distance from 1 to 3 tiles,
because the others were never sent out to sea. Their 6 last ships, ordered at 14:18-14:20, were never given an order:
enemies were ordered onto their docks from 14:30, so they were likely lost in the queue or at the dock. So the review
takes ship counts and strength from train orders, and uses the boats found only for fleet movements.

Ships still queued when their dock was lost are refunded and not counted (see `training.lost_in_queue`), by the dock's
estimated loss time. That time often comes from the last attack order, so it can be late: player 4's last 6
ships finish before their docks' estimated losses and still count.

## What it reports

- Per player: docks, with when each was likely lost (`losses.py`); warships trained by type and the first one; fishing
  ships trained and sent to fish; naval techs (a tech's domain from `gods._domains`); fleet movements, the biggest
  group of 3+ boats each minute by place.
- Fish nearest each team's home bases.
- Every 3 minutes: warships trained by each team, fishing ships sent to fish by then, and `navy_strength`, the fight math
  on each team's warships trained in the 6 minutes before against the other's. The whole team counts rather than a
  third, since few players train ships.

## Limits

- Ships lost are not known, so a navy after a big fight is overstated, and an old fleet drops out after 6 minutes.
- The fight math has no terrain, so towers and docks firing on ships, and ships attacking the shore, are not in it.
- Fish food is not estimated: the data gives each fish 10 food, which looks wrong, and fishing trips are not modelled.
