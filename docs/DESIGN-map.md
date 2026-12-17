# The map

From the user: one straightforward map parser holding all the map data, including where units cannot walk from the
start, that is easy to update as the game goes on (trees cut down, for example).

Two layers:

- `snapshot.read_terrain` (as `replay.terrain`) reads the replay's terrain chunk into `TerrainLayers`: the map's size, and
  per tile its pass type, ground texture and water body, plus each tile corner's height. Byte layout in docs/FORMAT.md.
- `terrain.Terrain` (one per replay, `terrain_for`) turns that and the starting map's objects into a grid of 2-unit tiles
  that changes over the game, and finds walking routes on it. walls.py uses it.

## What it holds

| Data | From | Asked with |
|---|---|---|
| Size, tile size | the terrain chunk; maps need not be square (Mirage 210 × 280) | `width`, `depth`, `tile_size` |
| Pass type: land, water, underwater, shoreline, rock and cliffs, ice | the terrain chunk | `pass_type(xz)` |
| Water body and its depth | the terrain chunk names the body; its depth is in the game files (`gamefiles.water_depths`, by name) | `water(xz)` |
| Ground height | the terrain chunk, per tile corner, in map units; matches the height of the objects standing there | `height(xz)` |
| Ground texture | the terrain chunk, e.g. `norse\norse_grass_1`; land tiles only (below) | `texture(xz)` |
| Where land units cannot walk from the start | pass types 1, 2 and 4, and water 1 or more deep unless shoreline or ice | `base` |
| What stands on the map | below | `obstacles`, `blocked(t)` |
| Routes | A* over `blocked(t)`; no stepping diagonally past a blocked tile. Searches with walls start from the end walls usually ring (a site, a base), so one finding no way out ends soon | `route`, `extra_walk`, `walled_off` |

## What stands on it

Each `Obstacle` covers the tiles a unit could not stand on without overlapping it (its `obstructionradiusx/z`, grown by
a soldier's 0.5 radius, turned the way it faces), from `start` until `end`.

| Kind | Which | Stands |
|---|---|---|
| `tree` | Mother Nature's trees, one tile each (trees stand at tile centres) | from the start until an order first names the tree |
| `nature` | Mother Nature's other objects that are `Immoveable` and not `NonCollideable` or `NonSolid`: gold mines, berry bushes, settlements, ruins such as columns | the whole game: a mine or bush running out is not visible |
| `building` | starting town centers and towers; ordered buildings except farms, which can be walked over | from the order (or the start) until likely lost (battlefield.py); abandoned ones never |
| `wall` | each wall drag as one straight line (docs/DESIGN-walls.md) | from when its pieces were finished until one was lost |

Animals move and are left out, as are rotting logs, lilies and relics, which units walk through.

**Updating.** `remove(entity, t)` marks a map object gone from a time on. Trees are cut this way as the orders naming
them are read; anything else found to have gone can be taken off the same way. `blocked(t, mover, without)` then gives
the grid at any time: a mover's own team's walls are left out (gates), and so are those of `without`.

## What it leaves out

- Decoration (rocks, grass and other props) and a large map of 4-byte cells: about 80% of the terrain chunk, cosmetic.
- Two per-corner arrays and a per-tile array (`MT`) whose meaning is not known: all 0 or all 1 on most maps.
- The creep map: empty at the start of a game.
- Textures of water and cliff tiles: they hold small indexes into a list not found in the replay, so `texture` gives
  None there.
- Trees cut without an order naming them (villagers move on to the next tree by themselves), mines and bushes that ran
  out, gates, and wall pieces destroyed without an order naming them.
