"""When buildings finish: build points shared out among the builders at work.

From the Age of Mythology wiki's building page: time = build points / unified build rate, where the best builder adds
its full rate, the second 60% of its rate and each one after that 30%. Build points and villager rates come from the
game's data, with the player's techs applied. A build order names its builders and later orders on the spot add builders.

Tested on the auto-queue click a new town center gets when its owner has that option on: across 92 of them it came a
median of 6 seconds after this estimate, 62 of them within 15 seconds. Walking to the site is not modeled, nor are builders who leave, because
shift-queued orders make leaving look earlier than it is: tracking them gave worse estimates. So real times are usually a
little later, and a queued row of buildings by the same builders looks like it was built all at once. Which unit is
building is unknown, so all builders count as the culture's villager. Better builders (Kuafu, hero citizens) finish
sooner, and game-mode settings can too.

Whether a building was left unfinished does track departures, using the shift-queue flag (see commands.py): a builder
leaves when it gets an order more than LEAVE_R away that is not queued, and joins (or comes back) with an order on the
spot. If every builder left with over half its build points to do and none came back, the building was abandoned.
Nearer orders do not count: builders sent to the next foundation of a row still finished the first. Losses.py only trusts this
when no production order names the building, since one that trained or researched anything was finished.
"""
from __future__ import annotations

import itertools
import math

from .commands import CommandType as T
from .gamedata import apply_relative, tech_effects
from .replay import Replay, cached_on
from .training import research_clicks, research_finished, speed_techs

SECOND_SHARE = 0.6
OTHER_SHARE = 0.3
ON_SITE_R = 1.0         # an order on a foundation carries its position; up to 8 tiles gave the same accuracy
LEAVE_R = 50.0          # a builder sent nearer than this, often to the next foundation in a row, may still finish it
ABANDON_SHARE = 0.5     # left with more than this share of its build points to do, it was abandoned: with LEAVE_R, none
                        # of 629 buildings that later trained or researched were flagged across 20 replays
SETTLEMENT_TYPES = frozenset(('Settlement', 'VillageCenter', 'TownCenter'))


def unified_rate(builders: int, rate: float) -> float:
    """Build points per second from this many builders of one rate."""
    if builders < 1:
        return 0.0
    return rate * (1 + (SECOND_SHARE if builders > 1 else 0) + OTHER_SHARE * max(builders - 2, 0))


def _building_types(proto) -> set[str]:
    types = set(proto.unittypes) | {proto.name}
    return types | SETTLEMENT_TYPES if 'AbstractTownCenter' in types else types


def build_points(proto, techs: list[tuple[float, object]], at: float) -> float:
    """The building's build points with the player's techs at that moment."""
    base = float(proto.node.findtext('buildpoints') or 0) if proto.node is not None else 0.0
    points, types = base, _building_types(proto)
    for when, t in techs:
        if when > at:
            break
        for e in tech_effects(t):
            if (e.attrs.get('subtype') or '').lower() == 'buildpoints' and {x.text for x in e.findall('target')} & types:
                points = apply_relative(e.attrs.get('relativity', 'Absolute'), points, base, float(e.attrs.get('amount') or 0))
    return max(points, 0.0)


def _villager_build_rates(villager) -> dict[str, float]:
    """The villager's build rate by building type; {} when it builds nothing."""
    for action in (villager.node.findall('protoaction') if villager is not None and villager.node is not None else ()):
        if action.findtext('name') == 'Build':
            return {r.attrs.get('type'): float(r.text) for r in action.findall('rate')}
    return {}


def villager_builds(data, culture: str, proto) -> bool:
    """Whether the culture's villager can build this building: Norse villagers build only farms, houses and ox cart
    buildings, and their soldiers build the rest."""
    rates = _villager_build_rates(data.find(f'Villager{culture}'))
    return 'Building' in rates or bool(rates.keys() & _building_types(proto))


def builder_rate(data, culture: str, proto, techs: list[tuple[float, object]], at: float) -> float:
    """The culture's villager's rate on this building at that moment. Norse villagers build few buildings, and soldiers
    build at 1."""
    villager = data.find(f'Villager{culture}')
    types, rates = _building_types(proto), _villager_build_rates(villager)
    special = [v for k, v in rates.items() if k != 'Building' and k in types]
    base = special[0] if special else rates.get('Building', 1.0) if rates.keys() & types else 1.0
    rate, own = base, (villager.unittypes | {villager.name}) if villager is not None else frozenset()
    for when, t in techs:
        if when > at:
            break
        for e in tech_effects(t):
            if (e.attrs.get('subtype') or '').lower() == 'workrate' and e.attrs.get('action') == 'Build' \
                    and e.attrs.get('unittype') in types and {x.text for x in e.findall('target')} & own:
                rate = apply_relative(e.attrs.get('relativity', 'Absolute'), rate, base, float(e.attrs.get('amount') or 0))
    return rate if rate > 0 else base


