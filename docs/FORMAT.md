# .mythrec format notes

The game's `.bar` archives are described at the end.

Reverse-engineered from AoM: Retold build `AoMRT_s.exe 606844`. All integers are
little-endian. Strings are a `u32` character count followed by UTF-16LE.

## Container

| Offset | Type | Meaning |
|---|---|---|
| 0x00 | u32 | format version (7) |
| 0x04 | `RG` | magic |
| 0x17 | u32 | turn count (approximate, within a few turns) |
| 0x1b | u32 | compressed size |
| ... | `l33t` u32 | marker + decompressed size, then a zlib stream |
| after zlib | bytes | uncompressed command stream |

A 4-byte `Record Game.mythrec` exists while a game is being recorded. The game
keeps only `Record Game0`–`9` and rotates them, so archive them (`aom-coach archive`).

## Snapshot (decompressed)

A tree of chunks: 2-char tag + `u32` length. The top-level `BG` chunk contains:

- `FH`: build string (`AoMRT_s.exe 606844 //stream/Athens/stable`), map name, a game GUID.
- `MP`, whose first child `ST` holds the lobby settings (multiplayer games only; single-player games have none):
  u32 (0 or 0x11), u32 count (502), then for each a name, an i32 type and a value: 1 u32, 2 i32, 3 eight bytes (game
  sync state), 4 i16, 6 u8, 10 a string. Layout from the template's `ProfileKeys` (`snapshot.read_settings`). It names
  the game's settings (`gamespeed`, `gamemapsize`, `gamestartingresources`, `gameteamshareres`, `gameallowtitans`,
  `gamemilitaryautoqueue`, ...) and, for players 1-12, `gameplayer<n>name`, `teamid`, `civ`, `color`, `handicap`,
  `civwasrandom` and `rlinkid`, which is the aomstats profile id (players with none, AIs, have an empty string). Across
  the local multiplayer replays only `gamemilitaryautoqueue` varied among the settings (1 in one game).
- `GM`/`GD`: one `gd` chunk per game data file, as compiled XML (see `xmldata.py`).
  Chunk 0 = proto units (index = proto id), 1 = techs (index = tech id), 2 = civs.
  Civ id *n* is the *n*-th `<civ>` element (0 = Nature).
- Map triggers, including the random-map launch string
  `0/<map>.xs/<seed>/<numPlayers>/` + `(team, civ, color)` per player + options.
- Terrain and world state.
- One `BP` chunk per player:
  - `P1`: u32 id, u8, name.
  - `P2`: u32 len (0x24), u32 1, u32 civ id, ...
  - AI players contain `<Personality>.personality` (Balanced, Overwhelmer,
    Mythical, Conqueror, Defender, ...). The recording player contains
    `human_assist\human_assist`. Remote humans contain neither.
