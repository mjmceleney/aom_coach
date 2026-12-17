"""Trade: caravans, their routes and the gold they bring in, rebuilt from orders (see docs/DESIGN-trade.md).

  * caravans: train orders for TradeUnit protos, timed by the market's queue;
  * routes: a task order with the market selected that targets a town center of the player's team sets its rally point,
    and caravans finished there trade between the two. No later order names them, so a caravan stays on its route until
    that town center is lost or its owner's play ends. Caravan deaths are not visible;
  * gold: each trip brings the trade rate for town centers (game data: 0.8 gold per tile) times the market-to-town-center
    distance, 10% more (the Trade action's modifyamount) at an ally's town center, capped at what a caravan carries. So
    a caravan's gold per second is rate x speed / (2 x tile x how much longer the walk is than the straight line).
    Distance cancels out: it only delays the first trip.
"""
from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass, field
from functools import cached_property

from .analysis import WINDOW_S, end_of_play, fmt_time
from .battlefield import Building, battlefield_for
from .combat import researched
from .commands import CommandType as T
from .gamedata import apply_relative, tech_effects
from .mapdata import TILE
from .places import Places
from .replay import Replay, cached_on
from .training import research_items, training_items

SAMPLE_S = 60
PATH_RANGE = (1.0, 1.5)     # the walk against the straight line: high estimate, low estimate
RATE_TARGET = 'AbstractTownCenter'
# flags
MIN_CARAVANS = 5            # fewer trading than this counts as no real trade
TRADE_GRACE_S = 180         # time allowed to start trading after gold runs low, or to re-route after a cut
REFERENCE_CARAVANS = 10     # what a gold_without_trade flag is priced at
FLAGS = ('gold_without_trade', 'trade_route_cut')  # the economy review's trade flags

ASSUMPTIONS = [
    'Routes come from ORDERS: a task order with a market selected that targets a town center of the player\'s team sets '
    'its rally point, and every caravan finished there while it stands trades between the two. The rally steers only new '
    'caravans. Caravans sent by direct orders (games against the AI) count as trained with no route seen.',
    'A caravan trades until the town center at the far end is lost or its owner\'s play ends. Caravan deaths are not '
    'visible, so later trade gold is the most it could have been.',
    'Gold per trip is the game data\'s trade rate for town centers (0.8 gold per tile) times the straight-line distance '
    'from the market, 10% more at an ally\'s town center than at your own, capped at what a caravan carries, with trade '
    'and speed techs applied. A caravan\'s gold per second does not depend on the distance: the high estimate walks the '
    'straight line, the low one a path 1.5 times longer.',
    'A market no order links to a position is taken to be the player\'s market built most recently before its rally order.',
]


@dataclass
class Route:
    market: int                     # entity id of the market
    market_xz: tuple[float, float]
    tc: Building
    set_at: float
    joined: list[float] = field(default_factory=list)  # when each caravan on it finished training
    ends: float = math.inf


