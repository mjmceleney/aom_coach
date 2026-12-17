"""MCP server exposing AoM: Retold coaching data.

Run with:  .venv/Scripts/python -m aom_coach.mcp_server   (stdio transport)
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Literal

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

from . import battlefield, combat, digest, economy_review as eco_review, favor, gods, powers, stats, sync, techtree
from . import gathering, habits, mapdata, minutes, naval, trade as trade_mod
from . import play_style as style
from . import relics as relics_mod
from . import replay_benchmarks as replay_bench
from . import unit_choices as choices
from .analysis import fmt_time
from .archive import repo_root
from .coaching_guide import COACHING_GUIDE
from .config import Config, data_dir
from .gamedata import EFFECTS_HOW_TO_READ, GameData, Power, Proto, Tech, god_key
from .gamefiles import TERRAIN_HOW_TO_READ, terrain_effects
from .gametext import description, display_name
from .library import LADDERS, GameRef, all_games, canonical_god, clear_game_data_cache, find_game, latest_game_data
from .power_math import power_numbers
from .replay import Player, Replay, load_replay
from .report import CAVEATS, get_report

# Clients can cut these off (Claude Code at 4096 characters), so the rest lives in coaching_guide.py.
INSTRUCTIONS = """\
Coaching data for one Age of Mythology: Retold player ("you" in all results).

Before reviewing a game or giving advice, call coaching_guide() once: it has the suggested workflow, which tool
answers what, the areas of advisement every review must cover, and the user's own instructions, which override
these where they conflict. To review one game, then start with
game_digest(game).

Sources, and what each can and cannot tell you:
- Replays: every order each player gave, with timestamps (what they ORDERED, not what happened).
  No kills, losses or resources (economy_review estimates income and the bank). Auto-queued villagers are estimated from its clicks, reliable early and only the most it
  could have been later, since population cap and food are not visible. Units count as trained, and techs as researched, when
  their building's queue would have finished them: one thing at a time in the order clicked, so research holds up the
  units behind it and several buildings work in parallel. Greek heroes train alongside the queue, and pre-queued research
  jumps to the front (its time is the earliest possible, since it starts once affordable: treat a pre_queued est_reached_at
  as a lower bound, possibly minutes early). The population cap is not visible. military_production shows how much of the
  time the buildings were in use.
- aomstats (ranked games only): ratings, gods, minor gods, final score (economic/military/kills),
  units killed/lost, buildings razed, eAPM. Without it (unranked games, or the site unavailable) these are missing.
- Post-game screen stats (only when the player saved screenshots): resources gathered, villagers killed,
  real age-up times, god powers used.
coaching_guide() lists what each source can and cannot show, and a digest's game.sources says which a game has;
respect them and say how confident each claim is.

