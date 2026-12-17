"""Combat math: what a tech is worth to an actual army against an actual enemy army.

Unit stats are rebuilt from the game data with every upgrade the player had researched (including the
hidden techs applied on reaching each age), then compared with and without the tech(s) in question:

  * per unit: damage per second against the enemy's unit mix (after the enemy's armor and upgrades, and
    the attacker's bonus multipliers) and hit points;
  * per army: time to kill the enemy army (blending no aiming and ideal aiming, TARGETING_EFFICIENCY) and
    the Lanchester strength ratio (your effective DPS x total HP) / (theirs); above 1 your army is favored.

Assumptions (stated in every result): "BasePercent" upgrades add a share of the BASE value, so they stack
additively; DamageBonus "Absolute" adds to the multiplier; poison (DamageOverTime) does not stack on one
target; armies are the units trained by the chosen time (training.py), all present at once, fighting without micro.
See docs/DESIGN-fight-math.md for projectiles, special attacks, area damage and walking into range.
"""
from __future__ import annotations

import copy
import math
from collections import Counter
from dataclasses import dataclass, field

from mcp.server.mcpserver.exceptions import ToolError

from .analysis import fmt_time
from .facts import player_facts
from .gamedata import NORMAL_ATTACKS, GameData, Proto, Tech, apply_relative as _num, recharge_attack, tech_effects
from .replay import Replay
from .training import research_items, training_items

COMBAT = ('military', 'myth', 'hero', 'ship')
WINDOW_S = 360           # an army at a moment ~ the combat units trained in the 6 minutes before it
MIN_MATCHUP = 5          # units of a type trained before its matchup is worth flagging
COUNTERED_SHARE = 0.5    # share of the enemy army with a damage bonus against a unit for it to count as countered
OWN_BONUS_SHARE = 0.25   # share of the enemy army a unit has its own bonus against, above which it still has targets
BETTER_FACTOR = 0.6      # worse than this share of the player's best other unit, per resource, to count as a poor choice
SPLASH_UNITS_PER_SQ_TILE = 0.1  # how tightly enemies stand around a target in a fight: a judgement, since replays do not show it
TARGETING_EFFICIENCY = 0.3  # how well players aim units at what they counter: 0 no aiming, 1 always the ideal target. A judgement to tune
BASE_RANGED_HIT_RATE = 0.90  # baseline ranged hit rate against moving targets before Ballistics / tracking upgrades
AGE_PREFIXES = ('ArchaicAge', 'ClassicalAge', 'HeroicAge', 'MythicAge')
SILENT = frozenset(('enable', 'los', 'godpower', 'trainpoints', 'buildpoints', 'workrate', 'buildlimit',
                    'protounitflag', 'setunittype', 'commandadd', 'modifyspawn',
                    'actionaddattachingunit', 'resourcetricklerate', 'populationcapaddition',
                    'onhiteffectattachbone'))
ASSUMPTIONS = [
    'Armies are the combat units estimated to have finished training in the window before the chosen time, all present at once; the player '
    'faces an equal share of the enemy team\'s army (its counts divided by the number of opponents). Losses, '
    'micro and positioning are ignored, so read changes in percent rather than absolute outcomes.',
    '"BasePercent" upgrades add a share of the base value (they stack additively with other upgrades).',
    'Bonus-damage upgrades ("DamageBonus" Absolute) add to the existing multiplier.',
    'Damage multipliers apply both ways (x0.5 vs heroes halves the damage). When several match one target, such as x2 vs '
    'cavalry and x1.25 vs archers on a mounted archer, they are multiplied: the game data does not say how they combine.',
    'Poison (DamageOverTime) is per target and does not stack; with more attackers than targets each '
    'attacker gets a share of it.',
    'Each projectile in a volley does the attack\'s full damage, inferred because techs add projectiles as an upgrade. '
    'Special attacks count once per recharge in place of normal attacks. Area damage hits about 0.1 more enemies per square '
    'tile, a judgement, up to the enemy\'s size. Units with less range lose the time they walk into range, at their speed, '
    'from a fight of the length the armies would otherwise take.',
    'Techs count from when their research is estimated to finish. Chain bounces, stuns, minimum range and retreating out of '
    'range are not in the fight math.',
    f'Both sides aim units at what they counter at {TARGETING_EFFICIENCY:.0%} efficiency, a judgement: a blend of every unit firing '
    'at each enemy type in turn (0%) and every unit firing only at the remaining type it damages most (100%).',
]


