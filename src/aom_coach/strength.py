"""Army strength through a game: the fight math every few minutes, and the moments it says most about: attacks made
while weaker, stretches stronger without attacking, and the biggest swings. See docs/DESIGN-fight-math.md."""
from __future__ import annotations

import bisect

from .analysis import fmt_span, fmt_time
from .battlefield import Battlefield, battlefield_for
from .combat import COMBAT, Army, apply_tech, army, fight, researched, unit_stats
from .facts import player_facts
from .places import Places
from .replay import Replay, cached_on
from .training import training_items

STEP_S = 180              # one point of the timeline
NEW_UNITS_S = 180         # units trained this recently may not have had an order yet
ATTACK_UNITS = 10         # army units in one order next to an enemy building for it to count as an attack
WEAKER = 0.7              # an attack at a strength ratio under this was made while weaker
STRONGER = 1.5            # a ratio of at least this, with no attack in the next STEP_S, was a chance not taken
MIN_SWING = 2.0           # the ratio changing by this factor between two points is a turning point
MAX_TURNING_POINTS = 3
NOTE = ("Strength is the fight math on each side's land army, with its upgrades then: yours against an equal share of "
        "the enemy team's army, and your team's against all of it. Above 1 favors you. Army size is the units ordered "
        f'both before and after each time (so alive then), plus units trained in the {NEW_UNITS_S // 60} minutes before '
        'it that no order had named yet; units left idle the whole time are missed. The unit types are those trained in '
        'the 6 minutes before (or auto-queued), scaled to that size. Checked against the post-game largest army for 12 '
        'players in 2 games: off by 14 units on average, against 39 counting only the units trained in those 6 minutes.')


def auto_queued_military(replay: Replay) -> list[str]:
    """Players who auto-queued soldiers: those units are not in the replay one by one, so their unit types are assumed."""
    facts = player_facts(replay)
    return [p.name for p in replay.players
            if any(pr.category in COMBAT and pr.category != 'ship' for _, pr in facts[p.id].auto_queue_toggles)]


def land_units_at(replay: Replay, player) -> tuple[list[tuple[float, float]], list[float], list[float]]:
    """(first, last) order time of each land army unit, the first order times sorted, and the land combat units' training
    finish times sorted."""
    bf = battlefield_for(replay)
    spans = {}
    for s, u, _ in bf.moves[player.id]:
        if u not in bf.boats[player.id]:
            first, _last = spans.get(u, (s, s))
            spans[u] = (first, s)
    trained = sorted(i.finished for i in training_items(replay)[player.id]
                     if i.proto.category in COMBAT and i.proto.category != 'ship')
    return list(spans.values()), sorted(first for first, _ in spans.values()), trained


def army_size(replay: Replay, player, at_s: float) -> int:
    """Land army units alive at a time: those ordered both before and after it, plus those trained in the NEW_UNITS_S
    before it beyond the units first ordered in that time (new units waiting at the rally point)."""
    cache = cached_on(replay, 'land_units', dict)
    if player.id not in cache:
        cache[player.id] = land_units_at(replay, player)
    spans, firsts, trained = cache[player.id]
    seen = sum(first <= at_s <= last for first, last in spans)
    recent = lambda times: bisect.bisect_right(times, at_s) - bisect.bisect_right(times, at_s - NEW_UNITS_S)
    return seen + max(recent(trained) - recent(firsts), 0)


def _land_army(replay: Replay, player, at_s: float) -> Army:
    """The player's land army: the unit types of army() (else the soldiers they auto-queued), scaled to army_size()."""
    techs = researched(replay, player, at_s)
    mix = [(n, s) for n, s in army(replay, player, at_s, techs) if s.category != 'ship']
    if not mix:
        queued = {pr.name for t, pr in player_facts(replay)[player.id].auto_queue_toggles
                  if t <= at_s and pr.category in COMBAT and pr.category != 'ship'}
        for name in sorted(queued):
            stats = unit_stats(replay.data.find(name))
            for tech in techs:
                apply_tech(stats, tech, replay.data)
            mix.append((1, stats))
    size = army_size(replay, player, at_s)
    total = sum(n for n, _ in mix)
    return [(n * size / total, s) for n, s in mix] if size and total else []


def _ratio(ours: Army, theirs: Army) -> float | None:
    ratio = fight(ours, theirs)['strength_ratio'] if ours and theirs else None
    return round(ratio, 2) if ratio is not None else None


def strength_timeline(replay: Replay, player, step_s: int = STEP_S) -> list[dict]:
    """Every step_s: {'t', 'yours', 'team'}, the strength ratios then (None while a side has no army)."""
    rows = []
    for t in range(step_s, int(replay.duration_seconds) + 1, step_s):
        armies = {p.id: _land_army(replay, p, t) for p in replay.players}
        ours = [unit for p in replay.players if p.team == player.team for unit in armies[p.id]]
        theirs = [unit for p in replay.players if p.team != player.team for unit in armies[p.id]]
        opponents = sum(p.team != player.team for p in replay.players) or 1
        rows.append({'t': t, 'yours': _ratio(armies[player.id], [(n / opponents, s) for n, s in theirs]),
                     'team': _ratio(ours, theirs)})
    return rows


