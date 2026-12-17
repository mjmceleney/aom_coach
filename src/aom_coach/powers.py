"""God power review: for each cast, what the power does (from the game data) and what was around it.

power_math.py works out what can be calculated (gather gains, fight changes, damage per hit). Each cast is also judged
by context, which the rest of the god powers rely on:
  * category: from the game data (who it affects, what it hits, whether it creates units), with a short list
    of economy/utility powers whose purpose the data does not state;
  * where it landed: which base it was near, enemy and friendly army inside its radius, enemy buildings it
    can hit inside its radius, whether a fight was going on;
  * timing: how long it sat unused after it became available, and enemy attacks on the team while it did.
"""
from __future__ import annotations

from collections import Counter

from .analysis import end_of_play, fmt_span, fmt_time
from .battlefield import ARMY_R, Battlefield, attacks_on, battlefield_for
from .facts import player_facts
from .favor import Favor, power_cast_cost
from .gamedata import GameData
from .gametext import description
from .god_power_notes import GOD_POWER_NOTES
from .power_math import ASSUMPTIONS as MATH_ASSUMPTIONS, DEFAULT_RADIUS, impact, power_numbers
from .replay import Replay
from .training import PRE_QUEUED_UNCERTAINTY_S, research_items

# purposes the game data does not state
ECONOMY = frozenset(('GreatHunt', 'GaiaForest', 'PlentyVault', 'DwarvenMine', 'Rain', 'Prosperity', 'Lure',
                     'ShrineOfTheHunt', 'WalkingBerryBushes', 'Creation', 'ProsperousSeeds', 'VibrantLand'))
UTILITY = frozenset(('UnderworldPassage', 'Vision', 'Spy', 'Undermine', 'CeaseFire', 'Eclipse', 'Vanish',
                     'SacredGate', 'WellOfUrd', 'AmeNoUkihashi'))
ARMY_TARGETS = ('Unit', 'MilitaryUnit', 'LandMilitary', 'HandUnitsAttack', 'HumanSoldier', 'Valid', 'Frost')
BUILDING_TARGETS = ('Building', 'EarthquakeAttack', 'MilitaryProductionBuilding', 'Dock', 'Tower')
BIG_ATTACK = 10         # enemy units in an attack worth answering with a power
MIN_SITE_VALUE = 5      # ignore attacks on lone docks or drop-sites
HELD_UNUSED_S = 300     # held this long without a cast, a free god power counts as wasted
USABLE_CATEGORIES = ('economy', 'offensive', 'summon', 'support')  # worth casting in most games, unlike utility ones
NO_NOTE = 'none yet: use the game-data mechanics and god_power_impact numbers rather than guessing'

ASSUMPTIONS = [
    'Effects are judged by context, not simulated: what was inside the radius from when it was cast until its active '
    'time ran out (the most at any order then), from ORDERS (army positions are last-ordered points; see vulnerability '
    'assumptions). Units sent to one point count as spread over a disc that grows with their number, so a group '
    'ordered just outside the edge is partly inside.',
    'Category comes from the game data (affects / hits / creates), plus a fixed list for economy and utility '
    'god powers. The first cast of a god power is free; later casts cost its recharge cost plus the repeat cost per '
    'earlier recharge (cost-reducing techs such as Ring Oath are not applied).',
    'Available = estimated time the granting age was reached (click + research time). For Greek players the '
    'favor balance is estimated from prayer (see favor_review); for other cultures a recast listed as idle '
    'during an attack may have been unaffordable then.',
    "strategy_notes are the player's own knowledge and outrank the category and assessment. For god powers in "
    'no_strategy_note, base advice on the game-data mechanics and god_power_impact numbers.',
]


def strategy_note(name: str) -> str:
    return GOD_POWER_NOTES.get(name, {}).get('note', NO_NOTE)


def category(d: dict) -> str:
    name, rel, hits = d['power'], d.get('affects'), ' '.join(d.get('hits') or [])
    if name in ECONOMY:
        return 'economy'
    if name in UTILITY:
        return 'utility'
    if (good_against := GOD_POWER_NOTES.get(name, {}).get('good_against')):
        if 'armies' not in good_against:
            return 'offensive (buildings)'
        return 'offensive' if 'buildings' in good_against else 'offensive (army)'
    if rel in ('Enemy', 'All', 'EnemyNotMotherNature') or (rel is None and hits):
        on_army = any(k in hits for k in ARMY_TARGETS)
        on_buildings = any(k in hits for k in BUILDING_TARGETS)
        if on_army and on_buildings:
            return 'offensive'
        if on_buildings:
            return 'offensive (buildings)'
        return 'offensive (army)' if on_army or not hits else 'offensive'
    if d.get('creates'):
        return 'summon'
    if rel in ('Ally', 'Player'):
        return 'support'
    return 'other (effect not described in the game data)'


