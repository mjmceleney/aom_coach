# Habits across games

`flag_habits` (`habits.py`) answers "is this a one-off or something I keep doing" by counting, across every game with
a replay, how often each digest flag was raised in wins and in losses.

It uses replays alone. The flags and the result both come from each game's digest, so nothing here needs aomstats.

## How it counts

- **Games:** the newest `last_n` games with replays, or all of them, optionally filtered by `ladder` (`'team'`, `'1v1'`, or `'any'`), `min_duration_min`, `max_duration_min`, and `god`. Games against AI are never in the list (they are often played on fast forward and are not worth reviewing). A game is left out when its result is unknown or its digest has no flags (the player was not found in the replay); `games_left_out` says how many. With `god`, only the games the player played that god in (from each game's report), before `last_n` is applied. Passing `compare_recent` (e.g. `10`) compares the most recent `compare_recent` games against earlier ones.
- **A flag is raised** in a game when it has anything in it. The two flags that hold several of their own are split:
  `economy.unassigned_villagers`, `eco_upgrades_vs_lobby.late` and so on.
- **Each row:** `in_wins` and `in_losses` as "raised/games", `rate_per_10m_wins` and `rate_per_10m_losses` (controlling for game duration), `median_cost_est` across the games that raised it and priced it (see DESIGN-flag-costs.md), and `losses_with_it`, the games to open next.
- **Order:** by share of losses with the flag less share of wins with it, so the flags that go with losing come first.

## Limits

- It shows what goes with losing, not what causes it. A flag can be raised in losses because the game was already lost
  (banked resources after the army died).
- With few games it says little. Under 5 wins or 5 losses the result carries a `few_games` warning.
- Digests are cached, but the first call builds one for every game that has none, a few seconds each.
- Flags only. The digest's sections that are not flags (army strength, unit choices at fights, missed upgrades) are
  not counted yet.
