"""Economy math: what a tech is worth in resources, for a player's real economy in a game.

  * gather rates: the culture's villager, with the player's upgrades at each moment, per resource source
    (farm, hunt, herd, berries, wood, gold, temple favor); carry capacity and villager speed count through
    the walk to the drop-off;
  * extra resources over the rest of the game: the rate change applied to what the player SPENT on each
    resource in each 3-minute window (spending stands in for gathering: villager assignments are not in
    the replay);
  * cost savings: discounts applied to what the player actually spent on after getting the tech;
  * time saved: faster building is the villager time saved on what the player built, at their gather rate; faster
    training is the share of each unit's train time saved, times what the unit cost (what its building turns into army
    in that time); cheaper god powers are the favor saved on the casts the player made;
  * net = extra resources + savings + time saved - the techs' own cost.
"""
from __future__ import annotations

import copy
import math
from collections import Counter, defaultdict
from dataclasses import dataclass

from .analysis import WINDOW_S, fmt_time
from .battlefield import battlefield_for
from .combat import researched, tech_cost
from .commands import CommandType as T
from .construction import build_points, builder_rate
from .gamedata import GameData, Tech, apply_relative, tech_effects
from .losses import SAME_SPOT_R
from .replay import Replay
from .training import GENERIC_BUILDINGS, SpeedTechs, research_clicks, research_finished, speed_techs, train_seconds, \
    training_items

SOURCES = {'farm': ('AbstractFarm', 'Food'), 'hunt': ('Huntable', 'Food'), 'herd': ('Herdable', 'Food'),
           'berries': ('WildCrops', 'Food'), 'wood': ('WoodResource', 'Wood'), 'gold': ('GoldResource', 'Gold'),
           'temple favor': ('AbstractTemple', 'Favor'), 'fish': ('FishResource', 'Food')}
# assumed round trip to a drop-off at base villager speed: wood lines move away from the storehouse,
# farms, mines and hunts are usually right next to theirs
WALK_S = {'Wood': 6.0, 'Gold': 3.0, 'Food': 3.0}
WALK_RANGE = (0.5, 2.0)  # reported as a range (half to double): carry and speed upgrades depend on it
FARM_FROM_S = 600        # food counts as hunting before this, farming after
BUILDING_TECHTYPES = {'Armory': 'ArmoryTechnology', 'AbstractTemple': 'TempleTechnology',
                      'GreatTemple': 'TempleTechnology', 'Calpulli': 'CalpulliTechnology'}  # CostBuildingTechs target -> techs researched there
UNQUANTIFIED = frozenset(('workrate', 'maximumvelocity', 'carrycapacity', 'cost', 'costbuildingtechs',
                          'researchrate', 'resource', 'resourcetricklerate', 'enable', 'godpower', 'textoutput',
                          'workratespecific', 'trainpoints', 'buildpoints', 'godpowercost', 'powercost',
                          'godpowercostfactor', 'market', 'resourcereturn', 'tributepenalty',
                          'bountyresourceearningreward', 'resourcebykbstat'))
ASSUMPTIONS = [
    'Villager assignments are not in the replay: the gain on each resource is the rate change applied to what '
    'the player spent on it (food counts as hunting before 10:00 and farming after).',
    'Carry capacity and villager speed are valued through an assumed round trip to a drop-off of '
    + ', '.join(f'{s:g} s for {r.lower()}' for r, s in WALK_S.items())
    + f'; extra_resources_range shows {WALK_RANGE[0]:g}x to {WALK_RANGE[1]:g}x those walks.',
    'Only techs with an economic effect are charged here; combat techs are costed under combat_impact. Favor is '
    'never mixed into the resource totals: the "favor" block lists favor costs, the god power\'s recharge cost and '
    '(Greek) extra prayer income and the prayer time the favor takes.',
    'Gather upgrades are "BasePercent" (a share of the base rate, additive with other upgrades).',
    'Discounts are applied to everything the player bought after getting the tech; techs count from when '
    'research started. "Percent" cost effects multiply the price (Forge of Olympus 0.25 = pay 25%), as Hades\' '
    '0.666 archer-tech discount does; if it means 25% off instead, its savings are a third as large.',
    'Faster building: build points over one villager\'s build rate, for everything the player ordered built after '
    'getting the tech (more builders on a site work less well each, so this is a low estimate), valued at the '
    'villager\'s average food, wood and gold rate then. Soldiers who build (Norse) count as villagers.',
    'Faster training: each unit trained after getting the tech is worth the share of its train time saved, times its '
    'cost, as the army its building would have trained in that time. That assumes the building had resources to '
    'keep training; when it sat idle the time saved was worth less. Speed-ups for one kind of building (a Hill '
    'Fort, a Chinese training yard) are not counted: which building trained a unit is not known.',
    'Cheaper god powers: the favor saved on the recharges the player cast after getting the tech (the first cast '
    'of each god power is free). More casts the saving might have paid for are not counted.',
]


