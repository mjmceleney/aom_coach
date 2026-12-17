"""When trained units appear and techs finish researching, and how well production buildings were used.

Every train and research order names its building, and each building works through one queue, in the order clicked,
one thing at a time: units one after another, and research blocks the units behind it. So the same orders finish sooner
across several buildings. A unit's train time is its trainpoints, changed by the techs the player had when it started.
Two things do not wait their turn:
  * Greek heroes train alongside the queue, without affecting it;
  * pre-queued research (right click) jumps to the front and suspends what was in progress, which keeps its progress.
    The game takes the click before the research is possible, so it waits until the buildings it requires should stand.

Cancelled orders are left out (see cancels.py), though the time an item spent in progress before its cancel is not kept.
So are orders still in the queue when their building was lost (see losses.py), which the game refunds: they are found
from a first estimate made with them, which is then thrown away if any were (Replay.cancelled).
Not visible in a replay: when a player could afford pre-queued research (it really starts then, not when clicked),
and auto-queued units (which keep their building busy: research waits for the one in progress, and they resume after
it). Nor the population cap: living population is unknown, because deaths are. At the cap a finished unit waits for room and holds
up the units behind it, though research can still run. All of these make real times later, or units fewer.
"""
from __future__ import annotations

from bisect import bisect_right
from collections import defaultdict, deque
from dataclasses import dataclass, field

from .analysis import WINDOW_S, fmt_span, fmt_time
from .cancels import research_key
from .commands import CommandType as T
from .gamedata import apply_relative, tech_effects
from .replay import Replay, cached_on

MILITARY = ('military', 'myth', 'hero', 'ship')
REGULAR = ('military', 'ship')  # heroes and myth units come from town centers and temples, which have other jobs
GENERIC_BUILDINGS = ('Building', 'MilitaryBuilding')  # all a tech can be known to speed up: the building's type is unknown
SPEED_EFFECTS = ('trainpoints', 'researchpoints', 'trainingrate', 'buildingworkrate', 'buildpoints', 'workrate')
IDLE_S = 90             # this long with no military building at work is a production gap
PRE_QUEUED_SUPPRESS_S = 60      # suppress missed-tech flags within 1 min of a pre-queued age-up's earliest finish
PRE_QUEUED_UNCERTAINTY_S = 180  # pre-queued research can finish up to ~3 min later than earliest possible
LOW_USE = 0.15          # in use less than this counts as mostly idle; across 86 players the median was 29%
MIN_IDLE_BUILDINGS = 3  # military buildings it takes for mostly idle to mean too many buildings or too few resources
MIN_IDLE_WINDOWS = 2    # windows mostly idle for it to be a pattern; 14% of players reach this

ASSUMPTIONS = [
    'Trained and researched times are estimates. Each building works through one queue in the order clicked, one thing at '
    'a time, so research holds up the units behind it. Greek heroes train alongside the queue, and pre-queued research '
    '(right click) jumps to the front, suspending what was in progress, which keeps its progress.',
    'Pre-queued research is timed from the click, or from when the buildings it requires should finish if that is later. '
    'It really starts once it is also affordable, which a replay cannot show, so its finish time is usually early: on real '
    'post-game age-up times it ran up to about 3 minutes early, against about 4 seconds for normal clicks. Techs that speed up one building type are not applied. Research waiting for an auto-queued unit in progress, and the population cap, are not modeled either (a finished unit waiting for '
    'population room holds up the units behind it). All of these make real times later, or units fewer. Resources count '
    'as spent when queued.',
    'Cancelled orders are left out of units, research and spending, and so are those still queued when their building '
    'was lost, by its estimated loss time (they are refunded). A lone cancel in a mixed queue may take out the item '
    'next to the real one, and where auto-queue was used, research counts as cancelled only if it was clicked again.',
    'Military buildings are those that trained regular soldiers or ships (not heroes or myth units). One counts from '
    'the first time it was used, so one built and never used is missed, and "in use" means it was training or researching.',
]


@dataclass
class Item:
    player: int
    proto: object
    building: int | None
    ordered: float
    order: int                  # id() of its train order
    started: float = 0.0
    finished: float = 0.0
    spans: list[tuple[float, float]] = field(default_factory=list)  # when it was actually being worked on


