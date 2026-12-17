"""Relics: which map relics each player collected, and when, rebuilt from the orders in a replay.

The replay's starting map lists every relic with its entity id, and orders name the entity they target:
  * a relic pickup is an order by one to three units that targets a relic. A unit carries one relic, so an order that
    the same unit replaces with another relic within RETARGET_S was changed before it could count;
  * dropping it is an order that targets the player's own temple; temples are identified as the buildings where
    the player trained myth units or researched minor-god techs;
  * a relic belongs to the first player who ordered a unit onto it (one already being carried cannot be
    picked up); later thefts are not detected.
Checked against a post-game screen with relic counts (Nile Shallows 3v3): exact for all six players.
"""
from __future__ import annotations

from collections import Counter, defaultdict

from .analysis import fmt_time
from .commands import CommandType as T
from .mapdata import game_map_for
from .replay import Replay

MAX_CARRIERS = 3         # an order onto a relic by more units than this is an army passing by
RETARGET_S = 30          # a carrier sent to another relic this soon did not fetch the first one
DELIVERY_WINDOW_S = 400
FAVOR_PER_RELIC_MIN = 0.6  # every relic in a temple trickles favor (Retold; the Ankh of Ra gives 3.6)

ASSUMPTIONS = [
    'Relic positions are exact (from the replay\'s starting map). Pickups come from ORDERS: 1-3 units ordered onto a '
    'relic and not sent to another one within 30 seconds; a delivery is an order onto the player\'s own temple. '
    'Times are when the order was given: on a queued route of several relics, the real pickups come later.',
    'A relic is credited to the first player to order a unit onto it; relics stolen later (carrier killed, '
    'temple destroyed) are not detected. Relic types are not known, so each relic is valued at the 0.6 favor/min '
    'every relic gives (the Ankh of Ra gives 3.6), plus an unknown bonus of its own.',
]


def _temples(replay: Replay) -> dict[int, set[int]]:
    data = replay.data
    god_techs = {n for t in data.techs if t.is_age_up for n in data.god_unlocks(t).techs}
    temples = defaultdict(set)
    for c in replay.commands:
        if c.type == T.TRAIN and (p := data.proto(c.proto_id)) and p.category == 'myth':
            temples[c.player].update(c.units)
        elif c.type in (T.RESEARCH, T.RESEARCH_QUEUED) and (t := data.tech(c.tech_id)) and t.name in god_techs:
            temples[c.player].update(c.units)
    return temples


def find_relics(replay: Replay) -> dict:
    """{'on_map': relic ids, 'owner': {relic id: (player id, first order seconds)}, 'delivered': {relic id: seconds}}"""
    ids = {e.id for e in game_map_for(replay).relics}
    temples = _temples(replay)
    delivered: dict[int, float] = {}
    pickups = []
    for p in replay.players:
        seq = defaultdict(list)
        for c in replay.commands_for(p.id):
            if c.type == T.TASK and c.units and c.target_unit is not None:
                for u in c.units:
                    seq[u].append((c.seconds, c.target_unit, len(c.units)))
        for s in seq.values():
            for i, (t, tg, n) in enumerate(s):
                if tg in temples[p.id]:
                    prev = next((o for o in reversed(s[:i]) if o[1] in ids and 0 <= t - o[0] < DELIVERY_WINDOW_S), None)
                    if prev and (prev[1] not in delivered or t < delivered[prev[1]]):
                        delivered[prev[1]] = t
                elif tg in ids and n <= MAX_CARRIERS:
                    after = s[i + 1] if i + 1 < len(s) else None
                    if not (after and after[1] in ids and after[1] != tg and after[0] - t < RETARGET_S):
                        pickups.append((t, p.id, tg))
    owner: dict[int, tuple[int, float]] = {}
    for t, pid, tg in sorted(pickups):
        owner.setdefault(tg, (pid, t))
    return {'on_map': ids, 'owner': owner, 'delivered': delivered}


def held_by(found: dict, player_id: int, t: float) -> int:
    """Relics the player had collected by time t (counted from the pickup order)."""
    return sum(1 for p, s in found['owner'].values() if p == player_id and s <= t)


ECO_TARGETS = ('EconomicUpgraded', 'AgeUpgrade', 'TradeUnit', 'Farm', 'Storehouse', 'Granary', 'TownCenter')


