"""Team coordination analysis: ally defense help and push synchronization from replay orders."""
from __future__ import annotations

import statistics

from .analysis import end_of_play, fmt_span, fmt_time
from .battlefield import ARMY_R, MIN_GROUP, Battlefield, attacks_on
from .places import Places
from .replay import Replay

HELP_RESPONSE_S = 180
PUSH_UNITS = 10
PUSH_GAP_S = 90


def _push_times(bf: Battlefield, player) -> list[float]:
    """Spaced timestamps of a player's major attack orders near enemy buildings."""
    hits = sorted(t for t, pid, n, xz in bf.groups
                  if pid == player.id and n >= PUSH_UNITS and bf._near_enemy_building(pid, xz, t))
    out: list[float] = []
    for t in hits:
        if not out or t - out[-1] >= PUSH_GAP_S:
            out.append(t)
    return out


def team_coordination_review(replay: Replay, bf: Battlefield, places: Places, player) -> dict:
    """Ally defense help and synchronized vs. solo pushes for team games; empty dict for 1v1s."""
    allies = [p for p in replay.players if p.team == player.team and p.id != player.id]
    if not allies:
        return {}
    end = end_of_play(replay, player.id)
    foes = [pid for pid in bf.players if bf.team[pid] != player.team]

    ally_attacks = [a for a in attacks_on(bf, player.team)
                    if a['site_obj'].owner != player.id and a['t'] < end - 30
                    and a['enemy_units_peak'] >= MIN_GROUP and a['value'] >= MIN_GROUP]
    helped_delays: list[float] = []
    unhelped: list[dict] = []
    for a in ally_attacks:
        t, site = a['t'], a['site_obj']
        resp = next((gt for gt, pid, n, xz in sorted(bf.groups)
                     if pid == player.id and t - 15 <= gt <= t + HELP_RESPONSE_S
                     and n >= MIN_GROUP and site.distance(xz, gt) <= ARMY_R), None)
        if resp is not None:
            helped_delays.append(max(0.0, resp - t))
            continue
        free = [size for size, xz in bf.army_groups(player.id, t)
                if size >= PUSH_UNITS and bf.army_near(foes, xz, t) < MIN_GROUP]
        if free:
            unhelped.append({
                'when': fmt_span(t, a['t_end']),
                'ally': bf.names[site.owner],
                'site': places.name(site.centre(t), t),
                'enemy_units_peak': a['enemy_units_peak'],
                'your_free_army': max(free),
            })

    my_pushes = _push_times(bf, player)
    ally_pushes = [t for a in allies for t in _push_times(bf, a)]
    synced = sum(any(abs(t - at) <= PUSH_GAP_S for at in ally_pushes) for t in my_pushes)
    solo = len(my_pushes) - synced

    flags: dict = {}
    if unhelped:
        unhelped.sort(key=lambda r: -r['enemy_units_peak'])
        flags['ally_attacked_without_help'] = unhelped[:3]
    if solo >= 2 and solo > synced:
        flags['staggered_pushes'] = {'synchronized_pushes': synced, 'solo_pushes': solo}

    out: dict = {
        'ally_attacks_total': len(ally_attacks),
        'ally_attacks_helped': len(helped_delays),
        'median_help_response_s': round(statistics.median(helped_delays)) if helped_delays else None,
        'synchronized_pushes': synced,
        'solo_pushes': solo,
    }
    if flags:
        out['flags'] = flags
    return out
