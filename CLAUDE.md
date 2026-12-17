### User instructions

Before starting work, read every file in `user_instructions/` except its README.md. They are this user's own
instructions and are not committed. Where one conflicts with this file or with the aom-coach MCP server's instructions,
follow the user instruction.

### Sources of information

Use internal sources: this project's tools and code, the game files and replays, and your own knowledge. aomstats data
reached through the project's tools counts as internal. Do not search or read external websites unless the user asks
for it in the conversation or a user instruction allows it, and then only as far as it allows.

Here are the most important priorities for this code base:

### Simplicity

Whenever possible, use the simplest solution. Be cautious when implementing features to consider if there are simpler options. Being simpler means:

1) Using less code when possible.
2) Using clear, easily understood code when there isn't a clear important reason to do something more complex (either to meet other requirements or to avoid a major performance cost).
3) Use easy to understand and descriptive variable and function names.
4) Be prepared to refactor code if it will contribute to simplicity.

### Understanding

Before making a change, make sure you understand the requirements well. If there is ever a time when you do not understand fully what is being asked, or if there is a design decision that needs clarification, please ask the user.

If a vague request is made, make as few assumptions as possible, and interview the user to gain clarification. If they say they do not care or have no preference, try to be consistent with other decisions that have been made in the project as a first priority, and if that is unclear, go for the most widely accepted, safe, and reliable choice. If there is a simpler choice, use that one if the user does not express a preference.

### Performance

Performance is a priority, but it is a lower priority than everything above this. When the above have been satisfied, then choose the most performant option.

### Documentation

Try to be clear in documentation. When implementing something complex, create a design document to explain the behaviors of the code. Request feedback on it for choice that you're uncertain about. And be sure to update the changelog for any larger changes.