@dataclass
class Attack:
    damage: dict[str, float]
    rof: float
    range: float
    bonus: dict[str, float]
    dot: float = 0.0          # poison damage per second while active
    dot_on: bool = False
    projectiles: float = 1.0
    area: float = 0.0         # radius of its splash
    cone: float = 360.0       # degrees of that circle it reaches
    bounces: float = 0.0      # extra targets hit by chaining projectiles (e.g. Fated Arrows)
    tracking: float = 1.0     # effective hit-rate multiplier from Ballistics / tracking upgrades


@dataclass
class Stats:
    name: str
    unittypes: frozenset[str]
    category: str
    hp: float
    armor: dict[str, float]
    speed: float
    attacks: dict[str, Attack]
    base: dict = field(default_factory=dict, repr=False)
    charged: str | None = None   # the special attack `recharge` belongs to
    recharge: float = 0.0
    cost: dict[str, float] = field(default_factory=dict)
    pop: float = 1.0             # population slots used (e.g. Tusks of Apedemak reduces War Elephant 5 -> 4)
    regen: float = 0.0           # hit points regenerated per second
    lifesteal: float = 0.0       # share of damage dealt returned as hit points


def unit_stats(p: Proto) -> Stats:
    n = p.node
    num = lambda tag, default=0.0: float(n.findtext(tag) or default) if n is not None else default
    attacks = {}
    for a in (n.findall('protoaction') if n is not None else []):
        dmg = {x.attrs.get('type'): float(x.text) for x in a.findall('damage')}
        if not dmg:
            continue
        max_r = float(a.findtext('maxrange') or 0)
        atk = Attack(dmg, float(a.findtext('rof') or 1), max_r,
                     {x.attrs.get('type'): float(x.text) for x in a.findall('damagebonus')},
                     projectiles=float(a.findtext('numberprojectiles') or 1), area=float(a.findtext('damagearea') or 0),
                     cone=float(a.findtext('coneareaangle') or 360),
                     tracking=BASE_RANGED_HIT_RATE if max_r > 2 else 1.0)
        for oh in a.findall('onhiteffect'):
            if oh.attrs.get('type') == 'DamageOverTime':
                atk.dot = sum(float(x.text) for x in oh.findall('damage'))
                atk.dot_on = oh.attrs.get('active') != '0'
        attacks[a.findtext('name')] = atk
    s = Stats(p.name, p.unittypes | {p.name}, p.category, num('maxhitpoints'),
              {a.attrs.get('type'): float(a.attrs.get('value')) for a in (n.findall('armor') if n is not None else [])},
              num('maxvelocity'), attacks, charged=recharge_attack(n) if n is not None else None,
              recharge=num('rechargetime'), cost=dict(p.cost), pop=num('populationcount', 1.0))
    s.base = {'hp': s.hp, 'speed': s.speed, 'damage': {k: dict(a.damage) for k, a in attacks.items()}, 'recharge': s.recharge,
              'cost': dict(p.cost), 'pop': s.pop, 'armor': dict(s.armor),
              'bonus': {k: dict(a.bonus) for k, a in attacks.items()},
              'rof': {k: a.rof for k, a in attacks.items()}, 'range': {k: a.range for k, a in attacks.items()},
              'projectiles': {k: a.projectiles for k, a in attacks.items()}, 'area': {k: a.area for k, a in attacks.items()}}
    return s


