"""A spreadsheet (CSV) of every player's estimated state at the end of each minute, gathering into one table the
estimates the other tools make: the bank (gathering.py, favor.py), villagers and their jobs, income and spending, age
and techs (training.py), buildings standing (battlefield.py, losses.py), units trained and army strength (strength.py).
"""
from __future__ import annotations

import bisect
import csv
from collections import Counter
from pathlib import Path

from .battlefield import battlefield_for
from .combat import COMBAT
from .config import data_dir
from .digest import digest_signature
from .facts import player_facts
from .favor import Favor
from .economy_review import RESOURCE_OF, RESOURCES, economy_windows
from .gathering import gathering_for
from .gametext import display_name
from .library import GameRef
from .losses import razed_by_enemies
from .replay import Replay, load_replay
from .report import cached_json
from .strength import NOTE as STRENGTH_NOTE, army_size, land_units_at, strength_timeline
from .training import research_items, training_items

MINUTE_S = 60
AOMSTATS = 'aomstats.io (https://aomstats.io)'

NOTES = [
    'One row per player for the end of each full minute, until the player resigned or the game ended. Everything is '
    'estimated from orders: replays hold no resources, deaths or game state.',
    "Income is halfway between economy_review's estimate (the middle of its range) and what was spent that minute, and "
    'the bank follows from it: checked against post-game resources gathered for 12 players in 2 games, this halves '
    "the estimate's drift and cut the error in the end-of-game bank by a sixth. Banks are at least 0. Favor is "
    "favor_review's balance (blank for Chinese, where it cannot be modelled); favor spent beyond its estimated income "
    'counts as income, so it too stays at least 0.',
    'Villager columns are civilians alive and their jobs from their last order. In ranked games, villager deaths the '
    f'orders miss are added from {AOMSTATS} units lost (less every other unit the player made), at the enemy attacks '
    "on the player's sites; other deaths are only partly visible, so counts can run high late in a game. \"units "
    'created" counts villagers the same way: starting, auto-queued and trained ones, and those created by techs.',
    'Buildings count from when construction should have finished until losses.py shows them gone; buildings never '
    f'finished are left out. In ranked games the uncertain losses are matched to {AOMSTATS} buildings razed, but '
    'houses, farms and walls no order names cannot be seen being destroyed, so their counts can run high after raids.',
    "Units and techs researched count when their building's queue would have finished them. Auto-queued soldiers are "
    'not in replays one by one: "units created" adds the army units first ordered beyond those trained, as the type '
    'last auto-queued.',
    'army: land army units alive. military_rating: ' + STRENGTH_NOTE,
]


def _auto_queued(replay: Replay, player) -> list[tuple[float, object]]:
    """(first ordered, proto) for land army units beyond those trained, for a player who auto-queued soldiers: shared in
    turn among the soldier types switched on then (each click switches its type on or off), else the last one clicked."""
    toggles = [(t, pr) for t, pr in player_facts(replay)[player.id].auto_queue_toggles
               if pr.category in COMBAT and pr.category != 'ship']
    if not toggles:
        return []
    _, firsts, trained = land_units_at(replay, player)
    out, on, i = [], {}, 0
    for seen, t in enumerate(firsts, 1):
        while i < len(toggles) and toggles[i][0] <= t:
            if on.pop(toggles[i][1].name, None) is None:
                on[toggles[i][1].name] = toggles[i][1]
            i += 1
        if i and bisect.bisect_right(trained, t) + len(out) < seen:
            types = list(on.values()) or [toggles[i - 1][1]]
            out.append((t, types[len(out) % len(types)]))
    return out


def _standing(replay: Replay, pid: int, t: float) -> Counter:
    return Counter(display_name(replay.data.find(b.name)) for b in battlefield_for(replay).buildings
                   if b.owner == pid and b.abandoned_at is None and b.ready <= t <= b.lost_at)


