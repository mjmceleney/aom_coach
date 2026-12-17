"""How fast a player reacted to raids on their own economy: villagers pulled off the site, the town bell rung or the
army sent, and when the villagers went back to work. See docs/DESIGN-raid-response-and-rally.md.

An attack is dated by the enemy's first order onto the site, plus the raiders' walk from where they were last sent, at
the median speed of the land army the attacker had trained by then (their unit types are not in the orders).
"""
from __future__ import annotations

import math
import statistics

from .analysis import end_of_play, fmt_span, fmt_time, median_or_none
from .battlefield import ARMY_R, HIT_R, MIN_GROUP, STALE_S, Battlefield, attacks_on, battlefield_for
from .commands import CommandType as T
from .gathering import LAND, Gathering, gathering_for
from .places import Places
from .replay import Replay
from .training import training_items

EARLY_S = 10          # a response this long before the raiders' estimated arrival counts (they can be seen coming)
WINDOW_S = 60         # a response counts until this long after the raiders' arrival or their last order there
MIN_VILLAGERS = 3     # villagers gathering at the site for an attack to be measured
SLOW_S = 20           # seconds from arrival to first response for slow_raid_response
FLAG_VILLAGERS = 5    # villagers gathering at the site for slow_raid_response
INFANTRY_SPEED = 4.3  # raider speed before the attacker has trained any land army (a Hoplite's)
MAX_FLAGGED = 5
AWAY_CAP_S = 180      # a pulled villager never seen gathering again counts as lost for at most this long
KILLED_AFTER_S = 60   # a pulled villager never sent to gather again while its owner played on this long was likely killed

NOTE = ('Raiders arrive at the enemy\'s first order onto the site plus their walk from where they were last sent, at the '
        'median speed of the land army the attacker had trained by then, so a fast raid by a slow army reads as later '
        'than it was. A response is the first of: villagers gathering there sent off the site (into a building, onto '
        f'units or away), the town bell, or 5+ army units sent there, from {EARLY_S} s before arrival (raiders can be '
        f'seen coming) to {WINDOW_S} s after the later of arrival and the raiders\' last order there. Orders that keep villagers gathering at the site are routine and do not count. '
        'Back to work is the all-clear bell, an ungarrison, or a pulled villager sent to gather again. Kills are not '
        'visible, so a slow response is not priced.')


RAIDS_MADE_NOTE = (f'Your attacks on enemy sites where {MIN_VILLAGERS}+ villagers were gathering, timed as in raid_response. '
                   'villagers_pulled: villagers there that their owner sent away (into a building, onto units or elsewhere). '
                   'villager_minutes_lost_est: from being pulled until each was next sent to gather, at most '
                   f'{AWAY_CAP_S // 60} minutes each, priced at their gather rate in resources_lost_est. Villagers the town '
                   'bell sent inside are not in the orders, so a ring (town_bell) means more time lost than shown. Kills are '
                   'not visible. villagers_likely_killed_est counts pulled villagers never sent to gather again though '
                   f'their owner played on for {KILLED_AFTER_S} s, leaving out any let out of a garrison: across 8 players '
                   'with post-game stats it never came to more than the villagers they really killed, which also count '
                   'kills outside raids. Villagers left gathering may have died there too, so it is at the low end.')


def army_speed(replay: Replay, pid: int, t: float) -> float:
    """Median speed of the land army a player had trained by a time."""
    speeds = [float(i.proto.node.findtext('maxvelocity') or 0) for i in training_items(replay)[pid]
              if i.finished <= t and i.proto.category in ('military', 'myth', 'hero') and i.proto.node is not None]
    return statistics.median(s for s in speeds if s > 0) if any(speeds) else INFANTRY_SPEED


def raiders_from(bf: Battlefield, attack: dict) -> list[tuple[float, float]]:
    """Where the units of an attack's first order were last sent before it (within STALE_S), one point each."""
    t, pid, xz = attack['t'], attack['attacker_id'], attack['xz']
    moves = bf.moves[pid]
    raiders = {u for s, u, p in moves if s == t and p == xz}
    last = {}
    for s, u, p in moves:
        if s >= t:
            break
        if u in raiders and s > t - STALE_S:
            last[u] = p
    return list(last.values())


def arrival(replay: Replay, bf: Battlefield, attack: dict) -> float:
    """When the raiders of an attack reached the site: their first order onto it plus the walk there."""
    t, pid, xz = attack['t'], attack['attacker_id'], attack['xz']
    if not (last := raiders_from(bf, attack)):
        return t
    return t + statistics.median(math.dist(p, xz) for p in last) / army_speed(replay, pid, t)