def apply_tech(s: Stats, tech: Tech, data: GameData | None = None) -> list[str]:
    """Apply one tech's effects to a unit in place; returns effects on this unit the math does not model."""
    skipped = []
    for e in tech_effects(tech):
        a = e.attrs
        if a.get('type') != 'Data' or not any(t.text in s.unittypes for t in e.findall('target')):
            continue
        sub, op, amt = (a.get('subtype') or '').lower(), a.get('relativity', 'Absolute'), float(a.get('amount') or 0)
        if a.get('action'):
            acts = [a['action']] if a['action'] in s.attacks else []
        else:
            acts = list(s.attacks)
        if sub == 'damage':
            for k in acts:
                dmg, base = s.attacks[k].damage, s.base['damage'].get(k, {})
                for dt in ([a['damagetype']] if a.get('damagetype') else list(dmg)):
                    dmg[dt] = _num(op, dmg.get(dt, 0.0), base.get(dt, 0.0), amt)
        elif sub == 'hitpoints':
            s.hp = _num(op, s.hp, s.base['hp'], amt)
        elif sub == 'armorvulnerability':
            t = a.get('armortype')
            vuln = 1 - s.armor.get(t, 0.0)
            base_vuln = 1 - s.base.get('armor', {}).get(t, s.armor.get(t, 0.0))
            vuln = vuln * (1 + amt) if op == 'Percent' else _num(op, vuln, base_vuln, amt)
            s.armor[t] = 1 - vuln
        elif sub == 'damagebonus' and a.get('unittype'):
            ut = a['unittype']
            for k in acts:
                b = s.attacks[k].bonus
                base_b = s.base.get('bonus', {}).get(k, {}).get(ut, b.get(ut, 1.0))
                b[ut] = _num(op, b.get(ut, 1.0), base_b, amt)
        elif sub == 'rateoffire':
            for k in acts:
                s.attacks[k].rof = _num(op, s.attacks[k].rof, s.base.get('rof', {}).get(k, s.attacks[k].rof), amt)
        elif sub == 'maximumrange':
            for k in acts:
                s.attacks[k].range = _num(op, s.attacks[k].range, s.base.get('range', {}).get(k, s.attacks[k].range), amt)
        elif sub == 'maximumvelocity':
            s.speed = _num(op, s.speed, s.base['speed'], amt)
        elif sub == 'numberprojectiles':
            for k in acts:
                s.attacks[k].projectiles = _num(op, s.attacks[k].projectiles, s.base.get('projectiles', {}).get(k, s.attacks[k].projectiles), amt)
        elif sub == 'damagearea':
            for k in acts:
                s.attacks[k].area = _num(op, s.attacks[k].area, s.base.get('area', {}).get(k, s.attacks[k].area), amt)
        elif sub == 'rechargetime':
            s.recharge = _num(op, s.recharge, s.base['recharge'], amt)
        elif sub == 'cost':
            if a.get('resource') in s.cost:
                s.cost[a['resource']] = _num(op, s.cost[a['resource']], s.base['cost'][a['resource']], amt)
        elif sub == 'onhiteffectactive' and a.get('effecttype') == 'DamageOverTime':
            for k in acts:
                s.attacks[k].dot_on = True
        elif sub == 'onhiteffectactive' and a.get('effecttype') == 'Attach':
            continue  # visual effect
        elif sub == 'onhiteffect':
            et = a.get('effecttype')
            if et == 'Lifesteal' and a.get('targettype') in (None, 'Unit'):
                s.lifesteal = max(s.lifesteal, amt)
            elif et == 'DamageOverTime' and a.get('targettype') in (None, 'Unit'):
                for k in acts:
                    s.attacks[k].dot += amt
                    s.attacks[k].dot_on = True
            elif et in ('Attach', 'Snare'):
                continue
        elif sub == 'unitregenrate':
            s.regen = max(s.regen + amt, 0.0)
        elif sub == 'numberbounces':
            for k in acts:
                s.attacks[k].bounces += amt
        elif sub in ('trackrating', 'homingballistics', 'accuracy'):
            # Ballistics / tracking recovers missed shots against moving targets (BASE_RANGED_HIT_RATE -> 1.0)
            for k in acts:
                if s.attacks[k].range > 2:
                    s.attacks[k].tracking = 1.0
        elif sub == 'populationcount':
            s.pop = max(_num(op, s.pop, s.base.get('pop', s.pop), amt), 0.5)
        elif sub == 'ondamagemodify':
            # scales per 1% HP missing; average 50% missing HP over a unit's life in a fight
            mtype, avg = a.get('modifytype'), 50.0 * amt
            if mtype == 'Damage':
                for k in acts:
                    for dt, base_d in s.base['damage'].get(k, {}).items():
                        s.attacks[k].damage[dt] = s.attacks[k].damage.get(dt, 0.0) + base_d * avg
            elif mtype == 'ROF':
                for k in acts:
                    s.attacks[k].rof = max(s.attacks[k].rof * (1 + avg), 0.1)
            elif mtype == 'Speed':
                s.speed += s.base['speed'] * avg
            elif mtype == 'ArmorSpecific' and a.get('damagetype'):
                dt = a['damagetype']
                s.armor[dt] = 1 - (1 - s.armor.get(dt, 0.0)) * max(1 - avg, 0.1)
        elif sub == 'modifyspawn' and a.get('spawntype') == 'Dead' and data is not None:
            chance = float(a.get('chance') or 1.0)
            if (sp := data.find(a.get('proto') or '')) and sp.node is not None and sp.category in COMBAT:
                s.hp += float(sp.node.findtext('maxhitpoints') or 0) * amt * chance
        elif sub not in SILENT:
            skipped.append(f'{sub} {op} {amt:g}' + (f' ({a["action"]})' if a.get('action') else ''))
    return skipped


