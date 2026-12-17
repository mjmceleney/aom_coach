"""The map at turn 0: settlements, relics, gold and fish, plus the settlement race rebuilt from town center orders.

Positions come from the replay's world state, so they are exact. Who took a settlement comes from orders: a town
center order lands exactly on a settlement, but it may not have been finished, and losing one later is not visible.

A starting town center's spot can only take a new town center once the old one is gone, so an order there shows the
original had likely been destroyed by then.

Places are named after bases and map features, never coordinates, because players cannot see coordinates.
"""
from __future__ import annotations

import math
import statistics
from collections import Counter, deque
from typing import Callable

from .analysis import fmt_time
from .commands import CommandType as T
from .construction import finish_times
from .losses import MIN_REBUILD_S
from .replay import Replay, cached_on
from .snapshot import WorldEntity

ON_SITE = 1             # a town center order this close to a settlement or starting spot is on it
SETTLEMENT_R = 25       # a point this close to a settlement is at it
GOLD_R = 20             # a point this close to a gold mine is at it
FISH_R = 20             # a point this close to fish is on the water there
CENTER_R = 30           # a point this close to the middle of the starting bases is in the middle of the map
TILE = 2.0              # map units across one terrain tile
RANKS = {1: 'nearest', 2: '2nd-nearest', 3: '3rd-nearest'}

ASSUMPTIONS = [
    'Settlement positions are exact (from the replay\'s starting map). Claims come from ORDERS: a town center order '
    'may never have been finished, and a town center lost later is not visible.',
    '"Nearest" means nearest to a player\'s starting town center in a straight line; terrain and water are ignored.',
    'A new town center ordered on a starting town center\'s spot means the original was likely destroyed by then.',
    '"finished_about" is an estimate from the building\'s build points and the villagers sent to it. It is usually a few '
    'seconds early, because walking to the site is not counted, and later than this if builders were pulled away.',
]


def player_bases(replay: Replay) -> dict[int, tuple[float, float]]:
    """Each player's starting town center, or the middle of their first buildings if the replay's world is unreadable."""
    bases = {e.owner: (e.x, e.z) for e in replay.world if e.owner and (pr := replay.data.proto(e.proto_id))
             and 'AbstractTownCenter' in pr.unittypes}
    for p in replay.players:
        if p.id in bases:
            continue
        pts = [c.pos for c in replay.commands_for(p.id) if c.type == T.BUILD and c.pos][:6]
        if pts:
            bases[p.id] = (statistics.median(x for x, _, _ in pts), statistics.median(z for _, _, z in pts))
    return bases


def _xz(e: WorldEntity) -> tuple[float, float]:
    return (e.x, e.z)


def _tiles_from(width: int, depth: int, is_source: list[bool]) -> list[float]:
    """Each tile's distance in tiles from the nearest source tile, stepping sideways (inf if there are none)."""
    dist = [0 if s else math.inf for s in is_source]
    queue = deque(i for i, s in enumerate(is_source) if s)
    while queue:
        i = queue.popleft()
        x, z = divmod(i, depth)
        for nx, nz in ((x + 1, z), (x - 1, z), (x, z + 1), (x, z - 1)):
            if 0 <= nx < width and 0 <= nz < depth and dist[nx * depth + nz] == math.inf:
                dist[nx * depth + nz] = dist[i] + 1
                queue.append(nx * depth + nz)
    return dist


