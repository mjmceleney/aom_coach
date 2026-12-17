"""Favor: what each player spent it on, and an estimate of what they earned, by culture.

Spending is exact for what was queued: favor costs of units, techs (after the player's god discounts) and god-power
recharges (the first cast of each power is free).

Income, rebuilt from the orders in the replay with rates from the game data and the community's measurements
(https://ageofempires.fandom.com/wiki/Favor and its Formulae subpage):
  * Greek: villagers praying at temples (a villager counts while its last order sent it to the player's temple),
    on a diminishing-returns curve; per-villager prayer bonuses (Zeus, Golden Apples) add a flat amount each.
  * Egyptian: each Monument trickles at its own rate from the game data (Necropolis multiplies it).
  * Norse: Hersirs and Godis trickle 0.6/min each (Hammer of Thunder for Hersirs); combat favor comes from damage
    dealt, which the replay does not record, so it is estimated from kills (aomstats) and spread over the minutes
    the player's army was in contact.
  * Atlantean: each Oracle earns 0.6 to about 3.4 favor/min depending on the unexplored area it covers (more for
    Oranos, Perception, Prophetic Sight); reported as a range with the midpoint as estimate.
  * Japanese: each Shrine worked by a Miko earns 2.4/min plus a bonus for food/wood/gold in its aura, which the
    replay does not show; reported as a range (2.4 to about 7.7/min) with a typical estimate.
  * Aztec: Settlers devoted at the player's temple, each a burst of favor (from the game data, shrinking as the
    bursts add up, raised by devotion techs) plus a step up in a game-long trickle (wiki table, no bonus raises it).
    A devotion is a unit whose last order sends it onto its own temple; tonalli orbs are not counted yet.
  * Chinese (Favored Land tiles): spending only, for now.
"""
from __future__ import annotations

import bisect
import copy
import math
from collections import Counter, defaultdict

from .analysis import WINDOW_S, end_of_play, fmt_span, fmt_time
from .combat import researched, tech_cost
from .commands import CommandType as T
from .construction import finish_times
from .economy import apply_eco, villager
from .gamedata import tech_effects
from .relics import FAVOR_PER_RELIC_MIN, find_relics, held_by
from .replay import Replay

# total favor per minute from N praying villagers, no bonuses (community-measured in the game UI:
# https://forums.ageofempires.com/t/zeus-aphrodite-give-20-bonus-to-favor-income-but-this-is-incorrect/262178)
PRAYER_CURVE = [(0, 0), (1, 6), (2, 11), (4, 19), (6, 25), (9, 33), (13, 41), (18, 49), (30, 62), (57, 85),
                (100, 114)]
BASE_PRAYER_RATE = 0.1   # favor/s of the first villager (game data: VillagerGreek Gather AbstractTemple)
TEMPLE_R = 14            # an order this close to the player's temple sends the villager to pray
INCOME_CULTURES = ('Greek', 'Egyptian', 'Norse', 'Atlantean', 'Japanese', 'Aztec')
DEVOTE_R = 4             # an order this close to the player's temple targets the temple itself

# Atlantean Oracle favor/min: 0.6 at the floor, up to these at full coverage (wiki "Renewable resource" table)
ORACLE_MAX = {'Oracle': 3.41, 'OracleHero': 4.92}
ORACLE_MAX_FACTOR = {'Oranos': 4.38 / 3.41, 'Perception': 4.40 / 3.41, 'PropheticSight': 3.82 / 3.41}
ORACLE_FLOOR = 0.6
# Japanese Shrine with a Miko, favor/min: 2.4 with no resources in the aura; ~4.3-5.3 next to a herd or forest,
# ~7.7 with forest and a gold mine (wiki Shrine page)
SHRINE_LOW, SHRINE_EST, SHRINE_HIGH = 2.4, 4.5, 7.7
# Norse combat favor: 1 per 80 damage (64 for Odin), slowing linearly to half between 100 and 300 earned
BOUNTY_DAMAGE = {'default': 80.0, 'Odin': 64.0}
COMBAT_S1, COMBAT_S2 = 100.0, 300.0
# Aztec devotion trickle, favor/s by Settlers devoted so far in the game; flat from 15 on, no bonus raises it
# (https://ageofempires.fandom.com/wiki/Favor)
DEVOTION_TRICKLE = [0.0, 0.05, 0.093, 0.129, 0.162, 0.191, 0.216, 0.24, 0.261, 0.281, 0.299, 0.316, 0.331, 0.347,
                    0.36, 0.374]

