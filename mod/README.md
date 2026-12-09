# ticket-board mod

The agent factory's side pane: per ticket who must act (❓ open question · 👉 you · 🔄 working · ⏳ others · ✔ approved ·
⏸ paused), the step
checklist with implementation sub-steps, the latest CI run and alerts (uncommitted work, inbox items). Click a ticket to
fold it; the "copy" row copies its resume command. The button before each ticket's name pauses it after the running
phase (`factory ticket pause <KEY>`) and resumes it (`factory ticket resume <KEY>`): it reads `⏸ pause` (not paused),
`⏸ pausing…` (paused, a phase still runs; a press lifts the pause) or `▶ resume` (paused). Tickets assigned to others or nobody sit in folded groups.

It runs `bin/factory board --json` (no network, no LLM) every 10 seconds, only in a session started in a factory
folder. `/board` reopens the pane.

Load it: `./start` in the factory folder (runs `claude --plugin-dir mod`), or install it as a plugin from this repository.