def _granted_info(replay: Replay, player) -> dict[str, tuple[float, bool]]:
    """power -> (when the player got it, whether the granting age-up was pre-queued)."""
    data = replay.data
    out = {}
    if (t := data.tech_named(f'ArchaicAge{player.civ}')):
        for p, _ in data.god_unlocks(t).god_powers:
            out.setdefault(p, (0.0, False))
    for r in research_items(replay)[player.id]:
        if r.tech.is_age_up:
            for p, _ in data.god_unlocks(r.tech).god_powers:
                out.setdefault(p, (r.finished, getattr(r, 'pre_queued', False)))
    return out


def granted_powers(replay: Replay, player) -> dict[str, float]:
    """power -> when the player got it (archaic powers at 0, minor-god powers when the age was reached)."""
    return {p: t for p, (t, _) in _granted_info(replay, player).items()}


def power_named(data: GameData, name: str):
    return next((p for p in data.powers if p.name == name), None)


_power_named = power_named


def _place(bf: Battlefield, player, xz, t: float) -> str:
    owner, d = bf.nearest_base(xz, t)
    if owner is None or d > 60:
        return 'open map'
    if owner == player.id:
        return 'your base'
    who = bf.names[owner]
    return f"ally {who}'s base" if bf.team[owner] == player.team else f"enemy {who}'s base"


def _assess(cat: str, ctx: dict, idle_s: float | None, is_recast: bool = False) -> str:
    e, own, tgt = ctx.get('enemy_army_in_radius', 0), ctx.get('your_team_army_in_radius', 0), ctx.get('targets_in_radius', 0)
    if cat == 'offensive (army)':
        if e >= BIG_ATTACK:
            return f'good target: about {e} enemy army units in range'
        return f'small target: about {e} enemy army units in range' if e >= 3 else 'no enemy army seen in range'
    if cat == 'offensive (buildings)':
        return f'{tgt} enemy buildings it affects in range' if tgt else 'no affected enemy buildings seen in range'
    if cat == 'offensive':
        return f'about {e} enemy army units and {sum(ctx.get("enemy_buildings_in_radius", {}).values())} enemy buildings in range'
    if cat in ('support', 'summon'):
        if ctx.get('fight'):
            return 'cast during a fight'
        if e >= 3:
            return f'enemy army close ({e} units)'
        return f'no fight nearby ({own} of your team\'s army units in range)'
    if cat == 'economy':
        if is_recast:
            return 'recast'
        return 'cast early' if idle_s is not None and idle_s <= 120 else 'economy god power held a long time before use'
    return ''