@dataclass
class Villager:
    rates: dict[str, float]    # gather type -> resources per second while working
    base_rates: dict[str, float]
    carry: dict[str, float]
    speed: float
    base_speed: float
    drop_off: bool = True      # Atlantean villagers gather with no drop-off walk
    base_carry: dict[str, float] | None = None


def villager(data: GameData, culture: str) -> Villager | None:
    p = data.find(f'Villager{culture}')
    if p is None or 'AbstractVillager' not in p.unittypes:
        return None
    return gatherer(p)


def gatherer(p) -> Villager | None:
    """Gather rates, carry capacity and speed of any unit that gathers (villager, dwarf, fishing ship)."""
    if p is None or p.node is None:
        return None
    rates = {}
    for a in p.node.findall('protoaction'):
        if a.findtext('name') == 'Gather':
            rates.update({r.attrs.get('type'): float(r.text) for r in a.findall('rate') if 'resource' not in r.attrs})
    carry = {c.attrs.get('resourcetype'): float(c.text) for c in p.node.findall('carrycapacity')}
    speed = float(p.node.findtext('maxvelocity') or 4)
    return Villager(rates, dict(rates), carry, speed, speed, 'LogicalTypeGatherNoDropsite' not in p.unittypes, dict(carry))


def _targets_villager(e, unittypes) -> bool:
    return any(t.text in unittypes for t in e.findall('target'))


def apply_eco(v: Villager, tech: Tech, unittypes: frozenset[str]) -> None:
    for e in tech_effects(tech):
        a = e.attrs
        if a.get('type') != 'Data' or not _targets_villager(e, unittypes):
            continue
        sub, op, amt = (a.get('subtype') or '').lower(), a.get('relativity', 'Absolute'), float(a.get('amount') or 0)
        if sub == 'workrate' and a.get('action') == 'Gather' and a.get('unittype') in v.rates:
            k = a['unittype']
            v.rates[k] = apply_relative(op, v.rates[k], v.base_rates[k], amt)
        elif sub == 'carrycapacity' and a.get('resource') in v.carry:
            k = a['resource']
            base_c = v.base_carry[k] if v.base_carry and k in v.base_carry else v.carry[k]
            v.carry[k] = apply_relative(op, v.carry[k], base_c, amt)
        elif sub == 'maximumvelocity':
            v.speed = apply_relative(op, v.speed, v.base_speed, amt)


def effective_rate(v: Villager, source: str, walk_s: float | None = None, walk_scale: float = 1.0) -> float:
    """Resources per second including walking to the drop-off (temple favor has no drop-off).
    `walk_s` overrides the per-resource round trip; `walk_scale` scales it."""
    gtype, res = SOURCES[source]
    r = v.rates.get(gtype, 0.0)
    if not r or res == 'Favor' or not v.drop_off:
        return r
    carry = v.carry.get(res, 10.0)
    walk = (WALK_S.get(res, 3.0) if walk_s is None else walk_s) * walk_scale
    return carry / (carry / r + walk * v.base_speed / v.speed)