Before writing anything for the players, follow "Writing for the players" in coaching_guide(): how to name players,
the game's words, crediting aomstats, and advice a player can use live.
"""

server = MCPServer('aom-coach', instructions=INSTRUCTIONS)

_READ_ONLY = ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False)
_LOCAL_WRITE = ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=True, open_world_hint=False)
_NETWORK_SYNC = ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=True, open_world_hint=True)


def _replay_player(game: str, player: str | None = None) -> tuple[GameRef, Replay, Player]:
    """The game, its replay and the player named (no name means you)."""
    g = find_game(game)
    if g is None or g.replay is None:
        raise ToolError(f'no replay for game {game!r}; use list_games')
    r = load_replay(g.replay)
    p = r.find_player(player)
    if p is None:
        raise ToolError(f'player {player!r} not in game; players: {[x.name for x in r.players]}')
    return g, r, p


@server.tool(annotations=_READ_ONLY)
def coaching_guide() -> str:
    """How to review a game: the suggested workflow, which tool answers what, and the areas of advisement every review
    must cover. Call this once before reviewing a game or giving advice."""
    return COACHING_GUIDE + source_caveats() + user_instructions()


def source_caveats() -> str:
    """What each source can and cannot show. The text is the same for every game, so it is given once here instead of
    in each digest, whose game.sources names the sources that game has."""
    groups = {'replay': CAVEATS['replay'], 'aomstats': CAVEATS['aomstats'], 'digest flags (games with a replay)': digest.NOTES,
              "the digest's economy_review and the economy_review tool": gathering.ASSUMPTIONS,
              "the digest's god_power_review and the god_power_review tool": powers.ASSUMPTIONS + powers.MATH_ASSUMPTIONS,
              "the digest's vulnerability and the vulnerability tool": battlefield.ASSUMPTIONS}
    return ('\n## What each source can and cannot show\n\nA digest\'s game.sources says which of these apply to that game.\n\n'
            + '\n\n'.join(f'### {name}\n\n' + '\n'.join(f'- {note}' for note in notes) for name, notes in groups.items()) + '\n')


USER_INSTRUCTIONS_DIR: Path | None = (root / 'user_instructions') if (root := repo_root()) else None


def _instructions_dir() -> Path:
    if env := os.environ.get('AOM_COACH_INSTRUCTIONS_DIR'):
        return Path(env)
    return USER_INSTRUCTIONS_DIR if USER_INSTRUCTIONS_DIR is not None else data_dir() / 'user_instructions'


def user_instructions() -> str:
    """The user's own instruction files (user_instructions/*.md but its README), read on every call so edits apply
    at once, for clients outside this folder that never see CLAUDE.md. Empty when there are none."""
    inst_dir = _instructions_dir()
    if not inst_dir.is_dir():
        return ''
    files = sorted(f for f in inst_dir.glob('*.md') if f.name.lower() != 'readme.md')
    if not files:
        return ''
    texts = [f'### {f.name}\n\n{f.read_text(encoding="utf-8").strip()}' for f in files]
    return ('\n\n## User instructions\n\nThe user\'s own instructions. Where one conflicts with this guide or the server '
            'instructions, follow the user instruction.\n\n' + '\n\n'.join(texts) + '\n')


@server.tool(annotations=_READ_ONLY)
def list_games(limit: int = 20, ladder: Literal['team', '1v1', 'unranked', 'any'] = 'any',
               result: Literal['win', 'loss', 'any'] = 'any', god: str | None = None, map: str | None = None,
               with_replay_only: bool = False) -> list[dict]:
    """List your games, newest first: ranked matches (aomstats) and unranked local replays with other humans.

    Use the returned `game` value with game_digest and the other game tools."""
    pid = Config.load().profile_id
    out = []
    for g in all_games():
        if with_replay_only and not g.replay:
            continue
        if not g.match and ladder not in ('any', 'unranked'):  # saves loading a report just to filter it out
            continue
        if g.match:
            me = next((p for p in g.match['players'] if p['profile_id'] == pid), {})
            row = {'game': g.key, 'played_at': g.played_at.strftime('%Y-%m-%d %H:%M'),
                   'ladder': LADDERS.get(g.match['leaderboard_id']), 'map': g.match['mapname'].removeprefix('rm_'),
                   'god': canonical_god(me.get('god')), 'result': 'win' if me.get('win') else 'loss',
                   'rating': f'{me.get("old_elo")} -> {me.get("elo")}', 'duration': fmt_time(g.match['duration']),
                   'players': len(g.match['players']), 'has_replay': g.replay is not None}
        else:
            rep = get_report(g)
            row = {'game': g.key, 'played_at': g.played_at.strftime('%Y-%m-%d %H:%M'), 'ladder': 'unranked',
                   'map': rep['game']['map'], 'god': next((p['god'] for p in rep['players'] if p['kind'] == 'you'), None),
                   'result': rep['game']['result'] or 'unknown', 'duration': rep['game']['duration'],
                   'players': len(rep['players']), 'has_replay': True}
        if ladder != 'any' and row['ladder'] != ladder:
            continue
        if result != 'any' and row['result'] != result:
            continue
        if god and god_key(row['god'] or '') != god_key(god):
            continue
        if map and (row['map'] or '').lower() != map.lower().removeprefix('rm_'):
            continue
        out.append(row)
        if len(out) >= limit:
            break
    return out


@server.tool(annotations=_READ_ONLY)
def game_digest(game: str, player: str | None = None, include_shared: bool = True,
                areas: list[str] | None = None) -> dict:
    """Start here for one game: the one game report. `game` is a value from list_games (match id or 'replay:<hash>');
    `player` is whose game to review (you by default); every player's digest is cached once built.
    Set `include_shared=False` when reviewing another player in the same game to omit game-wide sections (`lobby`,
    `teams`, `team_checkpoints`, `army_movements`, `vulnerability`, `trade`, `map_control`) already in the first digest,
    or use `team_digest(game)` for a whole team at once. `areas` optionally filters `areas` to a subset of area names.
    Read it top to bottom:
    - `game` and `headline`: the result, the game's turning points (with causal `events`), `costliest_flags`, and
      `unpriced_key_flags`.
    - `teams`, `lobby` (one row per player), `postgame` (when saved) and `team_checkpoints` at 5/10/15/20 min.
    - `by_window`: the player's military, spending, villagers and orders in 3-minute rows, against the other players' median.
    - `areas`: one section per area of advisement, each with what the data shows, its automatic `flags`, `limits`, and `drill_down`.
    - `missing_sources`, `aomstats_credit` (ranked games) and `your_usual` medians."""
    try:
        result = digest.get_digest(game, player, include_shared=include_shared, areas=areas)
    except ValueError as e:
        raise ToolError(str(e)) from e
    if result is None:
        raise ToolError(f'game {game!r} not found; use list_games')
    return result


@server.tool(annotations=_READ_ONLY)
def team_digest(game: str) -> dict:
    """One compact digest for your whole team in a team game: shared game-wide sections (`teams`, `lobby`, `postgame`,
    `team_checkpoints`, `turning_points`, `army_movements`, `vulnerability`, `trade`, `map_control`) once, and each
    teammate's player-specific `headline`, `by_window`, and `areas` under `players`."""
    try:
        result = digest.team_digest(game)
    except ValueError as e:
        raise ToolError(str(e)) from e
    if result is None:
        raise ToolError(f'game {game!r} not found; use list_games')
    return result


