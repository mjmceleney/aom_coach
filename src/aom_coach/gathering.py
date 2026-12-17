"""Economy review: where villagers gathered, what that brought in, and what was left after spending.

Replays hold orders, not the game state, so all of this is estimated (see docs/DESIGN-economy-review.md):

  * civilians: starting units, villagers auto-queued, trained and created by techs (Thor's dwarf for each armory tech),
    held at the villager cap; fishing ships from when they were first sent to fish;
  * jobs: each villager does what its last order told it to (a named tree, mine, hunt, berry bush, herd or farm; a
    building it builds, then the farm or nearest resource of a drop site; a click on the ground near a resource).
    Villagers no order names yet follow the town centers' rally point;
  * deaths: a villager is gone once a newer id takes its entity slot (losses.py), which catches only some deaths, and
    villagers working at a site under attack are at risk. In ranked games, aomstats' units lost less every other unit
    made is a floor on villagers lost: deaths beyond those seen are placed at the enemy attacks on the player's sites;
  * income: villagers on each source times their gather rate with the player's upgrades, as a range, plus caravans'
    trade gold (trade.py);
  * bank: starting resources + income - spending, with market trades.
"""
from __future__ import annotations

import bisect
import math
from collections import Counter, defaultdict
from dataclasses import dataclass
from functools import cached_property

from .analysis import WINDOW_S, end_of_play
from .battlefield import HIT_R, attacks_on, battlefield_for, building_kind
from .combat import researched
from .commands import CommandType as T
from .construction import finish_times, villager_builds
from .economy import SOURCES, WALK_RANGE, apply_eco, effective_rate, gatherer
from .favor import civ_node, starting_units
from .gamedata import tech_effects
from .library import match_counters
from .losses import reused_by, seen_ids
from .mapdata import TILE
from .replay import Replay, cached_on
from .trade import trade_for
from .training import research_items, training_items
from .villagers import auto_queued_with_buildings

SAMPLE_S = 60
LAND = ('farm', 'hunt', 'herd', 'berries', 'wood', 'gold')
POOLED = ('gold', 'hunt', 'berries', 'herd')   # finite resources near a base; trees rarely run out
NEAR_R = 4 * TILE           # a ground click this close to a resource is a gather order on it
DROP_SITE_R = 20            # builders of a drop site gather the nearest resource this close to it
MINE_POOL_R = 14            # villager line of sight: miners who empty a mine move on to one this close
FOOD_POOL_R = 20            # hunt packs, herds and berry patches within this distance form one finite food pool
IDLE_SHARE = 0.15           # share of villager time not gathering in the low estimate (to tune on post-game stats)
CARTS = ('OxCart', 'Caravan')
MARKET_BUY, MARKET_SELL = 1.3, 0.7  # base gold per resource bought or sold; prices move with trades
DEFAULT_CAP = 100

ASSUMPTIONS = [
    'Built from ORDERS. Villager jobs come from the last order each villager got: a named tree, mine, hunt, berry bush, '
    f'herd or farm, a building it builds (then the farm, or the nearest resource to a drop site; shift-queued builds and '
    f'tasks chain after the previous build finishes), or a click on the ground within {NEAR_R / TILE:g} tiles of a '
    'resource. Villagers no order names yet follow the rally point their own town center had when they spawned. '
    'Villagers finishing a house, or sent anywhere else, count as not gathering until their next order. One that never '
    'gets another order counts as likely_dead from then, not as unassigned: most died, though some stood idle to the end.',
    'Civilians made: starting units, auto-queued and trained villagers and villagers created by techs, held at the '
    'villager cap (100, Atlantean 50) and the population cap from built houses, manors and town centers; villagers '
    'created by techs arrive even at the cap. Atlantean Hero Citizens promoted by Valor or manual promotion use Hero '
    'Citizen gather rates (including Theft of Fire). Deaths are only partly visible (an entity slot taken by a newer '
    'id). In ranked games, units lost on aomstats (https://aomstats.io) less every other unit the player made (trained, '
    'or named by an order) is the fewest villagers they can have lost: deaths beyond those seen are added at the enemy '
    'attacks on their sites, by villagers working there and how long the attack lasted ("villager_deaths_from_aomstats"), '
    'taken evenly from every resource. The rest still count, so later counts and income can run high.',
    f'Income is a range. Low: walks to the drop-off {WALK_RANGE[1]:g}x the assumed round trip, {IDLE_SHARE:.0%} of '
    f'villager time idle and villagers at a site under attack left out. High: walks {WALK_RANGE[0]:g}x, no idle time, '
    'everyone working. Finite pools run out: gatherers tied to a gold mine (within '
    f'{MINE_POOL_R:g} map units) or a hunt, herd or berry cluster (within {FOOD_POOL_R:g} map units) stop bringing in '
    'that resource once the pool is empty, in each bound. Other players gathering the same pools are not counted. '
    'Hunt decay, travel to far mines and lost farms are not modelled.',
    'Trade gold (source "trade") comes from caravans on routes the orders show (see the trade tool\'s assumptions): the '
    'most it could have been, since caravan deaths are not visible.',
    'Spending is the cost of what was ordered, as queued (cancelled orders and those lost with their building are left '
    'out), with villagers costed as the civilian estimate makes them (plus manual Atlantean hero citizen promotions). '
    'Favor is left out (see favor_review). Market trades '
    f'use base prices ({MARKET_BUY:g} gold per resource bought, {MARKET_SELL:g} per resource sold). Tribute sent counts '
    'as spending, and tribute received, less the tax, as negative spending.',
    'bank = starting resources + income - spending, as a range. What was spent was gathered (or traded for), so where '
    'spending is above even the high bound, the difference is added to income as '
    '"of_which_inferred_from_spending" (and offset against untracked rally income on other resources to avoid '
    'double-counting). A large low bound means banked resources, or villager deaths the replay does not show.',
    'Checked against post-game resources gathered for 12 players in 2 games: 31+ of 36 totals within 20% of the range.',
]


