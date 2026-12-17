"""Keep the local data up to date: archive replays, pull aomstats data, link the two.

Designed to run unattended (scheduled task); network steps run at most every few hours.
"""
from __future__ import annotations

import gzip
import json
import logging
import time
import urllib.error
import zlib
from datetime import datetime
from pathlib import Path

from . import aomstats
from .archive import archive_replays, default_archive_dir
from .config import Config, data_dir
from .container import ReplayFormatError, read_mythrec
from .snapshot import read_setup

log = logging.getLogger(__name__)
NETWORK_INTERVAL = 6 * 3600
DUMP_INTERVAL = 24 * 3600
MAX_REPLAY_DOWNLOADS = 10      # tried per run
LINK_TIME_TOLERANCE = 15 * 60  # replay file time vs match completion time (s)
LINK_DURATION_TOLERANCE = 300  # (s): in 9 games the match ran 19 to 148 s longer than its replay


def _state_path() -> Path:
    return data_dir() / 'sync_state.json'


def links_path() -> Path:
    return data_dir() / 'links.json'


def load_links() -> dict[str, int]:
    """Replay file name -> aomstats match id."""
    p = links_path()
    return json.loads(p.read_text()) if p.exists() else {}


def _replay_facts(f: Path, facts: dict) -> dict | None:
    """What linking needs from a replay: its map, length, player names and profile ids (multiplayer games only). Reading
    them means decompressing the whole file, so they are kept in `facts` by file name (archived replays never change).
    None if it cannot be read."""
    if f.name not in facts or (facts[f.name] is not None and 'profile_ids' not in facts[f.name]):
        try:
            raw = read_mythrec(f)
            setup = read_setup(raw.snapshot)
            facts[f.name] = {'map': setup.map_name, 'duration': raw.turn_count_hint * 0.05,
                             'names': sorted(p.name.lower() for p in setup.players),
                             'profile_ids': sorted(p.profile_id for p in setup.players if p.profile_id)}
        except ReplayFormatError:
            facts[f.name] = None
    return facts[f.name]


def _same_players(match: dict, replay: dict) -> bool:
    """Every player aomstats lists is in the replay: by profile id, or by name for a replay without them."""
    if replay['profile_ids']:
        return all(int(p['profile_id']) in replay['profile_ids'] for p in match['players'])
    aliases = [p['alias'].lower() for p in match['players'] if p.get('alias')]
    return bool(aliases) and all(a in replay['names'] for a in aliases)


def link_replays(store: aomstats.MatchStore) -> int:
    """Match local and downloaded replays to aomstats matches by map, end time, duration and players: their profile ids
    where the replay has them, otherwise their names."""
    links = load_links()
    facts_path = links_path().with_name('replay_facts.json')
    facts = json.loads(facts_path.read_text()) if facts_path.exists() else {}
    by_file = {m['replay_file'].removesuffix('.gz'): int(k) for k, m in store.matches.items() if m['replay_file']}
    new = 0
    files = list(default_archive_dir().glob('*.mythrec')) + list((aomstats.stats_dir() / 'replays').glob('*.mythrec'))
    for f in files:
        if f.name in links:
            continue
        if f.name in by_file:
            links[f.name] = by_file[f.name]
            new += 1
            continue
        if (replay := _replay_facts(f, facts)) is None:
            continue
        ended = f.stat().st_mtime
        for k, m in store.matches.items():
            if (m['mapname'] == f'rm_{replay["map"]}'
                    and abs(m['completiontime'] - ended) < LINK_TIME_TOLERANCE
                    and abs(m['duration'] - replay['duration']) < LINK_DURATION_TOLERANCE
                    and _same_players(m, replay)):
                links[f.name] = int(k)
                new += 1
                break
    links_path().write_text(json.dumps(links, indent=1))
    facts_path.write_text(json.dumps(facts, indent=1))
    return new


def linked_replay(match_id: int) -> Path | None:
    for name, mid in load_links().items():
        if mid == match_id:
            for d in (default_archive_dir(), aomstats.stats_dir() / 'replays'):
                if (d / name).exists():
                    return d / name
    return None


def download_missing_replays(store: aomstats.MatchStore) -> list[str]:
    """Fetch replays aomstats has for matches with none here, newest first. Returns the new file names."""
    downloads, tries = [], 0
    for m in sorted(store.matches.values(), key=lambda m: -m['completiontime']):
        if tries >= MAX_REPLAY_DOWNLOADS:
            break
        if m['replay_file'] and linked_replay(m['match_id']) is None:
            tries += 1
            try:
                p = aomstats.download_replay(m)
            except (urllib.error.HTTPError, gzip.BadGzipFile, EOFError, zlib.error) as e:  # this replay only: the others may be fine
                log.warning('replay of match %s not downloaded: %s', m['match_id'], e)
                continue
            if p:
                downloads.append(p.name)
    return downloads


def _network_step(summary: dict, step: str, action) -> bool:
    """One aomstats step, kept apart from the others: the site may block or change one address and not the rest."""
    try:
        summary[step] = action()
        return True
    except (OSError, ValueError) as e:  # network trouble, or a reply that is no longer the JSON expected
        log.warning('%s failed: %s', step, e)
        summary.setdefault('network_errors', {})[step] = str(e)
        return False


def run(force_network: bool = False, weeks: int = 4) -> dict:
    """One sync pass. Returns a summary of what changed."""
    summary = {'archived': [str(p.name) for p in archive_replays()]}
    state = json.loads(_state_path().read_text()) if _state_path().exists() else {}
    cfg = Config.load()
    now = time.time()
    store = aomstats.MatchStore.load()
    if cfg.profile_id and (force_network or now - state.get('last_network', 0) > NETWORK_INTERVAL):
        ok = _network_step(summary, 'new_matches', lambda: sum(
            aomstats.fetch_profile_matches(cfg.profile_id, leaderboard=lb, store=store)
            for lb in aomstats.RANKED_LEADERBOARDS))
        if force_network or now - state.get('last_dumps', 0) > DUMP_INTERVAL:
            if _network_step(summary, 'dumps', lambda: [p.name for p in aomstats.sync_dumps(weeks)]):
                state['last_dumps'] = now
            else:
                ok = False
        store = aomstats.MatchStore.load()  # after the dumps: a new leaderboard snapshot may remove names
        summary['linked'] = link_replays(store)
        ok = _network_step(summary, 'downloaded_replays', lambda: download_missing_replays(store)) and ok
        if ok:  # otherwise try again next run
            state['last_network'] = now
    summary['linked'] = summary.get('linked', 0) + link_replays(store)
    try:
        from .prepare import prepare  # imported here: it needs library, which imports this module
        summary['prepared'] = prepare()
    except Exception as e:  # a digest problem must not stop replays being archived
        log.warning('preparing games failed: %s', e)
        summary['prepare_error'] = str(e)
    state['last_run'] = now
    _state_path().write_text(json.dumps(state, indent=1))
    prepared = summary.get('prepared', [])  # logged as counts: failures are logged by game as they happen
    log.info('sync %s: %s', datetime.now().isoformat(timespec='seconds'),
             summary | {'prepared': len(prepared), 'digests_built': sum(row.get('digests_built', 0) for row in prepared)})
    return summary