def relic_pool(data) -> dict:
    """What the map's relics can be: each relic grants one of these techs (which one is not in the replay)."""
    from .gamedata import tech_effects
    kinds, examples = Counter(), defaultdict(list)
    for t in data.techs:
        if not t.name.startswith('Relic'):
            continue
        effs = [e for e in tech_effects(t) if e.attrs.get('type') == 'Data'
                and not (e.attrs.get('subtype') == 'ResourceTrickleRate' and e.attrs.get('resource') == 'Favor')]
        if not effs:
            continue
        targets = ' '.join(x.text or '' for e in effs for x in e.findall('target'))
        sub = ' '.join(e.attrs.get('subtype', '') for e in effs)
        kind = ('economy' if any(k in targets for k in ECO_TARGETS) or 'ResourceTrickleRate' in sub
                else 'buildings' if 'Building' in targets or 'Wall' in targets or 'House' in targets
                else 'military')
        kinds[kind] += 1
        e = effs[0]
        examples[kind].append(f'{t.name.removeprefix("Relic")}: {e.attrs.get("subtype")} {e.attrs.get("amount")} '
                              f'{e.attrs.get("resource") or e.attrs.get("action") or ""} -> '
                              f'{",".join(x.text for x in e.findall("target") if x.text)[:30]}'.replace('  ', ' '))
    return {'relic_types_by_kind': dict(kinds.most_common()),
            'economy_examples': examples['economy'][:6], 'military_examples': examples['military'][:4]}


def relic_review(replay: Replay, player) -> dict:
    found = find_relics(replay)
    out = {'player': player.name, 'assumptions': ASSUMPTIONS}
    if not found['on_map']:
        out['note'] = 'this map has no relics, or the replay\'s starting map could not be read'
        return out
    names ={p.id: p.name for p in replay.players}
    team = {p.id: p.team for p in replay.players}
    end = replay.duration_seconds
    rows = []
    for p in replay.players:
        times = sorted(s for pid, s in found['owner'].values() if pid == p.id)
        rows.append({'player': p.name, 'team': 'yours' if p.team == player.team else 'enemy', 'relics': len(times),
                     'collected_at': [fmt_time(s) for s in times],
                     'favor_from_relics_est': round(sum((end - s) / 60 * FAVOR_PER_RELIC_MIN for s in times))})
    by_team = Counter(team[pid] for pid, _ in found['owner'].values())
    total = len(found['owner'])
    mine, theirs = by_team.get(player.team, 0), total - by_team.get(player.team, 0)
    on_map = len(found['on_map'])
    advice = [f'{total} of the map\'s {on_map} relics were picked up in this game: {player.name}\'s team {mine}, the enemy {theirs}.']
    gm = game_map_for(replay)
    who = lambda rid: (names[found['owner'][rid][0]]
                       + f' {fmt_time(found["owner"][rid][1])}') if rid in found['owner'] else 'nobody'
    nearest = [e for e in gm.relics if gm.nearest_home((e.x, e.z))[0] == player.id]
    if nearest:
        advice.append(f'The {len(nearest)} relics nearest {player.name}\'s base went to: {", ".join(who(e.id) for e in nearest)}.')
    first = sorted(s for _, s in found['owner'].values())
    if first:
        advice.append(f'The first relic was picked up at {fmt_time(first[0])} and the last at {fmt_time(first[-1])}; '
                      'relics taken early pay for the whole game (0.6 favor/min each plus their own bonus).')
    you = next(r for r in rows if r['player'] == player.name)
    if not you['relics'] and theirs:
        advice.append(f'{player.name} collected none: a hero (or Miko, Priest, Hersir...) sent for the nearest relics in the '
                      'Classical Age is usually worth it.')
    pool = relic_pool(replay.data)
    eco_share = pool['relic_types_by_kind'].get('economy', 0) / max(sum(pool['relic_types_by_kind'].values()), 1)
    advice.append(f'About {eco_share:.0%} of relic types help the economy (e.g. +10% gather rate, +30 gold/min), the '
                  'rest units or buildings; each relic held is a coin flip worth taking early.')
    out.update({'relics_on_map': on_map, 'relics_identified': total, 'by_player': rows, 'advice': advice, 'relic_pool': pool})
    return out