# --- damage -----------------------------------------------------------------------------------

def hit_damage(atk: Attack, target: Stats) -> float:
    """One hit after armor and every multiplier that matches the target, including those that reduce damage."""
    hit = sum(d * (1 - target.armor.get(t, 0.0)) for t, d in atk.damage.items())  # Divine has no armor
    return hit * math.prod(m for cls, m in atk.bonus.items() if cls in target.unittypes)


def units_hit(atk: Attack, enemy_n: float) -> float:
    """Enemies one strike reaches: its target, plus those standing inside its splash or hit by bounces, up to enemy_n."""
    nearby = SPLASH_UNITS_PER_SQ_TILE * math.pi * atk.area ** 2 * atk.cone / 360 + atk.bounces * 0.5
    return 1 + max(min(nearby, enemy_n - 1), 0)


def attack_dps(atk: Attack, target: Stats, enemy_n: float = 1) -> float:
    """Damage per second from every projectile and everything in its splash, with `enemy_n` enemies to reach."""
    return hit_damage(atk, target) * atk.projectiles * units_hit(atk, enemy_n) / atk.rof if atk.rof > 0 else 0.0


def normal_attacks(att: Stats) -> dict[str, Attack]:
    return {k: a for k, a in att.attacks.items() if k in NORMAL_ATTACKS} or att.attacks


def dps(att: Stats, target: Stats, enemy_n: float = 1) -> tuple[float, float]:
    """(direct DPS of the unit's best normal attack vs target, with its special attack once per recharge in place of normal
    attacks; poison DPS of that normal attack if active)."""
    best = max(normal_attacks(att).values(), key=lambda a: attack_dps(a, target, enemy_n), default=None)
    if best is None:
        return 0.0, 0.0
    direct = attack_dps(best, target, enemy_n)
    charged = att.attacks.get(att.charged)
    if charged is not None and charged is not best and att.recharge > 0:
        direct = (direct * att.recharge + attack_dps(charged, target, enemy_n) * charged.rof) / (att.recharge + charged.rof)
    return direct, best.dot if best.dot_on else 0.0


Army = list[tuple[float, Stats]]


def _reach(s: Stats) -> float:
    return max((a.range for a in normal_attacks(s).values()), default=0.0)


def _walk_in_s(unit: Stats, opposing: Army) -> float:
    """Seconds a unit spends walking into range of the enemies that outrange it, averaged over them. Without micro nobody
    backs away, so speed only matters here."""
    total = sum(n for n, _ in opposing)
    if not unit.speed or not total:
        return 0.0
    return sum(n * max(_reach(t) - _reach(unit), 0) for n, t in opposing) / total / unit.speed


def _seconds_with_no_aiming(rates: list[list[float]], hp: list[float]) -> float:
    """Every attacker fires at each target type in turn, so none favors what it counters."""
    total = 0.0
    for t, target_hp in enumerate(hp):
        rate = sum(row[t] for row in rates)
        total += target_hp / rate if rate else float('inf')
    return total


def _seconds_with_ideal_aiming(rates: list[list[float]], hp: list[float]) -> float:
    """Every attacker fires only at the remaining target type it damages most."""
    left = {t: target_hp for t, target_hp in enumerate(hp) if target_hp > 0}
    elapsed = 0.0
    while left:
        incoming = dict.fromkeys(left, 0.0)
        for row in rates:
            best = max(left, key=row.__getitem__)
            incoming[best] += row[best]
        if not any(incoming.values()):
            return float('inf')
        step = min(left[t] / rate for t, rate in incoming.items() if rate)
        elapsed += step
        left = {t: remaining for t in left if (remaining := left[t] - incoming[t] * step) > 1e-9}
    return elapsed


