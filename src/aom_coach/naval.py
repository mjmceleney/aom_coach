"""Naval play from a replay's orders: docks, the ships each player trained, where their boats were sent, and each team's
navy against the other's over time. See docs/DESIGN-naval.md."""
from __future__ import annotations

import math
from collections import Counter

from .analysis import fmt_time
from .battlefield import ARMY_R, attacks_on, battlefield_for
from .combat import army, fight, researched
from .commands import CommandType as T
from .digest import movements_for
from .gods import tech_domains
from .places import Places
from .replay import Replay
from .training import research_items, training_items

STEP_S = 180     # one row of the timeline
MIN_BOATS = 3    # boats in one order for it to show as a fleet movement
MIN_WARSHIPS_FOR_LEAD = 3
MIN_UNTOUCHED_FISHING = 5
ASSUMPTIONS = [
    'Ships come from train orders, counted when their dock would have finished them. Deaths are not in replays, so a '
    'navy\'s size is what was trained in the 6 minutes before, as in the land fight math.',
    'navy_strength is the fight math (see combat assumptions) on each team\'s whole navy against the other\'s, not a third '
    'of it, because few players train ships. Above 1 your team\'s navy is favored. Transports count, with no attack.',
    'Fishing ships are units sent to gather fish, which includes ones made by auto-queue. Other boats are units a player '
    'with a dock sent at least 3 tiles out to sea, by the replay\'s water map, and never more than 15 tiles inland. '
    'Shallows count as water there, but players without a dock never have boats.',
    'Fleet movements are the biggest group of 3+ boats a player ordered each minute, by place. Ships never sent out to '
    'sea, such as ones left guarding a dock, do not show there but do count in navy_strength. Deaths are not known.',
]


def _team_navy(replay: Replay, players, at_s: float):
    out = []
    for p in players:
        out += [(n, s) for n, s in army(replay, p, at_s, researched(replay, p, at_s)) if s.category == 'ship']
    return out


def _first_orders(replay: Replay, pid: int, units: set[int]) -> list[float]:
    """When each of these units was first given an order."""
    first = {}
    for c in replay.commands_for(pid):
        if c.type == T.TASK:
            for u in c.units:
                if u in units:
                    first.setdefault(u, c.seconds)
    return list(first.values())


def _strength(ours, theirs) -> float | str | None:
    if ours and theirs:
        ratio = fight(ours, theirs)['strength_ratio']
        return round(ratio, 2) if ratio is not None else None
    return 'only your team has ships' if ours else 'only their team has ships' if theirs else None


def untouched_enemy_water(replay: Replay, player) -> list[dict]:
    """Enemies who kept standing docks and 5+ fishing ships untouched while the player's team dominated water."""
    bf = battlefield_for(replay)
    if not any(b.kind == 'dock' for b in bf.buildings):
        return []
    allies = [p for p in replay.players if p.team == player.team]
    enemies = [p for p in replay.players if p.team != player.team]
    warships = sum(1 for p in allies for i in training_items(replay)[p.id]
                   if i.proto.category == 'ship' and 'AbstractWarship' in i.proto.unittypes)
    if warships < MIN_WARSHIPS_FOR_LEAD:
        return []
    had_lead = False
    for t in range(STEP_S, int(replay.duration_seconds) + STEP_S, STEP_S):
        ns = _strength(_team_navy(replay, allies, min(t, replay.duration_seconds)),
                       _team_navy(replay, enemies, min(t, replay.duration_seconds)))
        if ns == 'only your team has ships' or (isinstance(ns, (int, float)) and ns >= 2.0):
            had_lead = True
            break
    if not had_lead:
        return []
    ally_ids = {p.id for p in allies}
    out = []
    for e in enemies:
        standing = [b for b in bf.buildings if b.owner == e.id and b.kind == 'dock' and not math.isfinite(b.lost_at)]
        fishing = len(bf.fishing[e.id])
        if not standing or fishing < MIN_UNTOUCHED_FISHING:
            continue
        attacked = any(a['site_obj'].owner == e.id and any(b.kind == 'dock' for b in a['site_obj'].buildings)
                       for a in attacks_on(bf, e.team))
        if not attacked:
            attacked = any(pid in ally_ids and any(math.dist(xz, d.xz) <= ARMY_R for d in standing)
                           for _, pid, _, xz in bf.boat_groups)
        if not attacked:
            out.append({'enemy': e.name, 'standing_docks': len(standing), 'fishing_ships': fishing})
    return out


