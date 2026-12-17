"""Which train and research orders were cancelled.

A cancel names one item of a building's queue by its number. The player clicks the item they want, so it need not be the
last one. In a test game with known cancels, the numbers rose in click order and were shared by all players, like a
game-wide counter. Orders do not carry the number, so a cancel is matched by estimate:

  * the highest number seen so far, in all of a game's cancels, gives the counter's rough value at each moment;
  * a building's cancels are matched highest number first, each to the click nearest its estimated time, and each to an
    earlier click than the last, because numbers rise in click order.

So a whole queue cancelled together is matched exactly. A lone cancel in a mixed queue may be matched to its neighbor:
the counter runs about 2 numbers a turn, too unevenly to separate clicks a second apart, so the newest of them is taken.
Auto-queued items have numbers but no clicks, so a cancel with no click near its time removes nothing. Where auto-queue
was used, a cancel just after a research click is often the auto-queued unit in progress, so the research can start: 4 of
10 age-ups otherwise taken back were followed by a later age without being clicked again. So there, research counts as
cancelled only if clicked again later, which misses some real cancels but never takes back research that went through.

Cancelling the auto-queued villager in progress also switches auto-queue off for that villager type, so a player who
did not mean to stop it clicks auto-queue again straight away. A cancel followed within REENABLE_TURNS by an auto-queue
click on the same building, while that type was on, took that villager, not a clicked order, and villagers.py reads the
click as back on. With it off, the cancel took a clicked villager (the test game cancels three, then switches it on). In a
3v3 Alfheim game players 2 (3:07, 3:08) and 1 (0:37, 0:38) did this; read as a plain off, it hid
40-80 villagers that their later orders name.
"""
from __future__ import annotations

from bisect import bisect_left
from collections import defaultdict
from typing import Iterable

from .commands import Command, CommandType as T

ORDERS = (T.TRAIN, T.RESEARCH, T.RESEARCH_QUEUED)
MATCH_TURNS = 600  # 30 seconds: 82% of cancels came this soon after an order on that building
REENABLE_TURNS = 100  # 5 seconds: an auto-queue click this soon after a cancel on its building switches it back on


def autoqueue_cancels(commands: list[Command]) -> dict[int, Command]:
    """id() of each cancel that took an auto-queued villager -> the auto-queue click that switched it back on.
    Only while that click's type was on: a cancel with auto-queue off took a clicked order."""
    clicks = defaultdict(list)
    ordered = sorted(enumerate(commands), key=lambda x: (x[1].turn, x[0]))
    for pos, (_, c) in enumerate(ordered):
        if c.type == T.AUTOQUEUE:
            for u in c.units:
                clicks[(c.player, u)].append((pos, c))
    on, out = set(), {}  # (player, building, type) switched on
    for pos, (_, c) in enumerate(ordered):
        if c.type == T.AUTOQUEUE:
            on ^= {(c.player, u, c.proto_id) for u in c.units}
        elif c.type == T.CANCEL and c.units:
            soon = [k for kpos, k in clicks[(c.player, c.units[0])] if kpos > pos and c.turn <= k.turn <= c.turn + REENABLE_TURNS]
            if soon and (key := (c.player, c.units[0], soon[0].proto_id)) in on:
                out[id(c)] = soon[0]
                on.discard(key)
    return out


def _counter(cancels: list[Command]) -> list[tuple[int, int]]:
    """(turn, number) each time a cancel set a new highest number."""
    points = [(0, 0)]
    for c in sorted(cancels, key=lambda c: c.turn):
        if c.item > points[-1][1]:
            points.append((c.turn, c.item))
    return points


def _estimate(points: list[tuple[int, int]], item: int) -> float:
    """The turn the counter reached this number. Never later than the cancel, which had to come after it."""
    k = bisect_left(points, item, key=lambda p: p[1])
    (t1, n1), (t2, n2) = points[k - 1], points[k]
    return t1 + (t2 - t1) * (item - n1) / (n2 - n1) if n1 != n2 else t2


def research_key(tech) -> str:
    """What repeat clicks have in common: the tech, or the age, since different gods' age-ups are one choice."""
    return tech.techtype if tech.is_age_up and tech.techtype else tech.name


def cancelled_orders(commands: Iterable[Command], data) -> set[int]:
    """id() of each train or research order that a later cancel took back."""
    commands = list(commands)
    took_villager = autoqueue_cancels(commands)
    cancels = list({(c.player, c.item): c for c in reversed(commands)  # a repeated click cancels nothing more
                    if c.type == T.CANCEL and c.item is not None and c.units}.values())
    if not cancels:
        return set()
    orders, queues, clicked_at = defaultdict(list), defaultdict(list), defaultdict(int)
    auto = set()
    for c in commands:
        if c.type in ORDERS and c.units:
            orders[(c.player, c.units[0])].append(c)
            if c.type != T.TRAIN and (t := data.tech(c.tech_id)):
                clicked_at[(c.player, research_key(t))] = c.turn
        elif c.type == T.AUTOQUEUE:
            auto.update((c.player, u) for u in c.units)
    for c in cancels:
        queues[(c.player, c.units[0])].append(c)

    def clicked_again(o: Command) -> bool:
        t = data.tech(o.tech_id)
        return t is not None and clicked_at[(o.player, research_key(t))] > o.turn

    points = _counter(cancels)
    out = set()
    for key, queue in queues.items():
        pool = orders[key]
        before = len(pool)
        for c in sorted(queue, key=lambda c: -c.item):
            if id(c) in took_villager:
                continue
            at = _estimate(points, c.item)
            near = [i for i in range(before) if pool[i].turn <= c.turn and abs(pool[i].turn - at) <= MATCH_TURNS]
            if not near:
                continue
            idx = min(near, key=lambda i: (abs(pool[i].turn - at), -i))
            order = pool[idx]
            if order.type == T.TRAIN or key not in auto or clicked_again(order):
                out.add(id(order))
                before = idx
    return out