@dataclass
class Job:
    t: float
    task: str                       # a LAND source, 'building', 'garrisoned', 'fighting' or 'unassigned'
    xz: tuple[float, float] | None
    until: float = math.inf         # 'building' only: when the building should finish
    then: str = 'unassigned'        # 'building' only: the job after that

    def task_at(self, t: float) -> str:
        return self.then if self.task == 'building' and t >= self.until else self.task


def _source(pr) -> str | None:
    return next((s for s in LAND if s != 'farm' and SOURCES[s][0] in pr.unittypes), None) if pr else None


def villager_cap(data, culture: str | None) -> float:
    p = data.find(f'Villager{culture}') if culture else None
    return float(p.node.findtext('buildlimit') or DEFAULT_CAP) if p is not None and p.node is not None else DEFAULT_CAP


def created_by_techs(replay: Replay, player) -> list[tuple[float, object]]:
    """(when, proto) for each villager a tech creates, such as Thor's dwarf for every armory tech."""
    data = replay.data
    end = end_of_play(replay, player.id)
    triggers = defaultdict(list)  # techtype -> techs each research of that type sets off
    for t in researched(replay, player, end):
        for e in tech_effects(t):
            if e.attrs.get('type') == 'SetOnTechResearchedTech' and (x := data.tech_named(e.text or '')):
                triggers[e.attrs.get('techtype')].append(x)
    out = []
    for r in research_items(replay)[player.id]:
        if r.finished > end:
            continue
        for t in (r.tech, *triggers.get(r.tech.techtype, ())):
            for e in tech_effects(t):
                p = data.find(e.attrs.get('unit') or '') if e.attrs.get('type') == 'CreateUnit' else None
                if p is not None and 'AbstractVillager' in getattr(p, 'unittypes', ()):
                    out.append((r.finished, p))
    return out


