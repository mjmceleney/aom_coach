# How the digest is laid out

`game_digest` is the one report a review reads. It used to be laid out by how each part was computed: a reviewer had
to collect one area's numbers from the lobby table, the timeline, the flags and the cost ranking, and the most costly
finding came two-thirds of the way down. It is now laid out in the order a review is written.

## Order

| Key | What it holds |
|---|---|
| `game` | Result, map, ladder, length, patch, sources, rating change. |
| `player` | Whose game this digest is about. |
| `headline` | `turning_points` (from the fight math, with causal `events`), `costliest_flags` (the flags ranked by `cost_est`, each with its `area`), and `unpriced_key_flags`. |
| `teams`, `lobby`, `postgame`, `team_checkpoints` | Everyone compared. `lobby` is one row per player, keyed by column name. |
| `by_window` | The player's game in 3-minute rows: military population trained, resources spent and villagers made (each as `you` and `others_median`), orders, orders near enemy and own bases, and the share of time military buildings were in use. |
| `areas` | One section per area of advisement, below. |
| `missing_sources` | The sources the game lacks, and what they would have added. |
| `aomstats_credit` | Ranked games only: the credit aomstats.io's terms ask for wherever its data is shown. |
| `your_usual` | The player's own medians in wins and losses (ranked games). Added on each call, since it changes with every new game. |

Without a replay only `game`, `teams`, `lobby`, `missing_sources` and `aomstats_credit` are there. For follow-up calls, `game_digest` supports `include_shared=False` (to omit game-wide sections already loaded) and `areas=[...]` (to fetch a subset of areas), and `team_digest(game)` returns shared game-wide sections once alongside every teammate's `headline`, `by_window`, and `areas`.

What each source can and cannot show (`CAVEATS` in `report.py`, and the digest's own `NOTES` about its flags) is the
same text for every game, so `coaching_guide()` gives it once, grouped by source, instead of each digest repeating
about 3,900 characters of it. A digest's `game.sources` says which groups apply.

## Areas

The sections are the areas of advisement from `coaching_guide.py`, in its order, so the guide and the digest use the
same names. `AREAS` in `digest.py` lists them. Each section has:

- what the data shows for that area;
- `flags`: the automatic flags filed under it (flag names are unchanged);
- `limits`: what the data cannot show for it, so a review says so instead of guessing;
- `drill_down`: the tools with more detail.

| Area | Data | Flags |
|---|---|---|
| `attack_timing_and_targets` | `army_strength`, `army_movements` (every player, by name) | `attacked_while_weaker`, `stronger_without_attacking` |
| `minor_god_selection` | `god_picks` (what each god unlocked and what was used), `god_techs_for_your_army` (every minor god scored on the army built, see DESIGN-god-techs.md) | `god_techs_not_researched` |
| `upgrade_timing` | `upgrades_researched` (every economic, military and myth tech: ordered, estimated done), `missed_upgrades` | `techs_that_benefit_nothing_built`, `eco_upgrades_vs_lobby` |
| `god_powers_and_favor` | `god_powers`, `unit_abilities_used`, `god_power_moments`, `god_power_review` | `free_god_powers_never_cast`, `more_villagers_praying_than_needed` |
| `age_up_time` | `ages` (clicked, earliest reached) | |
| `raiding_and_defending` | `buildings_lost`, `raid_response`, `raids_made`, `walls`, `vulnerability` | `own_economy_hit_with_little_defense`, `small_raids_on_own_economy`, `slow_raid_response`, `raids_not_taken` |
| `team_coordination` | `ally_attacks_helped`, `median_help_response_s`, `synchronized_pushes`, `solo_pushes`, `tribute_sent`, `tribute_received` | `ally_attacked_without_help`, `staggered_pushes` |
| `army_composition` | `top_units_trained`, `units_trained_by_category`, `unit_choices_at_fights` | `units_badly_matched` |
| `economy_and_production` | first military, town centers, auto-queue, market, `military_production` and its gaps, `trade`, `economy_review` | `production_stalls_while_fighting`, `rally_far_from_fights`, `military_buildings_mostly_idle`, `economy` |
| `scouting_and_map_control` | `scouting`, `map_control` | `little_early_scouting` |
| `naval_play` | `naval` | `untouched_enemy_water` |

## Drill-down tools folded in

Reviews called `economy_review`, `god_power_review`, `vulnerability` and `army_movements` after the digest almost
every time, often with no reason given: about four extra model turns per review, each slower than the server work
behind it. The digest now carries their results under the same names, built by the same functions, so the numbers
match the tools exactly. It leaves out what is given elsewhere:

- `assumptions`: the same text every game, so `coaching_guide()` gives it once, with the other caveats.
- `player` and `god`: the digest names its player once.
- the economy `flags`: already under `economy_and_production.flags.economy`.
- `vulnerability`'s `buildings_lost`: the area's own `buildings_lost` has the first few.
- `god_power_review`'s `descriptions` and `numbers`: in-game text and god power numbers, for when advice needs them.

Sites in `vulnerability` and in `god_power_review`'s `idle_during_attacks` are named by place (`Site.label` with
`Places.name`), not coordinates, as everything in the digest is. The tools still exist, for another player than the
digest's or for the parts listed above. This made the digest about 59,000 characters instead of 37,000.

Every player's digest is cached, not only the game's own player's, since team reviews read one per ally.

## Rules

- **Everything appears once.** A flag is filed under one area even when it bears on two (a production stall is
  economy, though it also weakens an attack); the headline's ranking points to it by `area` and `flag`. The turning
  points are only in the headline, a god pick's times are only under `age_up_time`, and the caveats are only in
  `coaching_guide()`.
- **Numbers carry their labels.** Rows are keyed by name, so nothing is read by position.
- **Code reads flags through `digest.all_flags(digest)`**, which gives every flag by name whichever area holds it.
  `flag_habits` uses it, so moving a flag to another area changes nothing there.

## Open

- `naval` under `naval_play` counts clicks and `naval_review` counts the training queue, so they can differ.