@server.tool(annotations=_READ_ONLY)
def army_movements(game: str, player: str | None = None, min_units: int = digest.ARMY_MIN) -> dict:
    """Where each player's main army was ordered through the game, as stretches of time at named places (bases and
    buildings, no coordinates). Already included in `game_digest` (and `team_digest`) for the default `min_units`:
    only call this to change `min_units` or inspect without a digest."""
    _, r, p = _replay_player(game, player)
    return digest.army_movements(r, p if player else None, min_units)


@server.tool(annotations=_READ_ONLY)
def player_orders(game: str, player: str, start_min: float = 0, end_min: float | None = None,
                  kinds: list[str] | None = None, limit: int = 150) -> dict:
    """Decoded orders for one player in a time window (needs a replay).

    `kinds` filters by order type, e.g. ["train", "research", "build", "research_queued", "autoqueue", "cancel",
    "use_power", "market", "set_stance", "set_formation", "unit_command", "task", "resign"]; "task" = move/gather/attack
    orders; "use_power" = god powers and unit abilities. Train and research orders that were later cancelled are
    marked "(cancelled)". Positions are map coordinates."""
    _, r, p = _replay_player(game, player)
    lines = []
    for c in r.commands_for(p.id):
        if c.seconds < start_min * 60 or (end_min is not None and c.seconds > end_min * 60):
            continue
        if kinds and c.type_name not in kinds:
            continue
        what = r.describe(c)
        pos = c.pos or (c.points[0] if c.points else None)
        lines.append(f'{fmt_time(c.seconds)} {c.type_name} {what}'.rstrip()
                     + (' (lost with its building)' if id(c) in r.lost_in_queue
                        else ' (cancelled)' if id(c) in r.cancelled else '')
                     + (f' units={len(c.units)}' if c.units else '')
                     + (f' at=({pos[0]:.0f},{pos[2]:.0f})' if pos else ''))
        if len(lines) >= limit:
            lines.append('... (limit reached; narrow the window)')
            break
    return {'player': p.name, 'god': p.civ, 'orders': lines}