@dataclass
class Research:
    player: int
    tech: object
    building: int | None
    ordered: float
    order: int                  # id() of its research order
    started: float = 0.0
    finished: float = 0.0
    spans: list[tuple[float, float]] = field(default_factory=list)
    pre_queued: bool = False


class SpeedTechs(list):
    """(when in effect, tech) for the techs that change training speed, earliest first. Speeds worked out with them are
    remembered, since they only change when another of these techs comes into effect."""

    def __init__(self, techs):
        super().__init__(sorted(techs, key=lambda x: x[0]))
        self.speeds: dict[tuple[int, int], tuple[float, float]] = {}  # (id() of the unit, techs in effect) -> _speed


def research_clicks(replay: Replay, player) -> list:
    """Research orders that count: of repeats of a tech, or different gods for one age, the earlier ones did not go through."""
    last = {}
    for c in replay.orders_for(player.id):
        if c.type in (T.RESEARCH, T.RESEARCH_QUEUED) and (t := replay.data.tech(c.tech_id)):
            last[research_key(t)] = c
    return sorted(last.values(), key=lambda c: c.turn)


def speed_techs(replay: Replay, player, clicks: list, done: dict[str, float] | None) -> SpeedTechs:
    """(when in effect, tech) for the techs that change training speed, including those applied on reaching each age."""
    data = replay.data
    culture = next((c.culture for c in data.civs if c.name == player.civ), None)
    reached, out, seen = {'ArchaicAge': 0.0}, [], set()
    for c in clicks:
        t = data.tech(c.tech_id)
        at = done[t.name] if done else c.seconds + t.research_seconds
        seen.add(t.name)
        out.append((at, t))
        if t.is_age_up and t.techtype:
            reached[t.techtype] = at
    for age, at in reached.items():
        for suffix in ('General', culture, player.civ):
            if suffix and (t := data.tech_named(f'{age}{suffix}')) and t.name not in seen:
                seen.add(t.name)
                out.append((at, t))
    keep = [(at, t) for at, t in out
            if any((e.attrs.get('subtype') or '').lower() in SPEED_EFFECTS for e in tech_effects(t))]
    return SpeedTechs(keep)


def _speed(proto, techs: SpeedTechs, at: float) -> tuple[float, float]:
    """(train seconds, or 0 without a unit; building work rate) with the player's techs at that moment."""
    in_effect = bisect_right(techs, at, key=lambda x: x[0])
    if (known := techs.speeds.get((id(proto), in_effect))) is not None:
        return known
    seconds, rate = (proto.train_seconds if proto else 0.0), 1.0
    types = proto.unittypes | {proto.name} if proto else frozenset()
    for _, t in techs[:in_effect]:
        for e in tech_effects(t):
            a = e.attrs
            sub = (a.get('subtype') or '').lower()
            targets = {x.text for x in e.findall('target')}
            op, amount = a.get('relativity', 'Absolute'), float(a.get('amount') or 0)
            if sub == 'trainpoints' and targets & types:
                seconds = apply_relative(op, seconds, proto.train_seconds, amount)
            elif sub in ('trainingrate', 'buildingworkrate') and targets & set(GENERIC_BUILDINGS):
                rate = apply_relative(op, rate, 1.0, amount)
    techs.speeds[id(proto), in_effect] = max(seconds, 0.0), rate if rate > 0 else 1.0
    return techs.speeds[id(proto), in_effect]


def train_seconds(proto, techs: SpeedTechs, at: float) -> float:
    """The unit's train time with the player's techs at that moment."""
    seconds, rate = _speed(proto, techs, at)
    return seconds / rate


def research_seconds(tech, techs: SpeedTechs, at: float) -> float:
    """The tech's research time with the player's techs at that moment, e.g. a god's cheaper age-ups."""
    seconds = tech.research_seconds
    kinds = {tech.name, tech.techtype, *tech.flags}
    for when, t in techs:
        if when > at:
            break
        for e in tech_effects(t):
            if (e.attrs.get('subtype') or '').lower() == 'researchpoints' \
                    and ({x.text for x in e.findall('target')} | {e.text}) & kinds:
                seconds = apply_relative(e.attrs.get('relativity', 'Absolute'), seconds, tech.research_seconds,
                                         float(e.attrs.get('amount') or 0))
    return max(seconds, 0.0) / _speed(None, techs, at)[1]


