# Design: fight math and unit choices

`combat.py` compares two armies from what a replay shows they trained and researched. It reads stats from the tables in the
replay, so it matches that game's patch. Results are for comparing options, not for predicting who won: losses, micro and
positioning are not in it.

## One unit's damage

`combat.dps` gives a unit's damage per second against one target, in these steps:

1. **One hit:** damage after armor, times every matching multiplier (`hit_damage`).
2. **Projectiles:** times the attack's `numberprojectiles`.
3. **Splash:** times the enemies one strike reaches (`units_hit`).
4. **Special attack:** mixed in once per recharge.

### Projectiles

Each projectile counts as the attack's full damage, so a Petrobolos fires 3 shots of 45 crush and 10 pierce every 4 seconds.
The data does not say this directly. It is inferred because Restless Army adds projectiles as an upgrade, Empower raises the
"number of projectiles fired", and an ability describes three arrows as "greatly" damaging a target. None of those would help
if the damage were shared. All projectiles are assumed to hit. **A test game could confirm this.**

### Splash

`units_hit = 1 + SPLASH_UNITS_PER_SQ_TILE × π × area² × cone share`, up to how many enemies there are.

`SPLASH_UNITS_PER_SQ_TILE` is 0.1, a judgement, because replays do not show how tightly units stand. The densest god power
cast measured was 0.06 units per square tile, over a much wider area than these attacks reach, and order positions blur that
further. A Gore (radius 3, 170° cone) reaches about 2.3 units, and a Hetairos (radius 1.5) about 1.7. Damage falling off
towards the edge of the area is ignored.

Siege weapons gain little from this. Their splash is on `AntiWallAttack`; the `RangedAttack` they use on units has none.

### Special attacks

A unit's `rechargetime` belongs to its special attack (`recharge_attack`). The data does not link them, so this is the first
damaging attack that is not a normal attack, not kept for certain targets (walls, buildings, flying units, myth units) and not
switched off. Dying does not count, so a Lampades' self-destruct is left out.

A unit attacks normally through the recharge and then uses its special attack:

```
dps = (normal dps × recharge + special dps × its attack time) / (recharge + its attack time)
```

A Minotaur against a Hoplite goes from 9.3 to 10.6 per second, or 13.1 with 10 enemies to splash. Stuns, throws and other
on-hit effects are not counted, and neither is a special attack's poison.

Upgrades to recharge time, splash and projectiles apply. Anastrophe makes a Pentekonter recharge every 5 attacks rather than
5 seconds; the math reads it as seconds.

## Walking into range

Without micro nobody retreats, so range and speed only decide how long a unit walks before it can attack. For each unit,
`_walk_in_s` averages `(enemy reach - its reach) / its speed` over the enemies, counting only those that outrange it.

`fight` first works out how long the fight would last with no walking, then gives each unit the share of that time it spends
attacking: `fight length / (fight length + walking time)`. Ten archers against ten equal melee units, with 15 tiles to cross
at speed 4, turn a 1.0 strength ratio into 1.375.

Not modelled: retreating and kiting, which need micro; minimum range, so siege still fires at units beside it; melee units
blocking each other, or a front line protecting ranged units. Fast units get no credit beyond walking in sooner.

## Aiming at counters

`TARGETING_EFFICIENCY` says how well players aim units at what they counter. It is a judgement, set to 30%, and applies to both
sides. Each side's time to kill the other is a blend:

```
time = (1 - efficiency) × time with no aiming + efficiency × time with ideal aiming
```

- **No aiming (0%):** every attacker fires at each enemy type in turn, so none favors what it counters. This is how the fight
  math worked before this setting existed, so 0% gives the earlier results.
- **Ideal aiming (100%):** every attacker fires only at the remaining enemy type it damages most, and moves on when that type is
  dead. This uses damage per second after armor, multipliers, projectiles, splash and poison. It takes each attacker's best
  target rather than solving for the best plan for the whole army, so a real player could sometimes do better.

Blending the two times is a simplification: it does not simulate a player who aims well some of the time.

Across 57 players with a fight at the end of 10 multiplayer games, compared with 0%:

| Efficiency | Median size of change in strength ratio | Over 10% | Largest | Favored side flipped |
|---|---|---|---|---|
| 30% | 2.5% | 0 | 9.5% | 1 |
| 50% | 4.2% | 6 | 16.2% | 3 |
| 100% | 9.0% | 27 | 34.1% | 5 |

In all 57 fights, on both sides, ideal aiming was never slower than no aiming. Nothing here has been checked against real fights.

## Effect on results

The strength ratio at the end of each game, across 51 players in 9 multiplayer games: the median changed by 5.4%, 15 players
changed over 10% and 3 over 25%. For 2 players the favored side flipped, both in one 3v3 game. No `badly_matched` flag changed.

## Unit choices

`unit_choices(game, at_min)` answers "what should I have trained instead?".

**What could be trained:** the walk in `techtree.py`, run on the techs the player had by then, which covers their age and their
minor gods, with what the player did train added on top. Of 5,111 land units trained in 9 multiplayer games, the walk alone
found all but 77. Of those, 71 are Dryads, which train at trees given by god powers, so they appear only if the player trained
some. Heroes and water units are left out.

**How they are scored:** each unit is added to the player's real army, and the fight math reruns against the enemy's land army.
Adding a fixed 1,000 resources of it gives `strength_with_1000_resources`, and 20 population gives
`strength_with_20_population`. An earlier version ranked one-on-one duels, which put every archer near zero and needed its own
formula for how cost scales. Rerunning the fight avoids both.

**Seconds to die:** `seconds_to_die_to_one_enemy`, here and in `badly_matched`, is a unit's hit points divided by the damage of
one average attacker from the enemy mix. Averaging separate one-on-one fights instead let weak attackers dominate: a Cyclops
showed about 230 seconds at 9:00 in a 3v3 game, where 3 Hersirs of 22 enemies did over half the damage to it.

Players aim counters at what they counter, so each attacker's share of that average is multiplied by
`1 + TARGETING_EFFICIENCY × (its damage multiplier - 1)`. At 30%, a Hersir's x6 against myth units counts 2.5 times and an x2
counts 1.3 times, while an x0.5 counts 0.85 times. The same Cyclops gets about 64 seconds, against 102 with no weighting. Across
418 units for 60 players in 10 multiplayer games, the figure fell by a median of 30% from the old formula, and all 4
`badly_matched` flags stayed the same.

**Favor:** one favor counts as 8 resources (`FAVOR_WORTH`), since a Greek villager gathers about 0.85 gold or 0.1 favor per
second. Other cultures get favor differently, so this is a rough price.

**Limits:**

- It ranks matchups, not plans. It adds one unit type to the army and does not see a front line protecting archers.
- It ignores what the player could afford, how fast a building trains, and travel.
- The enemy mix comes from orders the player could not see, so advice must rest on what they could have scouted.
- The 1,000 resources are added on top of the army, so results for a small army swing more.

## Lookups

`lookup` shows the same inputs: `min_range`, `projectiles`, `area`, `recharge_s`. It also gives health and normal attack
damage per 100 resources and per population (raw, before armor), gather rates and carry capacity, and garrison space, build
points, build limit and population added. These are base stats. `lookup(name, game, at_min, player)` adds `in_this_game`, the
stats of a unit or building with that player's upgrades and cost changes.

## How we know it is right

Tests check values by hand from the game data: Minotaur against Hoplite, Petrobolos projectiles, splash limits, tech changes
to each field, and the walking example above. Rankings were read on three multiplayer games and looked reasonable. None of
this has been checked against the game itself. The most useful test games would cover projectiles and how far splash reaches.

## Strength through a game