@server.tool(annotations=_READ_ONLY)
def my_trends(group_by: Literal['god', 'map', 'duration_bucket', 'team_size', 'classical_god', 'heroic_god', 'mythic_god',
                                'enemy_god'] = 'god',
              ladder: Literal['team', '1v1'] = 'team', last_n: int | None = None, min_games: int = 2,
              god: str | None = None) -> dict:
    """Your win rate and median stats grouped by god, map, game length, team size, minor god picked in each age, or
    god on the enemy team (ranked games from aomstats). With `god`, only the games you played that god in, such as
    group_by='heroic_god', god='Zeus' for your heroic picks as Zeus. A minor god is 'not reached' where the game ended
    before that age and 'unknown' where aomstats has no minor gods for the game."""
    return stats.my_trends(group_by, ladder, last_n, min_games, god)


@server.tool(annotations=_READ_ONLY)
def wins_vs_losses(ladder: Literal['team', '1v1'] = 'team', last_n: int | None = None, god: str | None = None) -> dict:
    """Median stats in your wins vs your losses (score split, kills, losses, buildings razed, eAPM,
    share of team score, rating gap to opponents). With `god`, only the games you played that god in."""
    return stats.wins_vs_losses(ladder, last_n, god)


@server.tool(annotations=_READ_ONLY)
def flag_habits(last_n: int | None = None, god: str | None = None,
                ladder: Literal['team', '1v1', 'any'] = 'any',
                min_duration_min: float | None = None, max_duration_min: float | None = None,
                compare_recent: int | None = None) -> dict:
    """How often each game_digest flag was raised in your wins and in your losses, flags raised more in losses first,
    with rate_per_10m_wins / rate_per_10m_losses (to control for game duration) and median_cost_est. Filter by `ladder`
    or duration bounds, or pass `compare_recent` (e.g. 10) to compare recent games against earlier ones."""
    return habits.flag_habits(last_n, god, ladder, min_duration_min, max_duration_min, compare_recent)


@server.tool(annotations=_READ_ONLY)
def benchmarks(ladder: Literal['team', '1v1'] = 'team', rating_min: int | None = None,
               rating_max: int | None = None, god: str | None = None, map: str | None = None) -> dict:
    """What winners vs losers look like in everyone's ranked games (aomstats weekly data, recent weeks).
    Defaults to your current rating ±75. With `god`, adds that god's minor-god pick win rates."""
    return stats.benchmarks(ladder, rating_min, rating_max, god, map)


@server.tool(annotations=_READ_ONLY)
def play_style(last_n: int | None = None, god: str | None = None,
               ladder: Literal['team', '1v1', 'any'] = 'any',
               map_type: Literal['any', 'land', 'water'] = 'any',
               compare_recent: int | None = None) -> dict:
    """How you play, against the other players in your games: age-up clicks, first military unit, villagers and army by
    fixed times, army mix by class, share of orders near enemy bases, town centers by 15 minutes, god power casts,
    tribute sent and orders a minute. Filter by `god`, `ladder`, or `map_type`, or pass `compare_recent` for shifts."""
    return style.play_style(last_n, god, ladder, map_type, compare_recent)


@server.tool(annotations=_READ_ONLY)
def replay_benchmarks(last_n: int | None = None, god: str | None = None,
                      ladder: Literal['team', '1v1', 'any'] = 'any',
                      map_type: Literal['any', 'land', 'water'] = 'any') -> dict:
    """What the other players in your games did by fixed times, winners against losers, with your own medians in your
    wins and losses. Filter by `god`, `ladder`, or `map_type`."""
    return replay_bench.replay_benchmarks(last_n, god, ladder, map_type)