def fight(mine: Army, enemy: Army) -> dict:
    """Both armies fire after walking into range, aiming at what they counter as well as TARGETING_EFFICIENCY says."""
    def _eff_hp(dfn: Army, att: Army, dur_s: float | None) -> list[float]:
        if not dur_s:
            return [n_t * t.hp for n_t, t in dfn]
        alive_s = min(dur_s / 2, 30.0)
        n_att = sum(n for n, _ in att) or 1
        out = []
        for n_t, t in dfn:
            extra = t.regen * alive_s
            if t.lifesteal > 0 and att:
                avg_out = sum(n_a * dps(t, a, n_att)[0] for n_a, a in att) / n_att
                extra += min(t.lifesteal * avg_out * alive_s, t.hp * 1.5)
            out.append(n_t * (t.hp + extra))
        return out

    def time_to_kill(att: Army, dfn: Army, fight_s: float | None = None) -> float:
        n_att = sum(n for n, _ in att) or 1
        n_dfn = sum(n for n, _ in dfn) or 1
        poison_share = min(1.0, n_dfn / n_att)  # poison does not stack on one target
        rates = []
        for n_u, u in att:
            share_fighting = fight_s / (fight_s + _walk_in_s(u, dfn)) if fight_s else 1.0
            hit_rate = min((a.tracking for a in normal_attacks(u).values()), default=1.0)
            rates.append([n_u * share_fighting * (d * hit_rate + p * poison_share)
                          for d, p in (dps(u, t, n_dfn) for _, t in dfn)])
        hp = _eff_hp(dfn, att, fight_s)
        no_aiming = _seconds_with_no_aiming(rates, hp)
        if not math.isfinite(no_aiming):
            return no_aiming
        return (1 - TARGETING_EFFICIENCY) * no_aiming + TARGETING_EFFICIENCY * _seconds_with_ideal_aiming(rates, hp)
    fight_s = min(time_to_kill(mine, enemy), time_to_kill(enemy, mine))  # who walks how far depends on how long it lasts
    fight_s = fight_s if math.isfinite(fight_s) else None
    t_enemy, t_you = time_to_kill(mine, enemy, fight_s), time_to_kill(enemy, mine, fight_s)
    hp_you, hp_enemy = sum(_eff_hp(mine, enemy, fight_s)), sum(_eff_hp(enemy, mine, fight_s))
    eff_you = hp_enemy / t_enemy if t_enemy else 0.0
    eff_enemy = hp_you / t_you if t_you else 0.0
    ratio = (eff_you * hp_you) / (eff_enemy * hp_enemy) if eff_enemy and hp_enemy else None
    return {'time_to_kill_enemy_s': t_enemy, 'time_to_kill_you_s': t_you,
            'your_effective_dps': eff_you, 'enemy_effective_dps': eff_enemy, 'strength_ratio': ratio}


def _rounded(f: dict) -> dict:
    return {k: (float(f'{v:.3g}') if isinstance(v, float) else v) for k, v in f.items()}


# --- game state -------------------------------------------------------------------------------

def researched(replay: Replay, player, at_s: float) -> list[Tech]:
    """Techs in effect for a player at a time: those finished researching, plus the hidden techs of each age reached."""
    data = replay.data
    culture = next((c.culture for c in data.civs if c.name == player.civ), None)
    reached = {'ArchaicAge'}
    out, seen = [], set()
    for r in research_items(replay)[player.id]:
        if r.finished <= at_s:
            seen.add(r.tech.name)
            out.append(r.tech)
            if r.tech.is_age_up and r.tech.techtype:
                reached.add(r.tech.techtype)
    for age in reached:
        for suffix in ('General', culture, player.civ):
            if suffix and (t := data.tech_named(f'{age}{suffix}')) and t.name not in seen:
                out.append(t)
                seen.add(t.name)
    return out