def _spending(replay: Replay, player, start: float, end: float) -> dict[int, Counter]:
    """3-minute window index -> resources spent on orders (train, build, research) in it."""
    data = replay.data
    out = defaultdict(Counter)
    seen = set()
    for c in replay.orders_for(player.id):
        if not start <= c.seconds <= end:
            continue
        item = None
        if c.type in (T.TRAIN, T.BUILD):
            item = data.proto(c.proto_id)
        elif c.type in (T.RESEARCH, T.RESEARCH_QUEUED) and (t := data.tech(c.tech_id)) and t.name not in seen:
            seen.add(t.name)
            item = t
        if item:
            out[int(c.seconds // WINDOW_S)].update(item.cost)
    return out


def _orders_after(replay: Replay, player, start: float) -> list[tuple[float, object]]:
    data = replay.data
    out, seen = [], set()
    for c in replay.orders_for(player.id):
        if c.seconds < start:
            continue
        if c.type in (T.TRAIN, T.BUILD) and (p := data.proto(c.proto_id)):
            out.append((c.seconds, p))
        elif c.type in (T.RESEARCH, T.RESEARCH_QUEUED) and (t := data.tech(c.tech_id)) and t.name not in seen:
            seen.add(t.name)
            out.append((c.seconds, t))
    return out


def _savings(data: GameData, tech: Tech, orders: list, market_trades: list | None = None,
             tributes: list | None = None) -> tuple[Counter, list[str]]:
    """Resources a tech's discounts, market/tribute bonuses, bounties and death returns would have saved."""
    saved, notes = Counter(), []
    for e in tech_effects(tech):
        a = e.attrs
        sub = (a.get('subtype') or '').lower()
        targets = [t.text for t in e.findall('target') if t.text]
        res, op, amt = a.get('resource'), a.get('relativity', 'Absolute'), float(a.get('amount') or 0)
        if sub == 'cost' and res:
            for _, item in orders:
                types = getattr(item, 'unittypes', frozenset()) | {item.name}
                if any(t in types for t in targets) and res in item.cost:
                    base = item.cost[res]
                    saved[res] += (base * (1 - amt) if op in ('BasePercent', 'Percent')
                                   else base - amt if op in ('Assign', 'Override') else -amt)
        elif sub == 'costbuildingtechs' and res:
            techtypes = {BUILDING_TECHTYPES[t] for t in targets if t in BUILDING_TECHTYPES}
            if not techtypes:
                notes.append(f'cheaper techs at {", ".join(targets)}')
            for _, item in orders:
                if isinstance(item, Tech) and item.techtype in techtypes and res in item.cost:
                    base = item.cost[res]
                    saved[res] += (base * (1 - amt) if op in ('BasePercent', 'Percent')
                                   else base - amt if op in ('Assign', 'Override') else -amt)
        elif sub == 'market' and market_trades:
            comp = a.get('component')
            for _, m_amt in market_trades:
                if comp == 'BuyFactor' and m_amt > 0:
                    saved['Gold'] += m_amt * (-amt)
                elif comp == 'SellFactor' and m_amt < 0:
                    saved['Gold'] += (-m_amt) * amt
        elif sub == 'tributepenalty' and tributes:
            # base tribute penalty is 20%: Absolute (-0.10) lowers it by 10%; Assign (0.0) removes it
            cut = -amt if op == 'Absolute' else max(0.20 - amt, 0.0)
            for _, t_res, t_amt in tributes:
                saved[t_res] += t_amt * cut
        elif sub == 'resourcereturn' and res and amt > 0:
            # estimate ~50% of matching trained units die during the match
            for _, item in orders:
                if not isinstance(item, Tech):
                    types = getattr(item, 'unittypes', frozenset()) | {item.name}
                    if any(t in types for t in targets):
                        saved[res] += 0.5 * amt
        elif sub == 'bountyresourceearningreward' and a.get('resourcetype') and a.get('unittype') and amt > 0:
            # modest estimate: ~2 triggers per unit for flat bounties (Vikings), ~100 damage per unit for per-HP bounties (Ivory Netsuke)
            ut, bres = a['unittype'], a['resourcetype']
            per_unit = 2.0 * amt if amt >= 1.0 else 100.0 * amt
            for _, item in orders:
                if not isinstance(item, Tech):
                    types = getattr(item, 'unittypes', frozenset()) | {item.name}
                    if ut in types:
                        saved[bres] += per_unit
        elif sub == 'researchrate':
            notes.append(f'research {amt:g}x faster at {", ".join(targets)}')
    return saved, notes


def _other_effects(tech: Tech) -> list[str]:
    out = []
    for e in tech_effects(tech):
        a = e.attrs
        sub = (a.get('subtype') or '').lower()
        if a.get('type') != 'Data' or (sub in UNQUANTIFIED and sub != 'workrate'):
            continue
        targets = ', '.join(t.text for t in e.findall('target') if t.text)
        if sub == 'workrate' and a.get('action') != 'Gather':
            if a.get('action') == 'Build':
                continue  # valued as build time saved
            out.append(f'{a.get("action")} rate x{a.get("amount")} -> {a.get("unittype") or targets}')
        elif sub in ('buildingworkrate', 'trainingrate') and {t.text for t in e.findall('target')} & set(GENERIC_BUILDINGS):
            continue  # valued as training time saved
        elif sub in ('buildingworkrate', 'trainingrate', 'buildrate', 'gathererlimit',
                     'populationcapaddition', 'dropoffheal', 'unitregenrate'):
            out.append(f'{a.get("subtype")} {a.get("relativity")} {a.get("amount")} -> {targets}')
    return out


class Economy:
    """One player's economy in a game, for valuing techs from a moment to the end."""

    def __init__(self, replay: Replay, player):
        self.replay, self.player = replay, player
        data = self.data = replay.data
        self.culture = next((c.culture for c in data.civs if c.name == player.civ), None)
        self.base = villager(data, self.culture) if self.culture else None
        p = data.find(f'Villager{self.culture}') if self.culture else None
        self.unittypes = (p.unittypes | {p.name}) if p else frozenset()
        hp = data.find('VillagerAtlanteanHero') if self.culture == 'Atlantean' else None
        self.hero_base = gatherer(hp) if hp is not None else None
        self.hero_unittypes = (hp.unittypes | {hp.name}) if hp is not None else frozenset()
        self._favor_model = None
        self._speed_model = None
        self._gathering = None
        self._vil_cache: dict = {}
        self._hero_vil_cache: dict = {}

    def _hero_share(self, at_s: float) -> float:
        """Share of Atlantean citizens that are Hero Citizens at `at_s` (from Valor casts and manual promotions)."""
        if self.hero_base is None:
            return 0.0
        if self._gathering is None:
            from .gathering import gathering_for
            self._gathering = gathering_for(self.replay, self.player)
        g = self._gathering
        if not g.hero_villagers:
            return 0.0
        alive = g.villagers_alive(at_s)
        if not alive:
            return 0.0
        n_hero = sum(1 for u, ht in g.hero_villagers.items() if ht <= at_s < g.gone.get(u, math.inf))
        return min(n_hero / alive, 1.0)

    def _hero_villager_at(self, at_s: float, without: set[str], extra: list[Tech]) -> Villager | None:
        if self.hero_base is None:
            return None
        key = (at_s, frozenset(without), tuple(id(t) for t in extra))
        if key not in self._hero_vil_cache:
            v = copy.deepcopy(self.hero_base)
            for t in researched(self.replay, self.player, at_s):
                if t.name not in without:
                    apply_eco(v, t, self.hero_unittypes)
            for t in extra:
                apply_eco(v, t, self.hero_unittypes)
            self._hero_vil_cache[key] = v
        return self._hero_vil_cache[key]

    def _blended_rate(self, at_s: float, source: str, without: set[str], extra: list[Tech],
                      walk_scale: float = 1.0, use_heroes: bool = True) -> float:
        """Effective gather rate blending normal and Atlantean Hero Citizens at `at_s`."""
        v = self._villager_at(at_s, without, extra)
        r_norm = effective_rate(v, source, walk_scale=walk_scale)
        if self.hero_base is None or not use_heroes:
            return r_norm
        h_share = self._hero_share(at_s)
        if h_share <= 0.0:
            return r_norm
        vh = self._hero_villager_at(at_s, without, extra)
        return (1 - h_share) * r_norm + h_share * effective_rate(vh, source, walk_scale=walk_scale)

    def _villager_at(self, at_s: float, without: set[str], extra: list[Tech]) -> Villager:
        key = (at_s, frozenset(without), tuple(id(t) for t in extra))
        if key not in self._vil_cache:
            v = copy.deepcopy(self.base)
            for t in researched(self.replay, self.player, at_s):
                if t.name not in without:
                    apply_eco(v, t, self.unittypes)
            for t in extra:
                apply_eco(v, t, self.unittypes)
            self._vil_cache[key] = v
        return self._vil_cache[key]

    @property
    def favor(self):
        if self._favor_model is None:
            from .favor import Favor
            self._favor_model = Favor(self.replay, self.player)
        return self._favor_model

    def _speed_techs(self, without: set[str], extra: list[Tech], from_s: float) -> SpeedTechs:
        """The player's techs that change build and train times, when each came into effect, without `without` and with
        `extra` from `from_s`."""
        if self._speed_model is None:
            self._speed_model = speed_techs(self.replay, self.player, research_clicks(self.replay, self.player),
                                            research_finished(self.replay, self.player.id))
        return SpeedTechs([x for x in self._speed_model if x[1].name not in without] + [(from_s, t) for t in extra])

    def _gather_rate(self, at_s: float, without: set[str]) -> float:
        """One villager's average food, wood and gold rate at that moment, walks included."""
        v = self._villager_at(at_s, without, [])
        food = 'hunt' if at_s < FARM_FROM_S else 'farm'
        return sum(effective_rate(v, s) for s in (food, 'wood', 'gold')) / 3

    def time_saved(self, techs: list[Tech], from_s: float, without: set[str]) -> tuple[float, Counter]:
        """(resources the villagers would have gathered in the build time saved, the training time saved as the cost
        of the units it would have trained) on what the player built and trained after `from_s`."""
        data = self.replay.data
        before, after = self._speed_techs(without, [], from_s), self._speed_techs(without, techs, from_s)
        building, rates = 0.0, {}
        for c in self.replay.orders_for(self.player.id):
            if c.type != T.BUILD or c.seconds < from_s or not (p := data.proto(c.proto_id)):
                continue
            seconds = (build_points(p, before, c.seconds) / builder_rate(data, self.culture, p, before, c.seconds)
                       - build_points(p, after, c.seconds) / builder_rate(data, self.culture, p, after, c.seconds))
            if seconds > 0:
                w = int(c.seconds // WINDOW_S)
                if w not in rates:
                    rates[w] = self._gather_rate((w + 0.5) * WINDOW_S, without)
                building += seconds * rates[w]
        training = Counter()
        for i in training_items(self.replay)[self.player.id]:
            if i.started >= from_s and (t0 := train_seconds(i.proto, before, i.started)):
                saved = 1 - train_seconds(i.proto, after, i.started) / t0
                if saved > 0:
                    training.update({r: v * saved for r, v in i.proto.cost.items()})
        return building, training

    def god_power_favor_saved(self, tech: Tech, from_s: float) -> float:
        """Favor a god-power discount would have saved on the recharges cast after `from_s`."""
        saved = 0.0
        for e in tech_effects(tech):
            a = e.attrs
            if (a.get('subtype') or '').lower() not in ('godpowercost', 'powercost', 'godpowercostfactor'):
                continue
            for t, favor, kind, name in self.favor.spend:
                if kind == 'god powers' and t >= from_s and a.get('protopower') in (None, name):
                    saved += favor - apply_relative(a.get('relativity', 'Absolute'), favor, favor, float(a.get('amount') or 0))
        return saved

    def _favor(self, techs: list[Tech], from_s: float, owned: list[Tech]) -> dict:
        """Favor side of a set of techs, kept apart from food/wood/gold: what they cost in favor, what they add
        to prayer income, and (Greek) how much prayer time that favor takes."""
        from .favor import prayer_per_min
        data = self.replay.data
        cost = sum(tech_cost(data, t, owned).get('Favor', 0) for t in techs if not t.is_age_up)
        out = {'favor_cost_of_techs': round(cost)}
        if saved := round(sum(self.god_power_favor_saved(t, from_s) for t in techs)):
            out['god_power_favor_saved_est'] = saved
        powers = [p for t in techs if t.is_age_up for p, _ in data.god_unlocks(t).god_powers]
        if powers:
            details = [p.details() for name in powers if (p := next((x for x in data.powers if x.name == name), None))]
            out['god_power_recharge_cost'] = {d['power']: d.get('favor_cost') for d in details}
        f = self.favor
        if f.culture == 'Greek':
            gain = f.extra_income(techs, from_s)
            if round(gain):
                out['extra_prayer_favor_est'] = round(gain)
            n = f.praying(min(from_s + WINDOW_S, self.replay.duration_seconds))
            marginal = prayer_per_min(n + 1, f.bonus_per_villager(from_s)) - prayer_per_min(n, f.bonus_per_villager(from_s))
            if cost and marginal:
                out['prayer_to_fund_techs'] = (f'{cost / marginal:.0f} villager-minutes of prayer '
                                               f'(one more villager at {n} praying adds {marginal:.1f}/min)')
        elif f.culture == 'Atlantean':
            gain = f.extra_income(techs, from_s)
            if round(gain):
                out['extra_oracle_favor_est'] = round(gain)
            else:
                out['favor_income_note'] = (f'{self.culture} favor techs are listed, not valued: their income depends on '
                                            'map coverage or combat (see favor_review)')
        elif f.models_income:
            out['favor_income_note'] = (f'{self.culture} favor techs are listed, not valued: their income depends on '
                                        'map coverage or combat (see favor_review)')
        else:
            out['income_model'] = f'not modeled for {self.culture} yet'
        return out

    def _gatherers(self, source: str, resource: str, rate: float, at_s: float) -> tuple[int, str]:
        """About how many villagers were on a source, and how that was worked out. A farm holds one gatherer."""
        if source == 'farm':
            spots = []  # a retried order lands on the same spot
            for b in battlefield_for(self.replay).buildings:
                if b.owner == self.player.id and b.kind == 'farm' and b.standing(at_s) \
                        and all(math.dist(b.xz, s) > SAME_SPOT_R for s in spots):
                    spots.append(b.xz)
            return len(spots), 'farms standing then (an upper bound: most lost farms are not visible)'
        start, end = max(at_s - WINDOW_S / 2, 0), min(at_s + WINDOW_S / 2, self.replay.duration_seconds)
        spent = sum(w[resource] for w in _spending(self.replay, self.player, start, end).values())
        villagers = round(spent / max(end - start, 1) / rate)
        return villagers, f'{resource.lower()} spent around then, divided by the gather rate'

    def cast_gain(self, effects: Tech, at_s: float, active_s: float) -> list[dict]:
        """What a temporary gather bonus adds over its duration, per source it speeds up."""
        if self.base is None:
            return []
        before, during = self._villager_at(at_s, set(), []), self._villager_at(at_s, set(), [effects])
        out = []
        for source, (_, resource) in SOURCES.items():
            r0, r1 = effective_rate(before, source), effective_rate(during, source)
            if not r0 or abs(r1 - r0) < 1e-9:
                continue
            villagers, how = self._gatherers(source, resource, r0, at_s)
            per_villager = (r1 - r0) * active_s
            out.append({'source': source, 'resource': resource, 'duration_s': round(active_s),
                        'rate_per_villager': f'{r0 * 60:.1f} -> {r1 * 60:.1f}/min ({(r1 / r0 - 1) * 100:+.0f}%)',
                        'gain_per_villager': round(per_villager, 1), 'villagers_est': villagers, 'villagers_from': how,
                        'gain_est': round(per_villager * villagers)})
        return out

    def _extra(self, techs: list[Tech], from_s: float, without: set[str], walk_scale: float = 1.0,
               until: float | None = None) -> Counter:
        """Extra resources gathered from `from_s` to `until` (the end if not given), valued on the player's spending per window."""
        extra = Counter()
        end = self.replay.duration_seconds if until is None else until
        has_prom = any(t.name == 'ClassicalAgePrometheus' for t in techs)
        base_heroes = not (has_prom and 'ClassicalAgePrometheus' in without)
        for w, spent in sorted(_spending(self.replay, self.player, from_s, end).items()):
            t = (w + 0.5) * WINDOW_S
            food = 'hunt' if t < FARM_FROM_S else 'farm'
            for res, src in (('Food', food), ('Wood', 'wood'), ('Gold', 'gold')):  # favor: see _favor
                r0 = self._blended_rate(t, src, without, [], walk_scale=walk_scale, use_heroes=base_heroes)
                r1 = self._blended_rate(t, src, without, techs, walk_scale=walk_scale, use_heroes=True)
                if r0 and spent.get(res):
                    extra[res] += spent[res] * (r1 / r0 - 1)
        # resource trickles (Vaults of Erebus, Flood of the Nile) and one-off grants (Tlaloques)
        dur = max(end - from_s, 0.0)
        for tech in techs:
            for e in tech_effects(tech):
                a = e.attrs
                if a.get('type') != 'Data':
                    continue
                sub, res, amt = (a.get('subtype') or '').lower(), a.get('resource'), float(a.get('amount') or 0)
                if sub == 'resourcetricklerate' and res in ('Food', 'Wood', 'Gold') and amt > 0:
                    extra[res] += amt * dur
                elif sub == 'resource' and res in ('Food', 'Wood', 'Gold') and amt > 0:
                    extra[res] += amt
        return extra

    def evaluate(self, techs: list[Tech], from_s: float, without: set[str] | None = None) -> dict:
        if self.base is None:
            return {'error': f'no villager data for culture {self.culture!r}'}
        without = (without or set()) | {t.name for t in techs}
        end = self.replay.duration_seconds
        data = self.replay.data
        orders = _orders_after(self.replay, self.player, from_s)
        market_trades = [(c.seconds, c.amount) for c in self.replay.orders_for(self.player.id)
                         if c.type == T.MARKET and c.amount and c.seconds >= from_s]
        tributes = [(c.seconds, c.resource.title(), c.amount) for c in self.replay.orders_for(self.player.id)
                    if c.type == T.TRIBUTE and c.amount and c.resource and c.seconds >= from_s]
        owned = researched(self.replay, self.player, from_s)
        eco, idle, per_tech = [], [], {}
        saved, notes, cost = Counter(), [], Counter()
        favor = self._favor(techs, from_s, owned)
        for t in techs:
            gain = {k: v for k, v in self._extra([t], from_s, without).items() if round(v)}
            if (fg := round(self.favor.extra_income([t], from_s))):
                gain['Favor'] = fg
            s, n = _savings(data, t, orders, market_trades, tributes)
            n += _other_effects(t)
            building, training = self.time_saved([t], from_s, without)
            timed = {k: v for k, v in {'build_time_value_est': round(building),
                                       'training_time_value_est': {k: round(v) for k, v in training.items() if round(v)},
                                       'god_power_favor_saved_est': round(self.god_power_favor_saved(t, from_s))}.items() if v}
            if not (gain or +s or n or timed):
                if not t.is_age_up:
                    idle.append(t.name)
                continue
            eco.append(t)
            saved += s
            notes += n
            c = {k: v for k, v in (tech_cost(data, t, owned) if not t.is_age_up else {}).items() if k != 'Favor'}
            cost.update(c)
            if not t.is_age_up:
                per_tech[t.name] = {'value_est': {k: round(v) for k, v in (Counter(gain) + s).items() if round(v)},
                                    **timed, 'cost': c}
        if not eco:
            return {'from': fmt_time(from_s), 'no_economic_effect': idle, 'favor': favor}
        rate_change = {}
        has_prom = any(t.name == 'ClassicalAgePrometheus' for t in eco)
        base_heroes = not (has_prom and 'ClassicalAgePrometheus' in without)
        for s in SOURCES:
            r0 = self._blended_rate(end, s, without, [], use_heroes=base_heroes)
            r1 = self._blended_rate(end, s, without, eco, use_heroes=True)
            if r0 and abs(r1 - r0) > 1e-9:
                rate_change[s] = f'{r0 * 60:.1f} -> {r1 * 60:.1f}/min per villager ({(r1 / r0 - 1) * 100:+.1f}%)'
        extra = self._extra(eco, from_s, without)
        lo, hi = (sum(self._extra(eco, from_s, without, w).values()) for w in WALK_RANGE)
        if round(saved['Favor']):
            favor['favor_saved_on_your_orders_est'] = round(saved['Favor'])
        saved.pop('Favor', None)
        building, training = self.time_saved(eco, from_s, without)
        if round(training['Favor']):
            favor['training_time_favor_est'] = round(training['Favor'])
        training.pop('Favor', None)
        net = Counter()
        for res in set(extra) | set(saved) | set(training) | set(cost):
            net[res] = round(extra[res] + saved[res] + training[res] - cost[res])
        out = {'from': fmt_time(from_s), 'gather_rate_change': rate_change,
               'extra_resources_est': {k: round(v) for k, v in extra.items() if round(v)},
               'savings_on_your_orders': {k: round(v) for k, v in saved.items() if round(v)},
               'build_time_value_est': round(building),
               'training_time_value_est': {k: round(v) for k, v in training.items() if round(v)},
               'techs_cost': dict(cost), 'net_est': {k: v for k, v in net.items() if v},
               'net_total_est': sum(net.values()) + round(building),
               'per_tech': per_tech, 'not_quantified': notes, 'no_economic_effect': idle, 'favor': favor}
        if rate_change and round(lo) != round(hi):
            out['extra_resources_range'] = (f'{round(min(lo, hi))}-{round(max(lo, hi))} '
                                            f'(walks {WALK_RANGE[0]:g}x-{WALK_RANGE[1]:g}x the estimate)')
        return out