@server.tool(annotations=_READ_ONLY)
def god_options(god: str | None = None, game: str | None = None, player: str | None = None,
                map: str | None = None, enemy_gods: list[str] | None = None,
                age: Literal['classical', 'heroic', 'mythic', 'all'] = 'all', has_water: bool | None = None) -> dict:
    """Every minor god a major god can pick, what each gives (god power, units with their counters, techs by
    domain: naval / economy / military / myth / hero), and how it fits a situation.

    With `game` (review): your god, map and both armies come from that replay (`player` = someone else in it).
    Without a game (planning): pass `god`, and optionally `map` and `enemy_gods`; enemy armies then come from
    what players of those gods built in your replays. Population win rates are included as a secondary signal.
    Naval techs are judged by the player's own water access (from their docks and the nearest dock and fish to their
    base in a game); `has_water` states it when planning, or overrides what the replay suggests."""
    replay, me = None, None
    if game:
        _, replay, me = _replay_player(game, player)
    return gods.god_options(god, replay, me, map, enemy_gods, age, has_water)


@server.tool(annotations=_READ_ONLY)
def tech_impact(game: str, techs: list[str], player: str | None = None, at_min: float | None = None,
                window_min: float = 6) -> dict:
    """Combat math for techs in a real game: each tech (and all together) added to the player's actual upgrades,
    for their army vs the enemy team's army (units trained in the `window_min` minutes before `at_min`, default
    game end). Returns per-unit DPS vs the enemy mix and HP/armor/range changes, army time-to-kill both ways,
    the Lanchester strength ratio, and the tech cost after the player's god discounts. Each result also has
    `economy`: gather-rate changes, extra resources and savings from `at_min` to the end, net of cost.
    Already-researched techs are measured by removing them. Read changes in percent; see `assumptions`."""
    _, r, p = _replay_player(game, player)
    return combat.tech_impact(r, p, techs, at_min, window_min)


@server.tool(annotations=_READ_ONLY)
def vulnerability(game: str, player: str | None = None) -> dict:
    """Where the player's team was exposed and where the enemy was, from the orders in the replay. Already included in
    `game_digest` for the reviewed player (with `buildings_lost` clipped to 4): only call this for unclipped
    `buildings_lost` or an enemy player."""
    _, r, p = _replay_player(game, player)
    return battlefield.vulnerability(r, p)


@server.tool(annotations=_READ_ONLY)
def naval_review(game: str, player: str | None = None) -> dict:
    """The fight over the water: each player's docks (and when they were likely lost), warships trained by type, fishing
    ships trained and sent to fish (including auto-queued), naval techs, and where their fleets were sent; fish nearest
    each team; and every 3 minutes, warships trained, fishing ships at work and each team's navy against the other's
    (navy_strength, above 1 favors your team). See `assumptions`."""
    _, r, p = _replay_player(game, player)
    return naval.naval_review(r, p)


@server.tool(annotations=_READ_ONLY)
def economy_review(game: str, player: str | None = None) -> dict:
    """The player's economy rebuilt from orders, every 3 minutes. Already included in `game_digest` for the reviewed
    player: only call this to inspect another player without building their full digest."""
    _, r, p = _replay_player(game, player)
    return eco_review.economy_review(r, p)


@server.tool(annotations=_READ_ONLY)
def god_power_review(game: str, player: str | None = None) -> dict:
    """Every god power the player cast and powers never cast. Already included in `game_digest` for the reviewed player
    (with `idle_during_attacks` clipped to 5): only call this for another player or unclipped `idle_during_attacks`."""
    g, r, p = _replay_player(game, player)
    return powers.god_power_review(r, p, g.match)