def _run_queue(entries: list[tuple], techs: SpeedTechs) -> None:
    """One building's queue. Entries are (item, jumps to the front?), in the order clicked."""
    pending = deque(entries)
    queue: deque = deque()
    left: dict[int, float] = {}
    now = 0.0
    while pending or queue:
        if not queue:
            now = max(now, pending[0][0].ordered)
        while pending and pending[0][0].ordered <= now:
            item, jumps = pending.popleft()
            (queue.appendleft if jumps else queue.append)(item)
        if not queue:
            continue
        item = queue[0]
        if id(item) not in left:
            item.started = now
            left[id(item)] = (train_seconds(item.proto, techs, now) if isinstance(item, Item)
                              else research_seconds(item.tech, techs, now))
        finish = now + left[id(item)]
        if pending and pending[0][0].ordered < finish:
            until = pending[0][0].ordered
            left[id(item)] = finish - until
        else:
            until = finish
            item.finished = finish
            queue.popleft()
        item.spans.append((now, until))
        now = until


def _requirements_met(replay: Replay, player, clicks: list) -> dict[str, float]:
    """Pre-queued tech -> when the buildings it requires should stand: the game takes the click sooner, but cannot start it."""
    from .construction import first_standing  # imported here: construction needs this module's research times
    standing = first_standing(replay, player, speed_techs(replay, player, clicks, None))
    out = {}
    for c in clicks:
        if c.type == T.RESEARCH_QUEUED:
            tech = replay.data.tech(c.tech_id)
            for kind, needs in replay.data.requirements(tech).items():
                if times := [standing[n] for n in needs if n in standing]:
                    out[tech.name] = (min if kind == 'any_of' else max)(times)
    return out


def _simulate(replay: Replay, player, clicks: list, done: dict[str, float] | None,
              requirements_met: dict[str, float]) -> tuple[list[Item], list[Research]]:
    techs = speed_techs(replay, player, clicks, done)
    culture = next((c.culture for c in replay.data.civs if c.name == player.civ), None)
    counted = {id(c) for c in clicks}
    queues, items, research = defaultdict(list), [], []
    for c in replay.orders_for(player.id):
        building = c.units[0] if c.units else None
        if c.type == T.TRAIN and (pr := replay.data.proto(c.proto_id)):
            item = Item(player.id, pr, building, c.seconds, id(c))
            items.append(item)
            alongside = culture == 'Greek' and pr.category == 'hero'
            queues[('hero', building) if alongside else building].append((item, False))
        elif id(c) in counted:
            tech = replay.data.tech(c.tech_id)
            r = Research(player.id, tech, building, max(c.seconds, requirements_met.get(tech.name, 0.0)), id(c),
                         pre_queued=(c.type == T.RESEARCH_QUEUED))
            research.append(r)
            queues[building].append((r, c.type == T.RESEARCH_QUEUED))
    for entries in queues.values():
        _run_queue(sorted(entries, key=lambda entry: entry[0].ordered), techs)
    return items, research


def _all(replay: Replay) -> dict[int, tuple[list[Item], list[Research]]]:
    def _build():
        out = {}
        for p in replay.players:
            clicks = research_clicks(replay, p)
            requirements_met = _requirements_met(replay, p, clicks)
            _, research = _simulate(replay, p, clicks, None, requirements_met)
            # techs can speed up other buildings, so run again with the finish times the first run found
            out[p.id] = _simulate(replay, p, clicks, {r.tech.name: r.finished for r in research}, requirements_met)
        return out
    return cached_on(replay, 'training', _build)


def lost_in_queue(replay: Replay) -> set[int]:
    """id() of each train and research order still in its building's queue when the building was lost: the game refunds
    it. Losses are found from training estimated with these orders (see `redo_without_lost`)."""
    from .battlefield import battlefield_for  # imported here: the battlefield needs this module's research times
    down = battlefield_for(replay).downtime
    return {i.order for items, research in _all(replay).values() for i in [*items, *research]
            if (d := down.get(i.building)) and i.ordered < d[0] < i.finished}


