"""Buildings lost during a game, inferred from the orders in a replay. Nothing in a replay says a building fell, so:

  * entity ids are (reuse counter << SLOT_BITS) | slot, and the game reuses a slot only after its occupant is gone, so a
    newer id in a building's slot shows it was gone by the time that id was first named. Across 18 games, an old id was
    named after its slot's reuse in 5 of 3,818 cases, against 12% for random pairs. It does not say who removed it: a
    player may have deleted their own building;
  * a building's spot only takes an overlapping new one once the old one is gone, though it may have been cancelled or
    deleted rather than destroyed. Across 18 games most same-owner repeats came within 30 seconds, which are retries, so
    only a repeat at least MIN_REBUILD_S later counts; walls are left out because players redraw them;
  * enemy orders can name a building as their target. A building attacked by MIN_LIKELY or more units, with no sign of
    life from its own team after the last of those orders, was likely lost around then. Fewer attackers (down to
    MIN_ATTACKERS), or too little time left in its owner's game to show life, only make it possible. Silence is weak
    evidence for buildings nobody gives orders to (farms, houses), so "likely" needs a real attack: at 3 units, players
    were credited with 8 more losses than they razed across 8 games; at 10, with 2;
  * a delete order takes down what it names: a foundation, a finished building or a unit all look the same. It says the
    owner removed the building, so it is no loss to an enemy. A foundation is usually never named by any other order, but
    ids rise as things are created, so the next higher id to be named shows when it was made at the latest. In two test
    games that picked the right building type all 6 times, though among a row of houses not necessarily the right house;
  * a building whose builders were all sent away early (see construction.py) was probably never finished, so it is no
    loss either. Any production order naming it proves it was finished and overrides this: none of 629 buildings that
    trained or researched were flagged across 20 replays.

Orders that name a building carry its exact position, the same one as its build order, which links ids to buildings.
Buildings no order ever names are invisible here: the replay shows nothing about them.
"""
from __future__ import annotations

import math
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Callable

from .analysis import fmt_time, resigned_at
from .commands import CommandType as T
from .library import match_counters
from .replay import Replay

SLOT_BITS = 18
MIN_REBUILD_S = 60      # a new building on the same spot this much later shows the old one was gone
SAME_SPOT_R = 2.0       # buildings with centers this close would overlap, so they cannot both stand
LINK_R = 0.1            # an order naming a building carries that building's exact position
MARGIN_S = 5            # an old id named this soon after its slot's reuse does not disprove the reuse
DELETE_LINK_S = 30      # a deleted id's next higher id was named this soon after its build order
FOUNDATION_SHARE = 0.5  # deleted within this share of its estimated build time, it was still a foundation: town centers
                        # took under half their estimate in fewer than 5% of 92 cases, from better builders
MIN_ATTACKERS = 3       # enemy units that must have been ordered onto a building for it to count as attacked
MIN_LIKELY = 10         # ...for an attacked building that was never used again to count as likely lost
LATE_S = 250            # 90% of attacked buildings that kept producing did so within this, so a shorter silence says little
IMPORTANT = ('town_center', 'fortress', 'military', 'dock')  # listed first, biggest loss to a player first
PRODUCTION = (T.TRAIN, T.RESEARCH, T.RESEARCH_QUEUED, T.AUTOQUEUE, T.BUILDING_COMMAND)
APPLIED = ('deleted', 'unfinished', 'gone', 'likely')  # the confidence levels that remove a building from the battlefield

ASSUMPTIONS = [
    'Lost buildings are inferred from orders. "deleted": its owner cancelled or deleted it, which the replay can only tell '
    'apart when it came too soon for the building to be finished, so it is no loss to an enemy, though the owner may have '
    'done it under attack. "unfinished": every builder was sent far away before it was half built and none came back, '
    'and it never trained or researched anything, so it was probably never finished and is no loss either. "gone": the replay shows the building no longer existed by "gone_by" (its '
    'entity slot was reused, or a new building was ordered on its spot a minute or more later); it may have been '
    'deleted or cancelled rather than destroyed. "likely": 10+ enemy units were ordered onto it and its own team never used it after the last of those '
    'orders. "possible": the same with 3-9 units, or too close to the end of its owner\'s game to tell. Only gone and '
    'likely buildings stop counting as standing. In ranked games, likely and possible are matched to the buildings '
    'each team\'s enemies razed by aomstats\' count (https://aomstats.io): the most-attacked possible losses become '
    'likely while gone + likely falls short of it, and the least-attacked likely ones become possible while above it.',
    'A building is only tracked once an order names it or something is built on its spot, so most houses, farms and '
    'walls are invisible and these lists are incomplete; aomstats\' buildings razed is the real total, when available.',
]