@server.tool(annotations=_READ_ONLY)
def god_power_impact(game: str, god_power: str, at_min: float | None = None, player: str | None = None) -> dict:
    """What casting a god power at a moment in a game would work out to, whether or not it was cast: the gain from gather
    god powers (per villager and for the player), the change to a fight from combat god powers, and damage per hit
    against the enemy's units and buildings. Also gives its numbers. `at_min` defaults to the end of the game."""
    _, r, p = _replay_player(game, player)
    power = r.data.find_power(_internal_name(r.data, god_power, r.data.powers))
    if power is None or not power.is_god_power:
        raise ToolError(f'{god_power!r} is not a god power')
    at_s = r.duration_seconds if at_min is None else min(at_min * 60, r.duration_seconds)
    return powers.god_power_impact(r, p, power, at_s)


@server.tool(annotations=_READ_ONLY)
def unit_choices(game: str, at_min: float | None = None, player: str | None = None) -> dict:
    """What should the player have trained? Every land unit they could train at a moment, with their upgrades, ranked by value
    per resource and per population against the enemy's land army then: seconds to kill and to die to one enemy, cost, how many
    they did train, and whether they had the building. `at_min` defaults to the end of the game. See `assumptions`."""
    _, r, p = _replay_player(game, player)
    return choices.unit_choices(r, p, r.duration_seconds if at_min is None else min(at_min * 60, r.duration_seconds))


@server.tool(annotations=_READ_ONLY)
def favor_review(game: str, player: str | None = None) -> dict:
    """Favor for one player: everything spent (units, techs after god discounts, god-power recharges; first
    casts are free) by 3-minute window, estimated income by source and the banked balance, with advice.
    Greek: praying villagers (and how many each window needed); Egyptian: monuments; Norse: Hersir/Godi trickle
    plus combat favor estimated from kills; Atlantean: oracles and Japanese: worked shrines, as ranges;
    Aztec: Settler devotion (burst plus trickle) estimated from orders, tonalli not counted. Chinese: spending only."""
    g, r, p = _replay_player(game, player)
    return favor.favor_review(r, p, g.match)


@server.tool(annotations=_READ_ONLY)
def relics(game: str, player: str | None = None) -> dict:
    """Relics in a game: how many the map had (from the replay's starting map), how many each player collected and
    when (first pickup order), each team's total, the favor they gave (0.6/min per relic), who got the ones nearest
    the player, and advice; see `assumptions`."""
    _, r, p = _replay_player(game, player)
    return relics_mod.relic_review(r, p)


@server.tool(annotations=_READ_ONLY)
def trade(game: str, player: str | None = None) -> dict:
    """Caravans and trade gold in a game: the player's caravans, their routes (market to whose town center), how many
    were trading every 3 minutes and the trade gold they brought in as a range, when a route was cut by its town center
    falling, flags (gold near the base running low without trade, routes cut and not re-routed), advice, and every
    player's caravans and trade gold for comparison; see `assumptions`."""
    _, r, p = _replay_player(game, player)
    return trade_mod.trade_review(r, p)


@server.tool(annotations=_READ_ONLY)
def settlements(game: str, player: str | None = None) -> dict:
    """The settlement race in a game: every settlement on the map (from the replay's starting map), who ordered a
    town center on it first and when, each player's expansion times, which ones nearest the player went to the enemy,
    and starting town centers that were likely destroyed. See `assumptions`."""
    _, r, p = _replay_player(game, player)
    return mapdata.settlement_review(r, p)


@server.tool(annotations=_LOCAL_WRITE)
def minute_spreadsheet(game: str) -> dict:
    """Writes a CSV spreadsheet of every player's estimated state at the end of each minute: bank (food, wood, gold,
    favor), age and techs researched, villagers and their jobs, fishing ships, income and spending that minute, army
    size, military rating (their army against an equal share of the enemy team's, and their team's against the enemy team's; above 1
    favors them), buildings standing by type and units created so far by type. One row per player per minute. Returns
    the file's path, its columns and `notes` on how each column is estimated."""
    g = find_game(game)
    if g is None or g.replay is None:
        raise ToolError(f'no replay for game {game!r}; use list_games')
    return minutes.minute_spreadsheet(g)


