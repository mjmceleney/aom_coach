# Raid response and rally points

Two parts of the review, both from orders the tools already parse:

1. **Raid response** (`raid_response.py`, raiding and defending): when an enemy army reached one of the player's
   economic sites, how fast the player reacted by pulling villagers, ringing the town bell or sending the army, and
   when the villagers went back to work.
2. **Rally points** (`digest.rally_far_from_fights`, economy and production): where each military building sent its
   new units, against where the player's army was fighting.

## What the replays show (checked on the 13 multiplayer replays, 2026-11-20)

- **Town bell (type 34)** names one town center. Bells come in pairs 3-60 seconds apart: the first rings it, the second
  sounds the all-clear. Like auto-queue (type 66), on and off have identical bytes, so the state comes from counting.
  59 bells in 13 games; one player rang 8, all after 22:00. Not yet confirmed in a test game.
- **Ungarrison (type 14)** names a town center, tower, fortress or other building, or a unit (a transport). It is how
  garrisoned villagers come back out without the all-clear.
- **Gather points (type 4)** are always followed by a task order on the same building, and that task order sets the
  rally point (in `gathering.py` for town centers, in `rally_far_from_fights` for military buildings).
- **Unit ids are reused.** An id is an index plus a generation times 2^18, and the index is used again after a unit
  dies. So "the newest id named" does not date when a unit was made, and a unit's wait at its rally point before its
  first order cannot be measured. Measured that way, every player's median wait came out at 380-450 s late in the
  game, which is not real. So the rally point check uses where the rally point was, not how long units waited.

## 1. Raid response

Each attack on the player's own economic site (`attacks_on`, the same attacks the other raid flags use) with 3+
villagers gathering there is measured.

**Arrival.** The enemy's first order onto the site, plus the raiders' walk: the median distance from where the units in
that order were last sent (within 4 minutes) to the site, at the median speed of the land army the attacker had
trained by then. Their unit types are not in the orders, so a fast raid by a player with a slow army reads as arriving
later than it did. With no earlier position known, arrival is the order itself.

**Response window.** From 10 s before arrival (raiders can be seen coming) to 60 s after the later of arrival and the
raiders' last order on the site. Villagers count from 10 s before arrival.

| Field | What it is |
|---|---|
| `villagers_pulled_at` | first order that takes a villager gathering there off the site: into a building, onto a unit, building something, or gathering more than 25 tiles from the site. Orders that keep them gathering at the site are routine work and do not count. |
| `town_bell_at` | the town bell rung (not the all-clear) on any of the player's town centers. |
| `army_sent_at` | 5+ army units ordered to within 40 tiles of the site. |
| `first_response_s` | seconds from arrival to the earliest of the three (negative: before arrival). None: no response in the window. |
| `back_to_work_at` | after villagers were pulled or the bell rung: the earliest of the all-clear, any ungarrison, or a pulled villager sent to gather again. |

The digest's `raiding_and_defending` area gets `raid_response`: the player's median `first_response_s`, attacks
measured and those with no response, against the median of every other player in the game measured alike.

The flag `slow_raid_response` lists up to 5 attacks (the most villagers first, shown by time) with 5+ villagers
gathering there and no response within 20 s. It has **no `cost_est`**: its gathering stopped is already priced in
`own_economy_hit_with_little_defense` or `small_raids_on_own_economy` for the same attack, and what a slow response
costs (villagers killed) is not visible.

**Coaching use.** The game warns the player when they are attacked (a sound and a flare on the minimap), so the advice
is usable live: "when the attack warning sounds at your gold, ring the bell or pull those villagers within 10 seconds",
"ring the all-clear once the raiders are gone".

On the 7 newest multiplayer replays, most players' medians were between -9 and 16 s: most raids get an answer near
arrival, and the flag catches the ones that did not (anatolia: player 1's 27 units at an estimated 27:43, with 37
villagers gathering at player 6's fortress site and nothing done for over a minute).

## 1b. Raids the player made

`raids_made` measures the player's own attacks the same way from the enemy's side: each attack (`attacks_on` the enemy
team, by this player) on a site with 3+ enemy villagers gathering, with the enemy's response. It sits in the digest's
`raiding_and_defending` area beside `raid_response`, so a review credits good raids before it names raids not taken
(from the user: a review called out a player for not raiding in the game where they killed 10+ villagers).

| Field | What it is |
|---|---|
| `villagers_pulled` | villagers there that their owner sent off the site, as in `villagers_pulled_at`. |
| `villager_minutes_lost_est` | each pulled villager, from being pulled until it was next sent to gather, at most 3 minutes. A villager sent straight to gather somewhere the raiders' orders did not reach lost nothing; one sent into their path counts like any other pulled villager. |
| `resources_lost_est` | those minutes at the enemy's gather rate per villager then. |
| `villagers_likely_killed_est` | pulled villagers never sent to gather again though their owner played on for 60 s, leaving out any garrisoned and later let out by an ungarrison order (that brings them back to work with no order of their own). |
| `town_bell` | the enemy rang the bell: villagers it sent inside are in no order, so more time was lost than shown. |

**Kills.** Replays show no deaths, so kills were checked against the post-game `villagers_killed` of the 12 players in
the 2 games with screenshots. Every player's estimate was at or under the real count, as it should be: the real count
also has kills in fights and town center dives. Signals tried and dropped: workers at the site never ordered again
(167 against 22 real, since farmers and woodcutters go minutes without orders), entity slots reused (12 against 22, 15
against 108), and villagers the raiders' orders named (21 against 20 real, 16 against 108). In a 3v3 Alfheim game it
finds 15 for player 2: at 17:51 player 3 sent 15 villagers to chop wood at player 3's 2nd-nearest settlement, where
player 2's army arrived a minute later and the town center fell; none was ordered again.

## 2. Rally points

For each building that trained land army (military, myth units, heroes; docks left out), the rally point is the point
of the last task order with that building selected; with none, units gather at the building.

A unit finished within 60 s of one of the player's fights (their order of 5+ army units with 5+ enemy army units near,
as in `production_stalls_while_fighting`) whose rally point was more than 150 tiles (REACH) from that fight counts.
Those within 90 s of each other form a stretch, and stretches of 5+ units are listed in `rally_far_from_fights`: when,
where the army was fighting, the units trained most, and each building's rally point by place name. No `cost_est`:
how long the units sat there cannot be measured, and some were walked over by hand.

**Coaching use.** "Set your Temples' rally point at your forward fortress once you push" is something a player can act
on live, since they set the rally point themselves. A home rally point can be right when defending at home, and such
fights are near the rally point, so they are not listed.