- `J1`: world state. Each entity on the map is an `H1` chunk holding:
  - `EN` (98 or 254 bytes): u32 id, u32, u32 owner (0 = Mother Nature), ..., f32 x, y, z at +32 (y is the height), then
    the way it faces, f32 x, y, z at +44.
  - `P1`: u32 proto id, ...

  The `TN` child of `J1` (4 bytes in, among its first children) holds terrain (`snapshot.read_terrain`). It holds one
  byte, then a `T3` chunk: a u32 version (15), then these in order, all checked on 15 maps:

  | Part | What it holds |
  |---|---|
  | `TT` | u32 1, u32 6, one name (`PassableLand`), then u32 count and the 357 texture names (`norse\norse_grass_1`, ...), each a u32 length and UTF-16 text; then a list of 29 "cracked" textures |
  | (no tag) | u32 tiles along x, u32 tiles along z, f32 tile size (2), f32 10 (not known) |
  | `TT`, `PT` | the pass type of each tile (the two are the same), indexing `map_definitions/terrain_types.xml` |
  | `TS`, `PS` | u16 texture of each tile (the two are the same), indexing the texture names |
  | `WI` | u32 0, then u32 count and the 70 water body names, in the order of `map_definitions/water_bodies.xml` |
  | `WT` | the water body of each tile, indexing `WI`; `0xff` is land |
  | (no tag) | u32 corner count ((x tiles + 1) × (z tiles + 1)), then f32 per corner three times: the ground's height, then two arrays not known (all 0 or 1 on most maps) |
  | `MT` | u32 per tile, all 0 on every map seen |
  | `CM` | the creep map (u32 version 2, then per-tile arrays), empty at the start of a game |
  | `UM`, `UE`, `EM` | creep definitions (e.g. `GaiaCreepHealEffect`, `WitherSlow`), as in the game files |
  | the rest, about 80% of `TN` | decoration (`nature\rocks\egypt\rock_egypt_tiny_a` and other props) and a large map of 4-byte cells, cosmetic |

  Each tile layer is a tag, u32 size, u32 tile count, then the tiles. Tile (i, j) is item `i × (z tiles) + j` and covers x
  from 2i and z from 2j, so a tile is 2 units across; corner (i, j) is item `i × (z tiles + 1) + j`. Maps need not be
  square: Mirage is 210 × 280. The heights match the y of the map objects standing there (median 0.08 off on alfheim).

  Pass types: 0 PassableLand, 1 Water, 2 Underwater, 3 Shoreline ("passable all"), 4 NonPassableLand (rock and cliffs), 5
  Ice (passable, not buildable). Alfheim's rock plateaus, Giza's, Mirage's and Cloud Forest's rock and Anatolia's cliff
  strips are 4. Water bodies have a depth in the game files: shallows 0.49, "hybrid" water 0.99, the rest 2.5-3. A land
  unit can walk a tile unless its pass type is 1, 2 or 4, or it lies in a water body 1 or more deep and is not shoreline or
  ice (terrain.py). Marsh's lakes are shoreline, so land armies cross them; Watering Hole's ponds (`EgyptWateringHole`,
  depth 3) are not. Land-army orders do land on its ponds, but at about the rate they land on Alfheim's rock, which nothing
  crosses: players click across both. Checked on Anatolia: all 81 fish fall on water tiles, and all trees and gold on
  land.

  Land textures name the map's own set (Norse on alfheim, Egyptian on Giza). Water and cliff tiles hold small indexes
  (4-36) that give names of the wrong culture, so they index some other list, not found.

  Entity ids match those in commands: a `task` whose target is one of these ids targets that map object. Trees, mines,
  berries, hunt, fish, settlements, relics and each player's town center and towers are listed. Starting villagers
  are not, and relic types were not found in the records. A town center order lands exactly on a settlement, or on
  a starting town center's spot once the original is gone. Some water maps (River Styx) have no fish.

The snapshot is the game state at turn 0. **No stats or score are stored anywhere.**

## Command stream

- One turn = **50 ms** (20 turns/s). This is calibrated from consecutive file
  timestamps, not stored in the file.
- Turn: `u32 turn | u8 0 | u8 flags | ...`, then commands if `flags & 0x20`,
  then a sync block `01 19000000` + 25 × u32 checksums.
  Flag `0x80` adds a selection list (u8 count + u32 unit ids).
- The byte immediately before the first command is the command count.
- After the last turn there is a debug string table (source file names).

### Command layout

```
01 | u32 type | [u32 ?, 8×ff]   (type 14 only) | u8 type | u32 player | 8×ff | u32 3
   | u32 1 | u32 player | u32 F | u32 nUnits, nUnits × u32 unit id
   | u32 nPoints, nPoints × (f32 x, y, z)
   | u32 X | X bytes flags | 13 bytes | i32 | i32 | payload
```