def _internal_name(data: GameData, name: str, items=None) -> str:
    """Turn an in-game name into an internal one, unless it already is one ('Survival Equipment' -> 'HuntingEquipment')."""
    key = god_key(name)
    items = (*data.protos, *data.techs, *data.powers) if items is None else items
    return (next((x.name for x in items if god_key(x.name) == key), None)
            or min((x.name for x in items if god_key(display_name(x)) == key), key=len, default=name))


def _favor_per_cast(details: dict) -> dict:
    """The recast rule favor.py uses, spelled out, instead of the two raw numbers it comes from."""
    return {'first': favor.power_cast_cost(details, 0), 'second': favor.power_cast_cost(details, 1),
            'third': favor.power_cast_cost(details, 2), 'each_later_adds': details.get('repeat_cost') or 0.0}


def _terrain(item) -> dict:
    """What a tech's or god power's creep does to units standing on it, from the installed game."""
    if isinstance(item, Power):
        creeps = {c.attrs.get('creep') for c in item.node.findall('terraincreep')} if item.node is not None else set()
        found = [e for e in terrain_effects() if e.get('creep') in creeps]
    else:
        found = [e for e in terrain_effects() if e.get('needs_tech') == item.name]
    return {'terrain_effects': found, 'terrain_how_to_read': TERRAIN_HOW_TO_READ} if found else {}


def _with_links(data: GameData, item) -> dict:
    """An item's stats plus its in-game text and its place in the tech tree."""
    text = {'display_name': display_name(item), 'description': description(item)}
    details = item.details(data) if isinstance(item, Tech) else item.details()
    extra = {}
    if isinstance(item, Power):
        extra = {'favor_per_cast': _favor_per_cast(details), 'numbers': power_numbers(data, item)}
        details = {k: v for k, v in details.items() if k not in ('favor_cost', 'repeat_cost')}
    if details.get('effects') or extra.get('numbers', {}).get('effects'):
        extra['effects_how_to_read'] = EFFECTS_HOW_TO_READ
    return details | {k: v for k, v in text.items() if v} | data.links(item) | extra | _terrain(item)


@server.tool(annotations=_READ_ONLY)
def lookup(name: str, game: str | None = None, at_min: float | None = None, player: str | None = None) -> dict:
    """Unit, building, technology or god power data from the game files (exact patch of your newest replay, or of `game`):
    in-game name and description, cost, train/research time, hp, armor, attacks with damage multipliers vs unit classes
    (counters), minimum range, projectiles, splash area, special attack recharge, on-hit effects such as poison and stun
    (with the techs that switch them on), health and damage per 100 resources
    and per population, gather rates and carry capacity, garrison space, build limit and population added, every tech
    effect (effects_how_to_read explains them); where it is trained or researched, what unlocks it and what it requires;
    for a god power, its duration, radius, favor for each cast, what it hits, its numbers (multipliers, values by age,
    damage per hit, what it summons) and the player's strategy note; what creep (spreading terrain such as Lush) does to
    units, for a tech or god power that has one.
    These are base stats. With `game`, a unit or building also gets `in_this_game`: its stats with that player's upgrades
    at `at_min` (default the end of the game).
    Takes internal or in-game names, e.g. 'Toxotes', 'Hoplite', 'HeroicAgeHyperion', 'Walking Woods'; partial internal
    names work. For everything one god can get, use tech_tree."""
    if game is None:
        data = latest_game_data()
        if data is None:
            raise ToolError('no replay available to read game data from')
        return _lookup_item(data, name)
    _, r, p = _replay_player(game, player)
    out = _lookup_item(r.data, name)
    if 'name' in out and isinstance(proto := r.data.find(out['name']), Proto):
        at_s = r.duration_seconds if at_min is None else min(at_min * 60, r.duration_seconds)
        stats = combat.unit_stats(proto)
        for tech in combat.researched(r, p, at_s):
            combat.apply_tech(stats, tech)
        out['in_this_game'] = {'player': p.name, 'at': fmt_time(at_s), **combat.unit_now(stats)}
    return out


