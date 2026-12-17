"""Command-line entry point: `aom-coach <command> ...` (or `python -m aom_coach`)."""
from __future__ import annotations

import argparse
import logging
import sys
from datetime import datetime
from pathlib import Path

from . import sync
from .analysis import detect_outcome, fmt_time, save_result, summarize_player
from .aomstats import CREDIT, MatchStore
from .archive import archive_replays, default_archive_dir, default_source_dirs
from .config import Config, data_dir
from .library import LADDERS
from .replay import Replay


def _setup_logging(quiet: bool) -> None:
    data_dir().mkdir(parents=True, exist_ok=True)
    handlers = [logging.FileHandler(data_dir() / 'sync.log', encoding='utf-8')]
    if not quiet:
        handlers.append(logging.StreamHandler())
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s', handlers=handlers)


def _print_matches() -> None:
    cfg = Config.load()
    store = MatchStore.load()
    for m in sorted(store.matches.values(), key=lambda m: -m['completiontime']):
        me = next((p for p in m['players'] if p['profile_id'] == cfg.profile_id), None)
        if me is None:
            continue
        c = me.get('counters') or {}
        when = datetime.fromtimestamp(m['completiontime'])
        replay = sync.linked_replay(m['match_id'])
        src = ('local' if replay and replay.parent == default_archive_dir() else 'aomstats') if replay else '-'
        elo = f'{me["old_elo"]}->{me["elo"]}' if me.get('old_elo') else ''
        print(f'{m["match_id"]}  {when:%Y-%m-%d %H:%M}  {LADDERS.get(m["leaderboard_id"], m["leaderboard_id"]):<4} '
              f'{m["mapname"].removeprefix("rm_"):<16} {me["god"]:<12} {"WIN " if me["win"] else "LOSS"} '
              f'{elo:<10} {fmt_time(m["duration"]):>6}  score {c.get("score_Total", "?"):>6} '
              f'kills {c.get("stat_UnitsKilled", "?"):>4} lost {c.get("stat_UnitsLost", "?"):>4}  replay: {src}')
    print(CREDIT)


def _print_summary(replay: Replay) -> None:
    out = detect_outcome(replay)
    st = replay.stats
    print(f'=== {replay.path.name}')
    print(f'    map {replay.map_name}  mode {replay.game_mode}  length {fmt_time(replay.duration_seconds)}  '
          f'build {replay.build}  parsed {st.coverage:.1%} of command turns')
    if out.you_won is not None:
        names = ', '.join(replay.player(i).name for i in out.winners) or 'not determined'
        print(f'    result: {"WIN" if out.you_won else "LOSS"} (from {out.method}; winners: {names})')
    else:
        print(f'    result: unknown ({out.note})')
    for pid, secs in out.eliminated:
        print(f'    resigned: P{pid} {replay.player(pid).name} @ {fmt_time(secs)}')
    for p in replay.players:
        s = summarize_player(replay, p.id)
        kind = 'you' if p is replay.me else 'human' if p.is_human else f'AI:{p.ai_personality}'
        print(f'  P{p.id} team {p.team} {p.name:<30} {p.civ:<16} {kind:<16} '
              f'cmds {s.commands:5d} ({s.commands_per_minute:5.1f}/min)')
        if s.age_ups:
            print('      ages: ' + ', '.join(f'{t} {fmt_time(sec)}' for sec, _n, t in s.age_ups)
                  + '   (' + ', '.join(n for _s, n, _t in s.age_ups) + ')')
        cats = ', '.join(f'{k} {v}' for k, v in s.trained_by_category.most_common())
        print(f'      queued: {cats or "-"}   buildings: {sum(s.buildings.values())}   '
              f'techs: {len(s.techs)}   autoqueue: {len(s.autoqueued)}')
        top = ', '.join(f'{n} x{c}' for n, c in s.trained.most_common(6))
        if top:
            print(f'      top units: {top}')
    print()


def _print_commands(replay: Replay, player: int | None, ctype: str | None, limit: int) -> None:
    shown = 0
    for c in replay.commands:
        if player is not None and c.player != player:
            continue
        if ctype and c.type_name != ctype:
            continue
        what = replay.describe(c)
        print(f'{fmt_time(c.seconds):>6}  P{c.player}  {c.type_name:<16} {what:<28} units={len(c.units)}')
        shown += 1
        if shown >= limit:
            break