ASSUMPTIONS = [
    'Spending is favor of everything queued (units, techs after god discounts, god-power recharges); cancelled '
    'orders and those lost with their building are left out. The first cast of each god power is free; every later cast costs '
    'the god power\'s recharge cost, rising by its repeat cost.',
    'Income sources are rebuilt from orders plus the civ\'s starting units (e.g. the Japanese Miko, the '
    'Atlanteans\' 3 Oracles): units count from when they were trained and buildings from when they were ordered '
    'plus their build time; deaths and destroyed buildings are unknown, so late-game income can be overstated. '
    'Start favor comes from the civ data; no favor cap (none in Retold). Japanese shrines count one Miko each.',
    'Greek: villagers whose last order sent them next to the temple are counted as praying until their next order '
    '(villagers rallied straight to a temple are missed); income follows a community-measured diminishing-returns '
    'curve (6/min for 1 villager, 41 for 13, 114 for 100).',
    'Atlantean Oracles and Japanese Shrines depend on map coverage the replay does not show, so they are given as '
    'a range; Norse combat favor is estimated from kills x average enemy hit points (aomstats), not real damage.',
    'Aztec: a unit whose last order sends it onto its own temple, never to be ordered again, counts as a Settler '
    'devoted then (devoted Settlers are gone for good). Livestock from the map are left out, but trained livestock, '
    'Warrior Priests left at a temple and units still there when the game ended can be counted wrongly, and Settlers '
    'devoted by the temple\'s auto-devote are missed. Tonalli from fallen units is not counted, so income is low '
    'where there was fighting. Each burst counts the bonus favor toward the 300 at which bursts stop shrinking.',
    'The balance never goes below 0: favor spent beyond the estimated income was earned in ways the estimate misses, '
    'so it is added to income as "of_which_inferred_from_spending".',
    'Relics add 0.6 favor/min each from their pickup (see the relics tool for how they are found); the Ankh of Ra '
    '(3.6/min) cannot be told apart, and relics lost later keep counting.',
]


def prayer_per_min(n: float, bonus_per_villager_s: float = 0.0) -> float:
    """Total favor per minute from n praying villagers."""
    if n <= 0:
        return 0.0
    xs = [x for x, _ in PRAYER_CURVE]
    if n >= xs[-1]:
        (x0, y0), (x1, y1) = PRAYER_CURVE[-2:]
        base = y1 + (n - x1) * (y1 - y0) / (x1 - x0)
    else:
        i = bisect.bisect_right(xs, n)
        (x0, y0), (x1, y1) = PRAYER_CURVE[i - 1], PRAYER_CURVE[i]
        base = y0 + (n - x0) * (y1 - y0) / (x1 - x0)
    return base + n * bonus_per_villager_s * 60


def villagers_for(per_min: float, bonus_per_villager_s: float = 0.0) -> int:
    """Fewest praying villagers that make `per_min` favor per minute."""
    n = 0
    while prayer_per_min(n, bonus_per_villager_s) < per_min and n < 200:
        n += 1
    return n


def combat_favor(damage: float, god: str) -> float:
    """Norse favor from `damage` hit points dealt (closed form of the wiki's bounty formula)."""
    y1 = 1 / BOUNTY_DAMAGE.get(god, BOUNTY_DAMAGE['default'])
    y2 = y1 / 2
    x1 = COMBAT_S1 / y1
    if damage <= x1:
        return damage * y1
    b = (y1 - y2) / (COMBAT_S2 - COMBAT_S1)        # dS/dx = a - b*S in the transition zone
    a = y1 + b * COMBAT_S1
    top = a / b
    x2 = x1 + math.log((top - COMBAT_S1) / (top - COMBAT_S2)) / b
    if damage <= x2:
        return top - (top - COMBAT_S1) * math.exp(-b * (damage - x1))
    return COMBAT_S2 + y2 * (damage - x2)


def damage_for_combat_favor(favor: float, god: str) -> float:
    lo, hi = 0.0, 1e7
    for _ in range(60):
        mid = (lo + hi) / 2
        lo, hi = (mid, hi) if combat_favor(mid, god) < favor else (lo, mid)
    return hi


def devotion_scale(earned: float, start: float, end: float, min_scale: float) -> float:
    """Share of the full devotion burst still paid after `earned` burst favor: falls linearly from 1 at `start` to
    `min_scale` at `end` (game data: 18 favor at first, 17.14 for the second, never under 3.6)."""
    done = min(max((earned - start) / (end - start), 0.0), 1.0) if end > start else 0.0
    return 1 - (1 - min_scale) * done


