# Design: the tech tree

`tech_tree(god)` answers "what could this god have had in each age?". Nothing in the game files states this directly,
so `techtree.py` works it out by following the same links the game does.

## Where the data comes from

| Data | Source | Why |
|---|---|---|
| Units, buildings, techs, god powers | The tables embedded in each replay | Always the patch of that game; already parsed |
| Starting units and resources, the god's creep and its radius | The god's civ entry in the same tables | As above |
| English names and descriptions | `string_table.txt` in the installed game's `Data.bar` | Replays hold only string IDs |
| What creep does to units (Lush heals 1 per second; Channels adds 15% speed on it) | `gameplay\terrain_unit_effects.xml` in `Data.bar` | Replays do not carry it |

`gamefiles.py` reads both `Data.bar` files; the other `.bar` archives are mostly art and sound, and the rest of
`Data.bar`'s compiled tables duplicate what replays hold. The terrain file is compressed with LZ4 and, once decompressed,
is the same node format as the replay tables, so `parse_gd` reads it. The tool uses the patch of your newest replay, and
the text and terrain effects are the installed patch's, so they can briefly disagree if the game has updated since your
last game. That is accepted: coaching is for the current patch, and these files change rarely.

`tech_tree` lists the god's creep and its effects under `terrain`. `lookup` adds `terrain_effects` to a tech that a
terrain effect needs (`Channels`) and to a god power that spreads creep (`Wither`, `ArcadianMeadow`, `DroughtLand`).

## How effects are written

`lookup`, `god_options` and god power `numbers` write every effect, uncut, as `what: change -> targets`, with
`effects_how_to_read` beside them. The change follows `gamedata.apply_relative`, the rule the fight and gather math use:
`+10% of base` (BasePercent), `x0.8` (Percent), `+2` (Absolute) and `set to 8` (Assign or Override). Armor
(`ArmorVulnerability`, Percent) reads as `Pierce damage taken -15%`. Effects that differ only in their targets share a
line, which keeps a god's long bonus list short (Gaia's 36 effects become 15 lines). Renames (`SetName`) and messages
(`TextOutput`) are left out since they change nothing in play.

Some techs switch on an effect an attack already carries, switched off, in the unit's own data: Bite of the Shark turns on
the Murmillo's poison. The tech only says `+1`, so its line reads the numbers from each target unit instead:
`turns on HandAttack poison: 0.2 Divine per second for 3 s, on Unit, not AbstractSiegeWeapon -> Murmillo, MurmilloHero`.
A unit's `attacks` list these effects under `on_hit`, marking those still off, and `on_hit_turned_on_by` names the techs
that switch them on. Visual on-hit effects (`Attach`, shading, animations) are left out.

## How one god's tree is found

Every god starts from a hidden tech per age, named `<Age><God>`: `ArchaicAgeZeus`, `ClassicalAgeZeus` and so on. The game
applies each one by itself on reaching that age. From each one, the walk follows the tech's effects:

| Effect | Meaning | What the walk does |
|---|---|---|
| `GodPower` | Grants a god power | Records it |
| `Enable` with an amount above 0 | Makes a unit or building available | Records it |
| `TechStatus active` | Applies another tech now (such as `ClassicalAgeGreek`, shared by the culture) | Follows it |
| `TechStatus obtainable`, age-up tech | A minor god the player can choose | Records the choice, and walks it separately |
| `TechStatus obtainable`, the next age's hidden tech | Linked for the next age | Skips it: that age is walked on its own |
| `TechStatus obtainable`, other hidden tech | The game applies it when its conditions are met (such as `JasonEnable`) | Follows it, without listing it |
| `TechStatus obtainable`, any other tech | The player can research it | Lists it, and follows it |

Minor-god choices depend only on the major god, not on earlier picks, so the tree has no branches to multiply out. Each
pick's walk starts from what the major god already has, so a pick lists only what it adds.

Buildings list everything for every culture (a Temple lists 77 units), so each unit and tech is placed under only the
makers this god also unlocks. Makers can be units: Norse Ox Carts research economy techs. Whatever has no maker goes
under `not_at_a_building`: units from god powers or heroes, and helpers such as Dryads.

## Known limits

- **It shows what is available, not what was affordable or sensible.** A unit under a building from a later age arrives
  with that building, as with Odin's Huskarl and the Hill Fort.
- **A tech's own requirements are not part of the age placement.** It is listed in the first age it can be unlocked;
  `lookup` gives its `requires`.
- **Removals are ignored.** Only Fuxi's Nezha is ever disabled by a tech, and it is replaced as Nezha grows up.
- **God bonuses appear as text with X for each number.** The game fills those in from somewhere outside the string table.
  The real values are the effects on `ArchaicAge<God>`, which `lookup` shows.

## How we know it is right

A test compares the tree with what players did in your multiplayer replays. When this was built, across 10 replays (9
distinct games, one archived twice) and 8,238 direct train, build and research orders for things from after the archaic age, nothing was ordered before the
age-up for the age the tree gives it. The
tree was also missing almost nothing: across all 18 replays and 17,407 orders, 10 orders were outside it. Those were 9
for hidden techs the game applies itself (`WonderAgeTitan`, an Egyptian monument tech), and one Susanoo order for
`HeavyWarships`, a tech the data does not offer Japanese gods. Replays record orders, not results, so it may have done
nothing.

AI games are left out of the age check, because they are often played on fast forward.
