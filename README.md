# aom_coach

Parse Age of Mythology: Retold replays (`.mythrec`) and serve structured coaching analysis over CLI and an MCP server (`aom-coach-mcp`).

![Sample 1v1 coaching review](docs/assets/review_preview.png)

## Setup

```sh
python -m venv .venv
# Windows:
.venv/Scripts/python -m pip install -e ".[dev]"
# macOS / Linux:
.venv/bin/python -m pip install -e ".[dev]"
```

You can also install normally (`pip install .`), in which case replays, caches, and user instructions default to `~/.aom-coach/` instead of `<repo>/data/`.

## Usage

```sh
# One-time: who you are (aomstats profile id + in-game name)
.venv/Scripts/aom-coach config --profile-id <your aomstats profile id> --name "<your in-game name>"

# Archive new replays, pull your ranked matches + weekly data files from aomstats,
# fetch replays aomstats has that you don't, and link replays to matches
.venv/Scripts/aom-coach sync            # add --force to skip the 6-hour network throttle

# List archived (or given) replays with players and results
.venv/Scripts/aom-coach games

# Record win/loss for a replay whose outcome cannot be determined from resignations
.venv/Scripts/aom-coach label <replay-path-or-hash> <win|loss>

# Your ranked matches: result, rating change, final score, kills/losses, replay availability
.venv/Scripts/aom-coach matches

# Copy new replays out of the game's rotating Record Game0-9 slots (sync does this too;
# games against only AI are skipped unless --include-ai)
.venv/Scripts/aom-coach archive

# Summarize games: players, gods, teams, winner, age-up times, production
.venv/Scripts/aom-coach summary data/replays/*.mythrec

# Inspect decoded commands
.venv/Scripts/aom-coach commands data/replays/<file>.mythrec --player 1 --type research
```

From Python:

```python
from aom_coach import Replay, detect_outcome, summarize_player

r = Replay('data/replays/<replay>.mythrec')
me = r.recorder
print(me.name, me.civ, detect_outcome(r).winning_team == me.team)
print(summarize_player(r, me.id).age_ups)
```

## MCP server (AI coaching)

`aom-coach-mcp` (`src/aom_coach/mcp_server.py`) serves the data to an AI client over stdio.

