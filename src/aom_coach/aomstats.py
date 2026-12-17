"""Polite client for aomstats.io data.

Respects https://aomstats.io/terms:
  * weekly data files are downloaded once and re-downloaded only when their checksum changes;
  * no bulk page scraping: only the JSON endpoint behind a single profile's match list,
    and replay files for that profile's matches, with a delay between requests;
  * the leaderboard snapshot is refreshed at least every 30 days, and stored names and profile
    details of players no longer on it are removed (all of them, if the snapshot is older than that);
  * data shown from aomstats carries CREDIT.
"""
from __future__ import annotations

import csv
import functools
import gzip
import json
import logging
import time
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

from .config import data_dir

BASE = 'https://aomstats.io'
USER_AGENT = 'aom-coach/0.1 (+https://github.com/mjmceleney/aom_coach; replay analysis MCP server)'
REQUEST_DELAY = 2.0          # seconds between requests
LEADERBOARD_MAX_AGE = 7 * 86400
LEADERBOARD_TRUSTED_AGE = 30 * 86400  # terms: older than this, the snapshot no longer says who may be named
PROFILE_DETAILS = ('alias', 'clan_id', 'clan_name', 'one_trick_god', 'twitch_vod_url')
CREDIT = 'Data from aomstats.io (https://aomstats.io)'
KEEP_WEEKLY_FILES = 8        # weekly match files kept on disk: about two months of everyone's ranked games
RANKED_LEADERBOARDS = (1, 2)  # 1v1 supremacy, team supremacy
log = logging.getLogger(__name__)
_last_request = 0.0


def _request(url: str, data: bytes | None = None, timeout: int = 120) -> bytes:
    global _last_request
    wait = REQUEST_DELAY - (time.monotonic() - _last_request)
    if wait > 0:
        time.sleep(wait)
    headers = {'User-Agent': USER_AGENT}
    if data is not None:
        headers['Content-Type'] = 'application/json'
    req = urllib.request.Request(url if url.startswith('http') else BASE + url, data=data, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read()
    finally:
        _last_request = time.monotonic()


def stats_dir() -> Path:
    d = data_dir() / 'aomstats'
    d.mkdir(parents=True, exist_ok=True)
    return d


def _load_json(path: Path, default):
    return json.loads(path.read_text(encoding='utf-8')) if path.exists() else default


def _save_json(path: Path, obj) -> None:
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps(obj, indent=1, ensure_ascii=False), encoding='utf-8')
    tmp.replace(path)


# --- weekly data files -------------------------------------------------------

def sync_dumps(weeks: int = 4) -> list[Path]:
    """Download the newest `weeks` weekly match files and refresh the leaderboard snapshot. Only the newest
    KEEP_WEEKLY_FILES weekly files are kept: benchmarks read every one on disk, at about 30 MB each."""
    d = stats_dir()
    manifest_path = d / 'manifest.json'
    manifest = _load_json(manifest_path, {})
    listing = json.loads(_request('/api/db_dumps'))
    fetched = []
    entries = sorted(listing['weekly_matches'], key=lambda e: e['start_timestamp'], reverse=True)[:weeks]
    lb = listing['leaderboard']
    lb_age = time.time() - manifest.get('leaderboard_dump.csv.gz', {}).get('fetched', 0)
    if lb_age > LEADERBOARD_MAX_AGE:
        entries.append({**lb, 'url': lb['url']})
    for e in entries:
        name = e['url'].rsplit('/', 1)[-1]
        if manifest.get(name, {}).get('checksum') == e['checksum'] and (d / name).exists():
            manifest[name]['fetched'] = time.time()
            _save_json(manifest_path, manifest)
            continue
        log.info('downloading %s', name)
        (d / name).write_bytes(_request(e['url'], timeout=600))
        manifest[name] = {'checksum': e['checksum'], 'fetched': time.time()}
        _save_json(manifest_path, manifest)
        fetched.append(d / name)
    for old in sorted(d.glob('20*.csv.gz'))[:-KEEP_WEEKLY_FILES]:  # named by date, so the oldest come first
        log.info('removing %s', old.name)
        old.unlink()
        manifest.pop(old.name, None)
    _save_json(manifest_path, manifest)
    return fetched