def army(replay: Replay, player, at_s: float, techs: list[Tech], window_s: float = WINDOW_S) -> Army:
    """Units the player finished training in the `window_s` seconds up to `at_s`, with `techs` applied."""
    data = replay.data
    counts = Counter()
    for i in training_items(replay)[player.id]:
        if at_s - window_s < i.finished <= at_s and i.proto.category in COMBAT \
                and 'AbstractFishingShip' not in i.proto.unittypes:
            counts[i.proto.name] += 1
    culture = next((c.culture for c in data.civs if c.name == player.civ), None)
    if culture == 'Atlantean' and counts:
        from .battlefield import battlefield_for
        from .commands import CommandType as T
        army_ids = {u for _, u, _ in battlefield_for(replay).moves[player.id]}
        promoted_ids = set()
        for c in replay.commands_for(player.id):
            if not (at_s - window_s < c.seconds <= at_s):
                continue
            if c.type == T.USE_POWER and c.is_god_power and c.target_unit in army_ids:
                pw = data.power(c.power_id)
                if pw is not None and pw.name == 'Valor':
                    promoted_ids.add(c.target_unit)
            elif c.type == T.UNIT_COMMAND and c.command_id not in (None, -1):
                promoted_ids.update(u for u in c.units if u in army_ids)
        rem = len(promoted_ids)
        for name, n in list(counts.most_common()):
            if rem <= 0:
                break
            hero_name = f'{name}Hero'
            if data.find(hero_name) is not None:
                take = min(n, rem)
                counts[name] -= take
                if counts[name] == 0:
                    del counts[name]
                counts[hero_name] += take
                rem -= take
    out = []
    for name, n in counts.most_common():
        s = unit_stats(data.find(name))
        for t in techs:
            apply_tech(s, t, data)
        out.append((n, s))
    return out


def with_techs(base: Army, extra: list[Tech], data: GameData | None = None) -> tuple[Army, dict[str, list[str]]]:
    out, skipped = [], {}
    for n, s in base:
        s2 = copy.deepcopy(s)
        for t in extra:
            if miss := apply_tech(s2, t, data):
                skipped.setdefault(t.name, []).extend(f'{s.name}: {m}' for m in miss)
        out.append((n, s2))
    return out, skipped


def tech_cost(data: GameData, tech: Tech, owned: list[Tech]) -> dict[str, float]:
    """Cost after the player's own cost modifiers (e.g. Hades pays 2/3 for archer techs)."""
    cost = dict(tech.cost)
    for t in owned:
        for e in tech_effects(t):
            a = e.attrs
            if (a.get('subtype') or '').lower() == 'cost' and any(x.text == tech.name for x in e.findall('target')):
                r = a.get('resource')
                if r in cost:
                    cost[r] = _num(a.get('relativity', 'Absolute'), cost[r], tech.cost[r], float(a['amount']))
    return {k: round(v) for k, v in cost.items()}


def pct_change(a: float | None, b: float | None) -> str:
    if a is None or b is None:
        return f'{a} -> {b}'
    shown = f'{a:.3g} -> {b:.3g}'
    return f'{shown} ({round((b / a - 1) * 100, 1) + 0.0:+.1f}%)' if a else shown  # + 0.0 turns -0.0 into 0.0


def _bonus_vs(att: Stats, target: Stats) -> float:
    """The attacker's largest damage multiplier against this target from its normal attacks, as `hit_damage` applies it."""
    return max((math.prod(m for cls, m in a.bonus.items() if cls in target.unittypes) for a in normal_attacks(att).values()), default=1.0)


def unit_value(s: Stats, enemy: Army, own_n: float) -> dict | None:
    """Average seconds for one of this unit to kill one unit of the enemy mix, and to be killed by that mix's average damage
    per attacker, with each attacker weighted by its multiplier against this unit and TARGETING_EFFICIENCY, and how those trade
    for what it costs. `own_n` is the size of the army it fights in, which enemy splash can reach. None if it cannot hurt them all."""
    total = sum(n for n, _ in enemy)
    pairs = [(n, dps(s, e, total)[0], dps(e, s, own_n)[0], e) for n, e in enemy]
    if not total or any(out <= 0 for _, out, _, _ in pairs):
        return None
    kill = sum(n * e.hp / out for n, out, _, e in pairs) / total
    weights = [n * (1 + TARGETING_EFFICIENCY * (_bonus_vs(e, s) - 1)) for n, _, _, e in pairs]
    damage = sum(w * back for w, (_, _, back, _) in zip(weights, pairs)) / sum(weights)
    die = s.hp / damage if damage else math.inf
    return {'kill': kill, 'die': die, 'per_resource': die / kill / (sum(s.cost.values()) or 1)}


