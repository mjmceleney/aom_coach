# Design: god power numbers and calculations

`power_math.py` does two jobs: it shows the numbers behind each god power, and it works out what they meant at a moment in
a real game. Both read the tables embedded in the replay, so they match that game's patch.

## Numbers

`power_numbers` gives everything that says what a god power does, and leaves out how it looks, such as tree bending and
camera shake. The list of visual fields is in `VISUAL`, so a new field shows up by default.

| Group | Example | Where it comes from |
|---|---|---|
| `effects` | Rain: `WorkRate Gather AbstractFarm BasePercent 2.50 -> EconomicUpgraded` | The god power's `effect` and `armor` entries |
| `unit_modifiers` | Tailwind: speed multiplied by 1.5 | `unitmodify` entries |
| `by_age` | Dwarven Mine: 500 to 7,500 gold | `ageadjustment`, `ageinfo`, `maxfood`, and `unitmodify` entries with an age |
| `damage_per_hit` | Meteor: 580 crush + 40 divine, splash 8 | The invisible unit the god power strikes with |
| `summons` | Plague of Serpents: 14 serpents with their stats | `createunit` entries; lasting effects appear as `auras` |
| `transforms_into` | Citadel: `CitadelCenter` | `abstracttype` entries with `swapto` |
| `other_values` | Earthquake: damage zones and attack interval | Any other numeric field |

## Calculations

God power effects use nearly the same format as tech effects. `as_tech` rewrites them as a temporary tech, so the existing
gather and fight math applies with no second model.

| Result | Applies to | How |
|---|---|---|
| `economy` | Rain, Prosperity | `Economy.cast_gain`: the rate change including the walk to a drop-off, times the duration, per villager and for the player's estimated gatherers |
| `combat` | Flaming Weapons, Bronze, Eclipse | `Matchup.evaluate`: the existing fight math at that moment, with and without the god power |
| `hits` | Anything with a damage unit | `hit_damage`: one hit after armor and multipliers, against the enemy's most trained units and most built buildings |
| `healing` | Restoration | `healing`: hit points per second and the most per unit, then the most it could restore across the player's army |
| `at_this_age` | Anything with `by_age` | The values for the age the player had reached |

### Max and expected area damage

`per_hit` and `hits_to_kill` are the most a hit can do. Area god powers rarely reach that, so their results also carry two
factors, kept separate because they answer different questions.

**Share of the army caught** (`reach.share_of_enemy_army_caught`) says how much of the enemy army nearby, within 80 tiles,
was inside the god power. Paths count as a circle of the same area.

- **A real cast** uses its own estimate from where enemy units were last ordered, so a wide god power on a bunched army can
  read close to 100%. A group sent to one point counts as spread over a disc of `UNIT_AREA` (2.25 square map units) per
  unit, and the share of that disc inside the circle is counted (`Battlefield.army_in_area`). A point model put all 43 of
  player 1's units one map unit outside a Starfall in a 3v3 Alfheim game (20:39) and read 0; in the game 15-20 were inside,
  and the disc reads 15. The count is the most at any order from the cast until the god power's `active_s` runs out, since
  units walk into a god power that lasts (there, 27 once 22 units were sent towards its centre at 20:44). It is capped at
  the units nearby, so the share stays at most 1.
- **A cast that was not made** has no position, so it uses what real casts of that size caught. These are the rounded means
  from 23 casts in 9 multiplayer games, for damage god powers, leaving out traps like Spider Lair. The samples are small:

| Radius | Share caught | Measured mean | Casts |
|---|---|---|---|
| Under 15 | 15% | 15% | 8 |
| 15 to 22 | 40% | 38% | 9 |
| 22 and over | 50% | 49% | 6 |

**Landing factor** (`reach.landing_factor`) says how much of a hit a target inside the area should expect.

| God powers | Factor | Why |
|---|---|---|
| Earthquake | 0.34 | Its damage zones, averaged over its area |
| Scattered or wandering strikes: Meteor, Tempest, Starfall, Tornado and others | The game's `accuracy` (1 if it has none) × `SCATTER_LANDING` (0.5) | Strikes land apart and units move |
| Placed hits: Divine Slash, Kusanagi and others | 1 | They land where aimed |

`expected_per_hit` and `expected_hits_to_kill` apply the landing factor. They also apply to buildings, which cannot walk
away but are still missed by scattered strikes. `reach.expected_vs_max_on_army` multiplies both factors, so any maximum
against an army can be scaled by it.

`SCATTER_LANDING` is a judgement, because replays do not record hits. It is a constant at the top of `power_math.py`, so it is
easy to change after watching god powers in play.

### God powers placed on the player's own army

Players aim Bronze, Restoration, Tailwind, Vanish and Shifting Sands at their own units and position those units for them,
so these count as covering 95% of the army (`OWN_ARMY_COVERED`, `reach_on_own_army`). That is the middle of the player's own
90-100% estimate. Bronze's `combat` result applies it, by giving the effect to 95% of the army in the fight math.

