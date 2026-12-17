"""What a player's walls were worth: how much further enemy armies had to walk because of them. See docs/DESIGN-walls.md.

Routes are walked on the map in terrain.py. A wall can only make a route longer, so the route without the player's walls
is found first, and only when it crosses one of their walls is the route with them found too.
"""
from __future__ import annotations

import math
import statistics
from collections import defaultdict

from .analysis import end_of_play, fmt_time
from .commands import CommandType as T
from .mapdata import player_bases
from .places import Places
from .raid_response import army_speed, raiders_from
from .replay import Replay
from .terrain import Obstacle, Terrain, terrain_for

MIN_EXTRA_S = 5     # a route this much longer is listed as slowed
BETWEEN = 1.5       # a wall is between two points if the way through it is at most this much longer than straight (plus
                    # its own length): one further off is not checked, which keeps the searches few
MERGE_S = 60        # a player's slowed orders this close together are one move
MAX_LISTED = 8
AWAY_S = 60         # a move the walls closed completely counts as this long, for army_minutes_lost_est

NOTE = ('Routes are walked on a map of the cliffs, rock, deep water, starting forests, mines and other objects, every '
        'building standing then and wall lines, with trees named by gather orders cut. extra_walk_s: how much longer the walk was with your '
        'walls than without them, at the mover\'s median army speed; "no way through" means your walls closed every '
        'route on the map. enemy_moves_slowed: enemy army orders, each walked from where those units were last sent, '
        f'that took {MIN_EXTRA_S}+ s longer (one player\'s within {MERGE_S} s count as one move); army_minutes_lost_est '
        f'is units times seconds, a closed route counting {AWAY_S} s. walk_from_enemy_bases: from each enemy\'s starting '
        'town center to whichever of your economic sites your walls put furthest away, at the end. '
        'enemy_orders_onto_your_walls: enemy orders naming one of your wall pieces as their target. Trees cut without an '
        'order naming them are not known, so a wall behind a forest that was chopped through can read as worth more than '
        'it was.')


def _seconds(extra: float, speed: float) -> int | str:
    return 'no way through' if extra == math.inf else round(extra / speed)


def _orders_slowed(terrain: Terrain, places: Places, player, mine: list[Obstacle], end: float) -> list[dict]:
    """Enemy army orders that the player's walls made walk further: from where the units were last sent to where they
    were sent now, at the mover's median army speed. Orders by one player close together are one move."""
    replay, bf = terrain.replay, terrain.bf
    moves, last_by_pid = [], {}
    for t, pid, n, xz in bf.groups:
        if bf.team[pid] == player.team or t >= end:
            continue
        up = [o for o in mine if o.start <= t < o.end]
        start = up and raiders_from(bf, {'t': t, 'attacker_id': pid, 'xz': xz})
        if not start:
            continue
        origin = (statistics.median(x for x, _ in start), statistics.median(z for _, z in start))
        straight = math.dist(origin, xz)
        if not any(math.dist(origin, o.where) + math.dist(o.where, xz) <= BETWEEN * straight + 2 * o.half for o in up):
            continue
        extra = terrain.extra_walk(t, pid, (player.id,), origin, xz)
        if not extra or (seconds := extra / army_speed(replay, pid, t)) < MIN_EXTRA_S:
            continue
        if (last := last_by_pid.get(pid)) and t - last['t'] <= MERGE_S:
            last.update(t=t, units=max(last['units'], n), seconds=max(last['seconds'], seconds))
            last['extra_walk_s'] = _seconds(last['seconds'], 1)
            continue
        row = {'t': t, 'pid': pid, 'when': fmt_time(t), 'mover': bf.names[pid], 'units': n,
               'from': places.name(origin, t), 'to': places.name(xz, t), 'seconds': seconds,
               'extra_walk_s': _seconds(seconds, 1)}
        moves.append(row)
        last_by_pid[pid] = row
    return moves


def wall_review(replay: Replay, places: Places, player) -> dict:
    """The player's walls, the enemy army moves they made walk further, and how much further they put the player's
    economy from each enemy home base."""
    terrain = terrain_for(replay)
    mine = [o for o in terrain.obstacles if o.kind == 'wall' and o.owner == player.id]
    if not mine:
        return {}
    bf, end = terrain.bf, end_of_play(replay, player.id)
    cost = defaultdict(float)
    for c in replay.commands_for(player.id):
        if c.type in (T.BUILD, T.BUILD_WALL) and (pr := replay.data.proto(c.proto_id)) and 'AbstractWall' in pr.unittypes:
            for k, v in pr.cost.items():
                cost[k] += v
    slowed = _orders_slowed(terrain, places, player, mine, end)
    homes, at = player_bases(replay), end - 1
    sites = [s.centre(at) for s in bf.sites if s.owner == player.id and s.at(at)]
    routes = []
    for foe in (p for p in replay.players if p.team != player.team and p.id in homes):
        speed = army_speed(replay, foe.id, at)
        extra, xz = max(((terrain.extra_walk(at, foe.id, (player.id,), homes[foe.id], xz) or 0, xz) for xz in sites),
                        default=(0, None), key=lambda e: e[0])
        if extra / speed >= MIN_EXTRA_S:
            routes.append({'from': f"{foe.name}'s home base", 'to': places.name(xz, at),
                           'extra_walk_s': _seconds(extra, speed)})
    attacked = [c.seconds for c in replay.commands if bf.team.get(c.player) != player.team and c.type == T.TASK
                and any(b.id == c.target_unit for b in bf.walls if b.owner == player.id and b.id is not None)]
    return {'walls': [{'built': fmt_time(o.start), 'where': places.name(o.where, o.start), 'pieces': o.pieces,
                       'lost': fmt_time(o.end) if o.end < math.inf else None} for o in sorted(mine, key=lambda o: o.start)],
            'cost': {k: round(v) for k, v in cost.items()},
            'enemy_moves_slowed': {'moves': len(slowed), 'army_minutes_lost_est': round(sum(
                m['units'] * min(m['seconds'], AWAY_S) for m in slowed) / 60, 1),
                'longest': [{k: v for k, v in m.items() if k not in ('seconds', 't', 'pid')}
                            for m in sorted(slowed, key=lambda m: -m['units'] * m['seconds'])[:MAX_LISTED]]},
            'walk_from_enemy_bases': {'at': fmt_time(at), 'routes': routes},
            'enemy_orders_onto_your_walls': len(attacked), 'note': NOTE}