def _bell_rings(cmds) -> list[tuple[float, float]]:
    """(rung, all-clear or inf) for each time the town bell rang. Each town center's bell toggles."""
    clicks = {}
    for c in cmds:
        if c.type == T.TOWN_BELL and c.units:
            clicks.setdefault(c.units[0], []).append(c.seconds)
    rings = [(ts[i], ts[i + 1] if i + 1 < len(ts) else math.inf) for ts in clicks.values() for i in range(0, len(ts), 2)]
    return sorted(rings)


def response(replay: Replay, bf: Battlefield, g: Gathering, attack: dict) -> dict | None:
    """The player's reaction to one attack on their site, or None with too few villagers gathering there to measure."""
    site, player = attack['site_obj'], g.player
    arrived = arrival(replay, bf, attack)
    lo, hi = arrived - EARLY_S, max(arrived, attack['t_end']) + WINDOW_S
    workers = g.workers_at(site, lo)
    if len(workers) < MIN_VILLAGERS:
        return None
    pulled = {}  # villager -> when sent off the site
    for u in workers:
        pulled_at = next((j.t for j in g.jobs[u] if lo <= j.t <= hi
                          and (j.task not in LAND or not j.xz or site.distance(j.xz, j.t) > HIT_R)), None)
        if pulled_at is not None:
            pulled[u] = pulled_at
    cmds = replay.commands_for(player.id)
    bell = next(((rung, clear) for rung, clear in _bell_rings(cmds) if lo <= rung <= hi), None)
    shelter_at = next((c.seconds for c in cmds if c.type == T.SEEK_SHELTER and lo <= c.seconds <= hi
                       and (not c.units or any(u in workers for u in c.units))), None)
    army = next((t for t, pid, n, xz in bf.groups
                 if pid == player.id and lo <= t <= hi and n >= MIN_GROUP and site.distance(xz, t) <= ARMY_R), None)
    villagers_at = min(pulled.values(), default=None)
    first = min((t for t in (villagers_at, bell and bell[0], army, shelter_at) if t is not None), default=None)
    back = None
    if (stopped := min((t for t in (villagers_at, bell and bell[0], shelter_at) if t is not None), default=None)) is not None:
        again = [j.t for u, at in pulled.items() for j in g.jobs[u] if j.t > at and j.task in LAND]
        ungarrisoned = [c.seconds for c in cmds if c.type == T.UNGARRISON and c.seconds > stopped]
        back = min((*again, *ungarrisoned, bell[1] if bell else math.inf), default=math.inf)
        back = back if back < math.inf else None
    return {'attack': attack, 'villagers': len(workers), 'arrived': arrived, 'pulled': pulled,
            'first_response_s': None if first is None else round(first - arrived),
            'villagers_pulled': len(pulled), 'villagers_pulled_at': villagers_at, 'town_bell_at': bell and bell[0],
            'seek_shelter_at': shelter_at, 'army_sent_at': army, 'stopped_at': stopped, 'back_to_work_at': back}


def pulled_until(g: Gathering) -> dict[tuple[int, float], float]:
    """(villager, when pulled) -> when the raid ended, for each villager sent off a site of the player's during an attack
    on it: the later of the raiders' arrival and their last order there."""
    out = {}
    for a in attacks_on(g.bf, g.player.team):
        if a['site_obj'].owner == g.player.id and (r := response(g.replay, g.bf, g, a)):
            out |= {(u, at): max(r['arrived'], a['t_end']) for u, at in r['pulled'].items()}
    return out


def raid_responses(replay: Replay, player) -> list[dict]:
    """The player's reaction to every measurable attack on their own economic sites, earliest first."""
    bf = battlefield_for(replay)
    g = gathering_for(replay, player)
    end = end_of_play(replay, player.id)
    rows = [response(replay, bf, g, a) for a in attacks_on(bf, player.team)
            if a['site_obj'].owner == player.id and a['t'] < end]
    return sorted(
        (r for r in rows if r and (r['arrived'] + SLOW_S < end or (r['arrived'] < end and r['first_response_s'] is not None))),
        key=lambda r: r['arrived'],
    )