def redo_without_lost(replay: Replay) -> None:
    """Work training out again once `replay.cancelled` includes the orders lost in a queue. Construction and the
    battlefield read only research times from training, so they are kept unless one of those moved."""
    before = {p.id: research_finished(replay, p.id) for p in replay.players}
    kept = {cache: replay.pop_cache(cache) for cache in ('construction', 'battlefield')}
    replay.pop_cache('training')
    if all(research_finished(replay, p.id) == before[p.id] for p in replay.players):
        for cache, value in kept.items():
            if value is not None:
                replay.set_cache(cache, value)


def training_items(replay: Replay) -> dict[int, list[Item]]:
    """Player id -> every trained unit, in the order given, with when it started and finished."""
    return {pid: items for pid, (items, _) in _all(replay).items()}


def research_items(replay: Replay) -> dict[int, list[Research]]:
    """Player id -> every tech researched, in the order clicked, with when it started and finished."""
    return {pid: research for pid, (_, research) in _all(replay).items()}


def research_finished(replay: Replay, player_id: int) -> dict[str, float]:
    """Tech name -> when its research finishes (possibly after the game's end)."""
    return {r.tech.name: r.finished for r in research_items(replay)[player_id]}


def pre_queued_techs(replay: Replay, player_id: int) -> set[str]:
    """Tech names that were pre-queued (right-clicked), so their finish time is only a lower bound."""
    return {r.tech.name for r in research_items(replay)[player_id] if r.pre_queued}


def pre_queued_ages(replay: Replay, player_id: int) -> dict[str, float]:
    """Pre-queued age-up tech name -> earliest possible finish time."""
    return {r.tech.name: r.finished for r in research_items(replay)[player_id] if r.pre_queued and r.tech.is_age_up}


def production_review(items: list[Item], end: float, research: list[Research] = ()) -> dict:
    """How a player's military buildings were used: per window and overall, with stretches of nothing in progress."""
    work = defaultdict(list)
    for i in items:
        if i.proto.category in REGULAR and i.building is not None:
            work[i.building] += i.spans
    if not work:
        return {'military_buildings_used': 0, 'gaps': [], 'windows': []}
    for r in research:
        if r.building in work:
            work[r.building] += r.spans
    work = {b: w for b, spans in work.items() if (w := sorted((a, min(f, end)) for a, f in spans if a < end))}
    if not work:
        return {'military_buildings_used': 0, 'gaps': [], 'windows': []}
    first = {b: w[0][0] for b, w in work.items()}

    def overlap(a: float, b: float, c: float, d: float) -> float:
        return max(0.0, min(b, d) - max(a, c))

    windows = []
    for k in range(max(int(end // WINDOW_S) + (end % WINDOW_S > 0), 1)):
        a, b = k * WINDOW_S, min((k + 1) * WINDOW_S, end)
        avail = sum(overlap(a, b, first[x], end) for x in work)
        busy = sum(overlap(a, b, s, f) for x in work for s, f in work[x])
        windows.append({'window': f'{a // 60}-{(a + WINDOW_S) // 60}',
                        'buildings': sum(first[x] < b for x in work),
                        'in_use_share': round(min(busy / avail, 1.0), 2) if avail else None})
    spans = sorted(s for w in work.values() for s in w)
    gaps, reach = [], spans[0][1]
    for s, f in spans[1:]:
        if s - reach >= IDLE_S:
            gaps.append((reach, s))
        reach = max(reach, f)
    if end - reach >= IDLE_S:
        gaps.append((reach, end))
    mil = [i for i in items if i.proto.category in REGULAR]
    waits = [i.started - i.ordered for i in mil]
    return {'military_buildings_used': len(work),
            'gaps': [f'{fmt_span(a, b)} ({fmt_time(b - a)})' for a, b in gaps],
            'longest_queue_wait_s': round(max(waits, default=0)),
            'unfinished_at_end': sum(i.finished > end for i in mil), 'windows': windows}