def _print_games(files: list[Path]) -> None:
    for f in files:
        r = Replay(f)
        out = detect_outcome(r)
        result = {True: 'WIN', False: 'LOSS', None: '?'}[out.you_won]
        print(f'{r.file_hash}  {f.name[:15]}  {r.map_name:<16} {r.game_mode:<10} '
              f'{fmt_time(r.duration_seconds):>6}  {result:<4}')
        for team in sorted({p.team for p in r.players}):
            members = ', '.join(f'{p.name} ({p.civ}{", you" if p is r.me else ""})'
                                for p in r.players if p.team == team)
            print(f'{"":14}team {team}: {members}')


def _resolve(target: str) -> Path:
    """A replay path, or an archived replay's hash (or hash prefix)."""
    path = Path(target)
    if path.exists():
        return path
    matches = [f for f in default_archive_dir().glob('*.mythrec') if f.stem.rsplit('_', 1)[-1].startswith(target)]
    if len(matches) != 1:
        raise SystemExit(f'{target!r}: expected one archived replay, found {len(matches)}')
    return matches[0]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog='aom-coach', description=__doc__)
    sub = ap.add_subparsers(dest='cmd', required=True)

    p = sub.add_parser('games', help='list archived (or given) replays with players and results')
    p.add_argument('files', nargs='*', type=Path)

    p = sub.add_parser('label', help='record whether you won a game the replay cannot decide')
    p.add_argument('replay', help='replay path or archive hash (prefix)')
    p.add_argument('result', choices=['win', 'loss'])

    p = sub.add_parser('summary', help='summarize one or more replays')
    p.add_argument('files', nargs='+', type=Path)

    p = sub.add_parser('commands', help='list decoded commands from a replay')
    p.add_argument('file', type=Path)
    p.add_argument('--player', type=int)
    p.add_argument('--type', help='e.g. research, train, build, resign, unknown_25')
    p.add_argument('--limit', type=int, default=200)

    p = sub.add_parser('archive', help='copy new replays into the archive folder')
    p.add_argument('--src', type=Path, action='append', help='replay folder (default: game folders)')
    p.add_argument('--dest', type=Path, help=f'archive folder (default: {default_archive_dir()})')
    p.add_argument('--include-ai', action='store_true', help='also archive games against only AI')

    p = sub.add_parser('config', help='show or set your profile id / player name')
    p.add_argument('--profile-id', type=int)
    p.add_argument('--name')

    p = sub.add_parser('sync', help='archive replays, pull aomstats data, link replays to matches')
    p.add_argument('--force', action='store_true', help='run network steps now even if done recently')
    p.add_argument('--weeks', type=int, default=4, help='weekly aomstats data files to keep current')
    p.add_argument('--quiet', action='store_true', help='log to data/sync.log only (for scheduled runs)')

    sub.add_parser('matches', help='list your ranked matches from aomstats with stats and replay status')

    args = ap.parse_args(argv)
    if args.cmd == 'config':
        cfg = Config.load()
        if args.profile_id is not None:
            cfg.profile_id = args.profile_id
        if args.name is not None:
            cfg.player_name = args.name
        cfg.save()
        print(cfg)
    elif args.cmd == 'sync':
        _setup_logging(args.quiet)
        summary = sync.run(force_network=args.force, weeks=args.weeks)
        if not args.quiet:
            for k, v in summary.items():
                print(f'{k}: {v}')
    elif args.cmd == 'matches':
        _print_matches()
    elif args.cmd == 'games':
        _print_games(args.files or sorted(default_archive_dir().glob('*.mythrec')))
    elif args.cmd == 'label':
        r = Replay(_resolve(args.replay))
        save_result(r, args.result)
        print(f'{r.path.name}: recorded {args.result} for {r.me.name if r.me else "recorder"}')
    elif args.cmd == 'summary':
        for f in args.files:
            _print_summary(Replay(f))
    elif args.cmd == 'commands':
        _print_commands(Replay(args.file), args.player, args.type, args.limit)
    elif args.cmd == 'archive':
        sources = args.src or default_source_dirs()
        created = archive_replays(sources, args.dest, include_ai=args.include_ai)
        print(f'archived {len(created)} new replay(s) from {", ".join(map(str, sources))}')
        for f in created:
            print(f'  {f.name}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