def devotion_trickle_per_min(devoted: int) -> float:
    """Aztec favor per minute from the trickle after `devoted` Settlers devoted in the game."""
    return DEVOTION_TRICKLE[min(devoted, len(DEVOTION_TRICKLE) - 1)] * 60


def power_cast_cost(details: dict, earlier_casts: int) -> float:
    """Favor for one cast: the power granted with an age is free to use; each recharge costs `cost`, rising by
    `repeatcost` per further recharge."""
    if earlier_casts == 0:
        return 0.0
    return (details.get('favor_cost') or 0) + (details.get('repeat_cost') or 0) * (earlier_casts - 1)


def civ_node(replay: Replay, civ: str):
    return next((c.node for c in replay.data.civs if c.name == civ), None)


def starting_favor(replay: Replay, civ: str) -> float:
    """Standard-game starting favor (the first startingresources block; the second is deathmatch)."""
    n = civ_node(replay, civ)
    sr = n.find('startingresources') if n is not None else None
    return float(sr.findtext('favor') or 0) if sr is not None else 0.0


def starting_units(replay: Replay, civ: str) -> list[tuple[float, str]]:
    """(spawn delay, unit) for the standard start (e.g. the Japanese Miko, the Atlanteans' 3 Oracles)."""
    n = civ_node(replay, civ)
    su = n.find('startingunits') if n is not None else None  # the first block is standard, then deathmatch
    out = []
    for u in (su.findall('unit') if su is not None else []):
        out += [(float(u.attrs.get('delay', 0)), u.text)] * int(float(u.attrs.get('count', 1)))
    return out


