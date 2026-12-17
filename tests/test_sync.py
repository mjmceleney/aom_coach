"""aomstats match storage and replay linking (no network access)."""
from __future__ import annotations

import gzip
import json
import time
import urllib.error
from types import SimpleNamespace

import pytest

from aom_coach import Replay, aomstats, sync
from aom_coach.archive import default_archive_dir


def _row(profile_id, alias, **kw):
    base = dict(match_id=100001, leaderboard_id=2, mapname='rm_marsh', duration=1489, patch='19.17020',
                startgametime=1700000000, completiontime=1700001500, profile_id=profile_id, alias=alias,
                replay_file=None, counters='{"score_Total": 39251, "stat_UnitsKilled": 97}')
    return {**base, **kw}


def _any_long_replay():
    """First archived replay with >10m duration."""
    for f in sorted(default_archive_dir().glob('*.mythrec')):
        r = Replay(f)
        if r.duration_seconds > 600:
            return r
    pytest.skip('no replay >10m archived')


def _players(replay):
    """(profile id, name) of each player in an archived replay."""
    return [(p.profile_id or (900000 + p.id), p.name) for p in replay.players if p.id]


def test_store_merges_player_rows_and_parses_counters():
    store = aomstats.MatchStore()
    assert store.add_rows([_row(1, 'a'), _row(2, 'b', replay_file='x.mythrec.gz')]) == 1
    assert store.add_rows([_row(1, 'a')]) == 0  # duplicate row ignored
    m = store.matches['100001']
    assert len(m['players']) == 2 and m['replay_file'] == 'x.mythrec.gz'
    assert m['players'][0]['counters']['score_Total'] == 39251


@pytest.fixture
def isolated_links(tmp_path, monkeypatch):
    monkeypatch.setattr(sync, 'links_path', lambda: tmp_path / 'links.json')
    monkeypatch.setattr(aomstats, 'stats_dir', lambda: tmp_path)
    return tmp_path


def test_link_local_replay_to_match(isolated_links):
    r = _any_long_replay()
    players = _players(r)
    mtime = int(r.path.stat().st_mtime)
    mapname = f'rm_{r.map_name.replace("-", "_")}'
    store = aomstats.MatchStore()
    store.add_rows([_row(*players[0], mapname=mapname, duration=int(r.duration_seconds), completiontime=mtime),
                    _row(*players[1], mapname=mapname, duration=int(r.duration_seconds), completiontime=mtime)])
    # a decoy: same map, different time
    store.add_rows([_row(9, 'someone', match_id=1, mapname=mapname, completiontime=mtime - 7200)])
    assert sync.link_replays(store) == 1
    assert json.loads((isolated_links / 'links.json').read_text())[r.path.name] == 100001


def test_no_link_when_names_disagree(isolated_links):
    _any_long_replay()
    store = aomstats.MatchStore()
    store.add_rows([_row(1, 'not in this game')])
    assert sync.link_replays(store) == 0


def test_link_by_profile_id_after_a_name_change(isolated_links, monkeypatch):
    r = _any_long_replay()
    orig_read_setup = sync.read_setup

    def setup_with_ids(snapshot):
        s = orig_read_setup(snapshot)
        for p in s.players:
            if p.id and p.profile_id is None:
                p.profile_id = 900000 + p.id
        return s

    monkeypatch.setattr(sync, 'read_setup', setup_with_ids)
    store = aomstats.MatchStore()  # aomstats has a newer name; the replay's lobby settings hold the same profile id
    profile_id, name = _players(r)[0]
    mtime = int(r.path.stat().st_mtime)
    mapname = f'rm_{r.map_name.replace("-", "_")}'
    store.add_rows([_row(profile_id, 'a new name', mapname=mapname, duration=int(r.duration_seconds), completiontime=mtime)])
    assert sync.link_replays(store) == 1
    store = aomstats.MatchStore()
    store.add_rows([_row(1, name, mapname=mapname, duration=int(r.duration_seconds), completiontime=mtime)])  # the right name, but a profile id not in the game
    sync.links_path().unlink()
    assert sync.link_replays(store) == 0