Tribute (type 19) has `u32 0` in place of `u32 1 | u32 player` (the template's `hasPlayerId2`); no other type was seen
with it.

### Known command types

| Type | Name | Payload |
|---|---|---|
| 0 | task (move/gather/attack) | not decoded; target point in `points` |
| 1 | research | i32 tech id |
| 2 | train | i32 proto id, i32 -1, i8 -1, u8 quantity: 1, or 5 for a batch (probably shift-click; about 0.5% of train commands in the local replays, all by humans). The template names the byte. `commands.py` makes a batch one command per unit, as single clicks are. |
| 3 | build | i32 proto id, f32 x, y, z |
| 7 | delete | Names one object by id, with no position or type. A foundation cancel, a finished building and a unit all look the same. A group delete sends one per object in one turn. Confirmed in a test game. A foundation's id is usually named by no other order; ids rise as things are created, so `losses.py` finds its build order from the next higher id. |
| 12 | use power | i32 -1 (god power) or caster proto, f32 x,y,z target, f32 x,y,z, 12 bytes, i32 target entity (-1 none), u32 power id (`powers` table). God power when cast by the player entity (`units == [player id]`); otherwise a unit ability. Verified against post-game "god powers used". |
| 13 | market | i32 resource (0 gold, 1 wood, 2 food, 3 favor), 4 bytes, f32 amount (negative = sell; lots of 100). Always traded against gold (`resourceMarket(-1,"food",100.0,"gold")` in `protounitcommands`). Per-player state holds buy/sell factors (1.3/0.7) and a per-resource price multiplier (1.0 at start); price step, floor/ceiling and drift are not yet identified. |
| 16 | resign | i32 subject player, i32 sender (or -1 when the host resigns for an AI), i32 players remaining |
| 23 | building command | i32 proto id, i32 `protounitcommands` id (e.g. Chinese training yard -> tower) |
| 45 | cancel queue item | u32 item number, then 8 more bytes (either 0 and 1, or -1 and -1; meaning unknown). Names one item, chosen by the player, and "cancel all" sends one per item. Numbers rise in click order and look like a counter shared by the whole game. Confirmed in a test game with known cancels. Orders do not carry the number, so `cancels.py` matches them by estimate. |
| 25 | set stance | u8 index into `stancedata` (Aggressive, Defensive, StandGround, Passive), then `ff ff ff ff ff` and usually a 0. One command per unit. The game also sends one by itself (Defensive) for units at the start and each new unit, so most type 25 commands are not clicks. Confirmed in a test game: every stance clicked on a Pharaoh. |
| 48 | set formation | i32 formation index, 0-2 (names not yet matched), then 4 zero bytes. Confirmed in the same test game, on a Priest. Earlier notes called this "set stance". |
| 53 | unit command | i32 `protounitcommands` id (-1 = none) |
| 66 | auto-queue | i32 proto id. A toggle: on and off have identical bytes, so the state comes from counting clicks. The options to auto-queue villagers at the start and on new town centers send these commands themselves, with no player click, and without those options they do not appear. After off, the unit in progress finishes and no more start. Research waits for the unit in progress, and units resume after it with no new command. |
| 69 | build wall | one wall post of a drag: i32 proto id, f32 x3 position, f32 x3 facing (the rest of the drag is in type 3 orders of the same turn) |
| 72 | research (pre-queued) | i32 tech id (age-ups clicked before they are affordable) |

Not yet confirmed. Names marked * come from ViRb3's 010 Editor template
(https://github.com/ViRb3/aom-replay-tool, `AgeOfMythologyReplay.bt`, patch 19.11687), which named 25 and 48 correctly:

| Type | Name | Seen in replays |
|---|---|---|
| 4 | set gather point* | Names town centers and military buildings. f32 x, y, z, then -2 and two -1s; or `-1.0` × 3, 0, an object id (a tree, a mine) and -1. Almost always followed by a `task`. |
| 9 | stop* | AI players, mostly. |
| 14 | ungarrison* | Has an extra 12-byte header field. Names town centers, towers and transport ships; some payloads list unit ids. `raid_response.py` reads one as villagers going back to work. |
| 18 | unknown | AI players only. |
| 19 | tribute* | Uses the short header (`u32 0` for the second player). i32 resource (as market), i32 recipient player, f32 amount, f32 tax (20% of the amount at the start; Tax Collectors give `TributePenalty` -0.10 and Ambassadors set it to 0), u8 1. Seen twice, in one 6-player game (1100 gold with 220 tax, 706 gold with 140.8). The sender pays the amount and the recipient gets the amount less the tax (1000 food at 20% costs 1000 and delivers 800, per the user, 2026-11-24). |
| 20 | — | Single-player games only, once each, from the recorder, payload f32 2.0. Maybe game speed. |
| 34 | town bell* | Names only town centers and settlements. Comes in pairs on one town center 3-60 s apart, so it looks like a toggle (ring, then all-clear) with identical bytes, as auto-queue is; `raid_response.py` reads it so. Not confirmed in a test game. |
| 35 | auto scout event* | One unit and one point, payload -1 or 332 (Obelisk). AI players, mostly. |
| 37 | change control group* | Bursts of one command per unit; second byte 1, 2, 3 or 5, like a group number. |
| 38 | repair* | AI players, mostly. |
| 41 | taunt* | AI players, at 5 s into the game and later. |
| 55 | unknown | f32 x, y, z and no units. |
| 67 | toggle auto unit ability* | Rare. |
| 68 | time shift* | Rare. One unit, one point. |
| 70, 81 | — | Single-player games, named by the player entity. 81 carries map positions. |
| 71 | seek shelter* | Rare. |
| 75 | prebuy god power* | AI players only. |
| 76 | — | Turn 0 only, before the auto-queue commands. |

Game data tables are located by their root element name (`proto`, `techtree`, `civs`,
`powers`, `protounitcommands`, `stancedata`, ...) rather than by position.

## Caveats

- Commands are *orders*. A queued unit can be never afforded, and
  units produced by auto-queue are not individually visible. Train and research orders
  name the building given them, so `training.py` can rebuild each building's queue. Type 72
  is research pre-queued by right click: the game takes the click even before the buildings
  the tech requires exist, and it jumps the queue once those stand and it is affordable.
  Timing it from when those buildings should finish, on real post-game age-up times it still
  finished up to about 3 minutes after that estimate, against about 4 seconds for type 1.
- New entities (trained units, buildings) get ids at simulation time, so a
  command referencing a unit id cannot be resolved to a unit type without a
  simulation, unless the unit existed at turn 0. The exception is a building named
  by a `task`: the order's point is usually the building's exact position, the same
  one as its build order.
- Entity ids look like `(reuse counter << 18) | slot`. A slot is reused only after its
  occupant is gone: across 18 games an old id was named after a newer id in its slot
  in 5 of 3,818 cases, against 12% for random pairs. The slot width is inferred (slots
  stayed under 12,346), so bits 16-17 could also be counter bits that never got used.
- Nothing in a replay says when a building finishes. The auto-queue option's click on a new town center comes about
  when it does, which tested `construction.py`'s estimate from build points and builders.
- Fast forward may compress a replay's clock, and nothing found in the file records it. A town center in a single-player
  game played on fast forward took 0.61 of its estimate. Across 83 in multiplayer games the median was 1.13, and no
  game's median fell below 0.94. Multiplayer games all share the launch options `0 0 0 0 1 0 1 0 1`.
- A build order within 2 tiles of an earlier one, a minute or more later, shows the
  earlier building was gone or cancelled. Most same-owner repeats within 30 seconds are
  retries, and players redraw walls often, so `losses.py` ignores both.

## .bar archives

Checked on `game/data/Data.bar`, whose header says version 6. Integers are little-endian, and strings are UTF-16LE.

| Offset | Type | Meaning |
|---|---|---|
| 0x00 | `ESPN` | magic |
| 0x04 | u32 | version (6) |
| 0x08 | u32 | 0x44332211 |
| 0x118 | u32 | number of files |
| 0x120 | u64 | offset of the directory, which runs to the end of the file |

The directory is a `u32` character count and the root folder's name (`game\data\`), then a `u32` file count, then for each
file:

```
u64 offset | u32 unpacked size | u32 stored size | u32 stored size again | u32 name characters | name | u32 (0 where seen)
```

A file whose two sizes differ is compressed, and starts with `alz4`, `u32` unpacked size, `u32` compressed size and `u32` 1,
followed by an LZ4 block, which `gamefiles.py` decompresses. A compiled table (`.XMB`) then starts with `X1` and holds
the same `XR`/`XN` nodes as the snapshot's tables. `strings\English\string_table.txt` is stored uncompressed as UTF-8, one
string per line: `ID = "STR_POWER_BOLT"   ;   Str = "Bolt"`.
