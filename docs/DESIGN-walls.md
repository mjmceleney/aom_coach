# Walls: what they were worth

From the user: a teammate's best play in a game was walling, and the review said nothing about it. Walls (and lines of
buildings, forests and cliffs) make armies walk around them, so their worth is the walk they add. `walls.py` measures
it on a map of the terrain and adds `walls` to the digest's `raiding_and_defending` area.

## The map

Routes are walked on the map in terrain.py (docs/DESIGN-map.md): cliffs, rock and deep water, then Mother Nature's
trees, mines, bushes and settlements, the players' buildings and their walls, each standing over its part of the game.
The mover's own team's walls have gates, so they do not block it.

Forests sit on the tiles in a checkerboard (neighbours 2.83 units apart, touching at the corners), so units may not step
diagonally past a blocked tile: a forest is solid and a one-tile gap is a way through.

**Walls.** A wall drag is one turn's wall orders from one player: `BUILD` orders for its segments and some posts, and
`BUILD_WALL` (type 69) orders for the other posts, all with the same facing. The wall runs across its facing, so the drag
is a straight line from its first post to its last, 2 units thick. Joining the pieces this way leaves no slivers between
them, and gates block enemies anyway. It stands from when its last piece should have been finished (construction.py)
until any piece of it is lost, and a drag with a piece left unfinished never stands.

## Routes

A* over the grid, 8 ways, a diagonal step √2. Walls can only make a route longer, so the route without the player's walls
is found first; only when it crosses one of their wall tiles is the route with them found too. Routes start and end at the
nearest free tile within 6.

**Enemy moves slowed.** Every enemy army order (`bf.groups`): from where those units were last sent (their median point,
within 4 minutes, as for raid arrival) to where they were sent now, at the mover's median army speed. Only orders with one
of the player's walls standing roughly between the two points are searched: the way through the wall's middle at most 1.5
times the straight line, plus the wall's length. A move 5+ s longer is listed; one player's slowed orders within 60 s are
one move. `army_minutes_lost_est` adds units × seconds, a closed route counting 60 s.

**Walk from enemy bases.** At the end of judged play, from each enemy's starting town center to the player's economic
site the walls put furthest away, when that is 5+ s.

**Enemy orders onto your walls.** Orders naming one of the player's wall pieces as their target: a wall that was attacked
was in someone's way. Only pieces an order has named are known.

## What it found (2026-11-24, 15 multiplayer replays)

- Alfheim (3v3): player 2's three walls each close a gap, from a rock plateau or a building to a line of
  trees, but there is open ground near each, so they add at most 7-8 s to any enemy route and slowed no move. Player 1's
  wall made player 4's 26 units walk about 38 s further at 14:28 (35 s before mines and bushes blocked too), and
  fell at 14:58.
- Watering Hole: player 6's seven walls chain the ponds together and close off their corner of the map from all
  three enemy bases by 10:00. No enemy army move was slowed: nobody tried to walk in.
- Megalopolis and Savannah: walls hit 4-13 times, slowing 3-5 moves for 40-70 army minutes.
- All of it runs in under 3 s a game; the grid is built in about 1 s.

## Not known

- Trees cut without an order naming them (villagers move on to the next tree by themselves), so a forest chopped through
  stays solid here and a wall behind it reads as worth more than it was.
- Gates, and wall pieces destroyed without an order naming them.
- Whether a wall kept raiders from trying at all: nothing in the orders shows a raid not sent. The coaching guide says
  not to call a wall wasted because it slowed no move.
- Missed raids (`raids_not_taken`) use the same routes (docs/DESIGN-economy-review.md).