def pulled_outcomes(g: Gathering, r: dict) -> tuple[float, int]:
    """For the villagers pulled off a site in an attack: the gathering time they lost, from being pulled until they were
    next sent to gather (at most AWAY_CAP_S each; none for those sent to gather where the raiders did not go), and how many were
    likely killed: never sent to gather again though their owner played on for KILLED_AFTER_S, and not let out of a
    garrison by an ungarrison order."""
    end = end_of_play(g.replay, g.player.id)
    ungarrisons = [c.seconds for c in g.replay.commands_for(g.player.id) if c.type == T.UNGARRISON]
    a = r['attack']
    raid_end = max(r['arrived'], a['t_end']) + WINDOW_S
    hit = [xz for t, pid, n, xz in g.bf.groups if pid == a['attacker_id'] and a['t'] <= t <= raid_end]
    seconds, killed = 0.0, 0
    for u, at in r['pulled'].items():
        job = g.job_at(u, at)
        moved = job.task in LAND and not any(math.dist(job.xz, xz) <= HIT_R for xz in hit)  # to gather out of reach
        task = job.task
        back = at if moved else next((j.t for j in g.jobs[u] if j.t > at and j.task in LAND), math.inf)
        seconds += min(max(min(back, end) - at, 0.0), AWAY_CAP_S)
        let_out = task == 'garrisoned' and any(t > at for t in ungarrisons)
        killed += back == math.inf and end - at >= KILLED_AFTER_S and not let_out
    return seconds, killed


def raids_made(replay: Replay, places: Places, player) -> dict:
    """The player's own attacks on enemy economic sites with villagers gathering there, measured as the enemy's raid
    response: how many villagers they pulled and the gathering time that cost them."""
    bf = battlefield_for(replay)
    end = end_of_play(replay, player.id)
    rows = []
    for team in sorted({p.team for p in replay.players if p.team != player.team}):
        for a in attacks_on(bf, team):
            if a['attacker_id'] != player.id or a['t'] >= end:
                continue
            g = gathering_for(replay, bf.players[a['site_obj'].owner])
            if not (r := response(replay, bf, g, a)):
                continue
            lost, killed = pulled_outcomes(g, r)
            rows.append({'when': fmt_span(a['t'], a['t_end']),
                         'target': places.name(a['site_obj'].centre(r['arrived']), r['arrived']),
                         'your_units_peak': a['enemy_units_peak'], 'villagers_gathering_there': r['villagers'],
                         'villagers_pulled': r['villagers_pulled'], 'town_bell': r['town_bell_at'] is not None,
                         'villager_minutes_lost_est': round(lost / 60, 1), 'villagers_likely_killed_est': killed,
                         'resources_lost_est': int(round(lost * g.income_per_villager(r['arrived']), -1))})
    return {'raids': rows, 'villager_minutes_lost_est': round(sum(r['villager_minutes_lost_est'] for r in rows), 1),
            'resources_lost_est': sum(r['resources_lost_est'] for r in rows),
            'villagers_likely_killed_est': sum(r['villagers_likely_killed_est'] for r in rows), 'note': RAIDS_MADE_NOTE} if rows else {}


def _median(rows: list[dict]) -> int | None:
    return median_or_none((r['first_response_s'] for r in rows), ndigits=None)


def raid_response_review(replay: Replay, places: Places, player) -> tuple[dict, list[dict]]:
    """The player's raid response against the rest of the lobby, measured alike, and the slow_raid_response flag."""
    mine = raid_responses(replay, player)
    others = [r for p in replay.players if p.id != player.id for r in raid_responses(replay, p)]
    summary = {'attacks_measured': len(mine), 'no_response': sum(r['first_response_s'] is None for r in mine),
               'your_median_first_response_s': _median(mine),
               'others_median_first_response_s': _median(others), 'others_attacks_measured': len(others), 'note': NOTE}
    at = lambda t: None if t is None else fmt_time(t)
    slow = [r for r in mine if r['villagers'] >= FLAG_VILLAGERS
            and (r['first_response_s'] is None or r['first_response_s'] > SLOW_S)]
    slow = sorted(sorted(slow, key=lambda r: -r['villagers'])[:MAX_FLAGGED], key=lambda r: r['arrived'])
    flag = [{'when': fmt_span(r['attack']['t'], r['attack']['t_end']),
             'site': places.name(r['attack']['site_obj'].centre(r['arrived']), r['arrived']),
             'attacker': r['attack']['attacker'], 'enemy_units_peak': r['attack']['enemy_units_peak'],
             'villagers_gathering_there': r['villagers'], 'raiders_arrived_est': fmt_time(r['arrived']),
             'first_response_s': r['first_response_s'], 'villagers_pulled': r['villagers_pulled'],
             'villagers_pulled_at': at(r['villagers_pulled_at']), 'town_bell_at': at(r['town_bell_at']),
             'seek_shelter_at': at(r.get('seek_shelter_at')),
             'army_sent_at': at(r['army_sent_at']), 'back_to_work_at': at(r['back_to_work_at'])} for r in slow]
    return summary, flag