def _rows_for(replay: Replay, player, match: dict | None) -> list[dict]:
    g = gathering_for(replay, player)
    windows = economy_windows(g, MINUTE_S)
    strength = {row['t']: row for row in strength_timeline(replay, player, MINUTE_S)}
    favor = Favor(replay, player, match)
    trained = [(i.finished, i.proto) for i in training_items(replay)[player.id] if 'AbstractVillager' not in i.proto.unittypes]
    trained += [(t, p) for t, p, _ in g.villagers] + _auto_queued(replay, player)
    research = research_items(replay)[player.id]
    start = g.starting_resources()
    rows = []
    for minute in range(1, int(g.end // MINUTE_S) + 1):
        t = minute * MINUTE_S
        w = windows[minute - 1]
        done = [r.tech for r in sorted(research, key=lambda r: r.finished) if r.finished <= t]
        ages = [tech for tech in done if tech.is_age_up]
        jobs = Counter()
        for source, n in w['villagers'].items():
            if source in RESOURCE_OF:
                jobs[RESOURCE_OF[source]] += n
        balance = favor.balance_at(t)
        row = {'minute': minute, 'player': player.name, 'team': player.team, 'god': player.civ,
               'age': ages[-1].techtype.removesuffix('Age') if ages else 'Archaic',
               'techs_researched': sum(not tech.is_age_up and bool({'CountsTowardEconomicScore', 'CountsTowardMilitaryScore'} & tech.flags)
                                       for tech in done),
               **{r.lower(): max(round(start[r] + ((w['bank_lo'][r] + w['bank_hi'][r]) / 2 - start[r]) / 2), 0)
                  for r in RESOURCES},
               'favor': round(balance) if balance is not None else '',
               'villagers': w['civilians'], **{f'villagers_on_{r.lower()}': jobs[r] for r in RESOURCES},
               'fishing_ships': w['fishing_ships'],
               **{f'income_{r.lower()}': round(((w['income_lo'][r] + w['income_hi'][r]) / 2 + w['spent'][r]) / 2)
                  for r in RESOURCES},
               **{f'spent_{r.lower()}': round(w['spent'][r]) for r in RESOURCES},
               'army': army_size(replay, player, t),
               'military_rating': _blank(strength.get(t, {}).get('yours')),
               'team_military_rating': _blank(strength.get(t, {}).get('team'))}
        row.update({f'buildings: {name}': n for name, n in _standing(replay, player.id, t).items()})
        row.update({f'units created: {name}': n
                    for name, n in Counter(display_name(p) for when, p in trained if when <= t).items()})
        rows.append(row)
    return rows


def _blank(value):
    return '' if value is None else value


def minute_table(replay: Replay, match: dict | None = None) -> list[dict]:
    """Every player's rows, minute by minute (players interleaved within each minute)."""
    rows = [row for p in replay.players for row in _rows_for(replay, p, match)]
    return sorted(rows, key=lambda row: row['minute'])


def write_csv(rows: list[dict], path: Path) -> list[str]:
    """Write the rows with the union of their columns (building and unit columns sorted, missing ones 0); returns the
    columns."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if not rows:
        path.write_text('', encoding='utf-8-sig')
        return []
    fixed = [k for k in rows[0] if ':' not in k]
    extra = sorted({k for row in rows for k in row if ':' in k})
    columns = fixed + extra
    with path.open('w', newline='', encoding='utf-8-sig') as f:  # the BOM makes Excel read player names as UTF-8
        writer = csv.DictWriter(f, columns, restval=0)
        writer.writeheader()
        writer.writerows(rows)
    return columns


def minute_spreadsheet(game: GameRef) -> dict:
    """minute_report for a game, written to data/reports/ and cached there until its inputs change. It shares the
    digests' signature, since both come from the same analysis: bump DIGEST_VERSION when either changes."""
    path = data_dir() / 'reports' / f'{game.key.replace(":", "_")}_minutes.csv'
    cache = path.with_suffix('.json')
    if not path.exists():  # the spreadsheet was deleted: rebuild it
        cache.unlink(missing_ok=True)
    return cached_json(cache, digest_signature(game), lambda: minute_report(load_replay(game.replay), path, game.match))


def minute_report(replay: Replay, path: Path, match: dict | None = None) -> dict:
    rows = minute_table(replay, match)
    columns = write_csv(rows, path)
    notes = list(NOTES)
    lost = Counter(next(p.team for p in replay.players if p.id == x.owner) for x in battlefield_for(replay).losses
                   if x.confidence in ('gone', 'likely'))
    for team, razed in sorted(razed_by_enemies(replay).items()):
        if razed > lost[team]:
            notes.append(f'Team {team}: its enemies razed {razed} buildings (from {AOMSTATS}), but the orders place only '
                         f'{lost[team]}: the other {razed - lost[team]} still count as standing.')
    return {'file': str(path), 'rows': len(rows), 'minutes': max((row['minute'] for row in rows), default=0),
            'columns': columns, 'notes': notes}