@dataclass
class Loss:
    id: int | None
    owner: int
    confidence: str         # 'deleted', 'unfinished', 'gone', 'likely', 'possible'
    lost_at: float          # best estimate: the delete order, else the last attack order, else gone_by
    last_alive: float       # the last order showing it stood
    last_attack: float | None = None
    gone_by: float | None = None
    attacker: int | None = None
    building: object | None = None  # the battlefield Building, when its position is known
    attackers: int = 0      # enemy units ordered onto it, over all the attack orders


@dataclass
class _Track:
    owner: int
    building: object | None = None
    alive: float = 0.0
    attacks: list[tuple[float, int, int]] = field(default_factory=list)  # (time, units, attacker)


def seen_ids(replay: Replay) -> dict[int, list[float]]:
    """Entity id -> [first, last] time an order names it; ids on the starting map count from turn 0."""
    seen = {e.id: [0.0, 0.0] for e in replay.world}
    for c in replay.commands:
        ids = () if c.units == (c.player,) else c.units  # cast by the player entity, not a map object
        for i in (*ids, c.target_unit):
            if i is not None and i >= 0:
                s = seen.setdefault(i, [c.seconds, c.seconds])
                s[1] = c.seconds
    return seen


def reused_by(seen: dict[int, list[float]]) -> dict[int, float]:
    """Entity id -> when a newer id in its slot was first named, unless the old id is still named after that."""
    slots = defaultdict(list)
    for i in seen:
        slots[i & ((1 << SLOT_BITS) - 1)].append(i)
    out = {}
    for ids in slots.values():
        for i in ids:
            newer = [seen[n][0] for n in ids if n >> SLOT_BITS > i >> SLOT_BITS]
            if newer and seen[i][1] <= min(newer) + MARGIN_S:
                out[i] = min(newer)
    return out