def _lookup_item(data: GameData, name: str) -> dict:
    name = _internal_name(data, name)
    item, power = data.find(name), data.find_power(name)
    key = name.lower().replace(' ', '')
    if power and (item is None or (power.name.lower() == key and item.name.lower() != key)):
        item = power
    if item is None:
        raise ToolError(f'nothing named like {name!r}')
    if power:
        power_details = _with_links(data, power) | {'strategy_note': powers.strategy_note(power.name)}
        if item is power:
            return power_details
        if power.name.lower() == key:  # a unit with the same name, like Sentinel: give both
            return _with_links(data, item) | {'god_power': power_details}
    return _with_links(data, item)


@server.tool(annotations=_READ_ONLY)
def tech_tree(god: str, age: Literal['archaic', 'classical', 'heroic', 'mythic', 'all'] = 'all') -> dict:
    """What a major god can get, age by age (exact patch of your newest replay): god powers, new buildings, units by the
    building that trains them, techs by the building that researches them, and each minor god on offer with what it
    adds. Each age lists only what it adds. Also the god's starting units and resources, and its creep (spreading
    terrain such as Gaia's Lush) with what it does to units. Use it for "what could this god have built by then?"; use
    lookup for an item's cost and stats, god_options to judge which minor god fits a game."""
    data = latest_game_data()
    if data is None:
        raise ToolError('no replay available to read game data from')
    tree = techtree.tech_tree(data, canonical_god(god), age)
    if tree is None:
        raise ToolError(f'{god!r} is not a major god')
    return tree


@server.tool(annotations=_NETWORK_SYNC)
def refresh_data() -> dict:
    """Archive new replays, pull the latest aomstats data and prepare the newest 20 games with replays (normally runs
    daily): every player's digest and the minute spreadsheet, so game_digest and minute_spreadsheet answer at once.
    `prepared` lists those games (key, map, result, players, spreadsheet path), newest first. Can take minutes after
    the analysis changes, since every game is then rebuilt."""
    result = sync.run(force_network=True)
    clear_game_data_cache()
    return result


@server.prompt()
def review_game(game: str) -> str:
    """Coaching review of one game."""
    return (f'Review game {game} for me. Call coaching_guide(), then start with game_digest("{game}"), and use the other tools '
            'only for what it leaves open. Explain why the winning team won, what I did well, and the 2-3 changes that would most '
            'improve my result in games like this. Cover the areas of advisement from coaching_guide(), '
            'plus anything else that decided the game. Compare against wins_vs_losses() and benchmarks() where '
            'useful, and state the confidence/source of each claim.')


@server.prompt()
def review_recent_form(last_n: int = 20) -> str:
    """Coaching review of recent ranked results."""
    return (f'Look at my last {last_n} ranked team games: call coaching_guide(), then use my_trends (by god, map, duration_bucket), '
            f'wins_vs_losses(last_n={last_n}), flag_habits(), play_style(), replay_benchmarks() and benchmarks(). What patterns separate my wins from my losses, '
            'and what should I practice next? Use game_digest on 1-2 representative games that have replays, and '
            'frame patterns using the areas of advisement from coaching_guide() where they fit.')


@server.prompt()
def god_guide(god: str) -> str:
    """Your personal guide to playing one god, published, or updated where it already exists."""
    return (f'Write or update my guide to playing {god}. Call coaching_guide() and follow its "Guides across games" '
            'section: what the guide holds, which tools to call, how sure to be with few games, and how to publish it '
            'or update the guide that already exists.')


@server.prompt()
def recommend_gods() -> str:
    """Which gods suit how you play, across every god, published, or updated where it already exists."""
    return ('Write or update my god recommendations. Call coaching_guide() and follow its "Guides across games" '
            'section: what the recommendations hold, which tools to call, how sure to be with few games, and how to '
            'publish them or update the ones that already exist.')


def main() -> None:
    server.run()


if __name__ == '__main__':
    main()