def god_power_review(replay: Replay, player, match: dict | None = None, place=None) -> dict:
    """See the god_power_review tool. `place` names attacked sites instead of giving their coordinates (Site.label)."""
    data = replay.data
    bf = battlefield_for(replay)
    mine = bf.team_ids(player.team)
    foes = [pid for pid in bf.players if pid not in mine]
    granted_info = _granted_info(replay, player)
    fav = Favor(replay, player, match)
    facts = player_facts(replay)[player.id]
    casts, n_cast = [], Counter()
    last_cast: dict[str, float] = {}
    for seconds, pw, xz in facts.casts:
        d = pw.details()
        cat = category(d)
        cost = power_cast_cost(d, n_cast[pw.name])
        worked_out = impact(replay, player, pw, seconds, n_cast[pw.name], xz)
        n_cast[pw.name] += 1
        is_recast = pw.name in last_cast
        t_avail, is_pq = granted_info.get(pw.name, (0.0, False))
        since = max(seconds - (last_cast.get(pw.name, t_avail)), 0.0)
        last_cast[pw.name] = seconds
        held = (f'at most {fmt_time(since)} (pre-queued age-up)'
                if not is_recast and is_pq else fmt_time(since))
        row = {'power': pw.name, 'at': fmt_time(seconds), 'category': cat, 'favor_cost': round(cost),
               'held_before_cast': held, 'radius': d.get('radius'), 'hits': (d.get('hits') or [])[:4],
               'creates': (d.get('creates') or [])[:2]}
        if worked_out:
            row['impact'] = worked_out
        if xz:
            r, active = d.get('radius') or DEFAULT_RADIUS, d.get('active_s') or 0
            ctx = {'location': _place(bf, player, xz, seconds),
                   'enemy_army_in_radius': round(bf.army_in_area(foes, xz, seconds, r, active)),
                   'your_team_army_in_radius': round(bf.army_in_area(mine, xz, seconds, r, active))}
            near = bf.buildings_near(foes, xz, seconds, r)
            hits = d.get('hits') or []
            ctx['targets_in_radius'] = sum(1 for b in near if (p := data.find(b.name)) and hits
                                           and any(h in p.unittypes or h == p.name for h in hits))
            ctx['enemy_buildings_in_radius'] = dict(Counter(b.kind for b in near))
            ctx['fight'] = (bf.army_near(foes, xz, seconds, ARMY_R) >= 3
                            and bf.army_near(mine, xz, seconds, ARMY_R) >= 3)
            row.update(ctx)
            row['assessment'] = _assess(cat, ctx, since, is_recast)
        else:
            row['assessment'] = 'cast on a unit (no position in the order)'
        casts.append(row)

    # powers that sat idle while the team was attacked
    attacks = [a for a in attacks_on(bf, player.team, place)
               if a['enemy_units_peak'] >= BIG_ATTACK and a['value'] >= MIN_SITE_VALUE]
    idle = []
    for name, (t0, is_pq) in sorted(granted_info.items(), key=lambda x: x[1][0]):
        pw = power_named(data, name)
        if pw is None:
            continue
        d = pw.details()
        cat = category(d)
        if (cat not in ('offensive (army)', 'offensive', 'support', 'summon')
                or GOD_POWER_NOTES.get(name, {}).get('not_during_attacks')):
            continue
        times = facts.cast_times(name)
        missed = []
        for a in attacks:
            if a['t'] < (t0 + PRE_QUEUED_UNCERTAINTY_S if is_pq else t0):
                continue
            if any(abs(s - a['t']) <= 90 or a['t'] <= s <= a['t_end'] + 30 for s in times):
                continue  # answered with this power
            before = sum(1 for s in times if s < a['t'])
            cost = power_cast_cost(d, before)
            if cost == 0:
                afford = 'free (first cast still unused)'
            elif (bal := fav.balance_at(a['t'])) is None:
                afford = f'recharge {cost:.0f} favor (balance not modeled for {fav.culture})'
            else:
                afford = (f'recharge {cost:.0f} favor, est. {max(bal, 0):.0f} banked: '
                          + ('likely affordable' if bal >= cost else 'likely not affordable'))
            missed.append(f'{fmt_span(a["t"], a["t_end"])}: {a["attacker"]} '
                          f'({a["enemy_units_peak"]} units) on {a["site"]} [{afford}]')
        if missed:
            entry = {'power': name, 'category': cat, 'available_from': fmt_time(t0),
                     'casts': [fmt_time(s) for s in times], 'attacks_on_team_without_it': missed[:5]}
            if is_pq:
                entry['available_from_note'] = 'earliest possible (pre-queued age-up)'
            idle.append(entry)
    unused = [{'power': n, 'category': category(power_named(data, n).details()), 'available_from': fmt_time(t)}
              for n, (t, _) in granted_info.items() if n not in n_cast and power_named(data, n)]
    names = sorted({*n_cast, *(u['power'] for u in unused)})
    return {'player': player.name, 'assumptions': ASSUMPTIONS + MATH_ASSUMPTIONS,
            'summary': {'casts': len(casts), 'favor_spent': sum(c['favor_cost'] for c in casts),
                        'by_category': dict(Counter(c['category'] for c in casts))},
            'casts': casts, 'never_cast': unused, 'idle_during_attacks': idle,
            'descriptions': {n: text for n in names if (pw := power_named(data, n)) and (text := description(pw))},
            'numbers': {n: nums for n in names if (pw := power_named(data, n)) and (nums := power_numbers(data, pw))},
            'strategy_notes': {n: GOD_POWER_NOTES[n]['note'] for n in names if n in GOD_POWER_NOTES},
            'no_strategy_note': [n for n in names if n not in GOD_POWER_NOTES]}


def god_power_impact(replay: Replay, player, power, at_s: float) -> dict:
    """What casting a god power at a moment would work out to, whether or not the player cast or even had it."""
    earlier = len([s for s in player_facts(replay)[player.id].cast_times(power.name) if s < at_s])
    worked_out = impact(replay, player, power, at_s, earlier)
    return {'god_power': power.name, 'player': player.name, 'at': fmt_time(at_s),
            'player_had_it_by_then': granted_powers(replay, player).get(power.name, float('inf')) <= at_s,
            'favor_cost_at_that_cast': round(power_cast_cost(power.details(), earlier)),
            'impact': worked_out or 'nothing here can be calculated: use numbers and judge by context',
            'numbers': power_numbers(replay.data, power), 'assumptions': MATH_ASSUMPTIONS}


def unused_free_god_powers(replay: Replay, player) -> list[dict]:
    """God powers held for 5+ minutes and never cast: the first cast is free. Situational ones are left out."""
    data = replay.data
    cast = {power.name for _, power, _ in player_facts(replay)[player.id].casts}
    end = end_of_play(replay, player.id)
    out = []
    for name, at in granted_powers(replay, player).items():
        if name not in cast and end - at >= HELD_UNUSED_S and (p := power_named(data, name)):
            cat = category(p.details())
            if cat.split(' ')[0] in USABLE_CATEGORIES:
                out.append({'god_power': name, 'category': cat, 'available_from': fmt_time(at),
                            'strategy_note': strategy_note(name)})
    return sorted(out, key=lambda x: x['category'] != 'economy')