def test_link_when_the_match_ran_longer_than_its_replay(isolated_links):
    r = _any_long_replay()
    store = aomstats.MatchStore()  # this match's duration is 148 s more than the replay's length
    mapname = f'rm_{r.map_name.replace("-", "_")}'
    store.add_rows([_row(*_players(r)[0], match_id=100002, mapname=mapname, duration=int(r.duration_seconds) + 148,
                         completiontime=int(r.path.stat().st_mtime) + 119)])
    sync.link_replays(store)
    assert json.loads((isolated_links / 'links.json').read_text())[r.path.name] == 100002


def test_one_unavailable_replay_does_not_stop_the_other_downloads(isolated_links, monkeypatch):
    store = aomstats.MatchStore()
    store.add_rows([_row(1, 'a', match_id=1, completiontime=200, replay_file='gone.mythrec.gz'),
                    _row(1, 'a', match_id=2, completiontime=100, replay_file='there.mythrec.gz')])

    def download(match):
        if match['match_id'] == 1:
            raise urllib.error.HTTPError('url', 404, 'Not Found', {}, None)
        return isolated_links / 'there.mythrec'
    monkeypatch.setattr(aomstats, 'download_replay', download)
    assert sync.download_missing_replays(store) == ['there.mythrec']


def test_linking_reads_each_replay_once(isolated_links, monkeypatch):
    r = _any_long_replay()
    players = _players(r)
    mtime = int(r.path.stat().st_mtime)
    mapname = f'rm_{r.map_name.replace("-", "_")}'
    store = aomstats.MatchStore()
    store.add_rows([_row(1, 'not in this game', match_id=1)])
    sync.link_replays(store)
    facts = json.loads((isolated_links / 'replay_facts.json').read_text())
    assert facts[r.path.name]['map'] == r.map_name and facts[r.path.name]['duration'] > 600
    assert players[0][1].lower() in facts[r.path.name]['names']

    def read_again(path):
        raise AssertionError(f'{path.name} was read a second time')
    monkeypatch.setattr(sync, 'read_mythrec', read_again)
    assert sync.link_replays(store) == 0
    store.add_rows([_row(*players[0], mapname=mapname, duration=int(r.duration_seconds), completiontime=mtime),
                    _row(*players[1], mapname=mapname, duration=int(r.duration_seconds), completiontime=mtime)])
    assert sync.link_replays(store) == 1  # linked from the kept facts once its match is known


def _leaderboard(tmp_path, profile_ids, fetched):
    with gzip.open(tmp_path / 'leaderboard_dump.csv.gz', 'wt', encoding='utf-8') as f:
        f.write('profile_id,alias\n' + ''.join(f'{p},name{p}\n' for p in profile_ids))
    (tmp_path / 'manifest.json').write_text(json.dumps({'leaderboard_dump.csv.gz': {'checksum': 'lb', 'fetched': fetched}}))


def _stored(tmp_path, rows):
    store = aomstats.MatchStore()
    store.add_rows(rows)
    store.save()
    return {r['profile_id']: r for r in aomstats.MatchStore.load().matches['100001']['players']}


def test_loading_removes_players_not_on_the_leaderboard(tmp_path, monkeypatch):
    monkeypatch.setattr(aomstats, 'stats_dir', lambda: tmp_path)
    _leaderboard(tmp_path, [1, 3], time.time())
    rows = _stored(tmp_path, [_row(1, 'listed', clan_name='clan'), _row(2, 'left', clan_name='clan'),
                              _row(3, 'hidden', tombstoned=True)])
    assert rows[1]['alias'] == 'listed' and rows[1]['clan_name'] == 'clan'
    assert rows[2]['alias'] is None and rows[2]['clan_name'] is None and rows[2]['counters']['score_Total'] == 39251
    assert rows[3]['alias'] is None
    on_disk = json.loads((tmp_path / 'matches.json').read_text())['100001']['players']
    assert [r['alias'] for r in on_disk] == ['listed', None, None]  # removed from the file, not just from this copy