def listed_profiles() -> set[int]:
    """Profile ids on the leaderboard snapshot, or none if it is missing or older than the terms allow."""
    fetched = _load_json(stats_dir() / 'manifest.json', {}).get('leaderboard_dump.csv.gz', {}).get('fetched', 0)
    path = stats_dir() / 'leaderboard_dump.csv.gz'
    if time.time() - fetched > LEADERBOARD_TRUSTED_AGE or not path.exists():
        return set()
    return _profiles_in(path, path.stat().st_mtime_ns)


@functools.cache
def _profiles_in(leaderboard: Path, _mtime_ns: int) -> set[int]:  # mtime: a new snapshot is read again
    with gzip.open(leaderboard, 'rt', encoding='utf-8', newline='') as f:
        return {int(r['profile_id']) for r in csv.DictReader(f)}


# --- one profile's matches ----------------------------------------------------

@dataclass
class MatchStore:
    """Matches of the configured profile, keyed by match id (players = one row each)."""
    matches: dict[str, dict] = field(default_factory=dict)

    @staticmethod
    def path() -> Path:
        return stats_dir() / 'matches.json'

    @classmethod
    def load(cls) -> 'MatchStore':
        """The stored matches, with the names and profile details the terms no longer allow removed first."""
        store = cls(_load_json(cls.path(), {}))
        if store.remove_unlisted_players():
            store.save()
        return store

    def remove_unlisted_players(self) -> bool:
        """Terms: drop the names and profile details of players not on a current leaderboard snapshot, or hidden."""
        rows = [r for m in self.matches.values() for r in m['players'] if any(r.get(k) for k in PROFILE_DETAILS)]
        if not rows:
            return False
        listed = listed_profiles()
        changed = False
        for r in rows:
            if r['profile_id'] not in listed or r.get('tombstoned'):
                r.update(dict.fromkeys(PROFILE_DETAILS))
                changed = True
        return changed

    def save(self) -> None:
        _save_json(self.path(), self.matches)

    def add_rows(self, rows: list[dict]) -> int:
        new = 0
        for r in rows:
            key = str(r['match_id'])
            m = self.matches.setdefault(key, {
                'match_id': r['match_id'], 'leaderboard_id': r['leaderboard_id'], 'mapname': r['mapname'],
                'duration': r['duration'], 'patch': r['patch'], 'startgametime': r['startgametime'],
                'completiontime': r['completiontime'], 'replay_file': None, 'players': []})
            new += not m['players']
            if r.get('replay_file'):
                m['replay_file'] = r['replay_file']
            if all(p['profile_id'] != r['profile_id'] for p in m['players']):
                if isinstance(r.get('counters'), str) and r['counters'].startswith('{'):
                    r = {**r, 'counters': json.loads(r['counters'])}
                m['players'].append(r)
        return new


def fetch_profile_matches(profile_id: int, leaderboard: int | None = None, max_pages: int = 20,
                          store: MatchStore | None = None) -> int:
    """Page through a profile's match list until reaching matches already stored."""
    store = store or MatchStore.load()
    before, total_new = None, 0
    for _ in range(max_pages):
        params = []
        if leaderboard is not None:
            params.append(f'leaderboard={leaderboard}')
        if before:
            params.append(f'before={before}')
        rows = json.loads(_request(f'/api/profile/{profile_id}/matches?' + '&'.join(params)))
        if not rows:
            break
        known = {k for k in store.matches if store.matches[k]['players']}
        page_ids = {str(r['match_id']) for r in rows}
        new = store.add_rows(rows)
        total_new += new
        if page_ids <= known or len(page_ids) < 10:
            break
        before = min(r['completiontime'] for r in rows)
    store.save()
    return total_new


def download_replay(match: dict) -> Path | None:
    """Fetch a match's replay from aomstats (as the site's download button does)."""
    name = match.get('replay_file')
    if not name:
        return None
    target = stats_dir() / 'replays' / name.removesuffix('.gz')
    if target.exists():
        return target
    target.parent.mkdir(parents=True, exist_ok=True)
    _request('/api/replays', data=json.dumps({'match_id': match['match_id']}).encode())  # download counter
    target.write_bytes(gzip.decompress(_request(f'/static/replays/{name}')))
    log.info('downloaded replay %s', target.name)
    return target