def _rebuilt(buildings: list) -> dict[int, float]:
    """id(building) -> when a new building was ordered on its spot, long enough later not to be a retry."""
    cell = lambda xz: (int(xz[0] // SAME_SPOT_R), int(xz[1] // SAME_SPOT_R))
    grid = defaultdict(list)
    for b in buildings:
        if 'Wall' not in b.name:
            grid[cell(b.xz)].append(b)
    out = {}
    for (cx, cz), bs in grid.items():
        near = [x for dx in (-1, 0, 1) for dz in (-1, 0, 1) for x in grid.get((cx + dx, cz + dz), ())]
        for b in bs:
            later = [x.at for x in near if x.at - b.at >= MIN_REBUILD_S and math.dist(x.xz, b.xz) <= SAME_SPOT_R]
            if later:
                out[id(b)] = min(later)
    return out


def _link(tracks: dict[int, _Track], targeted: list, buildings: list) -> None:
    """Give ids their buildings: an order naming a building carries its exact position."""
    spots = defaultdict(list)
    for b in buildings:
        spots[(round(b.xz[0]), round(b.xz[1]))].append(b)
    for c in targeted:
        i = c.target_unit
        if not c.points or (i in tracks and tracks[i].building is not None):
            continue
        x, z = c.points[0][0], c.points[0][2]
        near = [b for dx in (-1, 0, 1) for dz in (-1, 0, 1) for b in spots.get((round(x) + dx, round(z) + dz), ())
                if b.at <= c.seconds and b.id is None and math.dist(b.xz, (x, z)) <= LINK_R
                and (i not in tracks or tracks[i].owner == b.owner)]
        if near:
            b = max(near, key=lambda b: b.at)
            b.id = i
            t = tracks.setdefault(i, _Track(b.owner))
            t.building, t.alive = b, b.at


def _deleted(replay: Replay, tracks: dict[int, _Track], buildings: list) -> dict[int, float]:
    """Id -> when its owner deleted it, for ids that are buildings. Gives foundations no other order names their id."""
    named = {}
    for c in replay.commands:
        if c.type != T.DELETE and c.units != (c.player,):
            for i in (*c.units, c.target_unit):
                if i is not None and i >= 0:
                    named.setdefault(i, c.seconds)
    by_counter = defaultdict(list)
    for i, at in named.items():
        by_counter[i >> SLOT_BITS].append((i, at))
    out = {}
    for c in replay.commands:
        if c.type != T.DELETE:
            continue
        for i in c.units:
            if t := tracks.get(i):
                if t.owner == c.player and (t.building is None or t.building.at <= c.seconds):
                    out[i] = c.seconds
            elif i not in named:
                made_by = min((at for n, at in by_counter[i >> SLOT_BITS] if n > i), default=c.seconds)
                latest = min(made_by, c.seconds)
                near = [b for b in buildings if b.owner == c.player and b.id is None and 'Wall' not in b.name
                        and latest - DELETE_LINK_S <= b.at <= latest]
                if near:
                    b = max(near, key=lambda b: b.at)
                    b.id = i
                    tracks[i] = _Track(b.owner, b, alive=b.at)
                    out[i] = c.seconds
    return out


def find_losses(replay: Replay, buildings: list) -> list[Loss]:
    """Buildings the orders show or suggest were lost, oldest first. Sets lost_at on those that stop counting as standing."""
    team = {p.id: p.team for p in replay.players}
    ends = {p.id: resigned_at(replay, p.id) for p in replay.players}
    tracks = {b.id: _Track(b.owner, b) for b in buildings if b.id is not None}
    for c in replay.commands:
        if c.type in PRODUCTION and c.player in team:
            for u in c.units:
                tracks.setdefault(u, _Track(c.player))
    targeted = [c for c in replay.commands if c.type == T.TASK and c.target_unit is not None and c.player in team]
    _link(tracks, targeted, buildings)
    deleted = _deleted(replay, tracks, buildings)
    rebuilt = _rebuilt(buildings)
    produced = {u for c in replay.commands if c.type in PRODUCTION for u in c.units}  # cancelled orders count too
    for n, b in enumerate(buildings):  # no order named it, but its spot or builders show it went: tracked without an id
        if b.id is None and (id(b) in rebuilt or b.abandoned_at is not None and 'Wall' not in b.name):
            tracks[-n - 1] = _Track(b.owner, b, alive=b.at)

    for c in replay.commands:
        if c.player not in team:
            continue
        for i in c.units:
            if i in tracks and team[tracks[i].owner] == team[c.player]:
                tracks[i].alive = max(tracks[i].alive, c.seconds)
        if c.type == T.TASK and (t := tracks.get(c.target_unit)):
            if team[t.owner] == team[c.player]:
                t.alive = max(t.alive, c.seconds)
            elif c.seconds <= ends[t.owner]:
                t.attacks.append((c.seconds, len(c.units), c.player))

    reused = reused_by(seen_ids(replay))
    out = []
    for i, t in tracks.items():
        # a resigned player's buildings go anyway, so what happens to them afterwards says nothing
        gone = [x for x in (reused.get(i), rebuilt.get(id(t.building))) if x is not None and x <= ends[t.owner]]
        gone_by = min(gone, default=None)
        last_attack = max((a[0] for a in t.attacks), default=None)
        attackers = sum(a[1] for a in t.attacks)
        attacked = last_attack is not None and last_attack >= t.alive and attackers >= MIN_ATTACKERS
        if i in deleted:
            confidence, lost_at, gone_by = 'deleted', deleted[i], deleted[i]
        elif t.building is not None and t.building.abandoned_at is not None and i not in produced:
            confidence, lost_at = 'unfinished', t.building.abandoned_at
        elif gone_by is not None:
            confidence = 'gone'
            lost_at = last_attack if attacked and last_attack <= gone_by else gone_by
        elif attacked:
            confidence = 'likely' if attackers >= MIN_LIKELY and ends[t.owner] - last_attack >= LATE_S else 'possible'
            lost_at = last_attack
        else:
            continue
        units = Counter()
        for _, n, pid in t.attacks:
            units[pid] += n
        out.append(Loss(i if i >= 0 else None, t.owner, confidence, lost_at, t.alive, last_attack, gone_by,
                        units.most_common(1)[0][0] if units else None, t.building, attackers))
    _match_razed(replay, out)
    for loss in out:
        if loss.building is not None and loss.confidence in APPLIED:
            loss.building.lost_at = loss.lost_at
    return sorted(out, key=lambda x: x.lost_at)


def razed_by_enemies(replay: Replay) -> dict[int, int]:
    """Team -> buildings its enemies razed, from aomstats (ranked games where every player has a row); else empty."""
    counters = match_counters(replay)
    if any(p.id not in counters for p in replay.players):
        return {}
    return {team: sum(counters[p.id].get('stat_BuildingsRazed', 0) for p in replay.players if p.team != team)
            for team in {p.team for p in replay.players}}


def _match_razed(replay: Replay, losses: list[Loss]) -> None:
    """Where aomstats gives the buildings each team lost to its enemies, make 'likely' and 'possible' agree with it:
    the most-attacked possible losses become likely while the team lost more than gone + likely, and the least-attacked
    likely ones become possible while it lost fewer."""
    team = {p.id: p.team for p in replay.players}
    for tm, razed in razed_by_enemies(replay).items():
        mine = [x for x in losses if team.get(x.owner) == tm]
        found = sum(x.confidence in ('gone', 'likely') for x in mine)
        if found < razed:
            for x in sorted((x for x in mine if x.confidence == 'possible'), key=lambda x: -x.attackers)[:razed - found]:
                x.confidence = 'likely'
        elif found > razed:
            likely = sorted((x for x in mine if x.confidence == 'likely'), key=lambda x: x.attackers)
            for x in likely[:found - razed]:
                x.confidence = 'possible'


def _rank(loss: Loss) -> tuple:
    kind = loss.building.kind if loss.building is not None else 'military'  # ids known only from production
    return (IMPORTANT.index(kind) if kind in IMPORTANT else len(IMPORTANT), loss.lost_at)


def loss_review(losses: list[Loss], team: dict[int, int], names: dict[int, str], my_team: int,
                place: Callable[[tuple[float, float], float], str], limit: int = 15) -> dict:
    """Counts per team per confidence, and the biggest losses of each team in words a player can use."""
    def row(x: Loss) -> str:
        b = x.building
        what = f'{names[x.owner]} {b.name if b is not None else "production building"}'
        if b is not None:
            what += f' ({place(b.xz, x.lost_at)})'
        if x.confidence == 'unfinished':
            return (f'unfinished: {what}, its builders were all sent away by {fmt_time(x.lost_at)} before it was half '
                    'built, so it was probably never finished')
        facts = [f'last used {fmt_time(x.last_alive)}']
        if x.last_attack is not None:
            facts.append(f'last attacked {fmt_time(x.last_attack)} by {names[x.attacker]}')
        if x.confidence == 'deleted':
            early = b is not None and x.gone_by < b.at + FOUNDATION_SHARE * (b.ready - b.at)
            facts.append(f'{"cancelled while still a foundation" if early else "cancelled or deleted by its owner"} at '
                         f'{fmt_time(x.gone_by)}')
        elif x.gone_by is not None:
            facts.append(f'gone by {fmt_time(x.gone_by)}')
        return f'{x.confidence}: {what}, {", ".join(facts)}'

    mine = [x for x in losses if team[x.owner] == my_team]
    theirs = [x for x in losses if team[x.owner] != my_team]
    return {'your_team': dict(Counter(x.confidence for x in mine)), 'enemy': dict(Counter(x.confidence for x in theirs)),
            'your_team_biggest': [row(x) for x in sorted(mine, key=_rank)[:limit]],
            'enemy_biggest': [row(x) for x in sorted(theirs, key=_rank)[:limit]]}
