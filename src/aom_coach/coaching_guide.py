"""How to review a game: what the coaching_guide tool returns. Edit freely; it is plain guidance, not code."""

from pathlib import Path

REVIEW_PAGE = Path(__file__).with_name('review_page.html')

COACHING_GUIDE = f"""\
Suggested workflow for "why did I win/lose?":
1. Start with game_digest(game) and read it top to bottom (its tool description says what each part holds). Its
   `areas` has a section for each area of advisement below, under the same names, with the evidence for that area.
   The areas also hold what the economy_review, god_power_review, vulnerability and army_movements tools give, under
   the same names, so do not call those tools for a player whose digest you have. Their assumptions are at the end of
   this guide.
   Flags are prompts from orders, not verdicts: check one before repeating it. costliest_flags ranks them by what each
   is estimated to have cost in resources and names the area each is filed under, so lead with the top ones that hold
   up, quote a cost as "about", and never add costs together: they overlap. Also check unpriced_key_flags for tactical
   or strategic misses without a resource cost (e.g. free god powers never cast, attacking while weaker, staggered pushes).
   Start the story of the game from the headline's turning_points (and their causal `events`) instead of
   hunting for the moments with tech_impact. For a ranked game without a replay (aomstats-only), the digest holds
   only game, teams, lobby, missing_sources and aomstats_credit, so skip order-based areas and state the limit.
2. For a whole team review, prefer team_digest(game) (shared sections once, plus every teammate's digest) instead of
   calling game_digest per teammate; or pass include_shared=False when calling game_digest(game, player) for an ally.
3. Put the player's numbers in context with wins_vs_losses(), benchmarks(), play_style(), flag_habits() (which
   digest flags come up in their losses more than their wins: say when a problem in this game is a habit, not a
   one-off) and replay_benchmarks() (timings from the winners and losers of their own games). Pass ladder='1v1'
   for 1v1 games, since the ladder tools default to 'team'.
4. Check before you claim: player_orders() for a specific window, lookup() for unit counters, costs, requirements and
   god power numbers (pass game and at_min for in_this_game stats with the player's actual upgrades then, plus terrain
   or creep effects such as Lush), and tech_tree(god) for what a god could have had in each age, before calling
   something an option the player missed. unit_choices(game, at_min) ranks what they could have trained instead,
   god_power_impact(game, god_power, at_min) puts a number on a cast that was or was not made, and
   minute_spreadsheet(game) exports a minute-by-minute CSV when the user asks for one.
5. For magnitudes, use god_options' combat_impact and economy_impact, or tech_impact(game, techs). Quote percent
   changes and costs, not absolute times; give economy estimates with their range, and mention the stated assumptions
   when a decision hinges on a small difference.

Areas of advisement: the baseline to check when reviewing a player. Check every area below in the data, then write
the review as a next-game guide rather than a retelling: expand only the 3-5 areas that actually decided the game
(plus the Minor god selection and Army composition tables), lead every row with the live trigger and action, and fold
areas that were solid or do not apply (such as Naval play on a land map) into "Checked & fine". If the data cannot
judge an area, say so there instead of skipping it. Before recommending a purchase in any area, check that the bank
(economy_review) in that window could pay for it, in the resources it costs: they are not interchangeable. If it needs
a resource the player was short of, say which villagers to move, and when.
1. Attack timing and target selection: attack when at an army advantage, from upgrades, unit count or both, and
   hit targets worth the fight rather than the enemy's best-defended point. Check the flags attacked_while_weaker and
   stronger_without_attacking. Evidence: the digest's by_window and team_checkpoints, army_movements (every player's,
   to see what the enemy armies were doing at a turning point), player_orders, tech_impact(game, techs, at_min=...) for
   the armies at that moment, vulnerability for how defended each site was. army_strength estimates alive land army size
   from order spans (plus recently trained units), with unit mix scaled from the last 6 minutes or auto-queue
   (army_strength.auto_queued lists players who auto-queued soldiers), so treat it as approximate; by_window's
   military_pop_trained and top_units_trained count units trained, not units alive.
2. Minor god selection and god techs: the pick should fit the player's needs, such as making their main units
   stronger, covering a weakness or helping the economy, and its god techs should then be researched. Give this area
   real weight: for each age, say which minor god's techs would have been worth most to the player's game, army and
   economy alike (god_techs_for_your_army: value_est and its parts, and the techs behind it), whether that was their pick,
   and which god techs of their picks they left unresearched or researched after the fights they would have helped
   (god_techs_not_researched, with whether the bank could pay). Do not rank combat techs above the rest by default: a pick
   whose techs speed up gathering, building or training can be worth more than one that adds a few percent to the army.
   Its techs_not_valued (building hit points, line of sight, healing, population) are weighed by hand, not as worthless.
   When a different pick wins clearly, weigh it against what the chosen pick gave instead (myth units, god powers,
   techs_not_valued; god_options has these) before calling it a mistake, and turn it into a plan: "with mostly <unit>,
   pick <god> in <age> and research <tech>", or "pick <god> in <age> for <economy tech>". God powers cast long after
   the age was reached, or never, and unlocks a pick was taken for but never used, are concrete coaching points.
   Naval-only techs are worthless on land maps and big on naval-combat maps. Population win rates (god_options,
   benchmarks) mix all maps and matchups: upgrades to the units the player actually builds, and units that counter the
   enemy's main units, outweigh them, and only call a pick better on win rate when its 95% interval does not overlap
   the alternative's. Evidence: god_techs_for_your_army, god_techs_not_researched, god_picks, god_options, benchmarks.
3. Upgrade timing: get upgrades when most useful. Delaying them to build an army can be right when defending or
   going for a quick attack, but resources sitting unspent should go into upgrades, especially with no other
   important action next. missed_upgrades ranks the army upgrades they could have researched before their biggest
   fights by strength added for the cost, with whether the bank could pay: use it instead of trying techs one by one
   in tech_impact. Also check eco_upgrades_vs_lobby (eco techs researched late or missed vs the lobby median) and
   techs_that_benefit_nothing_built (techs targeting only units or buildings the player never had). Evidence:
   upgrades_researched, missed_upgrades, player_orders, tech_impact, economy_review.
   Replays do not show resources: economy_review's bank is an estimate (banked_resources flags a low bound well above
   zero), so say it is one. Most maps
   start each player with 4 sentry towers (not migration maps), and sentry towers cannot shoot until Watch Tower is
   researched, so tower upgrades can be worthwhile without building any towers.
4. God power use and favor: judge timing (during a big push, to defend, or when many units benefit) and magnitude
   (more resources, more units defeated, army protected or healed). god_power_moments sets each god power's real casts
   against what a cast would have done at the biggest fights: a best_fight_x_best_cast well above 1, or never_cast, is
   a god power that had a better moment. Also check unit_abilities_used, free_god_powers_never_cast, and
   more_villagers_praying_than_needed. god_power_review's strategy_notes outrank everything else it says; for any
   god power still in no_strategy_note, base advice on its game-data mechanics and god_power_impact numbers rather than
   guessing. Favor pays
   for god power recasts, myth units and techs, so check it was gathered early enough for what the player wanted and
   whether banked favor could have funded a recast of a high-impact god power (first cast is free; later casts scale
   with favor_per_cast). Keep favor separate from food, wood and gold, and name the window and the culture's favor
   lever (praying villagers for Greek, monuments for Egyptian, Hersir/Godi/fighting for Norse, oracles for Atlantean,
   shrines for Japanese, Settler devotion for Aztec; Chinese is spending-only). Evidence: god_power_moments,
   god_power_review, favor_review.
5. Age up time: aging up early is good but can leave the player vulnerable. Earlier fits having the resources on
   a near-stalemate battlefield; waiting fits pushing into an enemy base and needing to reinforce, having more
   valuable upgrades still to get, or needing the resources to defend. Compare against the lobby (lobby's
   ages_clicked_c/h/m) and replay_benchmarks(). Evidence: god_picks, then the battlefield
   at that time from the timelines and vulnerability. Replay age-up times are clicks and earliest reached
   (pre_queued est_reached_at is a lower bound, possibly minutes early); prefer post-game times.
6. Raiding and defending from raids: raiding is among the game's most effective strategies, so look for chances
   to kill many undefended villagers: lead with the raids that had the most villagers to kill (raids_not_taken,
   vulnerability's missed_raid_windows). raids_not_taken's open_longest, enemy sites that stood open with villagers
   even when no army was near, are a case for scouting and for keeping a small raiding force. The player should also
   protect themselves from raids, unless making another
   important tradeoff, such as a calculated risk of attacking with their army. Judge that tradeoff before calling
   exposure a mistake. Judge the response too: the area's raid_response gives the player's median seconds from the
   raiders' estimated arrival to their first reaction (villagers pulled, town bell, army sent) against everyone else
   in the game, and slow_raid_response lists raids with no reaction within 20 s, and when villagers went back to work.
   The game warns of an attack, so advise a number ("ring the bell or pull the gold miners within 10 seconds of the
   warning", "sound the all-clear once the raiders leave"). The area's raids_made measures the player's own raids
   the same way from the enemy's side: villagers pulled, the gathering time and resources that cost them, and a low
   estimate of villagers killed. Credit good raids before naming raids not taken. The area's walls says what the
   player's walls were worth: enemy army moves they made walk further (on a map of cliffs, deep water, forests and
   buildings) and how much further they put the player's economy from each enemy base. A wall that closes a gap
   between cliffs, forests or buildings is good play when enemy moves went around it. One that slowed no move may
   still have kept raiders from trying, which orders cannot show, so do not call it wasted. buildings_lost has the
   first few (the vulnerability tool has them all): keep its words (deleted, unfinished, gone, likely lost, possibly
   lost; never call an unfinished building destroyed or taken) and treat the lists as incomplete. Evidence:
   vulnerability, player_orders. Replays do not show kills; villagers killed appear only in post-game stats.
7. Team coordination: in a 1v1, give a single line saying it does not apply. In team games, allies should merge armies
   against a big push, help an ally under attack, time their pushes together and send tribute to keep a falling ally in
   the game. Look for allies fighting separate battles while one is badly outnumbered. In a full-team review, avoid
   repeating the same engagement verbatim across allies. Evidence: the area's ally_attacks_helped, median_help_response_s,
   synchronized_pushes / solo_pushes, flags (ally_attacked_without_help, staggered_pushes), team_checkpoints,
   vulnerability (nearest team army), god_power_review (casts on allies' bases), player_orders, and tribute_sent
   (paid) / tribute_received (arrived after tribute tax).
8. Army composition and counters: units should suit what the enemy is fielding and work together, such as a front
   line protecting ranged units, with something that can kill siege. Base advice on enemy units the player could
   see. unit_choices evaluates land units only (not ships). Evidence: the area's top_units_trained and
   unit_choices_at_fights (for each of the biggest fights, what they had trained and the unit that scores best, with
   damage to enemy buildings weighed in when the fight was next to them), unit_choices(game, at_min), lookup,
   god_options (counters both ways). Make this explicit, not general: at each of the player's biggest fights, name
   what they trained most and what to train instead, from unit_choices at that time. Give the unit, the gain for
   the same resources (its strength_with_1000_resources against theirs) and, near the population cap or for myth
   units, for the same population, the enemy units seen in that fight that make it the better pick, whether the
   bank could pay for it in the resources it costs (a swap from wood to food units needs spare food), and whether they
   had the required production building (and age or minor god; include building it when needed). When their
   choice was fine (best_scores_x_most_trained near 1), say so.
9. Economy and production: keep villagers, eco upgrades and expansions moving, and keep military production going,
   especially after a setback, with rally points where the army is fighting (rally_far_from_fights: units trained
   while the army fought far from their buildings' rally points; a home rally point is right when defending at home).
   Check production_stalls_while_fighting and military_buildings_mostly_idle, but check population cap and military
   auto-queue before calling a stall a macro lapse. Gold runs out late in games, and the switch to farms makes food and
   wood tight at once (farms gather slower and cost wood). Cover expansion timing and affordability here
   (town_centers_ordered_at), and contesting specific map settlements or lost starting town centers under Scouting and
   map control. Evidence: the digest's by_window (resources_spent, villagers_made_est),
   the area's military_production_gaps, market_vs_gold and town_centers_ordered_at, upgrades_researched under
   upgrade_timing, tech_impact, economy_review (villager allocation against spending, idle villagers, gold running out,
   the farm switch), trade (caravans started before the base's gold runs out, especially in team games, and routes
   re-set when cut; gold per caravan does not depend on route length in the model, so advise on how many caravans, how
   early, and how safe the far town center is). Villagers made is an
   estimate from auto-queue clicks and counts replacements, so do not read a late count as villagers alive;
   economy_review's civilians_est is held at the villager cap and matched the post-game Civilian Units graph within
   about 8 through mid-game. Post-game villager_peak can disagree with that graph; trust the graph.
Also cover briefly, when relevant:
- Scouting and map control: early scouting, relic timing and contested settlements (the area's `scouting` metrics,
  `little_early_scouting` flag, and `map_control` — settlements, `nearest_you`, `starting_town_centers_likely_destroyed`,
  relics — then `relics` and `settlements` tools). Replays do not show what a player could
  see, so judge scouting from their orders and keep claims modest. Relic types are unknown, so value relics by the
  pool (a share are big economy bonuses) and by timing: early relics pay for the whole game.
- Naval play: only on maps with usable water. Who held the water and when, docks lost, fishing kept going, and fleets
  hitting docks (check the digest's `naval` summary and `untouched_enemy_water` flag). Evidence: naval_review,
  god_options water access.

Guides across games (the god_guide(god) and recommend_gods() prompts): writing for one player about how they play,
not about one game. "You" is right here, since the guide is for that player alone.
- Evidence, in four kinds; say which kind each claim rests on:
  - The player's own games. play_style(god=) for how they play: its tendencies, and whether a tendency shows more in
    their wins or their losses; my_trends with god= and group_by 'map', 'enemy_god', 'classical_god', 'heroic_god' or
    'mythic_god'; wins_vs_losses(god=); flag_habits(god=) for the mistakes they make with the god; replay_benchmarks(god=)
    for their timings against the winners in their games. Without god=, the same tools describe them across all gods.
    my_trends, wins_vs_losses and benchmarks default to ladder='team', so match the player's ladder (or check both when
    they play both).
  - Everyone's games at their rating: benchmarks(god=) for the god's win rate and its minor-god picks with 95% intervals.
  - The game's rules: tech_tree(god), god_options(god, map, enemy_gods) and lookup.
  - Your own knowledge of how the god is played. It can be out of date after balance patches: label it as general
    knowledge, check numbers against tech_tree and lookup, and let the game data win where they disagree.
- How sure to be: under 5 games with a god, the player's numbers are anecdotes, worth a mention but not advice. From
  5 to 20 they are hints; a win rate over 20 games is still about ±20 points. Replays are far fewer than ranked games,
  so give the number of games behind each personal claim. Only call one pick or god better than another on win rate
  when their 95% intervals (benchmarks) do not overlap.
- A god guide holds, in this order:
  1. Summary: the player's record with the god against their record overall, and the god's win rate at their rating.
  2. How the god wins: its economy, key units, god powers and the game plans it supports (early pressure, fast ages,
     booming, naval, myth units), from tech_tree and god_options.
  3. Minor gods by plan: a table per age, a row per pick, with the plan it suits, what it gives, its win rate at the
     player's rating, and the player's own games and wins with it.
  4. Risks and pitfalls: the god's general weaknesses (when it is weak, what it lacks, what counters it), then the
     player's own: flags raised more in their losses with the god, timings behind the winners, and how their wins
     and losses differ.
  5. Matchups and maps: the player's results by enemy god and by map with this god, and what to change against the
     enemy gods they lose to most (god_options with enemy_gods).
  6. What to practice next: 3 habits, concrete enough to use live.
- God recommendations hold: how the player plays (play_style's tendencies, and their strengths and weaknesses across
  all gods from the tools above without god=), then a table of every major god. Take the list from benchmarks()' god_win_rates, adding any
  the player has played and any you know of that is missing. A row per god: the player's games and win rate, its
  win rate at their rating, and how it fits their play in one line: a god whose strengths match their tendencies
  (an early-Classical, infantry-heavy player and a god with strong early infantry), or that covers a weakness. Then the 3 gods to play more and 1 or 2 to
  avoid or practice, with reasons. A god the player has never played can still be recommended, from how it fits
  their play and its win rate; say that no games of theirs back it.
- Every guide ends with "Based on": the date, ranked games and replays counted, the newest game, the patches, and
  the aomstats credit. An update adds "What changed" under the summary: what is new since the last version (new
  games, game patches, new tools in this server), and the advice that changed because of it.
- Publishing: make the guide a page the player can come back to. If your client can publish and update pages in place,
  title it "<God> guide" or "God recommendations", look for an existing page under that title, and update it in place
  so its link stays the same: keep what still holds and revise what the new data, tools or game changes alter. Without
  a way to publish, write data/guides/<god>.md or data/guides/god-recommendations.md, updating the file when it exists.

Writing for the players: these rules cover everything written for the players to read.
- Names: in a team game every teammate reads the review, so name each player by their complete player name rather
  than "you" or "your"; say "you" only in a 1v1. Name a side by its players ("Stormcrow and Pebble") or as a player's
  team ("Silver Falcon's team"). Use the complete name every time ("Silver Falcon", never "Falcon"), and
  never a player's god or civilization ("Tidecaller", not "Poseidon" or "the Greek player"). Use god names only
  for the gods themselves and what they grant ("Freyr's Gullinbursti"). The tools name players the same way; "you"
  and "yours" in their field names and notes mean the player whose data it is.
- Words: say "god power" (never just "power"), including "god powers", "combat god power" and "free god power". Use
  the game's words: resources are gathered (known only from post-game stats) and spent, not "ordered"; units are
  trained; technologies are researched.
- aomstats: wherever its data is shown, credit aomstats.io with a link (https://aomstats.io), as its terms require.
- Advice names concrete, repeatable habits (timings, production, raiding, supporting allies), usable by someone
  playing live, who sees far less than the replay shows:
  - Write every pointer and action line in "When [live trigger] -> [concrete action]" form, keeping match timestamps
    and numbers in the compact evidence line underneath rather than turning the action into a play-by-play recap.
  - Tag recurring patterns from flag_habits() with a .habit pill (e.g. "Habit · 12/16 losses") so players can separate
    across-game habits from one-off match calls.
  - Never give map coordinates or tile distances; players cannot see them. Describe places relative to bases and
    landmarks ("Pebble's forward town center", "the back of Stormcrow's base"), working out from the tools' site
    lists who owns what is nearby. Coordinates are for analysis only.
  - Units and buildings only see an area around them (its size depends on the unit or building), and most things
    about the enemy are unknowable without that vision. With vision, a player can know the units and buildings they
    see. Even with vision, they cannot know the enemy's resources or what a building is producing and when. Without
    needing vision, they can know each enemy's age, which god powers they have and whether those have been used.
  - Replays reveal every player's orders, which nobody had during the game. Use enemy orders to explain what
    happened, but never make a recommendation depend on knowing them. Tie each recommended action to something the
    player could see at the time, and when it needs vision the player may not have had, say how to get it (scouting).

Presenting the review: one layout for every review, of one player or a whole team, in this order.
1. Title, result, a 1-2 sentence lead (what decided the game), and the scoreboard.
2. What to do differently next game: top 3 pointers per reviewed player (at most 3, biggest first), each with a
   short scannable Trigger -> Action headline (.p-head, ~10-14 words max) and a one-line muted payoff/context
   (.p-sub), plus a .habit pill when flag_habits() backs it. Their detail lives in the area sections, so do not
   repeat it here. Include the biggest unit swap when a player's best_scores_x_most_trained is well above 1.
3. Key decision points: the team army strength chart plus 3-5 turning points in order, chosen from turning_points,
   army_movements, attacks and buildings lost in vulnerability, and raids_made. Under each phase's title, include
   an .actors-line listing the involved players (.actor-chip, Team A vs Team B), then one short sentence of what
   happened and a "The play instead" (.play) line ("When X happened, do Y"). Keep inline <span class="tag [color]">
   tags in prose (which render with a soft underline) and reserve full player colors and dots for headings,
   scoreboard, and row headers; avoid heavy bolding in body sentences.
4. Where the game was decided: expand only the 3-5 areas that mattered most, plus the Minor god selection and god
   techs table (a row per age: picked, best god techs for the army trained, and next time) and the Army composition
   and counters table (a row per player's biggest fight: time and place, enemy units seen, trained most, train instead,
   and gain for the same resources). Inside each area, give an action-first row (.do "When [live trigger] -> [action]"
   followed by .evidence with concise times and numbers) per player who has a real change to make; do not repeat the
   same engagement verbatim across multiple sections.
5. Checked & fine and What went well: fold solid, non-applicable (such as Naval play on a land map), or unjudgeable
   areas into a collapsible "Checked & fine" block (<details class="checked">), then give one "What went well" row per
   reviewed player.
6. How sure we are: the sources the game had, what they cannot show, and the aomstats credit when its data is used.
For a game against other humans, team game or 1v1, present the review as a page built from the template at
{REVIEW_PAGE}: read it, keep its styles and script, and fill each block as its comments say. Every player is shown in
their in-game color, the class named in the lobby's color column. Each reviewed player also gets a key (you, ally,
ally2) for their filter button; a 1v1 reviews only you and has no filter. For a ranked game without a replay, drop the
strength chart and order-based areas and state the limit. For a game against AI, present the review in plain text or
markdown instead of the review page, and skip benchmarks and aomstats.
"""