def naval_review(replay: Replay, player) -> dict:
    bf = battlefield_for(replay)
    places = Places(bf, player.id)
    data = replay.data
    layers = replay.terrain
    head = {'player': player.name,
            'water_share_of_map': f'{sum(t != 0xff for t in layers.water) / len(layers.water):.0%}' if layers else 'unknown'}
    if not any(b.kind == 'dock' for b in bf.buildings):
        return head | {'note': 'nobody built a dock in this game'}

    allies = [p for p in replay.players if p.team == player.team]
    enemies = [p for p in replay.players if p.team != player.team]
    fish_near = Counter(replay.player(pid).team == player.team for pid in
                        (places.map.nearest_home((e.x, e.z))[0] for e in places.map.fish) if pid is not None)
    players = []
    for p in replay.players:
        ships = [i for i in training_items(replay)[p.id] if i.proto.category == 'ship']
        warships = [i for i in ships if 'AbstractWarship' in i.proto.unittypes]
        docks = [b for b in bf.buildings if b.owner == p.id and b.kind == 'dock']
        techs = [r for r in research_items(replay)[p.id] if 'naval' in tech_domains(data, r.tech)[0]]
        players.append({
            'player': p.name, 'team': 'yours' if p.team == player.team else 'enemy',
            'docks': [f'{fmt_time(b.at)}: {places.name(b.xz, b.at - 1)}'
                      + (f', likely gone by {fmt_time(b.lost_at)}' if math.isfinite(b.lost_at) else '') for b in docks],
            'warships_trained': dict(Counter(i.proto.name for i in warships).most_common()),
            'first_warship': fmt_time(warships[0].finished) if warships else None,
            'fishing_ships_trained': sum('AbstractFishingShip' in i.proto.unittypes for i in ships),
            'fishing_ships_sent_to_fish': len(bf.fishing[p.id]),
            'naval_techs': [f'{r.tech.name} {fmt_time(r.finished)}' for r in techs],
            'fleet_movements': movements_for(bf, places, p.id, MIN_BOATS, bf.boat_groups),
        })

    fishing_from = {p.id: _first_orders(replay, p.id, bf.fishing[p.id]) for p in replay.players}
    timeline, prev_t = [], 0.0
    for t in range(STEP_S, int(replay.duration_seconds) + STEP_S, STEP_S):
        t = min(t, replay.duration_seconds)
        row = {'at': fmt_time(t)}
        for label, team in (('yours', allies), ('enemy', enemies)):
            row[f'warships_trained_{label}'] = sum(prev_t < i.finished <= t and 'AbstractWarship' in i.proto.unittypes
                                                   for p in team for i in training_items(replay)[p.id])
            row[f'fishing_ships_sent_by_then_{label}'] = sum(s <= t for p in team for s in fishing_from[p.id])
        row['navy_strength'] = _strength(_team_navy(replay, allies, t), _team_navy(replay, enemies, t))
        timeline.append(row)
        prev_t = t
    untouched = untouched_enemy_water(replay, player)
    return head | {'fish_nearest_your_team': fish_near[True], 'fish_nearest_enemy_team': fish_near[False],
                   'players': players, 'timeline': timeline,
                   **({'untouched_enemy_water': untouched} if untouched else {}),
                   'assumptions': ASSUMPTIONS}