class Favor:
    def __init__(self, replay: Replay, player, match: dict | None = None):
        self.replay, self.player = replay, player
        data = replay.data
        self.culture = next((c.culture for c in data.civs if c.name == player.civ), None)
        self.start = starting_favor(replay, player.civ)
        self.spend: list[tuple[float, float, str, str]] = []  # (t, favor, kind, what)
        self._techs_cache: dict[int, set[str]] = {}
        casts = Counter()
        seen = set()
        self.trained: list[tuple[float, object]] = [
            (s, p) for s, name in starting_units(replay, player.civ) if (p := data.find(name)) and p.name == name]
        self.built: list[tuple[float, object, tuple[float, float]]] = []
        ready = finish_times(replay)
        for c in replay.orders_for(player.id):
            if c.type == T.TRAIN and (p := data.proto(c.proto_id)):
                self.trained.append((c.seconds, p))
                if p.cost.get('Favor'):
                    self.spend.append((c.seconds, p.cost['Favor'], 'units', p.name))
            elif c.type == T.BUILD and c.pos and (p := data.proto(c.proto_id)):
                self.built.append((ready.get(id(c), c.seconds), p, (c.pos[0], c.pos[2])))
            elif c.type in (T.RESEARCH, T.RESEARCH_QUEUED) and (t := data.tech(c.tech_id)) and t.name not in seen:
                seen.add(t.name)
                f = tech_cost(data, t, researched(replay, player, c.seconds)).get('Favor')
                if f:
                    self.spend.append((c.seconds, f, 'techs', t.name))
            elif c.type == T.USE_POWER and c.is_god_power and (pw := data.power(c.power_id)):
                f = power_cast_cost(pw.details(), casts[pw.name])
                casts[pw.name] += 1
                if f:
                    self.spend.append((c.seconds, f, 'god powers', pw.name))
        self.models_income = self.culture in INCOME_CULTURES
        self._balance: list[float] | None = None
        self.combat = None
        self.relics = find_relics(replay)
        if self.culture == 'Greek':
            self._prayer_orders()
        elif self.culture == 'Norse':
            self.combat = self._norse_combat(match)
        self.devoted: list[tuple[float, float]] = self._devotions() if self.culture == 'Aztec' else []

    # --- shared ---------------------------------------------------------------------------------

    def techs_at(self, t: float) -> set[str]:
        w = int(t // WINDOW_S)
        if w not in self._techs_cache:
            self._techs_cache[w] = {x.name for x in researched(self.replay, self.player, (w + 1) * WINDOW_S)}
        return self._techs_cache[w]

    def _rate_mult(self, t: float, unittypes, actions) -> float:
        """Product of favor work-rate upgrades researched by t that target these unit types."""
        mult = 1.0
        data = self.replay.data
        for name in self.techs_at(t):
            tech = data.tech_named(name)
            for e in tech_effects(tech) if tech else []:
                a = e.attrs
                if (a.get('subtype') == 'WorkRate' and a.get('action') in actions
                        and any(x.text in unittypes for x in e.findall('target'))):
                    op, amt = a.get('relativity', 'BasePercent'), float(a.get('amount', 1))
                    mult = (mult * amt if op == 'Percent' else mult + (amt - 1) if op == 'BasePercent'
                            else amt if op in ('Assign', 'Override') else mult + amt)
        return mult

    def _count(self, t: float, names=(), unittype: str | None = None) -> Counter:
        c = Counter()
        for s, p in self.trained:
            if s <= t and (p.name in names or (unittype and unittype in p.unittypes)):
                c[p.name] += 1
        return c

    def sources(self, t: float) -> list[dict]:
        """Favor sources at time t: {'source', 'count', 'per_min_est', 'per_min_low', 'per_min_high'}."""
        out = self._culture_sources(t)
        if self.relics and (k := held_by(self.relics, self.player.id, t)):
            r = k * FAVOR_PER_RELIC_MIN
            out.append({'source': 'relics', 'count': k, 'per_min_est': r, 'per_min_low': r, 'per_min_high': r})
        return out

    def _culture_sources(self, t: float) -> list[dict]:
        if self.culture == 'Greek':
            n = self.praying(t)
            r = prayer_per_min(n, self.bonus_per_villager(t))
            return [{'source': 'praying villagers', 'count': n, 'per_min_est': r, 'per_min_low': r, 'per_min_high': r}]
        if self.culture == 'Egyptian':
            out = []
            mons = Counter(p.name for s, p, _ in self.built if s <= t and 'AbstractMonument' in p.unittypes)
            for name, k in mons.items():
                p = self.replay.data.find(name)
                base = sum(float(r.text) for a in p.node.findall('protoaction') if a.findtext('name') == 'AutoGather'
                           for r in a.findall('rate') if r.attrs.get('type') == 'Favor') * 60
                r = base * self._rate_mult(t, p.unittypes | {name}, ('Autogather', 'AutoGather'))
                out.append({'source': name, 'count': k, 'per_min_est': r, 'per_min_low': r, 'per_min_high': r})
            return out
        if self.culture == 'Norse':
            out = []
            for name, k in self._count(t, ('Hersir', 'Godi')).items():
                r = 0.6 * k * self._rate_mult(t, {name}, ('AutoGather',))
                out.append({'source': f'{name} (passive)', 'count': k, 'per_min_est': r, 'per_min_low': r,
                            'per_min_high': r})
            return out
        if self.culture == 'Atlantean':
            out = []
            techs = self.techs_at(t) | {f'god:{self.player.civ}'}
            factor = math.prod(f for key, f in ORACLE_MAX_FACTOR.items() if key in techs or f'god:{key}' in techs)
            low_mult = 1.1 if 'PropheticSight' in techs else 1.0
            counts = self._count(t, tuple(ORACLE_MAX))
            if 'SonsOfTheSun' in techs and counts['Oracle']:
                counts['OracleHero'] += counts.pop('Oracle')
            for name, k in counts.items():
                lo, hi = ORACLE_FLOOR * low_mult * k, ORACLE_MAX[name] * factor * k
                out.append({'source': name, 'count': k, 'per_min_est': (lo + hi) / 2, 'per_min_low': lo,
                            'per_min_high': hi})
            return out
        if self.culture == 'Aztec':
            n = sum(1 for s, _ in self.devoted if s <= t)
            r = devotion_trickle_per_min(n)
            return [{'source': 'settlers devoted (trickle)', 'count': n, 'per_min_est': r, 'per_min_low': r,
                     'per_min_high': r}] if n else []
        if self.culture == 'Japanese':
            shrines = sum(1 for s, p, _ in self.built if s <= t and 'AbstractShrineJapanese' in p.unittypes)
            mikos = sum(self._count(t, ('Miko',)).values())
            k = min(shrines, mikos)
            if not k:
                return []
            m = self._rate_mult(t, {'Miko'}, ('GatherShrine',))
            return [{'source': 'shrines worked by a Miko', 'count': k, 'per_min_est': SHRINE_EST * m * k,
                     'per_min_low': SHRINE_LOW * m * k, 'per_min_high': SHRINE_HIGH * m * k,
                     'shrines_built': shrines, 'mikos_trained': mikos}]
        return []

    def income(self, t0: float, t1: float) -> tuple[float, float, float]:
        """(estimate, low, high) favor earned in [t0, t1)."""
        src = self.sources((t0 + t1) / 2)
        mins = (t1 - t0) / 60
        est, lo, hi = (sum(s[k] for s in src) * mins for k in ('per_min_est', 'per_min_low', 'per_min_high'))
        if self.combat:
            c = self.combat['per_window'].get(int(t0 // WINDOW_S), 0.0) * (t1 - t0) / WINDOW_S
            est, lo, hi = est + c, lo + c * 0.5, hi + c * 1.5
        burst = self.devotion_burst(t0, t1)
        return est + burst, lo + burst, hi + burst

    def devotion_burst(self, t0: float, t1: float) -> float:
        return sum(f for s, f in self.devoted if t0 <= s < t1)

    # --- Aztec devotion ---------------------------------------------------------------------------

    def _devotions(self) -> list[tuple[float, float]]:
        """(time, burst favor) for each Settler devoted: a unit whose last order sends it onto the player's own
        temple. Livestock on the map at the start are left out; other units cannot be told from Settlers."""
        data = self.replay.data
        p = data.find('VillagerAztec')
        a = next((a for a in p.node.findall('protoaction') if a.findtext('name') == 'DevoteMinor'), None) if p else None
        if a is None:
            return []
        reward, start, end, min_scale = (float(a.findtext(k) or 0) for k in
                                         ('devotionfavorreward', 'reductionstart', 'reductionend', 'minscale'))
        cmds = self.replay.commands_for(self.player.id)
        temples = [(c.seconds, (c.pos[0], c.pos[2])) for c in cmds if c.type == T.BUILD and c.pos
                   and (b := data.proto(c.proto_id)) and 'AbstractTemple' in b.unittypes]
        last = {}
        for c in cmds:
            for u in c.units:
                last[u] = c
        not_settlers = {e.id for e in self.replay.world
                        if (w := data.proto(e.proto_id)) and 'AbstractVillager' not in w.unittypes}
        times = sorted(c.seconds for u, c in last.items() if u not in not_settlers and c.type == T.TASK and c.points
                       and any(t0 <= c.seconds and math.dist((c.points[0][0], c.points[0][2]), xz) <= DEVOTE_R
                               for t0, xz in temples))
        out, earned = [], 0.0
        for t in times:
            burst = reward * devotion_scale(earned, start, end, min_scale) * self._rate_mult(t, {p.name}, ('DevoteMinor',))
            earned += burst
            out.append((t, burst))
        return out

    # --- Greek prayer -----------------------------------------------------------------------------

    def _prayer_orders(self):
        data = self.replay.data
        cmds = self.replay.commands_for(self.player.id)
        self.temples = [(c.seconds, (c.pos[0], c.pos[2])) for c in cmds if c.type == T.BUILD and c.pos
                        and (p := data.proto(c.proto_id)) and 'AbstractTemple' in p.unittypes]
        self.orders: list[tuple[float, int, bool]] = []  # (t, unit, sent to pray)
        self.rallied_to_temple = False
        for c in cmds:
            if c.type == T.BUILD:
                self.orders += [(c.seconds, u, False) for u in c.units]
            elif c.type == T.TASK and c.points:
                xz = (c.points[0][0], c.points[0][2])
                pray = any(t0 <= c.seconds and math.dist(xz, txz) <= TEMPLE_R for t0, txz in self.temples)
                self.orders += [(c.seconds, u, pray) for u in c.units]
            elif c.type == T.SET_GATHER_POINT and c.pos:
                xz = (c.pos[0], c.pos[2])
                if any(t0 <= c.seconds and math.dist(xz, txz) <= TEMPLE_R for t0, txz in self.temples):
                    self.rallied_to_temple = True
        self.vil = villager(data, self.culture)
        p = data.find(f'Villager{self.culture}')
        self.vil_types = (p.unittypes | {p.name}) if p else frozenset()

    def praying(self, t: float) -> int:
        if self.culture != 'Greek':
            return 0
        state = {}
        for s, u, pray in self.orders:
            if s > t:
                break
            state[u] = pray
        return sum(state.values())

    def bonus_per_villager(self, t: float, extra=(), exclude: set[str] | frozenset[str] = frozenset()) -> float:
        if self.culture != 'Greek' or self.vil is None:
            return 0.0
        v = copy.deepcopy(self.vil)
        for tech in [*(x for x in researched(self.replay, self.player, t) if x.name not in exclude), *extra]:
            apply_eco(v, tech, self.vil_types)
        return max(v.rates.get('AbstractTemple', BASE_PRAYER_RATE) - BASE_PRAYER_RATE, 0.0)

    # --- Norse combat -----------------------------------------------------------------------------

    def _norse_combat(self, match: dict | None) -> dict | None:
        """Combat favor from kills (aomstats) x average enemy hit points, spread over the windows in which the
        player's army was ordered into contact with the enemy."""
        if not match:
            return None
        row = next((r for r in match['players'] if (r.get('alias') or '').lower() == self.player.name.lower()), None)
        c = (row or {}).get('counters') or {}
        kills, razed = c.get('stat_UnitsKilled'), c.get('stat_BuildingsRazed') or 0
        if kills is None:
            return None
        data = self.replay.data
        foes = [p for p in self.replay.players if p.team != self.player.team]
        hp = lambda p: float(p.node.findtext('maxhitpoints') or 0) if p.node is not None else 0.0
        units = [hp(p) for f in foes for c2 in self.replay.orders_for(f.id)
                 if c2.type == T.TRAIN and (p := data.proto(c2.proto_id)) and p.category in ('military', 'myth', 'hero')]
        bldgs = [hp(p) for f in foes for c2 in self.replay.commands_for(f.id)
                 if c2.type == T.BUILD and (p := data.proto(c2.proto_id)) and 'AbstractWall' not in p.unittypes
                 and 'AbstractFarm' not in p.unittypes]
        damage = kills * (sum(units) / len(units) if units else 100) + razed * (sum(bldgs) / len(bldgs) if bldgs else 1000)
        total = combat_favor(damage, self.player.civ)
        from .battlefield import ARMY_R, battlefield_for
        bf = battlefield_for(self.replay)
        foe_ids = [f.id for f in foes]
        weights = Counter()
        for t, pid, n, xz in bf.groups:
            if pid == self.player.id and (bf.army_near(foe_ids, xz, t, ARMY_R) >= 3
                                          or bf._near_enemy_building(pid, xz, t)):
                weights[int(t // WINDOW_S)] += n
        if not weights:
            return {'kills': kills, 'damage_est': round(damage), 'total_est': round(total), 'per_window': {}}
        s = sum(weights.values())
        return {'kills': kills, 'buildings_razed': razed, 'damage_est': round(damage), 'total_est': round(total),
                'per_window': {w: total * k / s for w, k in weights.items()}}

    # --- timeline -------------------------------------------------------------------------------

    def timeline(self) -> list[dict]:
        end = end_of_play(self.replay, self.player.id)
        n = max(int(end // WINDOW_S) + (end % WINDOW_S > 0), 1)
        spent = defaultdict(float)
        for t, f, _, _ in self.spend:
            if t <= end:
                spent[min(int(t // WINDOW_S), n - 1)] += f
        rows, balance = [], self.start
        for w in range(n):
            t0, t1 = w * WINDOW_S, min((w + 1) * WINDOW_S, end)
            row = {'window': fmt_span(t0, t1), 'favor_spent': round(spent[w])}
            if self.models_income:
                est, lo, hi = self.income(t0, t1)
                balance += est - spent[w]
                if balance < 0:  # spent beyond the estimate was earned in ways it misses
                    row['of_which_inferred_from_spending'] = round(-balance)
                    est, balance = est - balance, 0
                row.update({'income_est': round(est), 'balance_est': round(balance)})
                if round(lo) != round(hi):
                    row['income_range'] = f'{round(lo)}-{round(hi)}'
                src = self.sources((t0 + t1) / 2)
                row['sources'] = {s['source']: s['count'] for s in src}
                if self.combat and (c := self.combat['per_window'].get(w)):
                    row['sources']['combat (est)'] = round(c)
                if burst := self.devotion_burst(t0, t1):
                    row['sources']['devotion burst'] = round(burst)
                if self.culture == 'Greek':
                    bonus = self.bonus_per_villager(t1)
                    row['villagers_needed_for_this_spending'] = (
                        villagers_for(spent[w] / ((t1 - t0) / 60), bonus) if spent[w] and t1 > t0 else 0)
            rows.append(row)
        return rows

    def balance_at(self, t: float) -> float | None:
        """Estimated favor in the bank at time t."""
        if not self.models_income:
            return None
        if self._balance is None:
            step, bal, s, i = 10.0, self.start, 0.0, 0
            spend = sorted(self.spend)
            rate = {}
            self._balance = [bal]
            while s <= self.replay.duration_seconds:
                w = int(s // WINDOW_S)
                if w not in rate:
                    rate[w] = self.income(w * WINDOW_S, (w + 1) * WINDOW_S)[0] / WINDOW_S
                bal += rate[w] * step
                s += step
                while i < len(spend) and spend[i][0] <= s:
                    bal = max(bal - spend[i][1], 0.0)  # spent beyond the estimate was earned in ways it misses
                    i += 1
                self._balance.append(bal)
        return self._balance[min(max(int(t // 10), 0), len(self._balance) - 1)]

    def extra_income(self, techs, from_s: float) -> float:
        """Extra favor that adding `techs` from `from_s` would have earned with the same sources (Greek prayer
        bonuses and Atlantean Oracle favor techs such as PropheticSight)."""
        end = self.replay.duration_seconds
        if self.culture == 'Greek':
            added = {x.name for x in techs}
            total, t = 0.0, from_s
            while t < end:
                n = self.praying(t)
                gain = self.bonus_per_villager(t, techs, added) - self.bonus_per_villager(t, (), added)
                total += n * gain * min(WINDOW_S, end - t)
                t += WINDOW_S
            return total
        if self.culture == 'Atlantean':
            added = {x.name for x in techs}
            total = 0.0
            # Rheia's Gift: refunds all favor spent on technologies up to its research time (cap 2000)
            if 'RheiasGift' in added:
                total += min(sum(fav for s, fav, kind, _ in self.spend if kind == 'techs' and s <= from_s), 2000.0)
            oracle_techs = added & (set(ORACLE_MAX_FACTOR) | {'SonsOfTheSun'})
            if oracle_techs:
                t = from_s
                while t < end:
                    dt_min = min(WINDOW_S, end - t) / 60
                    base_techs = (self.techs_at(t) - added) | {f'god:{self.player.civ}'}
                    with_techs = base_techs | added
                    f0 = math.prod(f for key, f in ORACLE_MAX_FACTOR.items() if key in base_techs or f'god:{key}' in base_techs)
                    f1 = math.prod(f for key, f in ORACLE_MAX_FACTOR.items() if key in with_techs or f'god:{key}' in with_techs)
                    l0 = 1.1 if 'PropheticSight' in base_techs else 1.0
                    l1 = 1.1 if 'PropheticSight' in with_techs else 1.0
                    for name, k in self._count(t, tuple(ORACLE_MAX)).items():
                        n0 = 'OracleHero' if name == 'Oracle' and 'SonsOfTheSun' in base_techs else name
                        n1 = 'OracleHero' if name == 'Oracle' and 'SonsOfTheSun' in with_techs else name
                        m0 = (ORACLE_FLOOR * l0 + ORACLE_MAX[n0] * f0) / 2
                        m1 = (ORACLE_FLOOR * l1 + ORACLE_MAX[n1] * f1) / 2
                        total += (m1 - m0) * k * dt_min
                    t += WINDOW_S
            return total
        return 0.0


# --- review ----------------------------------------------------------------------------------------

def _advice(f: Favor, tl: list[dict]) -> list[str]:
    advice = []
    spent_total = sum(r['favor_spent'] for r in tl)
    income_total = sum(r['income_est'] for r in tl)
    if unseen := sum(r.get('of_which_inferred_from_spending', 0) for r in tl):
        first = next(r for r in tl if r.get('of_which_inferred_from_spending'))
        advice.append(f'From {first["window"]}, spending outran the favor income seen in the orders by {unseen} in all: '
                      'income was higher than detected (counted as of_which_inferred_from_spending), or spending waited '
                      'for favor.')
    if f.culture == 'Greek':
        if not f.temples:
            advice.append('No temple was built, so no villager could pray.')
        peak = max(tl, key=lambda r: r['villagers_needed_for_this_spending'])
        if peak['villagers_needed_for_this_spending']:
            advice.append(f'Heaviest favor window {peak["window"]}: {peak["favor_spent"]} favor, which takes about '
                          f'{peak["villagers_needed_for_this_spending"]} villagers praying the whole window '
                          f'(the orders show {peak["sources"].get("praying villagers", 0)}).')
        first = f.temples[0][0] if f.temples else None
        idle = [r for i, r in enumerate(tl) if first is not None and i * WINDOW_S >= first
                and not r['sources'].get('praying villagers') and r['balance_est'] < 50]
        if idle:
            advice.append(f'{len(idle)} three-minute windows after the temple with no villager sent to pray and under '
                          f'50 favor banked, starting {idle[0]["window"]}: favor techs, myth units and recharges waited.')
    elif f.culture == 'Egyptian':
        mons = Counter(p.name for _, p, _ in f.built if 'AbstractMonument' in p.unittypes)
        advice.append(f'Monuments ordered: {dict(mons) or "none"}. Each adds a steady trickle (4.5-12/min); the higher '
                      'monuments earn the most.')
    elif f.culture == 'Norse':
        c = f.combat
        passive = sum(s['count'] for s in f.sources(f.replay.duration_seconds) if s['source'] != 'relics')
        advice.append(f'{passive} Hersirs/Godis trained for passive favor (0.6/min each while alive).')
        if c:
            advice.append(f'Combat favor estimated at about {c["total_est"]} from {c["kills"]} kills '
                          f'(~{c["damage_est"]} damage); it slows to half after 300 combat favor, so early raids '
                          'are the cheapest favor.')
        need = max(unseen, 0)
        if need and not c:
            advice.append(f'Spending implies about {round(need)} favor from combat, roughly '
                          f'{round(damage_for_combat_favor(need, f.player.civ))} damage dealt.')
    elif f.culture == 'Atlantean':
        advice.append('Oracle favor depends on the unexplored area each Oracle sees: spread them out on high ground '
                      'and keep them still, away from buildings and each other.')
    elif f.culture == 'Aztec':
        n = len(f.devoted)
        if n:
            advice.append(f'About {n} Settler{"s" if n != 1 else ""} devoted, the first at {fmt_time(f.devoted[0][0])}: about '
                          f'{round(sum(b for _, b in f.devoted))} favor at once and a trickle of '
                          f'{devotion_trickle_per_min(n):.1f}/min after the last.')
        else:
            advice.append('No Settler devotion was seen in the orders.')
        if n < len(DEVOTION_TRICKLE) - 1:
            advice.append(f'The trickle grows with each Settler devoted, up to {devotion_trickle_per_min(99):.1f}/min '
                          f'at {len(DEVOTION_TRICKLE) - 1}, and lasts the whole game, so early devotions pay longest.')
        advice.append('Tonalli from fallen units is not counted yet, so favor income is understated where there was '
                      'fighting.')
    elif f.culture == 'Japanese':
        s = next((x for x in f.sources(f.replay.duration_seconds) if 'shrines_built' in x), None)
        if s:
            advice.append(f'{s["shrines_built"]} shrines ordered and {s["mikos_trained"]} Mikos trained; a shrine earns '
                          '2.4/min bare and up to ~7.7/min with a forest and a gold mine in its aura, so place shrines '
                          'to cover big forests or mines and give each one a Miko.')
        else:
            advice.append('No shrine with a Miko was seen, so no favor income was detected.')
        peak = max(tl, key=lambda r: r['favor_spent'])
        if peak['favor_spent']:
            need = math.ceil(peak['favor_spent'] / (SHRINE_EST * (WINDOW_S / 60)))
            advice.append(f'Heaviest favor window {peak["window"]}: {peak["favor_spent"]} favor, about {need} worked '
                          f'shrines at a typical {SHRINE_EST}/min each.')
    return advice


def favor_review(replay: Replay, player, match: dict | None = None) -> dict:
    f = Favor(replay, player, match)
    by_kind, by_item = Counter(), Counter()
    for _, amt, kind, what in f.spend:
        by_kind[kind] += amt
        by_item[what] += amt
    out = {'player': player.name, 'culture': f.culture, 'assumptions': ASSUMPTIONS,
           'starting_favor': f.start, 'favor_spent': round(sum(by_kind.values())),
           'spent_by_kind': {k: round(v) for k, v in by_kind.most_common()},
           'top_spending': {k: round(v) for k, v in by_item.most_common(8)},
           'timeline': f.timeline()}
    if not f.models_income:
        out['income_model'] = f'not modeled for {f.culture} yet; spending is exact'
        return out
    tl = out['timeline']
    low = min(tl, key=lambda r: r['balance_est'])
    out['income_est_total'] = sum(r['income_est'] for r in tl)
    out['lowest_balance'] = {'window': low['window'], 'balance_est': low['balance_est']}
    if f.culture == 'Greek':
        out['first_temple_ordered'] = fmt_time(f.temples[0][0]) if f.temples else None
    if f.culture == 'Norse':
        out['combat_estimate'] = ({k: v for k, v in f.combat.items() if k != 'per_window'} if f.combat
                                  else 'no aomstats kills for this game: combat favor not estimated')
    out['advice'] = _advice(f, tl)
    return out