class Trade:
    """One player's caravans and routes, and the gold they brought in."""

    def __init__(self, replay: Replay, player):
        self.replay, self.player = replay, player
        self.end = end_of_play(replay, player.id)
        bf = self.bf = battlefield_for(replay)
        self.items = [i for i in training_items(replay)[player.id]
                      if 'TradeUnit' in i.proto.unittypes and i.finished <= self.end]
        culture = next((c.culture for c in replay.data.civs if c.name == player.civ), None)
        self.proto = self.items[0].proto if self.items else replay.data.find(f'Caravan{culture}')
        self.ally_bonus = ally_bonus(self.proto)
        self.has_ally = any(p.team == player.team and p.id != player.id for p in replay.players)
        markets = {i.building for i in self.items}
        team_tcs = {b.id: b for b in bf.buildings
                    if b.id is not None and b.kind == 'town_center' and bf.team[b.owner] == player.team}
        rallies = defaultdict(list)  # market id -> [(when, town center or None)]
        for c in replay.commands_for(player.id):
            if c.type == T.TASK and c.units and c.units[0] in markets and c.seconds <= self.end:
                dest = team_tcs.get(c.target_unit)
                for m in c.units:
                    if m in markets:
                        rallies[m].append((c.seconds, dest))
        self.routes: list[Route] = []
        self.unrouted = 0
        by_rally = {}
        for i in self.items:
            standing = [r for r in rallies[i.building] if r[0] <= i.finished]
            if not standing or standing[-1][1] is None:
                self.unrouted += 1
                continue
            t, tc = standing[-1]
            if (i.building, t) not in by_rally:
                mxz = self._market_xz(i.building, t)
                if mxz is None:
                    self.unrouted += 1
                    continue
                route = Route(i.building, mxz, tc, t, ends=min(tc.lost_at, self.end))
                by_rally[(i.building, t)] = route
                self.routes.append(route)
            by_rally[(i.building, t)].joined.append(i.finished)

    def _market_xz(self, market: int, t: float) -> tuple[float, float] | None:
        mine = [b for b in self.bf.buildings if b.owner == self.player.id and b.name.startswith('Market')]
        if not mine:
            return None
        linked = next((b for b in mine if b.id == market), None)
        before = [b for b in mine if b.at <= t] or mine
        return (linked or max(before, key=lambda b: b.at)).xz

    # --- rates --------------------------------------------------------------------------------------

    def _upgraded(self, t: float) -> tuple[float, float, float]:
        """(rate, speed, carry) with the techs researched by a time."""
        rate0, speed0, carry0 = rate, speed, carry = base_rates(self.proto)
        if self.proto is None:
            return rate, speed, carry
        types = self.proto.unittypes | {self.proto.name}
        for tech in researched(self.replay, self.player, t):
            for e in tech_effects(tech):
                a = e.attrs
                if a.get('type') != 'Data' or not any(x.text in types for x in e.findall('target')):
                    continue
                sub, op, amt = (a.get('subtype') or '').lower(), a.get('relativity', 'Absolute'), float(a.get('amount') or 0)
                if sub == 'workrate' and a.get('action') == 'Trade' and a.get('unittype') == RATE_TARGET:
                    rate = apply_relative(op, rate, rate0, amt)
                elif sub == 'maximumvelocity':
                    speed = apply_relative(op, speed, speed0, amt)
                elif sub == 'carrycapacity' and a.get('resource') == 'Gold':
                    carry = apply_relative(op, carry, carry0, amt)
        return rate, speed, carry

    @cached_property
    def _rates_by_tech(self) -> list[tuple[float, tuple[float, float, float]]]:
        """(from when, (rate, speed, carry)), once for each change in what the player had researched."""
        times = sorted({0.0} | {r.finished for r in research_items(self.replay)[self.player.id] if r.finished <= self.end})
        return [(t, self._upgraded(t)) for t in times]

    def rates_at(self, t: float) -> tuple[float, float, float]:
        return next(r for s, r in reversed(self._rates_by_tech) if s <= t)

    @staticmethod
    def distance(route: Route) -> float:
        return math.dist(route.market_xz, route.tc.xz)

    def trip_gold(self, route: Route, t: float) -> float:
        """Gold one trip on the route brings in at a time."""
        rate, _, carry = self.rates_at(t)
        bonus = 1 + self.ally_bonus if route.tc.owner != self.player.id else 1
        return min(rate * self.distance(route) / TILE * bonus, carry)

    def gold_per_s(self, route: Route, t: float, path: float) -> float:
        """Gold one caravan on the route brings in per second at a time, for a walk `path` times the straight line."""
        d, speed = self.distance(route), self.rates_at(t)[1]
        return self.trip_gold(route, t) * speed / (2 * d * path) if d and speed else 0.0

    def trading(self, route: Route, t: float, path: float = PATH_RANGE[0]) -> int:
        """Caravans on the route that had reached the town center by a time and were still trading."""
        if not route.set_at <= t < route.ends:
            return 0
        walk = self.distance(route) * path / max(self.rates_at(t)[1], 0.1)
        return sum(j + walk <= t for j in route.joined)

    def gold_at(self, t: float) -> tuple[int, float, float]:
        """(caravans trading, low and high gold per second) at a time."""
        n = sum(self.trading(r, t) for r in self.routes)
        lo = sum(self.trading(r, t, PATH_RANGE[1]) * self.gold_per_s(r, t, PATH_RANGE[1]) for r in self.routes)
        hi = sum(self.trading(r, t) * self.gold_per_s(r, t, PATH_RANGE[0]) for r in self.routes)
        return n, lo, hi

    def gold_between(self, a: float, b: float, path: float = sum(PATH_RANGE) / 2) -> float:
        """Gold from trade between two times, at a walk `path` times the straight line (the middle estimate)."""
        return sum(self.trading(r, t, path) * self.gold_per_s(r, t, path) * SAMPLE_S
                   for t in range(int(a) + SAMPLE_S // 2, int(b), SAMPLE_S) for r in self.routes)

    def caravan_gold_per_s(self, t: float, ally: bool, path: float = sum(PATH_RANGE) / 2) -> float:
        """What one caravan would bring in per second at a time, trading with an ally's town center or the player's own,
        with the player's techs then."""
        rate, speed, _ = self.rates_at(t)
        return rate / TILE * (1 + self.ally_bonus if ally else 1) * speed / (2 * path)

    # --- flags -----------------------------------------------------------------------------------------

    def route_cuts(self) -> list[dict]:
        """Routes whose town center was lost, with no new route set at that market soon after."""
        out = []
        for r in self.routes:
            if r.ends >= self.end - TRADE_GRACE_S:
                continue
            n = self.trading(r, r.ends - 1)
            rerouted = any(x.market == r.market and r.ends <= x.set_at <= r.ends + TRADE_GRACE_S for x in self.routes)
            if n and not rerouted:
                out.append({'when': fmt_time(r.ends), 'route_to': f"{self.bf.names[r.tc.owner]}'s town center",
                            'caravans_trading': n,
                            'cost_est': int(round(n * self.gold_per_s(r, r.ends, sum(PATH_RANGE) / 2)
                                                  * (self.end - r.ends), -1))})
        return out


def _trade_action(proto):
    if proto is None or proto.node is None:
        return None
    return next((a for a in proto.node.findall('protoaction') if a.findtext('name') == 'Trade'), None)


def ally_bonus(proto) -> float:
    """How much more a trip pays at an ally's town center than at the player's own (0.1 is 10%)."""
    a = _trade_action(proto)
    return float(a.findtext('modifyamount') or 0) if a is not None else 0.0


def base_rates(proto) -> tuple[float, float, float]:
    """(trade gold per tile at town centers, speed, gold carried) of a caravan before upgrades."""
    if (a := _trade_action(proto)) is None:
        return 0.0, 0.0, 0.0
    node = proto.node
    rate = next((float(r.text) for r in a.findall('rate') if r.attrs.get('type') == RATE_TARGET), 0.0)
    carry = next((float(c.text) for c in node.findall('carrycapacity') if c.attrs.get('resourcetype') == 'Gold'), math.inf)
    return rate, float(node.findtext('maxvelocity') or 0), carry


def trade_for(replay: Replay, player) -> Trade:
    """A player's one Trade for a replay."""
    cache = cached_on(replay, 'trade', dict)
    if player.id not in cache:
        cache[player.id] = Trade(replay, player)
    return cache[player.id]


def gold_without_trade(tr: Trade, gold_low_at: float) -> dict | None:
    """Gold near the base ran low at `gold_low_at` and fewer than MIN_CARAVANS were trading soon after."""
    check = gold_low_at + TRADE_GRACE_S
    if check >= tr.end or tr.proto is None or (n := tr.gold_at(check)[0]) >= MIN_CARAVANS:
        return None
    per_s = tr.caravan_gold_per_s(check, ally=tr.has_ally)  # in a team game, trading with an ally
    gain = REFERENCE_CARAVANS * (per_s * (tr.end - check) - sum(tr.proto.cost.values()))
    return {'from': fmt_time(check), 'caravans_trading': n, 'caravans_trained': len(tr.items),
            'first_caravan_at': fmt_time(tr.items[0].finished) if tr.items else None,
            'cost_est': max(int(round(gain, -1)), 0)}


# --- review ------------------------------------------------------------------------------------------------

def _summary(tr: Trade) -> dict:
    return {'caravans_trained': len(tr.items),
            'first_caravan_at': fmt_time(tr.items[0].finished) if tr.items else None,
            'most_trading': max((tr.gold_at(t)[0] for t in range(SAMPLE_S // 2, int(tr.end), SAMPLE_S)), default=0),
            'trade_gold_est': _range(tr.gold_between(0, tr.end, PATH_RANGE[1]), tr.gold_between(0, tr.end, PATH_RANGE[0]))}


def _range(lo: float, hi: float) -> str:
    return f'{round(lo, -1):.0f}-{round(hi, -1):.0f}'


def lobby_trade(replay: Replay) -> list[dict]:
    """Caravans and estimated trade gold for every player, for comparing the lobby."""
    return [{'player': p.name, 'team': p.team, **_summary(trade_for(replay, p))} for p in replay.players]


def trade_review(replay: Replay, player) -> dict:
    tr = trade_for(replay, player)
    places = Places(tr.bf, replay.me.id if replay.me else None)
    routes = []
    for r in tr.routes:
        routes.append({'set_at': fmt_time(r.set_at),
                       'from': f"{player.name}'s market ({places.name(r.market_xz, r.set_at)})",
                       'to': f"{tr.bf.names[r.tc.owner]}'s town center ({places.name(r.tc.xz, r.set_at)})",
                       'distance_tiles': round(tr.distance(r) / TILE),
                       'gold_per_trip_est': round(tr.trip_gold(r, r.set_at)),
                       'caravans': len(r.joined), 'first_trading_at': fmt_time(min(r.joined)),
                       'cut_at': fmt_time(r.ends) if r.ends < tr.end else None})
    timeline = []
    for a in range(0, int(tr.end), WINDOW_S):
        b = min(a + WINDOW_S, tr.end)
        timeline.append({'window': f'{fmt_time(a)}-{fmt_time(b)}', 'caravans_trading': tr.gold_at((a + b) / 2)[0],
                         'trade_gold_est': _range(tr.gold_between(a, b, PATH_RANGE[1]), tr.gold_between(a, b, PATH_RANGE[0]))})
    from .gathering import economy_review, gathering_for  # gathering builds on this module
    flags = {k: v for k, v in economy_review(replay, player, gathering_for(replay, player))['flags'].items()
             if k in FLAGS}
    own, ally = (tr.caravan_gold_per_s(tr.end, ally=a) * 60 for a in (False, True))
    advice = [f'One caravan brings in about {own:.0f} gold a minute with your upgrades at your own town center and '
              f'{ally:.0f} at an ally\'s, at any distance, and never runs out: start them before the gold near your base '
              'does.']
    if 'trade_route_cut' in flags:
        advice.append('When the town center at the end of a route falls, set the market\'s rally point on another town '
                      'center of your team and send the caravans there, or they stop earning.')
    if any(r.tc.owner != player.id for r in tr.routes):
        advice.append('Trading with an ally puts the route through their base: it is only as safe as their town center.')
    short_or_exposed = []
    own_home = places.map.homes.get(player.id)
    enemy_homes = [places.map.homes[p.id] for p in replay.players if p.team != player.team and p.id in places.map.homes]
    for r in tr.routes:
        dist_tiles = round(tr.distance(r) / TILE)
        issues = []
        if dist_tiles < 40:
            issues.append(f'short route ({dist_tiles} tiles; high turnaround overhead)')
        if own_home and enemy_homes and min(math.dist(r.market_xz, eh) for eh in enemy_homes) < math.dist(r.market_xz, own_home):
            issues.append('market is closer to an enemy base than your own')
        if issues:
            short_or_exposed.append({'set_at': fmt_time(r.set_at), 'distance_tiles': dist_tiles, 'issues': issues})
    if short_or_exposed:
        flags['short_or_exposed_trade_routes'] = short_or_exposed
    return {'player': player.name, 'god': player.civ, **_summary(tr), 'caravans_without_a_route_seen': tr.unrouted,
            'routes': routes, 'timeline': [w for w in timeline if w['caravans_trading'] or w['trade_gold_est'] != '0-0'],
            'lobby': lobby_trade(replay), 'flags': flags, 'advice': advice, 'assumptions': ASSUMPTIONS}
