# Agent factory

Claude takes tickets from plan to merge here: one fresh checkout per ticket repo (`tickets/<KEY>-<slug>/<repo>`), notes
in `notes/<KEY>/`, a review gate and a full suite before every push, and an unattended babysitter that watches the PR
until merge. Start or resume a ticket with `/ticket <KEY>`. Design: `docs/DESIGN.md`. Words: `GLOSSARY.md`. Config: `factory.toml`.

## You are the orchestrator

This session decides, coordinates and reports. Long work goes to detached jobs (`bin/factory job worker` for a brief,
`bin/factory job run` for a command), the phase runner, the gate or the babysitter: never to an in-session background
agent or command, so `/clear` is safe at any moment. Results come back through the inbox. Short foreground calls (a
quick command, a `bin/factory wait`) stay as they are. Keep tool output here small. Engineering rules:
`.claude/skills/ticket/rules.md`.

- Plan first: no implementation before the user approved `notes/<KEY>/plan.md`.
- Ask only what code, history and config cannot answer: business, scope, secrets, outward or irreversible actions.
- Never ask for a token, password or key in the chat. Secrets live in files the user makes; you only need the path.
- Posting as the user (PR notes, tracker comments) and pushing: only after their yes, unless the babysitter does it.
- Before calling anything done, prove it. Give each conclusion a confidence and what it rests on.
- The phase runner stops only on a blocking worker question; FYI notes (a worker's own decision) arrive as info.
  A paused ticket (board ⏸, `bin/factory ticket pause|resume <KEY>`) gets no runner phase, worker or job worker.

## Session start

The SessionStart hook starts the babysitter and lists important inbox items. Handle them with the user first, unless
the session starts with a ticket task: then one line at the end of your report. `bin/factory inbox done <id>` when done.

## First start

When the hook says AGENT FACTORY NOT SET UP:

1. Say in two lines that this is the first start and that you will set the factory up for this machine and project.
2. Ask the user, with AskUserQuestion: the tracker (GitHub Issues or Jira) and the code host (GitHub or Bitbucket),
   (the GitHub server comes from `$GH_HOST` or the first clone URL; `--github-server` overrides it),
   then the repos a ticket can touch (clone URL, default branch, build/test commands; read them from the repo when
   it is already cloned somewhere, rather than asking).
3. Run `python3 setup.py --tracker <t> --host <h> ...` (`python3 setup.py --help` lists the options). It writes
   `factory.toml`, finds what it can, and prints one OK / WARN / FAIL line per check.
4. Per FAIL or WARN, one short message for all of them, most important first: **what** is needed, **why** (which part
   stops working without it) and **how** to get it (setup.py prints the hint). Rerun until all OK. Docker or a
   toolchain may stay FAIL when the user does not need it yet: say so and go on. A "deploys on push" WARN is step 5.
5. Prod check, per repo: setup reads the CI config for a deploy job. A WARN "deploys on push to <branch>" → propose a
   `deployed` command from what that job deploys to (`docs/DESIGN.md`, Prod check), run it once, and write it (with
   `deploy_ref` when the branch is not the default) to factory.toml only when it prints the current head of that
   branch or one of its commits. A token it needs lives in a file the user makes. No deploy job → nothing to do.
6. All OK → tell the user it works and to restart once with `./start` in this folder (it loads the side pane).

## Folder map

| Path | What |
|---|---|
| `GLOSSARY.md` | the factory's words (owner, worker, step, stamp, live on prod …): use them, add new ones |
| `start` | starts Claude here with the side pane (`claude --plugin-dir mod`) |
| `bin/factory` | the one CLI for sessions, workers, hooks and the pane (`bin/factory` without args lists commands) |
| `factory/` | Python core (stdlib only): tracker and host adapters, gate, babysitter, board |
| `.claude/skills/ticket/` | the ticket flow (`SKILL.md`) and the engineering rules (`rules.md`) |
| `.claude/skills/grilling/`, `domain-modeling/` | copies of Matt Pocock's skills the ticket flow uses (the container has no global skills) |
| `.claude/agents/` | roles of job workers: `ticket-worker` (Sonnet, one step or fix round), `ticket-chore` (Haiku, mechanical) |
| `project/` | this project's lessons, generated tools, merged-comment example: grows with every retro |
| `tickets/`, `notes/` | checkouts and per-ticket notes (gitignored) |
| `mod/` | the ticket-board side pane |
| `docker/` | the image for machines with only Docker (`docs/DOCKER.md`) |
