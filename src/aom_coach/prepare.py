"""Prepare the newest games ahead of time: every player's digest and the minute spreadsheet, so the tools read them from
the cache. One game per worker process: games are independent, while a game's digests share the analysis on its
loaded replay, so they stay together. Workers only write that game's own cache files.
"""
from __future__ import annotations

import logging
import os
from concurrent.futures import ProcessPoolExecutor

from .digest import cache_path, digest_signature, get_digest, own_digest
from .library import GameRef, all_games
from .minutes import minute_spreadsheet
from .replay import load_replay
from .report import read_cache

log = logging.getLogger(__name__)
PREPARE_GAMES = 20                               # newest games with replays to keep prepared
WORKERS = max(1, (os.cpu_count() or 2) // 2)     # leave half the cores for the rest of the machine


def prepare_game(game: GameRef) -> dict:
    """Every player's digest and the minute spreadsheet for one game, built where the cache is not current. Returns
    what is ready."""
    signature = digest_signature(game)
    built = int(read_cache(cache_path(game), signature) is None)
    yours = own_digest(game)
    names = [p.name for p in load_replay(game.replay).players]
    others = [name for name in names if name != yours.get('player')]  # your own digest is cached under the game alone
    built += sum(read_cache(cache_path(game, name), signature) is None for name in others)
    for name in others:
        get_digest(game, name)
    sheet = minute_spreadsheet(game)
    info = yours['game']
    return {'game': game.key, 'played_at': info['played_at'], 'map': info['map'], 'result': info['result'],
            'players': names, 'spreadsheet': sheet['file'], 'digests_built': built}


def prepare(limit: int = PREPARE_GAMES) -> list[dict]:
    """Prepare the newest `limit` games with replays in parallel. Returns one row per game: what is ready, or its error."""
    games = [g for g in all_games() if g.replay][:limit]  # listed here: listing can write data/replay_meta.json
    if not games:
        return []
    with ProcessPoolExecutor(min(len(games), WORKERS)) as pool:
        futures = [(game, pool.submit(prepare_game, game)) for game in games]
        rows = []
        for game, future in futures:
            try:
                rows.append(future.result())
            except Exception as e:  # one game's problem must not stop the others
                log.warning('preparing %s failed: %s', game.key, e)
                rows.append({'game': game.key, 'error': str(e)})
    return rows