def tiles_from_shore(replay: Replay) -> Callable[[tuple[float, float]], float]:
    """How many tiles out to sea a point is (positive), or how far inland (negative, -inf on a map with no water).
    Shallows count as water. Worked out once per replay."""
    def _build():
        layers = replay.terrain
        width, depth, tiles = (layers.width, layers.depth, layers.water) if layers else (1, 1, b'\xff')
        is_land = [t == 0xff for t in tiles]
        from_land, from_water = _tiles_from(width, depth, is_land), _tiles_from(width, depth, [not x for x in is_land])

        def lookup(xz) -> float:
            i, j = min(max(int(xz[0] // TILE), 0), width - 1), min(max(int(xz[1] // TILE), 0), depth - 1)
            return from_land[i * depth + j] or -from_water[i * depth + j]
        return lookup
    return cached_on(replay, 'tiles_from_shore', _build)


class GameMap:
    def __init__(self, replay: Replay):
        self.replay = replay
        self.homes = player_bases(replay)
        self.settlements: list[WorldEntity] = []
        self.relics: list[WorldEntity] = []
        self.gold: list[WorldEntity] = []
        self.fish: list[WorldEntity] = []
        self.starting_ships = 0
        for e in replay.world:
            if not (pr := replay.data.proto(e.proto_id)):
                continue
            if e.owner:
                self.starting_ships += 'AbstractTransportShip' in pr.unittypes
            elif 'AbstractSettlement' in pr.unittypes:
                self.settlements.append(e)
            elif pr.name == 'Relic':
                self.relics.append(e)
            elif 'GoldResource' in pr.unittypes:
                self.gold.append(e)
            elif 'FishResource' in pr.unittypes:
                self.fish.append(e)
        # each settlement ranks among those closest to the same player: "Pebble's 2nd-nearest settlement"
        self._ranks: dict[int, tuple[int, int]] = {}
        seen: Counter = Counter()
        for e in sorted(self.settlements, key=lambda e: self.nearest_home(_xz(e))[1]):
            pid = self.nearest_home(_xz(e))[0]
            if pid is not None:
                seen[pid] += 1
                self._ranks[e.id] = (pid, seen[pid])

    def nearest_home(self, xz) -> tuple[int | None, float]:
        return min(((pid, math.dist(h, xz)) for pid, h in self.homes.items()), key=lambda x: x[1], default=(None, math.inf))

    def fish_distance(self, xz) -> float | None:
        return min((math.dist(_xz(e), xz) for e in self.fish), default=None)

    def settlement_name(self, e: WorldEntity, owner: Callable[[int], str]) -> str:
        if e.id not in self._ranks:
            return 'a settlement'
        pid, rank = self._ranks[e.id]
        return f'{owner(pid)} {RANKS.get(rank, f"{rank}th-nearest")} settlement'

    def feature_name(self, xz, owner: Callable[[int], str]) -> str | None:
        """The map feature a point is at, in words a player can find, or None."""
        at = lambda objs, r: min(((d, e) for e in objs if (d := math.dist(_xz(e), xz)) <= r), key=lambda x: x[0], default=None)
        if found := at(self.settlements, SETTLEMENT_R):
            return self.settlement_name(found[1], owner)
        pid = self.nearest_home(xz)[0]
        gold, fish = at(self.gold, GOLD_R), at(self.fish, FISH_R)
        if pid is not None and gold and (not fish or gold[0] <= fish[0]):
            return f'the gold mine nearest {owner(pid)} home base'
        if pid is not None and (fish or tiles_from_shore(self.replay)(xz) > 0):
            return f'the water nearest {owner(pid)} home base'
        if len(self.homes) > 1:
            middle = (statistics.mean(x for x, _ in self.homes.values()), statistics.mean(z for _, z in self.homes.values()))
            if math.dist(middle, xz) <= CENTER_R:
                return 'the middle of the map'
        return None


def game_map_for(replay: Replay) -> GameMap:
    """The replay's one GameMap, built once."""
    return cached_on(replay, 'game_map', lambda: GameMap(replay))


def _town_center_orders(replay: Replay) -> list[tuple[float, int, tuple[float, float]]]:
    return sorted((c.seconds, c.player, (c.pos[0], c.pos[2])) for c in replay.commands
                  if c.type == T.BUILD and c.pos and (pr := replay.data.proto(c.proto_id))
                  and 'AbstractTownCenter' in pr.unittypes)


def settlement_claims(replay: Replay, gm: GameMap) -> dict[int, list[tuple[float, int]]]:
    """Settlement id -> (time, player) of each player's first town center order on it, earliest first."""
    orders = _town_center_orders(replay)
    claims = {}
    for e in gm.settlements:
        first: dict[int, float] = {}
        for t, pid, xz in orders:
            if math.dist(xz, _xz(e)) <= ON_SITE:
                first.setdefault(pid, t)
        claims[e.id] = sorted((t, pid) for pid, t in first.items())
    return claims


def destroyed_starts(replay: Replay, gm: GameMap) -> list[dict]:
    """New town centers ordered on starting spots: the original was likely gone by then."""
    out, seen = [], set()
    for t, pid, xz in _town_center_orders(replay):
        for owner, home in gm.homes.items():
            if math.dist(home, xz) <= ON_SITE and owner not in seen:
                seen.add(owner)
                out.append({'t': t, 'owner': owner, 'ordered_by': pid})
    return out


def settlement_review(replay: Replay, player) -> dict:
    gm = game_map_for(replay)
    names = {p.id: p.name for p in replay.players}
    team = {p.id: p.team for p in replay.players}
    owner = lambda pid: f"{names[pid]}'s"
    out = {'player': player.name, 'assumptions': ASSUMPTIONS, 'settlements_on_map': len(gm.settlements)}
    if not gm.settlements:
        out['note'] = 'this map has no settlements to claim'
    claims = settlement_claims(replay, gm)
    who = lambda t, pid: f'{names[pid]} {fmt_time(t)}'
    orders = _town_center_orders(replay)
    rows = []
    for e in gm.settlements:
        c = claims[e.id]
        here = [(t, pid) for t, pid, xz in orders if math.dist(xz, _xz(e)) <= ON_SITE]
        same_team = lambda pid: pid == player.id or (player.team is not None and team[pid] == player.team)
        rows.append({'settlement': gm.settlement_name(e, owner), 'first_ordered_by': who(*c[0]) if c else None,
                     'also_ordered_by': [who(*x) for x in c[1:]],
                     'rebuilt_after_likely_loss': [who(*b) for a, b in zip(here, here[1:]) if b[0] - a[0] >= MIN_REBUILD_S],
                     'team': None if not c else 'yours' if same_team(c[0][1]) else 'enemy',
                     '_t': c[0][0] if c else math.inf})
    rows.sort(key=lambda r: r.pop('_t'))
    by_player = []
    ready = finish_times(replay)
    finished = {(c.player, c.seconds): ready[id(c)] for c in replay.commands
                if id(c) in ready and (pr := replay.data.proto(c.proto_id)) and 'AbstractTownCenter' in pr.unittypes}
    for p in replay.players:
        times = sorted(t for c in claims.values() for t, pid in c if pid == p.id)
        by_player.append({'player': p.name, 'team': 'yours' if (p.id == player.id or (player.team is not None and p.team == player.team)) else 'enemy',
                          'settlements_ordered': len(times), 'ordered_at': [fmt_time(t) for t in times],
                          'finished_about': [fmt_time(finished.get((p.id, t), t)) for t in times]})
    lost_starts = [{'site': f'{owner(d["owner"])} starting town center', 'new_one_ordered_by': names[d['ordered_by']],
                    'at': fmt_time(d['t'])} for d in destroyed_starts(replay, gm)]
    firsts = {p.id: min((t for c in claims.values() for t, pid in c if pid == p.id), default=None) for p in replay.players}
    advice = []
    if gm.settlements and not any(claims.values()):
        advice.append(f'Nobody ordered a town center on any of the {len(gm.settlements)} settlements, so they did not '
                      'separate the players in this game.')
    elif gm.settlements:
        taken = Counter(team[c[0][1]] for c in claims.values() if c)
        advice.append(f'{sum(taken.values())} of {len(gm.settlements)} settlements were claimed: {player.name}\'s team first on '
                      f'{taken.get(player.team, 0)}, the enemy on {sum(taken.values()) - taken.get(player.team, 0)}.')
        others = [t for pid, t in firsts.items() if pid != player.id and t is not None]
        if firsts[player.id] is None:
            advice.append(f'{player.name} ordered no town center on a settlement.')
        elif others:
            advice.append(f'{player.name}\'s first expansion was ordered at {fmt_time(firsts[player.id])}; the others\' median was '
                          f'{fmt_time(statistics.median(others))}, earliest {fmt_time(min(others))}.')
        mine = [e for e in gm.settlements if gm._ranks.get(e.id, (None,))[0] == player.id]
        for e in mine:
            c = claims[e.id]
            if c and not (c[0][1] == player.id or (player.team is not None and team[c[0][1]] == player.team)):
                advice.append(f'{gm.settlement_name(e, owner).capitalize()} went to the enemy first: '
                              f'{who(*c[0])}.')
            elif not c:
                advice.append(f'{gm.settlement_name(e, owner).capitalize()} was never claimed.')
    out.update({'settlements': rows, 'by_player': by_player, 'advice': advice})
    if lost_starts:
        out['starting_town_centers_likely_destroyed'] = lost_starts
    return out


def scouting_review(replay: Replay, places, player) -> dict:
    """Early-game scouting (0-6 min) inferred from orders away from own base and near enemy bases / settlements."""
    from .analysis import end_of_play
    from .commands import CommandType as T
    gm = places.map
    own_home = gm.homes.get(player.id)
    if own_home is None:
        return {}
    enemy_homes = [(p.id, gm.homes[p.id]) for p in replay.players
                   if p.team != player.team and p.id in gm.homes]
    away_r = 45 * TILE
    enemy_r = 55 * TILE
    settle_r = 25 * TILE
    away_orders = 0
    first_enemy_at: float | None = None
    visited_settlements: set[int] = set()
    for c in replay.commands_for(player.id):
        if c.seconds > 360:
            break
        if c.type not in (T.TASK, 35):  # 35 = auto-scout
            continue
        pt = c.points[0] if c.points else c.pos
        if not pt:
            continue
        xz = (pt[0], pt[2])
        if math.dist(xz, own_home) > away_r:
            away_orders += 1
        for _, eh in enemy_homes:
            if math.dist(xz, eh) <= enemy_r and (first_enemy_at is None or c.seconds < first_enemy_at):
                first_enemy_at = c.seconds
        for s in gm.settlements:
            if math.dist(xz, _xz(s)) <= settle_r:
                visited_settlements.add(s.id)
    out: dict = {
        'orders_away_from_base_0_6m': away_orders,
        'first_order_near_enemy_base': fmt_time(first_enemy_at) if first_enemy_at is not None else None,
        'settlements_visited_0_6m': len(visited_settlements),
    }
    if away_orders < 3 and first_enemy_at is None and end_of_play(replay, player.id) >= 360:
        out['flag_little_early_scouting'] = {
            'orders_away_from_base_0_6m': away_orders,
            'settlements_visited_0_6m': len(visited_settlements),
        }
    return out
