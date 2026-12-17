# What each flag cost

The digest's flags point at likely coaching moments, but it was left to the coach to decide which mattered most. Each
flag row that can be priced now carries `cost_est`, in resources (food, wood and gold added together, favor left out),
and `costliest_flags` (in the digest's `headline`) ranks the rows, naming the area each flag is filed under, so a
review can lead with the biggest.

The costs are for ranking. They are estimates built on other estimates (orders, the economy rebuild, the fight math),
so the coach is told to check a flag before leading with it and to quote a cost as "about".

## How each flag is priced

| Flag | cost_est |
|---|---|
| `production_stalls_while_fighting` | The spending rate of the 3 minutes before the stall, over its length: what would have gone into production. Capped at the low end of the bank estimate in that window, because a stall with nothing in the bank could not be helped. |
| `techs_that_benefit_nothing_built` | What the tech cost. |
| `god_techs_not_researched` | At each big fight the tech was missing for, from the first one the bank could pay for it: the extra army the same strength gain would have taken (strength grows with the square of army size, so `army value x (sqrt(1 + gain) - 1)`), added up, less the tech's cost (favor at 8). See DESIGN-god-techs.md. |
| `own_economy_hit_with_little_defense`, `small_raids_on_own_economy` | Gathering stopped: the villagers working at the site when the attack began, at the average gatherer's income then, from the first attack order to 30 seconds after the last (`RECOVER_S`). |
| `units_badly_matched` | What the units cost, times the share the better unit would have made up: 1 - (this unit's value per resource / the better unit's). |
| `eco_upgrades_vs_lobby.late` | The extra resources the upgrade would have gathered between the lobby's median time for it and the player's (the `tech_impact` economy math, over that stretch). |
| `eco_upgrades_vs_lobby.missing` | The same from the lobby's median time to the end of the game, less the upgrade's cost. |
| `economy.unassigned_villagers` | Unassigned villagers times the average gatherer's income, for each window of the run, added up. |
| `economy.banked_resources` | The most that sat unspent: the low end of the bank estimate at its peak in the run. |

Not priced: idle military buildings, more villagers praying than needed, free god powers never cast, villager
allocation against spending, gold running out and the farm switch. They are listed in `not_priced` when they fired, and
a flag without a cost can still matter more than one with.

## Choices and their limits

- **Costs overlap.** Banked resources include what a production stall left unspent, and unassigned villagers lower the
  income that the bank is built from. The ranking compares rows; the costs must not be added together.
- **Villagers killed are not counted.** Replays do not record deaths, so an attack on the economy is priced only by the
  gathering it stopped. Its real cost is higher whenever villagers died.
- **Unassigned villagers leave out the likely dead.** A villager with no job who is never given another order counts
  as `likely_dead`, not unassigned (see DESIGN-economy-review.md). Before this, Anatolia's last 7 minutes showed 50 of
  114 villagers unassigned, priced at about 14,000 and ranked first; nearly all of them were never ordered again.
- **Production stalls use the spending rate just before them.** One large purchase right before a stall raises the rate.
  The cap at the bank estimate limits this.
- **Late upgrades are valued on spending.** As in `tech_impact`, the gain on each resource is the rate change applied to
  what the player spent on it in that stretch.
- **Town center idle time is not priced.** Villagers are estimated from auto-queue clicks, which assumes one villager
  after another while it is on, so the estimate has no gaps to find: population cap and food shortages are not visible.

## To tune

`RECOVER_S` (30 seconds) is a judgement. So is treating an unassigned villager as worth the average gatherer's income.
Both would be better set against post-game stats (villagers killed, resources gathered) as more games have them.