`strength.py` runs the same fight math every 3 minutes, on land units only, and puts it in the digest as
`army_strength` (under the `attack_timing_and_targets` area, one row per time; its `turning_points` go in the
digest's `headline`):

- `yours`: the player's army against an equal share of the enemy team's, as `tech_impact` does;
- `team`: the whole team's army against the whole enemy team's.

An army's unit types are the units trained in the 6 minutes before the moment, but its size comes from the orders
(`army_size`): every order names the units it moves, so a land army unit ordered both before and after a moment was
alive then. Units trained in the 3 minutes before that no order had named yet (waiting at the rally point) are added.
The types are scaled to that size. Units left idle all game are missed, and deaths show only as units that are never
ordered again.

Checked against the post-game screen's largest army for 12 players in 2 games, the peak size was off by 14 units on
average (from 2 to 50). Counting the units trained in the last 6 minutes was off by 39, and often 2 to 4 times too
high for players who trained a lot and lost a lot.

From the timeline:

| Output | Rule |
|---|---|
| `turning_points` | The team ratio changing by a factor of 2 or more between two points. Up to 3, with changes in who is favored first. |
| `attacked_while_weaker` (flag) | The player ordered 10 or more army units next to an enemy building within 90 seconds of a point where the team ratio was under 0.7. |
| `stronger_without_attacking` (flag) | The team ratio was 1.5 or more and the player sent no such attack in the next 3 minutes. Stretches in a row are merged; the last point is left out. |

The thresholds (0.7, 1.5, a factor of 2, 10 units) are judgements to tune.

Auto-queued soldiers are not in a replay one by one, but their orders are, so their army size still counts. With
nothing trained one by one, the unit types are the soldier types auto-queued by then. The digest names those players
under `auto_queued`. On one Nile Shallows game, an auto-queuing player who trained nothing one by one peaked at 58
against a real largest army of 57.

## Unit choices at the big fights

The digest's `unit_choices_at_fights` runs `unit_choices` at each of the player's biggest fights, so a review does not
have to find the moments and call the tool for each.

- **A big fight** is an order to 10 or more of the player's army units with 5 or more enemy army units within reach of
  the point. Fights are ranked by units on both sides; up to 3 are kept, at least 3 minutes apart.
- **Each fight** lists the top of the enemy mix, the units the player had trained in the 6 minutes before, and
  `added_strength`: how much 1000 more resources of each would have raised the strength ratio.
- **Damage to buildings.** The fight math is army against army, so a unit that is good against buildings gets no credit
  in it. Where enemy buildings stand within 25 of the fight, each unit also gets `damage_to_buildings_per_s`: what 1000
  resources of it would do to those buildings (their average), with its best normal attack and the buildings' base
  armor.
- **`score`** puts the two together, each as a share of the best unit the player could train: 80% strength added and
  20% damage to buildings. Away from enemy buildings it is strength added alone. The 80/20 split is a judgement
  (`BUILDINGS_WEIGHT`).
- **`best_choice`** is the unit with the highest score, and `best_scores_x_most_trained` divides its score by that of
  the player's most-trained unit. Near 1 the choice was fine.
- Units that cannot hurt the whole enemy army, such as rams, are not among the choices, as in `unit_choices`.

It is not a flag and has no cost: the best unit by the fight math nearly always differs from what was trained, often
by little, so a threshold would only add noise. The limits of `unit_choices` apply (no front line protecting ranged
units, enemy orders the player could not see, auto-queued soldiers missing from the enemy mix).

## Missed upgrades

The digest's `missed_upgrades` (`upgrades.py`) answers "which upgrade should I have had for that fight" without a
review trying techs one by one in `tech_impact`.

At each big fight (the same ones as above) it takes every tech the player could research then:

- made researchable by a tech they had (their age, their gods, the step before it in a line);
- with every tech it needs already researched;
- not an age-up, not free, researched at some building;
- not already ordered by the fight.

Each is added to the player's land army and the fight math rerun against the enemy's land army. Upgrades adding under
2% are dropped. The rest are ranked by strength added per 1000 resources (one favor counts as 8, as in `unit_choices`),
each shown at the fight where that was highest, and the top 5 kept.

| Field | Meaning |
|---|---|
| `added_strength` | How much the upgrade alone would have raised the strength ratio at that fight. |
| `added_strength_per_1000_resources` | The same, scaled to 1000 resources, so it compares with `added_strength` of units in `unit_choices_at_fights`. |
| `bank_could_pay` | `yes` if the low end of the bank estimate at the fight covers the cost, `maybe` if only the high end does, else `no`. Favor is not checked. |
| `building_ordered` | Whether they had started with or ordered a building that researches it. |
| `ordered_later_at` | When they did order it, if they did: late, not missed. |

Limits: only what the fight math models counts (an upgrade whose effect it cannot apply adds nothing and is dropped),
economy upgrades are not here (see `eco_upgrades_vs_lobby`), and the scaling to 1000 resources is linear, which
flatters cheap upgrades.