def test_an_old_leaderboard_snapshot_removes_every_name(tmp_path, monkeypatch):
    monkeypatch.setattr(aomstats, 'stats_dir', lambda: tmp_path)
    _leaderboard(tmp_path, [1], time.time() - 31 * 86400)
    assert _stored(tmp_path, [_row(1, 'listed')])[1]['alias'] is None


def test_one_blocked_aomstats_address_does_not_stop_the_others(tmp_path, monkeypatch):
    monkeypatch.setattr(sync, '_state_path', lambda: tmp_path / 'sync_state.json')
    monkeypatch.setattr(sync, 'links_path', lambda: tmp_path / 'links.json')
    monkeypatch.setattr(aomstats, 'stats_dir', lambda: tmp_path)
    monkeypatch.setattr(sync, 'archive_replays', lambda: [])
    monkeypatch.setattr(sync, 'Config', SimpleNamespace(load=lambda: SimpleNamespace(profile_id=1)))
    monkeypatch.setattr(sync, 'default_archive_dir', lambda: tmp_path)

    def blocked(*args, **kwargs):
        raise ValueError('Expecting value: line 1 column 1')  # an HTML page where JSON was expected
    monkeypatch.setattr(aomstats, 'fetch_profile_matches', blocked)
    monkeypatch.setattr(aomstats, 'sync_dumps', lambda weeks: [tmp_path / 'week.csv.gz'])
    monkeypatch.setattr('aom_coach.prepare.prepare', lambda: [])
    summary = sync.run(force_network=True)
    assert summary['dumps'] == ['week.csv.gz'] and summary['downloaded_replays'] == []
    assert set(summary['network_errors']) == {'new_matches'}
    assert 'last_network' not in json.loads((tmp_path / 'sync_state.json').read_text())  # retried next run


def test_old_weekly_files_are_removed(tmp_path, monkeypatch):
    monkeypatch.setattr(aomstats, 'stats_dir', lambda: tmp_path)
    monkeypatch.setattr(aomstats, 'KEEP_WEEKLY_FILES', 2)
    weeks = [f'2026-10-{day:02d}_2026-10-{day + 6:02d}.csv.gz' for day in (4, 11, 18)]
    for name in weeks[:2]:
        (tmp_path / name).write_bytes(b'old')
    (tmp_path / 'leaderboard_dump.csv.gz').write_bytes(b'leaderboard')
    manifest = {name: {'checksum': name, 'fetched': 0} for name in weeks[:2]} | \
        {'leaderboard_dump.csv.gz': {'checksum': 'lb', 'fetched': 9e12}}
    (tmp_path / 'manifest.json').write_text(json.dumps(manifest))
    listing = {'weekly_matches': [{'url': f'https://x/{name}', 'checksum': name, 'start_timestamp': i} for i, name in enumerate(weeks)],
               'leaderboard': {'url': 'https://x/leaderboard_dump.csv.gz', 'checksum': 'lb'}}
    monkeypatch.setattr(aomstats, '_request', lambda url, timeout=None: json.dumps(listing).encode() if url == '/api/db_dumps' else b'new')
    fetched = aomstats.sync_dumps()
    assert [f.name for f in fetched] == [weeks[2]]
    assert sorted(f.name for f in tmp_path.glob('20*.csv.gz')) == weeks[1:]  # the oldest went, the leaderboard stayed
    kept = json.loads((tmp_path / 'manifest.json').read_text())
    assert set(kept) == {*weeks[1:], 'leaderboard_dump.csv.gz'} and (tmp_path / 'leaderboard_dump.csv.gz').exists()