def _attacks(bf: Battlefield, player, start: float, end: float) -> list[tuple[int, float, tuple[float, float]]]:
    """(units, when, where) of the player's army orders next to enemy buildings in a stretch."""
    return [(n, t, xz) for t, pid, n, xz in bf.groups
            if pid == player.id and start <= t < end and n >= ATTACK_UNITS and bf._near_enemy_building(pid, xz, t)]


def attacked_while_weaker(rows: list[dict], bf: Battlefield, places: Places, player) -> list[dict]:
    """Attacks the player sent while their team's army was the weaker one (unless they had a local numbers edge)."""
    allies = [pid for pid in bf.players if bf.team[pid] == player.team]
    foes = [pid for pid in bf.players if bf.team[pid] != player.team]
    out = []
    for row in rows:
        strength = row['team'] if row['team'] is not None else row['yours']
        attacks = _attacks(bf, player, row['t'] - STEP_S / 2, row['t'] + STEP_S / 2)
        if strength is not None and strength < WEAKER and attacks:
            n, t, xz = max(attacks)
            local_allies = bf.army_near(allies, xz, t)
            local_foes = bf.army_near(foes, xz, t)
            if local_foes > 0 and local_allies >= local_foes * 1.2:
                continue
            out.append({'when': fmt_time(t), 'units_sent': n, 'where': places.name(xz, t),
                        'team_strength': row['team'], 'your_strength': row['yours'],
                        'local_units': f'{local_allies} vs {local_foes}'})
    return out


def stronger_without_attacking(rows: list[dict], bf: Battlefield, player) -> list[dict]:
    """Stretches the player's team was clearly stronger and the player sent no attack. The last point is left out,
    since the game ends after it."""
    allies = [p for p in bf.replay.players if p.team == player.team and p.id != player.id]
    out = []
    for row in rows[:-1]:
        if row['yours'] is None or row['team'] is None or row['team'] < STRONGER \
                or _attacks(bf, player, row['t'], row['t'] + STEP_S):
            continue
        ally_hit = any(_attacks(bf, a, row['t'], row['t'] + STEP_S) for a in allies)
        if out and out[-1]['end_s'] == row['t']:
            out[-1]['end_s'] = row['t'] + STEP_S
            out[-1]['team_strength_peak'] = max(out[-1]['team_strength_peak'], row['team'])
            out[-1]['ally_attacked'] = out[-1]['ally_attacked'] or ally_hit
        else:
            out.append({'start_s': row['t'], 'end_s': row['t'] + STEP_S,
                        'team_strength_peak': row['team'], 'ally_attacked': ally_hit})
    return [{'when': fmt_span(x['start_s'], x['end_s']), 'team_strength_peak': x['team_strength_peak'],
             'ally_attacked': x['ally_attacked']} for x in out]


def turning_points(rows: list[dict]) -> list[dict]:
    """The biggest changes in the team's strength ratio between two points, in the order they happened."""
    swings = []
    for a, b in zip(rows, rows[1:]):
        if a['team'] and b['team'] and max(b['team'] / a['team'], a['team'] / b['team']) >= MIN_SWING:
            swings.append((max(b['team'] / a['team'], a['team'] / b['team']), a, b))
    # a change in who is favored says more than a big change between two lopsided ratios
    biggest = sorted(swings, key=lambda swing: ((swing[1]['team'] >= 1) == (swing[2]['team'] >= 1), -swing[0]))[:MAX_TURNING_POINTS]
    return [{'when': fmt_span(a['t'], b['t']), 'team_strength': f"{a['team']} -> {b['team']}",
             'swing': 'up' if b['team'] > a['team'] else 'down',
             'who_is_favored_changed': (a['team'] >= 1) != (b['team'] >= 1)}
            for _, a, b in sorted(biggest, key=lambda swing: swing[1]['t'])]


def army_strength(rows: list[dict], undercounted: list[str]) -> dict:
    """The timeline, with its turning points. `undercounted` names the players who auto-queued soldiers."""
    out = {'by_time': [{'at': fmt_time(row['t']), 'yours': row['yours'], 'team': row['team']} for row in rows],
           'turning_points': turning_points(rows), 'note': NOTE}
    if undercounted:
        out['auto_queued'] = (f'{", ".join(undercounted)} auto-queued soldiers, which a replay does not show one by one: '
                              'their army sizes come from their orders, but their unit types are assumed from what they '
                              'auto-queued.')
    return out
