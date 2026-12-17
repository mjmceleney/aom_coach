"""Find games across sources: aomstats matches, local replays and downloaded replays."""
from __future__ import annotations

import functools
import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from . import aomstats, sync
from .archive import default_archive_dir
from .config import Config, data_dir
from .gamedata import god_key
from .gametext import strings
from .replay import cached_on, load_replay

LADDERS = {0: 'unranked', 1: '1v1', 2: 'team'}
_NAME_DATE = re.compile(r'(\d{4})-(\d{2})-(\d{2})[-_](\d{2})-?(\d{2})(?:-(\d{2}))?(z)?', re.I)


def _date_in_name(stem: str) -> datetime | None:
    """A replay's date from its file name, since a copied file's own date says nothing: archive names are local time
    ('2026-10-13_2045_...'), and ones ending in z are UTC ('...-2026-09-02-22-55-29z-...')."""
    if not (m := _NAME_DATE.search(stem)):
        return None
    try:
        when = datetime(*(int(x) for x in m.groups(default='0')[:6]))
    except ValueError:
        return None
    return when.replace(tzinfo=timezone.utc).astimezone().replace(tzinfo=None) if m.group(7) else when


@dataclass
class GameRef:
    key: str                  # match id, or 'replay:<hash>' for unranked local games
    match: dict | None        # aomstats match (all players' rows), if ranked
    replay: Path | None       # replay file, if we have one

    @property
    def played_at(self) -> datetime:
        if self.match:
            return datetime.fromtimestamp(self.match['completiontime'])
        return _date_in_name(self.replay.stem) or datetime.fromtimestamp(self.replay.stat().st_mtime)

    @property
    def replay_hash(self) -> str | None:
        return self.replay.stem.rsplit('_', 1)[-1] if self.replay and self.replay.parent == default_archive_dir() else None


def _replay_files() -> list[Path]:
    return sorted(default_archive_dir().glob('*.mythrec')) + sorted((aomstats.stats_dir() / 'replays').glob('*.mythrec'))


def all_games(include_ai: bool = False) -> list[GameRef]:
    """Your ranked matches plus local replays of games with other humans, newest first."""
    store = aomstats.MatchStore.load()
    links = sync.load_links()
    by_match: dict[int, Path] = {}
    for f in _replay_files():
        if f.name in links:
            by_match.setdefault(links[f.name], f)
    cfg = Config.load()
    games = []
    for k, m in store.matches.items():
        if cfg.profile_id and all(p['profile_id'] != cfg.profile_id for p in m['players']):
            continue
        games.append(GameRef(k, m, by_match.get(int(k))))
    linked = set(by_match.values())
    unlinked = [f for f in default_archive_dir().glob('*.mythrec') if f not in linked and f.name not in links]
    if unlinked:
        meta_path = data_dir() / 'replay_meta.json'
        meta = json.loads(meta_path.read_text()) if not include_ai and meta_path.exists() else {}
        before = len(meta)
        for f in unlinked:
            if include_ai or _has_other_humans(f, meta):
                games.append(GameRef(f'replay:{f.stem.rsplit("_", 1)[-1]}', None, f))
        if not include_ai and len(meta) > before:
            meta_path.write_text(json.dumps(meta, indent=1))
    return sorted(games, key=lambda g: g.played_at, reverse=True)


def _has_other_humans(replay: Path, meta: dict | None = None) -> bool:
    """Whether anyone besides the recorder is human (cached in data/replay_meta.json)."""
    save = meta is None
    if save:
        path = data_dir() / 'replay_meta.json'
        meta = json.loads(path.read_text()) if path.exists() else {}
    if replay.name not in meta:
        from .container import ReplayFormatError, read_mythrec
        from .snapshot import read_setup
        try:
            players = read_setup(read_mythrec(replay).snapshot).players
        except (ReplayFormatError, ValueError, OSError):
            return False
        meta[replay.name] = {'other_humans': any(p.is_human for p in players if p.id != 0 and not p.is_recorder)}
        if save:
            path.write_text(json.dumps(meta, indent=1))
    return meta[replay.name]['other_humans']


def find_game(ref: str | int) -> GameRef | None:
    """Match id, replay hash (prefix), or replay file name/path."""
    ref = str(ref).strip()
    path = Path(ref)
    if path.suffix == '.mythrec' and path.exists():
        for g in all_games(include_ai=True):
            if g.replay and g.replay.resolve() == path.resolve():
                return g
        return GameRef(f'replay:{path.stem}', None, path)
    games = all_games(include_ai=True)
    for g in games:
        if g.key == ref or g.key == f'replay:{ref}' or (g.replay and g.replay.name == ref):
            return g
    prefix = ref.removeprefix('replay:')
    if not prefix:
        return None
    return next((g for g in games if g.replay_hash and g.replay_hash.startswith(prefix)), None)


@functools.cache
def latest_game_data():
    """Game data tables from the newest replay (current patch), or None without replays."""
    g = next((g for g in all_games(include_ai=True) if g.replay), None)
    return load_replay(g.replay).data if g else None


@functools.cache
def _god_names() -> dict[str, str]:
    data = latest_game_data()
    return data.god_names() if data else {}


def clear_game_data_cache() -> None:
    """Call after new replays arrive: they may carry a newer patch. Parsed replays go too, as they hold the player name
    from the config."""
    load_replay.cache_clear()
    latest_game_data.cache_clear()
    _god_names.cache_clear()
    strings.cache_clear()


def canonical_god(name: str | None) -> str | None:
    """One spelling per god across replays and aomstats ('Inari Ōkami', 'ares' -> 'InariOkami', 'Ares')."""
    if not name:
        return name
    return _god_names().get(god_key(name), name)


def postgame_stats(replay_hash: str | None) -> dict | None:
    """Transcribed post-game screen stats (data/postgame/<hash>/stats.json), if any."""
    if not replay_hash:
        return None
    p = data_dir() / 'postgame' / replay_hash / 'stats.json'
    return json.loads(p.read_text(encoding='utf-8')) if p.exists() else None


def match_counters(replay) -> dict[int, dict]:
    """Player id -> aomstats' end-of-game counters (stat_UnitsLost, stat_BuildingsRazed, ...) for the replay of a ranked
    game, matched by profile id; empty for unranked games. Kept on the replay, since it is read by several analyses."""
    def _build():
        match_id = sync.load_links().get(replay.path.name) if getattr(replay, 'path', None) else None
        match = aomstats.MatchStore.load().matches.get(str(match_id)) if match_id else None
        rows = {r['profile_id']: r.get('counters') or {} for r in match['players']} if match else {}
        return {p.id: rows[p.profile_id] for p in replay.players if rows and p.profile_id in rows}
    return cached_on(replay, 'match_counters', _build)