class Gathering:
    """One player's economy rebuilt from orders: civilians, their jobs, income, spending and the bank."""

    def __init__(self, replay: Replay, player):
        self.replay, self.player = replay, player
        data = self.data = replay.data
        self.end = end_of_play(replay, player.id)
        self.culture = next((c.culture for c in data.civs if c.name == player.civ), None)
        bf = self.bf = battlefield_for(replay)
        self.resources: dict[int, tuple[str, tuple[float, float], float]] = {}
        for e in replay.world:
            if (src := _source(data.proto(e.proto_id))):
                amount = float(data.proto(e.proto_id).node.findtext('initialresource') or 0)
                self.resources[e.id] = (src, (e.x, e.z), amount)
        self._grid = defaultdict(list)
        for i, (_, xz, _) in self.resources.items():
            self._grid[self._cell(xz)].append(i)
        self._resource_pools()
        self.gone = reused_by(seen_ids(replay))
        self.trade = trade_for(replay, player)
        self._jobs()
        self._roster()

    # --- jobs ---------------------------------------------------------------------------------------

    def _resource_pools(self) -> None:
        """Finite map resources (gold, hunt, berries, herd) within pool radius form one pool that runs out once gathered."""
        self.pool_of: dict[str, dict[tuple[float, float], int]] = {}
        self.pool_amount: dict[str, Counter] = {}
        for src in POOLED:
            r = MINE_POOL_R if src == 'gold' else FOOD_POOL_R
            items = [(xz, amount) for s, xz, amount in self.resources.values() if s == src]
            parent = list(range(len(items)))

            def root(i: int) -> int:
                while parent[i] != i:
                    i = parent[i]
                return i

            for i, (xz, _) in enumerate(items):
                for j in range(i):
                    if math.dist(xz, items[j][0]) <= r:
                        parent[root(i)] = root(j)
            self.pool_of[src] = {xz: root(i) for i, (xz, _) in enumerate(items)}
            amounts = Counter()
            for i, (_, amount) in enumerate(items):
                amounts[root(i)] += amount
            self.pool_amount[src] = amounts

    @staticmethod
    def _cell(xz) -> tuple[int, int]:
        return int(xz[0] // DROP_SITE_R), int(xz[1] // DROP_SITE_R)

    def _nearest(self, xz, r: float, sources=LAND) -> tuple[str, tuple[float, float]] | None:
        cx, cz = self._cell(xz)
        best = min(((math.dist(xz, self.resources[i][1]), i) for dx in (-1, 0, 1) for dz in (-1, 0, 1)
                    for i in self._grid.get((cx + dx, cz + dz), ()) if self.resources[i][0] in sources), default=None)
        return (self.resources[best[1]][0], self.resources[best[1]][1]) if best and best[0] <= r else None

    def _job(self, c, buildings) -> Job | None:
        """What a task order sets its villagers to do; None for a drop-off, which keeps the job."""
        if c.target_unit in self.resources:
            src, xz, _ = self.resources[c.target_unit]
            return Job(c.seconds, src, xz)
        if (b := buildings.get(c.target_unit)) is not None:
            if b.owner != self.player.id and self.bf.team[b.owner] != self.player.team:
                return Job(c.seconds, 'fighting', b.xz)
            if b.kind == 'farm':
                return Job(c.seconds, 'farm', b.xz)
            if b.kind == 'drop_site':
                return None
            return Job(c.seconds, 'garrisoned' if b.kind in ('town_center', 'tower', 'fortress') else 'unassigned', b.xz)
        pt = c.points[0] if c.points else c.pos
        if c.target_unit is None and pt:
            xz = (pt[0], pt[2])
            near = self._nearest(xz, NEAR_R)
            return Job(c.seconds, near[0], near[1]) if near else Job(c.seconds, 'unassigned', xz)
        return Job(c.seconds, 'unassigned', None)  # a unit, a relic or something made in the game that no order links

    def _jobs(self) -> None:
        pid = self.player.id
        ready = finish_times(self.replay)
        buildings = {b.id: b for b in self.bf.buildings if b.id is not None}
        own = {i for i, b in buildings.items() if b.owner == pid}
        tc_ids = {i for i in own if buildings[i].kind == 'town_center'}
        tc_ids |= {b for _, _, b in auto_queued_with_buildings(self.replay, self.player)}
        tc_ids |= {i.building for i in training_items(self.replay)[pid] if 'AbstractVillager' in i.proto.unittypes}
        own |= tc_ids
        self.jobs: dict[int, list[Job]] = defaultdict(list)
        self.rally: list[Job] = []
        self.rally_by_tc: dict[int, list[Job]] = defaultdict(list)
        self.hero_villagers: dict[int, float] = {}
        self._manual_hero_promotions: list[tuple[float, int]] = []
        self.villager_ids: set[int] = set()
        economic = Counter()  # unit -> orders to gather or build, against all its orders
        soldiers = set()
        orders = Counter()
        valor_casts: list[tuple[float, int]] = []
        unit_cmds: list[tuple[float, tuple[int, ...]]] = []
        for c in self.replay.commands_for(pid):
            if not c.units:
                continue
            late = c.seconds > self.end  # after play stops being judged: it only helps tell villagers from army
            if c.type == T.USE_POWER and c.is_god_power and not late and c.target_unit is not None:
                pw = self.data.power(c.power_id)
                if pw is not None and pw.name == 'Valor':
                    valor_casts.append((c.seconds, c.target_unit))
                continue
            if c.type == T.UNIT_COMMAND and not late and self.culture == 'Atlantean' and c.command_id not in (None, -1):
                unit_cmds.append((c.seconds, c.units))
                continue
            if c.type == T.BUILD and c.pos and (pr := self.data.proto(c.proto_id)):
                orders.update(c.units)
                if not villager_builds(self.data, self.culture, pr):
                    soldiers.update(c.units)  # only soldiers build it (most Norse buildings)
                    continue
                economic.update(c.units)
                if late:
                    continue
                xz, kind = (c.pos[0], c.pos[2]), building_kind(pr)
                near = self._nearest(xz, DROP_SITE_R, ('wood', 'gold', 'hunt', 'berries')) if kind == 'drop_site' else None
                then = 'farm' if kind == 'farm' else near[0] if near else 'unassigned'
                dur = max(ready.get(id(c), c.seconds) - c.seconds, 0.0)
                for u in c.units:
                    if not c.queued:
                        while self.jobs[u] and self.jobs[u][-1].t >= c.seconds:
                            self.jobs[u].pop()
                    start = c.seconds
                    if c.queued and self.jobs[u] and self.jobs[u][-1].task == 'building' and self.jobs[u][-1].until > start:
                        start = self.jobs[u][-1].until
                    self.jobs[u].append(Job(start, 'building', xz, start + dur, then))
                if kind == 'farm':
                    self.villager_ids |= set(c.units)
            elif c.type in (T.TASK, T.SET_GATHER_POINT):
                job = self._job(c, buildings)
                if c.units[0] in own:  # an order with a building selected sets its rally point
                    if job is not None and not late:
                        tcs = [b_id for b_id in c.units if b_id in tc_ids]
                        if tcs:
                            self.rally.append(job)
                            for b_id in tcs:
                                self.rally_by_tc[b_id].append(job)
                    continue
                if c.type == T.SET_GATHER_POINT:
                    continue
                orders.update(c.units)
                if job is None or job.task in LAND:
                    economic.update(c.units)
                if job is None or late:
                    continue
                for u in c.units:
                    if not c.queued:
                        while self.jobs[u] and self.jobs[u][-1].t >= c.seconds:
                            self.jobs[u].pop()
                    if c.queued and self.jobs[u] and self.jobs[u][-1].task == 'building' and self.jobs[u][-1].until > c.seconds:
                        self.jobs[u].append(Job(self.jobs[u][-1].until, job.task, job.xz))
                    else:
                        self.jobs[u].append(job)
                if job.task in LAND:
                    self.villager_ids |= set(c.units)
        # army units sent onto a hunt or a herd (scouts, cavalry) are not villagers: most of a villager's orders gather or build
        self.villager_ids = {u for u in self.villager_ids - self.bf.fishing[pid] - soldiers if economic[u] >= orders[u] / 2}
        for u in self.villager_ids:
            self.jobs[u].sort(key=lambda j: j.t)
        self._times = {u: [j.t for j in self.jobs[u]] for u in self.villager_ids}
        for t, u in valor_casts:
            if u in self.villager_ids:
                self.hero_villagers.setdefault(u, t)
        for t, units in unit_cmds:
            promoted = [u for u in units if u in self.villager_ids and u not in self.hero_villagers]
            if promoted:
                for u in promoted:
                    self.hero_villagers[u] = t
                self._manual_hero_promotions.append((t, len(promoted)))

    def job_at(self, u: int, t: float) -> Job | None:
        i = bisect.bisect_right(self._times[u], t) - 1
        return self.jobs[u][i] if i >= 0 else None

    def _rally_at(self, t: float) -> str:
        i = bisect.bisect_right([j.t for j in self.rally], t) - 1
        return self.rally[i].task_at(t) if i >= 0 and self.rally[i].task in LAND else 'unassigned'

    def _rally_for_tc_at(self, tc_id: int | None, t: float) -> Job | None:
        rallies = self.rally_by_tc.get(tc_id) if tc_id is not None else None
        if rallies:
            i = bisect.bisect_right([j.t for j in rallies], t) - 1
            if i >= 0:
                return rallies[i] if rallies[i].task in LAND else None
        i = bisect.bisect_right([j.t for j in self.rally], t) - 1
        return self.rally[i] if i >= 0 and self.rally[i].task in LAND else None

    # --- civilians ------------------------------------------------------------------------------------

    def _roster(self) -> None:
        data, pid = self.data, self.player.id
        start = [(s, p) for s, name in starting_units(self.replay, self.player.civ)
                 if (p := data.find(name)) is not None and getattr(p, 'unittypes', None) is not None]
        trained = [i for i in training_items(self.replay)[pid] if i.finished <= self.end]
        made = [(t, p, False, b) for t, p, b in auto_queued_with_buildings(self.replay, self.player)]
        made += [(i.finished, i.proto, False, i.building) for i in trained if 'AbstractVillager' in i.proto.unittypes]
        made += [(t, p, True, None) for t, p in created_by_techs(self.replay, self.player)]
        made += [(s, p, True, None) for s, p in start if 'AbstractVillager' in p.unittypes]
        self.deaths_seen = sorted(self.gone[u] for u in self.villager_ids if u in self.gone)
        not_villagers = len(start) - sum('AbstractVillager' in p.unittypes for _, p in start) + max(
            sum('AbstractVillager' not in i.proto.unittypes for i in trained),
            len({u for _, u, _ in self.bf.moves[pid]} | self.bf.fishing[pid]))
        units_lost = match_counters(self.replay).get(pid, {}).get('stat_UnitsLost', 0)
        self.deaths_unseen = self._unseen_deaths(units_lost - not_villagers - len(self.deaths_seen))
        deaths = sorted(self.deaths_seen + self.deaths_unseen)
        self._pop_events = self._build_pop_cap_events()
        self.cap = villager_cap(data, self.culture)
        self.villagers: list[tuple[float, object, bool]] = []  # (arrived, proto, free), held at the cap
        self._villager_rallies: list[Job | None] = []          # rally Job active at the villager's TC when it spawned
        self.held_at_cap = 0
        self.held_by_housing = 0
        base_v = data.find(f'Villager{self.culture}') if self.culture else None
        base_pop = float(base_v.node.findtext('populationcount') or 1) if base_v is not None and base_v.node is not None else 1.0
        alive, civ_pop, d = 0, 0.0, 0
        for t, p, free, tc_id in sorted(made, key=lambda x: x[0]):
            while d < len(deaths) and deaths[d] <= t:
                alive, d = max(alive - 1, 0), d + 1
                civ_pop = max(civ_pop - base_pop, 0.0)
            v_pop = float(p.node.findtext('populationcount') or 1) if p is not None and p.node is not None else 1.0
            if not free:
                if alive >= self.cap:
                    self.held_at_cap += 1
                    continue
                if civ_pop + v_pop > self._pop_cap_at(t):
                    self.held_by_housing += 1
                    continue
            alive += 1
            civ_pop += v_pop
            self.villagers.append((t, p, free))
            self._villager_rallies.append(self._rally_for_tc_at(tc_id, t))
        self.deaths = deaths
        self.carts = sorted([s for s, p in start if p.name.startswith(CARTS)]
                            + [i.finished for i in trained if i.proto.name.startswith(CARTS)])
        first = {}
        for c in self.replay.commands_for(pid):
            if c.type == T.TASK:
                for u in c.units:
                    if u in self.bf.fishing[pid]:
                        first.setdefault(u, c.seconds)
        self.fishing = {u: (t, self.gone.get(u, math.inf)) for u, t in first.items()}
        self._arrived = [t for t, _, _ in self.villagers]

    def _build_pop_cap_events(self) -> list[tuple[float, float]]:
        """(finish_s, pop_added) for starting pop buildings and non-cancelled house/manor/TC build orders."""
        data, pid = self.data, self.player.id
        ready = finish_times(self.replay)
        start_cap = 0.0
        for e in self.replay.world:
            if e.owner == pid and (pr := data.proto(e.proto_id)) and pr.node is not None:
                if (add := float(pr.node.findtext('populationcapaddition') or 0)) > 0:
                    start_cap += add
        events: list[tuple[float, float]] = [(0.0, max(start_cap, 15.0))]
        for c in self.replay.commands_for(pid):
            if c.type == T.BUILD and c.seconds <= self.end and id(c) not in self.replay.cancelled:
                if (pr := data.proto(c.proto_id)) and pr.node is not None:
                    if (add := float(pr.node.findtext('populationcapaddition') or 0)) > 0:
                        events.append((ready.get(id(c), c.seconds), add))
        for r in research_items(self.replay)[pid]:
            if r.finished <= self.end:
                for e in tech_effects(r.tech):
                    a = e.attrs
                    if a.get('type') == 'Data' and (a.get('subtype') or '').lower() == 'populationcapaddition':
                        if (add := float(a.get('amount') or 0)) > 0:
                            events.append((r.finished, add))
        events.sort(key=lambda x: x[0])
        return events

    def _pop_cap_at(self, t: float) -> float:
        return sum(add for when, add in self._pop_events if when <= t)

    def _unseen_deaths(self, n: int) -> list[float]:
        """When `n` villager deaths the orders do not show happened: spread over the enemy attacks on the player's sites,
        by how many of their villagers worked there (else by attackers); evenly over the game without attacks."""
        if n <= 0:
            return []
        attacks = [a for a in attacks_on(self.bf, self.player.team) if a['site_obj'].owner == self.player.id]
        weights = [sum(1 for u in self.villager_ids if (job := self.job_at(u, a['t'])) and job.task in LAND and job.xz
                       and a['site_obj'].distance(job.xz, a['t']) <= HIT_R) * (a['t_end'] - a['t'] + SAMPLE_S) for a in attacks]
        if not any(weights):
            weights = [a['enemy_units'] for a in attacks]
        times = [a['t'] for a in attacks]
        if not any(weights):
            times, weights = [self.end * (i + 0.5) / n for i in range(n)], [1] * n
        out, total, done = [], sum(weights), 0.0
        for t, w in zip(times, weights):
            due = round((done + w) * n / total) - round(done * n / total)
            out += [t] * due
            done += w
        return out

    def villagers_alive(self, t: float) -> int:
        return max(bisect.bisect_right(self._arrived, t) - bisect.bisect_right(self.deaths, t), 0)

    def fishing_at(self, t: float) -> int:
        return sum(a <= t < g for a, g in self.fishing.values())

    def standing_farms_at(self, t: float) -> int:
        """Unique standing farm spots owned by the player at time `t`."""
        return len({(round(b.xz[0]), round(b.xz[1])) for b in self.bf.buildings
                    if b.owner == self.player.id and b.kind == 'farm' and b.standing(t)})

    def civilians_at(self, t: float) -> int:
        """Villagers, fishing ships, Ox Carts and caravans: what the post-game Civilian Units graph counts."""
        return self.villagers_alive(t) + self.fishing_at(t) + bisect.bisect_right(self.carts, t)

    @cached_property
    def pulled_until(self) -> dict[tuple[int, float], float]:
        """(villager, when pulled) -> when the raid ended, for villagers sent off a site during a raid on it."""
        from .raid_response import pulled_until  # it builds on this module
        return pulled_until(self)

    def _untracked_rallies_at(self, t: float, more: int) -> list[Job | None]:
        """Spawn-time rally Jobs for the `more` most recently spawned villagers up to `t`."""
        if more <= 0:
            return []
        idx = bisect.bisect_right(self._arrived, t)
        return self._villager_rallies[max(idx - more, 0):idx]

    def tasks_at(self, t: float, attacked=()) -> tuple[Counter, int]:
        """Villagers on each task at a time, and how many of those gathering were at a site under attack."""
        tasks, tracked, at_risk = Counter(), 0, 0
        for u in self.villager_ids:
            if self._times[u][0] > t or self.gone.get(u, math.inf) <= t:
                continue
            job = self.job_at(u, t)
            task = job.task_at(t)
            tracked += 1
            if task == 'unassigned' and t < self.pulled_until.get((u, job.t), -math.inf):
                task = 'pulled_from_raid'  # sent away from raiders: not idle until the raid is over
            elif task == 'unassigned' and job is self.jobs[u][-1]:
                task = 'likely_dead'  # never given another order (see docs/DESIGN-economy-review.md)
            tasks[task] += 1
            if task in LAND and job.xz and any(s.distance(job.xz, t) <= HIT_R for s in attacked):
                at_risk += 1
        if (more := self.villagers_alive(t) - tracked) > 0:
            # made but never named by an order since: each follows its own TC's rally point at the time it spawned
            for rjob in self._untracked_rallies_at(t, more):
                tasks[rjob.task if rjob is not None else 'no_orders_seen'] += 1
                if rjob is not None and rjob.xz and any(s.distance(rjob.xz, t) <= HIT_R for s in attacked):
                    at_risk += 1
        elif more < 0:  # deaths known from aomstats but not which villagers: take them from the gatherers evenly
            gathering = sum(tasks[s] for s in LAND)
            for s in LAND:
                tasks[s] -= min(round(-more * tasks[s] / gathering), tasks[s]) if gathering else 0
            at_risk = min(at_risk, sum(tasks[s] for s in LAND))
        if tasks['farm'] > (farms := self.standing_farms_at(t)):
            overflow = tasks['farm'] - farms
            tasks['farm'] = farms
            tasks['farm_overflow'] += overflow
        return tasks, at_risk

    def pool_gatherers_at(self, t: float, src: str) -> Counter:
        """Villagers gathering each finite pool of `src` at a time, including tracked villagers and rally villagers."""
        gatherers = Counter()
        pool_map = self.pool_of[src]
        tracked = 0
        for u in self.villager_ids:
            if self._times[u][0] > t or self.gone.get(u, math.inf) <= t:
                continue
            tracked += 1
            job = self.job_at(u, t)
            if job.task_at(t) != src or job.xz is None:
                continue
            # builders of a drop site go to the nearest resource of that kind
            xz = job.xz if job.task == src else (near[1] if (near := self._nearest(job.xz, DROP_SITE_R, (src,))) else None)
            if xz in pool_map:
                gatherers[pool_map[xz]] += 1
        if (more := self.villagers_alive(t) - tracked) > 0:
            for rjob in self._untracked_rallies_at(t, more):
                if rjob is not None and rjob.task == src and rjob.xz in pool_map:
                    gatherers[pool_map[rjob.xz]] += 1
        return gatherers

    def miners_at(self, t: float) -> Counter:
        """Villagers mining each gold pool at a time, for those whose orders tie them to a mine."""
        return self.pool_gatherers_at(t, 'gold')

    def working_at(self, site, t: float, safe=()) -> Counter:
        """Villagers gathering at a site at a time, by what they gather. `safe` is (point, radius) pairs, such as town
        centers and their range: villagers working inside one are left out."""
        return Counter(self.workers_at(site, t, safe).values())

    def workers_at(self, site, t: float, safe=()) -> dict[int, str]:
        """Villager -> what they gather, for those gathering at a site at a time (see working_at)."""
        workers = {}
        for u in self.villager_ids:
            if self._times[u][0] <= t < self.gone.get(u, math.inf):
                job = self.job_at(u, t)
                if (task := job.task_at(t)) in LAND and job.xz and site.distance(job.xz, t) <= HIT_R \
                        and not any(math.dist(job.xz, xz) <= r for xz, r in safe):
                    workers[u] = task
        return workers

    # --- income -----------------------------------------------------------------------------------------

    def _rates(self, t: float, walk_scale: float) -> dict[str, float]:
        """Gather rate per second for each source at a time, averaged over the villager types made so far."""
        owned = researched(self.replay, self.player, t)
        kinds = Counter(p.name for a, p, _ in self.villagers if a <= t) or Counter({f'Villager{self.culture}': 1})
        if self.culture == 'Atlantean' and self.hero_villagers and kinds['VillagerAtlantean']:
            n_hero = min(sum(1 for u, ht in self.hero_villagers.items() if ht <= t < self.gone.get(u, math.inf)),
                         kinds['VillagerAtlantean'])
            if n_hero:
                kinds['VillagerAtlantean'] -= n_hero
                kinds['VillagerAtlanteanHero'] += n_hero
        rates = Counter()
        for name, n in kinds.items():
            p = self.data.find(name)
            if (v := gatherer(p)) is None:
                continue
            for tech in owned:
                apply_eco(v, tech, p.unittypes | {p.name})
            for s in LAND:
                rates[s] += effective_rate(v, s, walk_scale=walk_scale) * n / sum(kinds.values())
        if (boat := gatherer(self.data.find(f'FishingShip{self.culture}'))) is not None:
            ship = self.data.find(f'FishingShip{self.culture}')
            for tech in owned:
                apply_eco(boat, tech, ship.unittypes | {ship.name})
            rates['fish'] = effective_rate(boat, 'fish', walk_scale=walk_scale)
        return rates

    def samples(self) -> list[dict]:
        """Every SAMPLE_S: villagers on each task and the income range (resources per sample) by source."""
        attacks = [a for a in attacks_on(self.bf, self.player.team) if a['site_obj'].owner == self.player.id]
        out = []
        pools_lo = {src: Counter(self.pool_amount[src]) for src in POOLED}
        pools_hi = {src: Counter(self.pool_amount[src]) for src in POOLED}
        for t in range(SAMPLE_S // 2, int(self.end), SAMPLE_S):
            attacked = [a['site_obj'] for a in attacks if a['t'] <= t <= a['t_end'] + SAMPLE_S / 2]
            tasks, at_risk = self.tasks_at(t, attacked)
            gathering = sum(tasks[s] for s in LAND)
            lo_rates, hi_rates = self._rates(t, WALK_RANGE[1]), self._rates(t, WALK_RANGE[0])
            working = (1 - IDLE_SHARE) * (1 - at_risk / gathering if gathering else 1)
            lo, hi = Counter(), Counter()
            for s in (*LAND, 'fish'):
                n = self.fishing_at(t) if s == 'fish' else tasks[s]
                lo[s] = n * lo_rates.get(s, 0) * SAMPLE_S * ((1 - IDLE_SHARE) if s == 'fish' else working)
                hi[s] = n * hi_rates.get(s, 0) * SAMPLE_S
            for src in POOLED:
                gatherers = self.pool_gatherers_at(t, src)
                lo[src] = _mine(pools_lo[src], gatherers, lo[src], tasks[src])
                hi[src] = _mine(pools_hi[src], gatherers, hi[src], tasks[src])
            tracked_n = sum(1 for u in self.villager_ids if self._times[u][0] <= t < self.gone.get(u, math.inf))
            rally_counts = Counter(rj.task for rj in self._untracked_rallies_at(t, self.villagers_alive(t) - tracked_n) if rj is not None)
            rally_lo, rally_hi = Counter(), Counter()
            for s, rn in rally_counts.items():
                if tasks[s]:
                    share = min(rn / tasks[s], 1.0)
                    rally_lo[s], rally_hi[s] = lo[s] * share, hi[s] * share
            caravans, trade_lo, trade_hi = self.trade.gold_at(t)
            lo['trade'], hi['trade'] = trade_lo * SAMPLE_S, trade_hi * SAMPLE_S
            out.append({'t': t, 'tasks': tasks, 'fishing': self.fishing_at(t),
                        'standing_farms': self.standing_farms_at(t), 'caravans': caravans, 'at_risk': at_risk,
                        'civilians': self.civilians_at(t), 'lo': lo, 'hi': hi, 'rally_lo': rally_lo, 'rally_hi': rally_hi})
        return out

    # --- spending -----------------------------------------------------------------------------------------

    def spending(self) -> list[tuple[float, Counter]]:
        """(when, cost) of everything ordered, with villagers as the civilian estimate made them. Favor is left out."""
        data, out, research = self.data, [], {}
        for c in self.replay.commands_for(self.player.id):
            if c.seconds > self.end or id(c) in self.replay.cancelled:
                continue
            if c.type in (T.TRAIN, T.BUILD) and (p := data.proto(c.proto_id)) and 'AbstractVillager' not in p.unittypes:
                out.append((c.seconds, Counter(p.cost)))
            elif c.type in (T.RESEARCH, T.RESEARCH_QUEUED) and (t := data.tech(c.tech_id)) and t.name not in research:
                # an age clicked again (another god) refunds the earlier click
                for name, (s, earlier) in list(research.items()):
                    if t.is_age_up and earlier.techtype == t.techtype:
                        out.remove((s, Counter(earlier.cost)))
                        del research[name]
                research[t.name] = (c.seconds, t)
                out.append((c.seconds, Counter(t.cost)))
            elif c.type == T.MARKET and c.amount and c.resource in ('food', 'wood'):
                res, n = c.resource.title(), c.amount
                m_bonus = 0.075 * sum(1 for r_item in research_items(self.replay)[self.player.id]
                                      if r_item.finished <= c.seconds and r_item.tech.name in ('TaxCollectors', 'Ambassadors'))
                buy_p, sell_p = max(MARKET_BUY - m_bonus, 1.0), min(MARKET_SELL + m_bonus, 1.0)
                gold = n * buy_p if n > 0 else n * sell_p
                out.append((c.seconds, Counter({res: -n, 'Gold': gold})))
            elif c.type == T.TRIBUTE and c.amount:  # the sender pays the amount, and the tax comes out of what arrives
                out.append((c.seconds, Counter({c.resource.title(): c.amount})))
        out += [(c.seconds, Counter({c.resource.title(): c.tax - c.amount})) for c in self.replay.commands
                if c.type == T.TRIBUTE and c.subject == self.player.id and c.amount and c.seconds <= self.end]
        out += [(t, Counter(p.cost)) for t, p, free in self.villagers if not free]
        if self._manual_hero_promotions:
            from .economy_review import RESOURCES
            v_base, v_hero = data.find('VillagerAtlantean'), data.find('VillagerAtlanteanHero')
            if v_base is not None and v_hero is not None:
                promo_cost = Counter({r: max(v_hero.cost.get(r, 0) - v_base.cost.get(r, 0), 0) for r in RESOURCES})
                for t, n_prom in self._manual_hero_promotions:
                    out.append((t, Counter({r: v * n_prom for r, v in promo_cost.items() if v})))
        trained_boats = sum('AbstractFishingShip' in i.proto.unittypes for i in training_items(self.replay)[self.player.id])
        boat = data.find(f'FishingShip{self.culture}')
        if boat is not None:  # auto-queued fishing ships, from when they were first sent out
            out += [(t, Counter(boat.cost)) for t, _ in sorted(self.fishing.values())[trained_boats:]]
        for _, cost in out:
            cost.pop('Favor', None)
        return sorted(out, key=lambda x: x[0])

    @cached_property
    def rows(self) -> list[dict]:
        """One row per WINDOW_S: villagers, income, spending and the bank (see economy_windows)."""
        from .economy_review import economy_windows
        return economy_windows(self)

    def row_at(self, t: float) -> dict:
        return next((r for r in self.rows if r['start_s'] <= t < r['end_s']), self.rows[-1])

    def income_per_villager(self, t: float) -> float:
        """Resources one gatherer brought in per second around a time: the middle of the estimate for its window."""
        from .economy_review import RESOURCE_OF, _gathered_mid
        row = self.row_at(t)
        gatherers = sum(n for s, n in row['villagers'].items() if s in RESOURCE_OF) + row['fishing_ships']
        return _gathered_mid(row) / gatherers / max(row['end_s'] - row['start_s'], 1) if gatherers else 0.0

    def gathering_stopped(self, site, start: float, end: float) -> float:
        """Resources the villagers working at a site would have gathered between two times, had they not been attacked."""
        return self.tasks_at(start, [site])[1] * self.income_per_villager(start) * (end - start)

    def starting_resources(self) -> Counter:
        n = civ_node(self.replay, self.player.civ)
        sr = n.find('startingresources') if n is not None else None
        return Counter({r.title(): float(sr.findtext(r) or 0) for r in ('food', 'wood', 'gold')}) if sr is not None \
            else Counter()


def _mine(left: Counter, gatherers: Counter, amount: float, total_gatherers: int = 0) -> float:
    """Take `amount` from the pools in proportion to their gatherers, no more than each has left; returns what was gathered.
    Gatherers not tied to any pool keep their share uncapped."""
    if not (tied := sum(gatherers.values())):
        return amount
    denom = max(total_gatherers, tied)
    untied_amount = amount * (denom - tied) / denom
    tied_amount = amount - untied_amount
    gathered = untied_amount
    for pool, n in gatherers.items():
        take = min(tied_amount * n / tied, left[pool])
        left[pool] -= take
        gathered += take
    return gathered


def gathering_for(replay: Replay, player) -> Gathering:
    """A player's one Gathering for a replay: it takes a while to build and does not change afterwards."""
    cache = cached_on(replay, 'gathering', dict)
    if player.id not in cache:
        cache[player.id] = Gathering(replay, player)
    return cache[player.id]


_REVIEW_EXPORTS = frozenset(('INCOME_SOURCES', 'RESOURCE_OF', 'RESOURCES', '_windows', 'economy_review', 'economy_windows'))


def __getattr__(name: str):
    if name in _REVIEW_EXPORTS:
        from . import economy_review
        return getattr(economy_review, name)
    raise AttributeError(f'module {__name__!r} has no attribute {name!r}')