def badly_matched(replay: Replay, player) -> list[dict]:
    """Military units the player trained 5+ of that most of the enemy army counters, while they counter little of it and
    the player had a better unit, per resource, of their own. A whole game's units are compared."""
    end = replay.duration_seconds
    m = Matchup(replay, player, end, end)
    total = sum(n for n, _ in m.enemy)
    mine = [(n, s) for n, s in army(replay, player, end, m.techs, end) if s.category == 'military']
    if not total or not mine:
        return []
    own_n = sum(n for n, _ in mine)
    values = {s.name: v for _, s in mine if (v := unit_value(s, m.enemy, own_n))}
    out = []
    for n, s in mine:
        if n < MIN_MATCHUP or s.name not in values:
            continue
        threats = {e.name: _bonus_vs(e, s) for _, e in m.enemy if _bonus_vs(e, s) > 1}
        share = sum(k for k, e in m.enemy if e.name in threats) / total
        own_targets = sum(k for k, e in m.enemy if _bonus_vs(s, e) > 1) / total
        others = {k: v['per_resource'] for k, v in values.items() if k != s.name}
        best = max(others, key=others.get, default=None)
        if share < COUNTERED_SHARE or own_targets >= OWN_BONUS_SHARE \
                or not math.isfinite(values[s.name]['per_resource']) \
                or (best and values[s.name]['per_resource'] > BETTER_FACTOR * others[best]):
            continue
        row = {'unit': s.name, 'trained': n, 'enemy_share_with_bonus_against_it': f'{share:.0%}',
               'bonuses_against_it': {k: round(v, 2) for k, v in threats.items()},
               'seconds_to_kill_one_enemy': round(values[s.name]['kill']), 'seconds_to_die_to_one_enemy': round(values[s.name]['die'])}
        if best and values[best]['per_resource'] > 0:
            # what the same resources would have been worth as the better unit
            spent = n * sum(v for k, v in s.cost.items() if k != 'Favor')
            row['cost_est'] = int(round(spent * (1 - values[s.name]['per_resource'] / values[best]['per_resource']), -1))
            if math.isinf(values[best]['die']):
                row['your_better_unit'] = f'{best}: kills in {values[best]["kill"]:.0f}s, takes no damage from this army'
            else:
                row['your_better_unit'] = (f'{best}: kills in {values[best]["kill"]:.0f}s, dies in {values[best]["die"]:.0f}s, '
                                           f'{values[best]["per_resource"] / values[s.name]["per_resource"]:.1f}x the value per resource')
        out.append(row)
    return out


class Matchup:
    """One player's army and upgrades vs the enemy team's, at a moment in a game."""

    def __init__(self, replay: Replay, player, at_s: float | None = None, window_s: float = WINDOW_S):
        self.replay, self.player, self.window_s = replay, player, window_s
        self.at_s = min(replay.duration_seconds if at_s is None else at_s, replay.duration_seconds)
        self.techs = researched(replay, player, self.at_s)
        # one player's army faces an equal share of the enemy team's (each opponent's units, upgrades kept)
        foes = [p for p in replay.players if p.team != player.team]
        self.enemy: Army = []
        for p in foes:
            self.enemy += [(n / len(foes), s) for n, s in
                           army(replay, p, self.at_s, researched(replay, p, self.at_s), window_s)]

    def baseline(self, without: set[str]) -> Army:
        return army(self.replay, self.player, self.at_s, [t for t in self.techs if t.name not in without],
                    self.window_s)

    def evaluate(self, techs: list[Tech], without: set[str] | None = None, covered: float = 1.0) -> dict:
        """Effect of adding `techs` to the player's upgrades (minus `without`, e.g. the other picks' techs), on the
        `covered` share of the army."""
        without = (without or set()) | {t.name for t in techs}
        before = self.baseline(without)
        after, skipped = with_techs(before, techs, self.replay.data)
        if not before or not self.enemy:
            return {'error': 'no army on one side by this time'}
        mixed = [(n * covered, s) for n, s in after] + [(n * (1 - covered), s) for n, s in before]
        f0, f1 = fight(before, self.enemy), fight(mixed, self.enemy)
        units = []
        enemy_n = sum(n for n, _ in self.enemy)
        for (n, s0), (_, s1) in zip(before, after):
            d0 = sum(k * sum(dps(s0, t, enemy_n)) for k, t in self.enemy) / enemy_n
            d1 = sum(k * sum(dps(s1, t, enemy_n)) for k, t in self.enemy) / enemy_n
            ranges = {k: f'{s0.attacks[k].range:g} -> {a.range:g}' for k, a in s1.attacks.items()
                      if k in s0.attacks and a.range != s0.attacks[k].range}
            tracking_changed = any(k in s0.attacks and a.tracking != s0.attacks[k].tracking for k, a in s1.attacks.items())
            if (abs(d1 - d0) > 1e-6 or abs(s1.hp - s0.hp) > 1e-6 or s1.armor != s0.armor or s1.speed != s0.speed
                    or ranges or tracking_changed or s1.regen != s0.regen or s1.lifesteal != s0.lifesteal):
                row = {'unit': s0.name, 'trained': n, 'dps_vs_enemy_mix': pct_change(round(d0, 2), round(d1, 2))}
                if s1.hp != s0.hp:
                    row['hp'] = pct_change(round(s0.hp), round(s1.hp))
                if s1.armor != s0.armor:
                    row['armor'] = {k: f'{s0.armor.get(k, 0):.2f} -> {v:.2f}' for k, v in s1.armor.items()
                                    if v != s0.armor.get(k, 0)}
                if ranges:
                    row['range'] = ranges
                if s1.speed != s0.speed:
                    row['speed'] = f'{s0.speed:g} -> {s1.speed:g}'
                units.append(row)
        ordered = player_facts(self.replay)[self.player.id].researched_at
        return {'techs': [t.name for t in techs],
                'cost': [tech_cost(self.replay.data, t, self.techs) for t in techs],
                'already_researched_at': {t.name: fmt_time(ordered[t.name]) for t in techs
                                       if t.name in ordered and ordered[t.name] <= self.at_s},
                'units_changed': units,
                'army': {'time_to_kill_enemy_s': pct_change(f0['time_to_kill_enemy_s'], f1['time_to_kill_enemy_s']),
                         'time_to_kill_you_s': pct_change(f0['time_to_kill_you_s'], f1['time_to_kill_you_s']),
                         'strength_ratio': pct_change(f0['strength_ratio'], f1['strength_ratio'])},
                'not_modeled': {k: sorted(set(v))[:6] for k, v in skipped.items()}}

    def summary(self) -> dict:
        return {'player': self.player.name, 'at': fmt_time(self.at_s),
                'army_window': f'{fmt_time(max(self.at_s - self.window_s, 0))}-{fmt_time(self.at_s)}',
                'your_army': {s.name: n for n, s in self.baseline(set())[:12]},
                'enemy_army_share': merge_armies(self.enemy),
                'baseline_fight': _rounded(fight(self.baseline(set()), self.enemy))}


