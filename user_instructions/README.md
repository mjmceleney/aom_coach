# User instructions

Put your own instructions for Claude in this folder, one topic per `.md` file (for example `coaching_style.md`,
`sources.md`, `my_games.md`). Everything here except this README is git-ignored, so your files stay on your machine
and you can write whatever suits you.

Claude reads every file here at the start of a session in this folder (`CLAUDE.md` says to). The `coaching_guide`
tool also returns them, so they apply wherever the aom-coach server is used, even outside this folder. Where one of
your instructions conflicts with `CLAUDE.md` or with the aom-coach MCP server's instructions, yours wins.

## What works well

- **Say what to do, and why.** "Keep reviews under a page: I read them on my phone between games" works better than
  "be brief". The reason lets Claude handle cases the rule does not mention.
- **Be specific.** "Point out every time I float more than 1000 of a resource" can be checked; "focus on my economy"
  leaves Claude to guess what you mean.
- **Say when it applies.** "In 1v1 reviews, ..." or "When I ask about a god, ..." keeps an instruction from spilling
  into everything.
- **Override on purpose.** If you mean to replace a project rule, name it: "Use map coordinates in reviews (I watch
  replays with the coordinate overlay), even though the server instructions say not to."
- **Keep it short and current.** A few clear lines are followed more reliably than pages. Delete what no longer
  applies rather than adding a contradicting line below it.

## Useful kinds of instructions

- **About you:** your skill level and goals, the gods and ladders you play, what you are working on right now.
- **Coaching style:** length, tone, how much detail, what to put first, what to leave out.
- **Sources:** which websites Claude may use, if any. By default it uses only this project's tools, the game files
  and replays, and its own knowledge (see `CLAUDE.md`).
- **Working on the code:** preferences for how changes are made, tested or explained.

## What does not belong here

- **Passwords, tokens or keys.** Instructions are read into the conversation like any other text.
- **Changes everyone should get.** A fix to how the tools work belongs in the code or `CLAUDE.md`, so others benefit.
- **Waivers of other people's terms.** Instructions cannot switch off what third parties require, such as crediting
  aomstats.io wherever its data is shown.
