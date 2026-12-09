# ticket-board mod

The agent factory's side pane: per ticket who must act (❓ open question · 👉 you · 🔄 working · ⏳ others · ✔ approved), the step
checklist with implementation sub-steps, the latest CI run and alerts (uncommitted work, inbox items). Click a ticket to
fold it; the "copy" row copies its resume command. Tickets assigned to others or nobody sit in folded groups.

It runs `bin/factory board --json` (no network, no LLM) every 10 seconds, only in a session started in a factory
folder. `/board` reopens the pane.

Load it: `./start` in the factory folder (runs `claude --plugin-dir mod`), or install it as a plugin from this repository.
