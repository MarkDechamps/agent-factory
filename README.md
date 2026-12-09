# Agent factory

A Claude Code workspace that takes tickets from plan to merge with as little of your attention as possible, without
trading away quality, and at low cost.

- `/ticket <KEY>`: fresh checkout per repo → read the ticket → grill and plan (you approve) → implement with cheap
  workers → review gate → full suite → push → hand over.
- **Phase runner**: `factory ticket run <KEY>` takes an approved plan to ready-to-push unattended, one fresh headless
  run per phase, with optional acceptance tests written from the plan's scenarios first and locked. Only a blocking
  worker question stops it; a pause (the board's ⏸ button, `factory ticket pause <KEY>`) stops it after the running
  phase, and `factory ticket resume <KEY>` continues.
- **Review gate**: a fresh headless reviewer per commit, with rules taken from the default branch (a branch cannot weaken
  its own review). Findings carry over from round to round; later rounds re-check only the delta on a cheaper model.
- **Push rule**: Claude can only push a commit the gate stamped CLEAN and the full suite stamped green. A git `pre-push`
  hook enforces it, however the push is typed. You push by hand freely.
- **Babysitter**: an unattended daemon watches every PR until merge. Polling is free (git + REST); a headless worker
  starts only for a real event: new review threads, failed CI, conflicts, a merge that needs a hand-over comment.
- **Inbox + side pane**: what needs you waits in the ticket-board pane and the session-start summary, decisions that
  are yours first.
- **Self-improving**: each ticket's retro turns repeated mechanical work into scripts under `project/tools/` and
  environment facts into `project/lessons.md`.

Supports GitHub (issues + PRs + Actions, also GitHub Enterprise Cloud and Server) and Jira + Bitbucket (PRs +
Pipelines), in any combination.

## Needs

Linux, macOS or WSL2 with git ≥ 2.38, Python ≥ 3.11, Claude Code. For GitHub: the `gh` CLI logged in (or a token file).
For Jira / Bitbucket: an Atlassian API token in a file (`chmod 600`).

Only Docker on the machine? Run it all in one container: `docs/DOCKER.md`.

## Start

```
git clone <this repo> ~/agent-factory && ~/agent-factory/start
```

On the first start Claude asks which tracker and host you use and which repos tickets touch, writes `factory.toml`
(`setup.py`), and checks every login. Restart once after that with `./start`, then: `/ticket <KEY>`.

Always start with `./start`: it loads the ticket-board side pane. Plain `claude` works but has no pane.

Useful commands: `bin/factory board`, `bin/factory inbox`, `bin/factory cost`, `bin/factory babysitter status`.
Design: `docs/DESIGN.md`. Tests: `python3 -m unittest discover -s tests`.
