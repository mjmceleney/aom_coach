# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [0.1.0] - 2026-12-16

Initial public release.

### Added

- **`.mythrec` replay parser:** Reads container, starting snapshot (map, players, lobby settings, terrain/water/obstacles, embedded game data tables), lockstep command stream, and outcome detection.
- **CLI (`aom-coach`):** `config`, `sync`, `archive`, `matches`, `games`, `label`, `summary`, and `commands`.
- **MCP server (`aom-coach-mcp`):** 28 tools with MCP `ToolAnnotations` (`coaching_guide`, `list_games`, `game_digest`, `team_digest`, `army_movements`, `player_orders`, `my_trends`, `wins_vs_losses`, `flag_habits`, `benchmarks`, `play_style`, `replay_benchmarks`, `god_options`, `tech_impact`, `vulnerability`, `naval_review`, `economy_review`, `god_power_review`, `god_power_impact`, `unit_choices`, `favor_review`, `relics`, `trade`, `settlements`, `minute_spreadsheet`, `lookup`, `tech_tree`, `refresh_data`) and 4 prompts (`review_game`, `review_recent_form`, `god_guide`, `recommend_gods`).
- **Optional external integrations:** `aomstats.io` match/leaderboard sync (with automatic name stripping for unlisted players) and installed `Data.bar` English text and terrain lookup.
- **Portable configuration:** Environment variable overrides (`AOM_COACH_DATA_DIR`, `AOM_COACH_ARCHIVE`, `AOM_COACH_INSTRUCTIONS_DIR`, `AOM_COACH_GAME_DIR`) and `~/.aom-coach/` fallback for non-editable installs.
- **Tests & CI:** Self-contained test suite using scrubbed offline AI skirmish fixtures and GitHub Actions CI across Windows and Ubuntu.
- **License:** MIT License (`LICENSE`).