def _on_site(c, order) -> bool:
    return c.type == T.TASK and bool(c.points) and \
        math.dist((c.points[0][0], c.points[0][2]), (order.pos[0], order.pos[2])) <= ON_SITE_R


def _finish(order, later: list, points: float, rate: float) -> float:
    """When the points run out, with builders joining as orders send them to the spot."""
    builders, left, now = set(order.units), points, order.seconds
    if not builders:
        return now + points / unified_rate(1, rate)
    for c in later:
        done = unified_rate(len(builders), rate) * (c.seconds - now)
        if done >= left:
            break
        if set(c.units) <= builders or not _on_site(c, order):
            continue
        left, now = left - done, c.seconds
        builders |= set(c.units)
    return now + left / unified_rate(len(builders), rate)


def _away(c, order) -> bool:
    """A task or build order far enough from the spot that a builder stops building there."""
    where = c.points[0] if c.type == T.TASK and c.points else c.pos if c.type == T.BUILD else None
    return where is not None and math.dist((where[0], where[2]), (order.pos[0], order.pos[2])) > LEAVE_R


def _abandoned(order, later: list, points: float, rate: float) -> float | None:
    """When the last builder was ordered away with points still to do, if none came back; None if it was finished."""
    builders, left, now = set(order.units), points, order.seconds
    for c in later:
        if builders and unified_rate(len(builders), rate) * (c.seconds - now) >= left:
            return None
        units = set(c.units)
        if _on_site(c, order):
            if units <= builders:
                continue
        elif c.queued or not units & builders or not _away(c, order):
            continue
        done = unified_rate(len(builders), rate) * (c.seconds - now)
        if done >= left:
            return None
        left, now = left - done, c.seconds
        builders = builders | units if _on_site(c, order) else builders - units
    return now if order.units and not builders and left > (1 - ABANDON_SHARE) * points else None


def _player_build_times(replay: Replay, player, techs: list[tuple[float, object]],
                        include_abandoned: bool = True) -> dict[int, tuple[float, float | None]]:
    out = {}
    orders = replay.orders_for(player.id)
    for k, c in enumerate(orders):
        if c.type == T.BUILD and c.pos and c.units and (pr := replay.data.proto(c.proto_id)):
            points = build_points(pr, techs, c.seconds)
            rate = builder_rate(replay.data, player.culture, pr, techs, c.seconds)
            finish = _finish(c, itertools.islice(orders, k + 1, None), points, rate)
            abandoned = _abandoned(c, itertools.islice(orders, k + 1, None), points, rate) if include_abandoned else None
            out[id(c)] = (finish, abandoned)
    return out


def first_standing(replay: Replay, player, techs: list[tuple[float, object]]) -> dict[str, float]:
    """Building name or type -> when the player's first one should finish. Buildings they start with are not included."""
    finished, out = {k: v[0] for k, v in _player_build_times(replay, player, techs, include_abandoned=False).items()}, {}
    for c in replay.orders_for(player.id):
        if id(c) in finished:
            for kind in _building_types(replay.data.proto(c.proto_id)):
                out[kind] = min(out.get(kind, finished[id(c)]), finished[id(c)])
    return out


def _build_times(replay: Replay) -> dict[int, tuple[float, float | None]]:
    def _build():
        out = {}
        for p in replay.players:
            techs = speed_techs(replay, p, research_clicks(replay, p), research_finished(replay, p.id))
            out |= _player_build_times(replay, p, techs)
        return out
    return cached_on(replay, 'construction', _build)


def finish_times(replay: Replay) -> dict[int, float]:
    """id() of each build order -> when its building should finish, if its builders stayed at it."""
    return {k: v[0] for k, v in _build_times(replay).items()}


def abandon_times(replay: Replay) -> dict[int, float]:
    """id() of each build order whose builders all left before it finished -> when the last one left."""
    return {k: v[1] for k, v in _build_times(replay).items() if v[1] is not None}