def tech_impact(replay: Replay, me, techs: list[str], at_min: float | None = None,
                window_min: float = WINDOW_S / 60) -> dict:
    found = [(n, replay.data.tech_named(n) or replay.data.find(n)) for n in techs]
    missing = [n for n, t in found if not isinstance(t, Tech)]
    if missing:
        raise ToolError(f'unknown techs: {missing}')
    from .economy import ASSUMPTIONS as ECO_ASSUMPTIONS, Economy
    m = Matchup(replay, me, None if at_min is None else at_min * 60, window_min * 60)
    eco = Economy(replay, me)
    out = {**m.summary(), 'assumptions': ASSUMPTIONS + ECO_ASSUMPTIONS}
    out['each'] = [{**m.evaluate([t]), 'economy': eco.evaluate([t], m.at_s)} for _, t in found]
    if len(found) > 1:
        techs_ = [t for _, t in found]
        out['together'] = {**m.evaluate(techs_), 'economy': eco.evaluate(techs_, m.at_s)}
    return out


def unit_now(s: Stats) -> dict:
    """A unit's stats with a player's upgrades, for lookups."""
    attacks = []
    for name, a in s.attacks.items():
        row = {'name': name, 'damage': {k: round(v, 2) for k, v in a.damage.items()}, 'range': round(a.range, 2),
               'seconds_per_attack': round(a.rof, 2)}
        extras = {'projectiles': a.projectiles if a.projectiles > 1 else None, 'area': round(a.area, 2) or None,
                  'recharge_s': round(s.recharge, 2) if name == s.charged and s.recharge else None,
                  'damage_multiplier_vs': {k: round(v, 2) for k, v in a.bonus.items()}, 'poison_per_s': a.dot if a.dot_on else None}
        attacks.append(row | {k: v for k, v in extras.items() if v})
    return {'hp': round(s.hp, 1), 'speed': round(s.speed, 2), 'cost': {k: round(v, 1) for k, v in s.cost.items()},
            'armor': {k: round(v, 3) for k, v in s.armor.items()}, 'attacks': attacks}


def merge_armies(a: Army) -> dict[str, int]:
    c = Counter()
    for n, s in a:
        c[s.name] += n
    return {k: round(v, 1) for k, v in c.most_common(12)}
