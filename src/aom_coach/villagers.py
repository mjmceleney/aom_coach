"""How many villagers auto-queue made, which the replay never shows one by one.

An auto-queue click toggles one villager type on or off at a town center, starting from off, and the options that switch
it on at the start and on new town centers send the same command. Cancelling the auto-queued villager in progress
switches its type off, which shows when an auto-queue click follows the cancel at once (see cancels.py); that click
switches it back on. While a type is on, villagers train one after another;
with two types on (Norse gatherers and dwarves), the town center makes one of each in turn. The one in progress
finishes after the click that turns the last type off, and they pause while the building works on anything else, then
resume.

Checked on the one multiplayer game with post-game villager peaks: 0.96 to 1.36 of the peak for all 6 players over 22
minutes, where above is expected because dead villagers get replaced. Against units lost in 48 ranked players,
villagers made is never too low to fit, but 4 players in games of 24+ minutes imply over 200 units alive at the end.
Auto-queue also stops at the population cap and when food runs out, neither of which a replay shows, so early counts are
the reliable ones and later ones are the most it could have been. A lost town center makes none from its estimated loss
(see losses.py) until it is next used. One rebuilt on its settlement keeps its id, so its next click reads as off.
"""
from __future__ import annotations

import bisect
from collections import defaultdict
from typing import Callable

from .analysis import end_of_play
from .battlefield import battlefield_for
from .cancels import autoqueue_cancels
from .commands import CommandType as T
from .replay import Replay
from .training import research_clicks, research_finished, research_items, speed_techs, train_seconds, training_items

CHECK_AT_S = 360        # by now a player with auto-queue running has made far more than FEW_BY_CHECK
FEW_BY_CHECK = 5        # fewer than this suggests the on and off clicks were misread, or that auto-queue really was off


def made_while_on(clicks: list[float], busy: list[tuple[float, float]], end: float,
                  seconds: Callable[[float], float]) -> list[float]:
    """When each villager finishes at one town center. Clicks alternate on and off; `seconds` is the train time then."""
    made, now = [], 0.0
    for on, off in zip(clicks[::2], [*clicks[1::2], end]):
        now = max(now, on)
        for start, finish in [*sorted(s for s in busy if s[1] > on and s[0] < off), (off, off)]:
            while now < min(start, off) and (t := seconds(now)) > 0:
                now += t
                made.append(now)
            # work that began after the villager in progress waited for it, so it ends that much later
            now = max(now, finish) if start < on else max(now, start) + finish - start
    return [t for t in made if t <= end]


def auto_queued_with_buildings(replay: Replay, player) -> list[tuple[float, object, int]]:
    """(when finished, villager proto, town center id) for each villager auto-queue made for this player."""
    commands = replay.commands_for(player.id)
    end = end_of_play(replay, player.id)
    toggles = defaultdict(list)  # building -> (click, villager type, switches it off only)
    for c in commands:
        if c.type == T.AUTOQUEUE and (pr := replay.data.proto(c.proto_id)) and 'AbstractVillager' in pr.unittypes:
            for building in c.units:
                toggles[building].append((c.seconds, pr, False))
    by_id = {id(c): c for c in commands}
    for cancel_id, click in autoqueue_cancels(commands).items():  # cancelling the villager in progress stops that type
        if (pr := replay.data.proto(click.proto_id)) and 'AbstractVillager' in pr.unittypes:
            toggles[by_id[cancel_id].units[0]].append((by_id[cancel_id].seconds, pr, True))
    for clicks in toggles.values():
        clicks.sort(key=lambda x: (x[0], not x[2]))  # a cancel's off comes before a click at the same moment
    if not toggles:
        return []
    techs = speed_techs(replay, player, research_clicks(replay, player), research_finished(replay, player.id))
    busy = defaultdict(list)
    for item in [*training_items(replay)[player.id], *research_items(replay)[player.id]]:
        busy[item.building] += item.spans
    down = battlefield_for(replay).downtime
    out = []
    for b, clicks in toggles.items():
        on_off, periods = _types_on(clicks)
        seconds, made_as = _alternating(periods, techs)
        out += [(t, pr, b) for t, pr in zip(made_while_on(on_off, busy[b], end, seconds), made_as)
                if not (b in down and down[b][0] < t < down[b][1])]
    return sorted(out, key=lambda x: x[0])


def auto_queued(replay: Replay, player) -> list[tuple[float, object]]:
    """(when finished, villager proto) for each villager auto-queue made for this player."""
    return [(t, pr) for t, pr, _ in auto_queued_with_buildings(replay, player)]


def _types_on(clicks: list[tuple[float, object, bool]]) -> tuple[list[float], list[tuple[float, tuple]]]:
    """Each villager type has its own toggle. Returns when the building starts and stops making any villager, and
    (from when, the types switched on) after every click."""
    on, on_off, periods = {}, [], []
    for t, pr, off_only in clicks:
        was_on = bool(on)
        if on.pop(pr.name, None) is None and not off_only:
            on[pr.name] = pr
        if was_on != bool(on):
            on_off.append(t)
        periods.append((t, tuple(on.values())))
    return on_off, periods


def _alternating(periods: list[tuple[float, tuple]], techs) -> tuple[Callable[[float], float], list]:
    """Train time for each villager started, choosing its type: with two types on, they take turns."""
    times, made_as = [t for t, _ in periods], []

    def seconds(at: float) -> float:
        kinds = periods[max(bisect.bisect_right(times, at) - 1, 0)][1] or made_as[-1:]
        last = made_as[-1] if made_as else None
        pr = kinds[(kinds.index(last) + 1) % len(kinds)] if last in kinds else kinds[0]
        made_as.append(pr)
        return train_seconds(pr, techs, at)
    return seconds, made_as
