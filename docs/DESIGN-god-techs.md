# God techs against the game played

A minor god is often chosen for its god techs, and those techs only pay off when they improve what the player actually
did: the units they trained, and the economy they ran. The digest's `minor_god_selection` area answers two questions,
in `god_techs.py`:

1. For each age the player reached, which minor god's techs would have been worth most to their game, in resources?
2. Which god techs of the gods they did pick would have helped their army, and were missing at their fights?

Both use the player's biggest fights (`big_fights`, the same ones as `unit_choices_at_fights` and `missed_upgrades`)
and land armies only (ships are left out, as in `missed_upgrades`). The first also uses the economy model
(`Economy.evaluate`, as in `god_options`' `economy_impact`).

## `god_techs_for_your_army`

One row per age reached (Classical, Heroic, Mythic), with every minor god the player's major god could pick then. All
options start from the same baseline: the player's real upgrades, minus every option of that age (each minor god's
age-up tech and all its god techs), as in `god_options`.

Every option is valued in resources, so a combat tech and an economy tech can be compared:

- **Combat.** At each big fight after the age was reached, each god tech is added alone to the baseline army. Those
  adding at least 2% (`MIN_ADDED`, as in `missed_upgrades`) help. The option's gain at a fight is the age-up tech plus
  its helpful techs that pay for themselves (below), added together. Strength grows with the square of army size, so
  the average gain over the fights, `x`, equals `sqrt(1 + x) - 1` more army. That share is applied to everything the
  player spent on land army (military, myth units, heroes; favor at 8) trained from the age-up to the end, the way the
  economy model applies a gather-rate gain to everything spent.
- **Economy.** `Economy.evaluate` on the age-up tech and the techs that pay for themselves: extra resources from faster
  gathering, discounts on what the player bought, faster building and training (below), and favor (Greek prayer
  bonuses, cheaper god powers, favor of units trained sooner) at 8 resources each.
- **Techs cost.** The cost of the techs counted, to this player (their cost modifiers applied), favor at 8. The
  age-up tech's cost is left out, since every option of an age costs the same to reach.

A tech **pays for itself** when its own value (its combat gain alone, priced the same way, plus its economy value) is
more than its cost. A player would skip a tech that does not, so only those that do count toward the option. An
option is never worth less than its age-up tech alone.

| Field | Meaning |
|---|---|
| `value_est` | `combat + economy + techs_cost` (the cost is negative). Options are listed best first by it. |
| `value_parts` | Those three parts. |
| `added_strength_by_fight` | How much the option would have raised the strength ratio at each fight. |
| `techs_that_help` | Every tech that helped the army or the economy: its best gain at a fight (`added_strength`, combat techs only), `value_est` (its own value less its cost: negative when it does not pay for itself), its cost and, for the chosen god, when it was researched. |
| `techs_not_valued` | Techs neither model put a number on, with their effects. Some improve units the player did not train. Others do what the models leave out: building hit points, line of sight, healing, population, unit abilities. The coach weighs these by hand. |
| `chosen` | The god the player picked. |
| `note` (age) | No big fight with a land army on both sides came after the age was reached, so combat is 0. |

### Time saved (in `Economy.evaluate`)

These are valued in the economy model, so `god_options` and `tech_impact` show them too:

- **Faster building** (`BuildPoints`, villager `WorkRate Build`): for every building the player ordered after getting
  the tech, its build points over one villager's build rate (`construction.build_points`, `builder_rate`), with and
  without the tech. The villager time saved is valued at the villager's average food, wood and gold rate then. More
  builders on a site each work less well, so the real time saved is more: this is a low estimate. Soldiers who build
  (Norse) count as villagers.
- **Faster training** (`TrainPoints`, and `TrainingRate` or `BuildingWorkRate` on every building): for every unit
  trained after getting the tech, the share of its train time saved (`training.train_seconds`), times its cost. That is
  what its building would have turned into army in the time saved, at the rate it was spending. It assumes the building
  had the resources to keep training. When it sat idle (see `military_production`) the time saved was worth less, so
  this is a high estimate. Speed-ups for one kind of building (Ydalir's Hill Forts, Divine Books' training yards) are
  not counted, since which building trained a unit is not known.
- **Cheaper god powers** (`GodPowerCost`, `PowerCost`): the favor saved on the recharges the player cast after getting
  the tech (`Favor.spend`; the first cast of each god power is free). Casts the saving might have paid for are not
  counted.

Research speed is not valued.

## `god_techs_not_researched` (flag)

For the chosen gods only, and against the army as it really was (the player's real upgrades, nothing removed). At each
big fight, it checks every god tech of theirs that they could research then and had not ordered (`upgrades.available`:
its prerequisites met). It is listed when it would have added at least 2%.

| Field | Meaning |
|---|---|
| `missing_at_fights` | The gain at each fight it was missing for. |
| `bank_could_pay_from` | The first of those fights where the bank estimate (its high end at least) covered the cost. Missing when it never did. |
| `ordered_later_at` | When it was ordered, if it was: late, not missed. |
| `cost_est` | See below. |

### Pricing

Strength grows with the square of army size in the fight math (both damage dealt and hit points scale with the number
of units), so a gain `x` in strength equals `sqrt(1 + x) - 1` more of the same army. At each fight from
`bank_could_pay_from` on, the tech is worth that share of the land army's value then (units valued as in
`unit_choices`, favor at 8). Those are added up across fights, since an upgrade keeps paying at every later fight, and
the tech's cost is subtracted once. The result is floored at 0.

On the six newest games the flag listed up to two techs per game, each adding 2-7%, and priced all of them at 0. In a
sample 3v3 game the land armies at the fights were worth about 1,400 and 2,200 resources: a +7% gain on 2,000 is about 70
resources of units, less than a tech costing 150 gold and 10 favor. The listing is still the coaching point. The price
only decides whether the flag ranks in `costliest_flags`.

## Limits

- Myth units and god powers a pick gives are not valued here (`god_options` lists them, `god_power_moments` judges the
  powers). Neither are naval techs, nor the `techs_not_valued`. A pick that loses on value can still be right for those.
- Combat and economy are valued differently: combat from a few fights, applied to all later army spending; economy
  over every 3-minute window. Both are estimates. Read big gaps, not small ones.
- Units trained, not units alive, as with all the fight math. An option's techs are scored on the units the player
  built with their real pick: a different pick might have led them to train different units.
- Buildings a tech is researched at, and techs it needs, are not checked for the other options. Both are checked
  for the flag.
- Upgrades help between the big fights too (raids, skirmishes), which the pricing leaves out, so `cost_est` is low.

## To tune

`MIN_ADDED` (2%) is shared with `missed_upgrades`. Faster training is priced high (see above); scaling it by how much of
the time the player's buildings were in use would lower it. The flag's `cost_est` still prices combat at the big fights
only, so it is lower than the same tech's value in `god_techs_for_your_army`. Pricing only at big fights is a choice. Counting every 3-minute
`army_strength` row after the tech was available would price upgrades higher.