Real casts do not get their own figure here. Orders are too rough for it: several casts read no units covered because they
were placed on allies or the units' last orders were stale, though the one Bronze cast read 83% and four Shifting Sands casts
read 63-95% of team units. A review still shows `your_team_army_in_radius` for each cast. Flaming Weapons and Eclipse reach the
whole army wherever they are cast, so they stay at 100%.

### Healing

Restoration heals 50 hit points per second for 6 seconds, so a unit regains at most 300. Buildings, siege weapons and ships
heal at half that rate, so at most 150. The rate, multiplier and duration come from the game data (`healspeed`,
`slowhealmultiplier`, `activetime`). The data does not give units for `healspeed`, or say what the slower rate applies to.
The hit points per second come from the player's knowledge of the game, and the slower targets from the player and the
game's description, which says it heals units and repairs buildings, siege weapons, and ships.

`your_army.most_restored` adds up what each unit type could regain, capped at its full health, across the 95% of the army
covered. `share_of_army_health` is that total over the health of the units Restoration can affect. Both are ceilings, because
replays do not show how hurt units were or whether they lived through the 6 seconds.

### How gatherers are counted

Replays do not record what villagers were doing.

- **Farmers** are the farms standing at that moment, as `Battlefield` tracks them, since a farm holds one gatherer. This is
  an upper bound, because most lost farms are not visible.
- **Other resources** come from what the player spent in the 3 minutes around the cast, divided by the gather rate. This
  is rougher, and a spending spree inflates it.

Each result says which method it used.

## Known limits

- **Results are estimates, not outcomes.** Replays do not record hits or kills. `hits` says what one hit does, and `reach`
  says what to expect; how many targets it really reached is unknown.
- **There is no total damage for a cast.** Strike counts and timings differ too much between god powers to add up reliably.
- **`combat` leans high.** It assumes the whole fight falls inside the god power's duration.
- **Matching damage multipliers are multiplied together**, in `hits` and in all fight math (`combat.hit_damage`). When
  several apply, such as ×2 vs cavalry and ×1.25 vs archers on a mounted archer, the data does not say how the game combines
  them. Only 35 attacker and target pairs among units are affected.
- **`accuracy` is read as a share of strikes that find a target.** The game does not document it.
- **Some field meanings are inferred.** The game does not document these fields. Unexplained ones include Rain's
  `altamount` and Pestilence's `trainratepenalty`. Bronze's `vulnerabilitypercentdelta` is read as a percent change.
- **God powers shaped by the engine are not calculated.** Lightning Storm's ramp and Implode's accumulation have no
  formula in the data, so they get their numbers and `hits`, and the coach judges them by context.
- **Not in the gain:** trade and fishing effects, Eclipse's monument favor, Communal Hearth and Plenty Vault income,
  and Dwarven Mine's faster gathering. Their numbers are available.

## How we know it is right

Tests check values by hand from the game data: Rain takes a Greek villager's farm rate from 0.7 to 1.75, Flaming Weapons
gives exactly 60% more damage, and Meteor does 45.8 to a Hoplite (580 × 0.01 + 40). They also run real casts from
multiplayer replays. None of this has been checked against the game itself, which a test game could do for Rain or Meteor.

## The best moment for a god power

The digest's `god_power_moments` (`power_moments.py`) compares each god power's real casts with what a cast would
have done at each of the player's biggest fights (the same fights as `unit_choices_at_fights`) after they had it.

Each god power gets one measure, so casts and fights compare on one number:

| Measure | For | Value |
|---|---|---|
| Strength added | God powers that change the player's own units (Bronze, Flaming Weapons) | Percent added to the strength ratio of the fight math, with the armies at that moment. The place does not matter. |
| Enemy army caught | God powers that hit an area of enemy units (Meteor, Frost, Thunder Burst) | Enemy army units inside its radius at the spot, from their last orders. |
| Enemy buildings caught | God powers that hit buildings (Earthquake, Pestilence) | Enemy buildings it affects inside its radius at the spot. |
| Health restored | Healing god powers (Restoration) | The most it could restore to the army the player had then. |

A fight's spot is where the player sent their army. `cast_then` marks a fight with a cast within 90 seconds.
`best_fight_x_best_cast` divides the best fight's value by the best cast's; `never_cast` marks a god power not used.
God powers with nothing above zero anywhere are left out.

Not covered, by design: god powers that summon, help the economy or are utility (their value is not in a fight), and
those that hit one target (Bolt), where any fight has a target.

Limits:

- Only the player's own big fights are moments. A god power can have a better use that is not one of them: an
  ally's fight, a building god power on a base nobody was fighting at, a defensive cast at home.
- Enemy positions are last orders, which the player could not see, and deaths are unknown, so counts late in a fight
  run high.
- Favor is not checked: the first cast is free, later ones cost favor.
- The measure counts what is inside the area, not the damage done. `god_power_impact` has that for a moment.