| Tool | What it returns |
|---|---|
| `coaching_guide` | how to review a game: the suggested workflow, which tool answers what, and the areas of advisement (edit `src/aom_coach/coaching_guide.py` to change it) |
| `list_games` | your ranked matches + unranked games with other humans (AI-only games hidden) |
| `game_digest` | start here: the one report for a game, about you or another player in it, laid out as a headline (turning points with causal `events`, `costliest_flags`, `unpriced_key_flags`), everyone compared, the player's game by 3-minute window, and one section per area of advisement with its flags, limits and the tools to drill into (see [docs/DESIGN-digest-layout.md](docs/DESIGN-digest-layout.md)). Supports `include_shared=False` and `areas=[...]` for lean follow-ups |
| `team_digest` | one compact digest for a whole team: shared game-wide sections once, and each teammate's `headline`, `by_window`, and `areas` under `players` |
| `army_movements` | where each player's main army was sent over time, at named places (bases and buildings, no coordinates) |
| `player_orders` | one player's decoded orders in a time window |
| `my_trends` | your win rate / medians grouped by god, map, game length, team size, minor god per age or enemy god; `god` keeps only the games you played that god in |
| `wins_vs_losses` | your median stats in wins vs losses (`god` for one god) |
| `replay_benchmarks` | what the other players in your games did by fixed times (ages, first military, villagers, military population, spending), winners against losers, next to your own (`god`, `ladder`, `map_type`); from replays alone |
| `play_style` | how you play against the other players in your games: timings, army mix by class, play near enemy bases, expansion, god power use, tribute; your percentile and the tendencies that stand out (`god`, `ladder`, `map_type`, `compare_recent`); from replays alone |
| `flag_habits` | how often each digest flag was raised in your wins and in your losses (`god`, `ladder`, `min_duration_min`, `max_duration_min`, `compare_recent`), from replays alone |
| `benchmarks` | winners vs losers and god / minor-god win rates at a rating band (aomstats weekly data); picks are compared among games that reached that age, with 95% intervals and a game-length-adjusted win rate |
| `god_options` | every minor god a major god can pick, what each gives (power, units and their counters, techs by domain), and how it fits a game or a planned matchup: map water, units you build, enemy units countered / countering; win rates as a secondary signal |
| `tech_impact` | combat and economy math for techs in a real game: added to the player's actual upgrades, their army vs the enemy's (per-unit DPS/HP/armor, time-to-kill, Lanchester strength ratio) and their economy (gather rates, extra resources, savings on what they bought, net of cost), with god cost discounts. `god_options` includes the same as `combat_impact` / `economy_impact` per pick |
| `vulnerability` | enemy attacks on the team's economic sites with how defended each was, what they likely cost and where the team's army was; buildings each team lost (gone, likely or possible, inferred from orders and incomplete); undefended enemy sites a free army could have raided, with the villagers gathering there; minutes each site was undefended |
| `naval_review` | the fight over the water: each player's docks (and when they were likely lost), warships trained by type, fishing ships trained and sent to fish, naval techs, fleet movements, nearest fish, and per-window navy strength (see [docs/DESIGN-naval.md](docs/DESIGN-naval.md)) |
| `god_power_review` | each god power cast: mechanics from the game data, favor cost, time held, where it landed and what was in its radius, and `impact` where it can be calculated; powers never cast; big attacks while combat powers sat unused; the in-game description, numbers and your strategy notes from `god_power_notes.py` for the powers involved |
| `god_power_impact` | what a god power would work out to at a moment in a game, cast or not: gather gain, fight change, damage per hit against the enemy's units and buildings. See [docs/DESIGN-god-power-math.md](docs/DESIGN-god-power-math.md) |
| `favor_review` | favor spent by window (units, techs, god-power recharges; first casts free); Greek: prayer income from villagers sent to temples (diminishing returns), banked balance, villagers needed to pray |
| `economy_review` | the economy rebuilt from orders, every 3 minutes: villagers on each resource, income, spending and the estimated bank per resource (ranges), resource pools near the base, the switch to farms, and flags (allocation against spending, gold running out, idle villagers, banked resources). See [docs/DESIGN-economy-review.md](docs/DESIGN-economy-review.md) |
| `trade` | caravans and trade gold: each player's routes (market to whose town center), caravans trading and trade gold per 3 minutes (ranges), routes cut when their town center fell, and flags for gold running low without trade. See [docs/DESIGN-trade.md](docs/DESIGN-trade.md) |
| `relics` | relics on the map, who collected each and when (exact relic ids from the replay's starting map, plus pickup orders), who got the ones nearest you, team totals, relic favor, what the relic pool offers |
| `settlements` | the settlement race: every settlement on the map, who ordered a town center on it first and when, each player's expansion times, ones nearest you that went to the enemy, starting town centers likely destroyed |
| `minute_spreadsheet` | a CSV (in `data/reports/`) with one row per player per minute: estimated bank (food, wood, gold, favor), age, techs researched, villagers and their jobs, fishing ships, income and spending, army size, military rating (own and team), buildings standing by type and units created by type. See [docs/DESIGN-minute-spreadsheet.md](docs/DESIGN-minute-spreadsheet.md) |
| `unit_choices` | what the player should have trained: every land unit they could train at a moment, ranked by what adding it to their army does to the fight. See [docs/DESIGN-fight-math.md](docs/DESIGN-fight-math.md) |
| `lookup` | unit/building/tech/god power data from the game files: in-game name and description, cost, hp, armor, attacks and counters, special attacks and projectiles, value per resource and population, gathering, building facts, tech effects, where it is made, what unlocks it and what it requires, and a god power's numbers. Takes internal or in-game names. With a game, adds a unit's upgraded stats at that moment |
| `tech_tree` | what one major god can get, age by age: god powers, new buildings, units and techs by where they are made, and each minor god on offer with what it adds. See [docs/DESIGN-tech-tree.md](docs/DESIGN-tech-tree.md) |
| `refresh_data` | run a sync now, which also prepares the newest 20 games (every player's digest and the minute spreadsheet), and list them |

All 28 tools declare MCP `ToolAnnotations`: 26 are read-only, `minute_spreadsheet` writes a local CSV, and `refresh_data` performs network I/O and updates local caches.

Prompts: `review_game(game)`, `review_recent_form(last_n)`, `god_guide(god)` (your guide to one god: how it wins, minor
gods by plan, risks and your own pitfalls, matchups) and `recommend_gods()` (every god rated for how you play). Both
publish a page and update it in place on later runs; see "Guides across games" in `coaching_guide.py`.

The server instructions hold what every answer needs: what each source can show, and a pointer to "Writing for the
players" in `coaching_guide`, where all the writing rules live (naming players, the game's words, the aomstats credit,
advice a live player can use). Keep them under 4096 characters, where Claude Code cuts them off (a test checks this).

`coaching_guide` also sets a baseline for reviews, the areas of advisement: attack timing and target
selection, minor god selection, upgrade timing, god power use and favor, age up time, raiding/defending from raids,
team coordination, army composition and counters, and economy and production. Scouting/map control and naval play
are covered briefly when relevant. They are a floor, so agents still raise anything else that decided a game.

Game data comes from the replays, so it matches each game's patch. Only the English names and descriptions come from the
installed game (`game/data/Data.bar`). If the game is not in the default Steam folder, set `AOM_COACH_GAME_DIR` to its
`game` folder; without it, everything works except that text.

Claude Code picks the server up automatically from `.mcp.json` when opened in this folder (`.mcp.json` uses the Windows `.venv` path; on macOS/Linux use `.venv/bin/aom-coach-mcp`).
To make it available everywhere: `claude mcp add --scope user aom-coach -- "<repo>/.venv/Scripts/aom-coach-mcp.exe"` (or `.../bin/aom-coach-mcp`).
For Claude Desktop or any other MCP client, add an entry under `mcpServers`:

```json
{
  "mcpServers": {
    "aom-coach": {
      "command": "aom-coach-mcp",
      "args": []
    }
  }
}
```

Or invoke it directly as `python -m aom_coach.mcp_server`.

Your own instructions for Claude go in `user_instructions/` (git-ignored, except its README, which explains how they
work). In this folder they override `CLAUDE.md` and the server instructions. `coaching_guide` returns them too, so
they also apply where the server is used outside this folder (user scope, Claude Desktop).

## Environment variables

| Variable | Purpose |
|---|---|
| `AOM_COACH_DATA_DIR` | Override the data directory (`data/` in a source checkout, `~/.aom-coach/` otherwise) |
| `AOM_COACH_ARCHIVE` | Override the replay archive directory (`<data_dir>/replays/`) |
| `AOM_COACH_INSTRUCTIONS_DIR` | Override the user instructions directory (`user_instructions/` in a source checkout, `<data_dir>/user_instructions/` otherwise) |
| `AOM_COACH_GAME_DIR` | Path to the installed `Age of Mythology Retold/game` folder if not in the default Steam location |

Reports (the per-game fact sheets the digest and the cross-game tools are built on) and digests are cached in
`data/reports/` and `data/digests/` and rebuilt automatically when their inputs change. `sync` (and `refresh_data`)
prepares your newest 20 games with replays (`prepare.py`): every player's digest and the minute spreadsheet, one game
per worker process on half the CPU cores, so they are ready before you ask. With nothing new this takes a few seconds;
after a change to the analysis (a new `DIGEST_VERSION`) rebuilding all 20 takes under a minute.

## Data layout (`data/`, git-ignored)

| Path | Contents |
|---|---|
| `replays/` | local replay archive (override with `AOM_COACH_ARCHIVE`) |
| `aomstats/*.csv.gz` | weekly match data files and leaderboard snapshot from aomstats.io |
| `aomstats/matches.json` | your ranked matches (all players' rows, final score/kills/losses) |
| `aomstats/replays/` | replays downloaded from aomstats for matches missing locally |
| `links.json` | replay file name -> aomstats match id |
| `postgame/<hash>/` | post-game screenshots and transcribed stats |
| `config.json`, `sync_state.json`, `sync.log` | settings, throttle state, log |

## Scheduled sync (optional)

The game keeps only the last 10 replays (`Record Game0`–`9`), so a daily sync leaves plenty of margin. On Windows, you can schedule `.venv\Scripts\pythonw.exe -m aom_coach sync --quiet` once a day in Task Scheduler (e.g., via `Register-ScheduledTask` in PowerShell); on macOS/Linux, add `.venv/bin/aom-coach sync --quiet` to `cron`.

## aomstats.io etiquette

Ratings, final scores, kills and losses come from
[aomstats.io](https://aomstats.io), used under its [terms](https://aomstats.io/terms).
`aomstats.py` follows them: weekly data files are fetched once and
re-fetched only when their checksum changes; requests are spaced 2 s apart; only
one profile's match list and its replays are fetched (no bulk page scraping);
the leaderboard snapshot is refreshed within 30 days, and whenever stored matches
are read, the names and profile details of players who are not on it (or are
hidden) are removed first, along with every name if the snapshot is older than
30 days; and data shown from aomstats credits it with a link.

The match list and replay downloads use addresses aomstats does not document,
which it may change or block. Everything still works without aomstats, or without
a profile id set: reports leave out ratings, score, kills and losses, and
`my_trends`, `wins_vs_losses` and `benchmarks` come back empty.

## What is (and isn't) available

Replays store the starting game state plus every player command. They contain no
score or stat snapshots. See [docs/FORMAT.md](docs/FORMAT.md) for the format and
the list of command types decoded so far.

## Tests

```sh
.venv/Scripts/python -m pytest
```

Tests run out of the box against scrubbed offline AI skirmish fixtures in `tests/fixtures/replays/` (see [tests/conftest.py](tests/conftest.py)), never touching your live archive in `data/replays/`. You can also point `AOM_COACH_ARCHIVE` at your own replay folder to run the parser checks against your own games; the tests still keep their cached data in `tests/fixtures/`.

## Docs

See [docs/FORMAT.md](docs/FORMAT.md) for `.mythrec` binary format notes and `docs/DESIGN-*.md` for design notes on the analysis modules.

## License

MIT — see [LICENSE](LICENSE).

*`aom-coach` is an unofficial community tool and is not affiliated with or endorsed by Microsoft Corporation or World's Edge. Age of Mythology: Retold is a trademark of Microsoft Corporation.*
