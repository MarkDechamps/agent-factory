# Agent factory: design

A Claude Code workspace that takes a ticket from plan to merge with as little attention from the owner as possible.
Goals, in order: **quality is never traded**, **low cognitive load** (the owner is interrupted only for decisions that
are theirs), **low cost** (scripts first, the cheapest model that can do the job, LLM runs only on real events).

## Pieces

| Piece | What | Where |
|---|---|---|
| Config | one `factory.toml` per workspace: owner, tracker, host, repos, budgets | `factory.toml` (gitignored), `factory.example.toml` |
| Python core | stdlib only (3.11+), one CLI: `bin/factory <group> <cmd>` | `factory/` |
| Tracker adapters | Jira, GitHub Issues: read ticket, children, status, comment | `factory/tracker/` |
| Host adapters | Bitbucket, GitHub: PR for branch, threads, reply/resolve, comment, pipeline status/log/rerun | `factory/host/` |
| Review gate | headless reviewer per commit, rules from the default branch, findings carried round to round, stamps | `factory/gate/review.py` |
| Suite | full test suite from config, stamps a green HEAD | `factory/gate/suite.py` |
| Push guard | git `pre-push` hook in every ticket checkout (only blocks when run by Claude) + PreToolUse hook that blocks bypasses | `factory/gate/prepush.py`, `factory/gate/guard.py` |
| Babysitter | unattended daemon: polls for free, starts a headless worker only on a real event | `factory/babysitter/` |
| Inbox | what needs the owner: `important` items first, `info` items after, in the pane and at session start | `.factory/inbox.jsonl` |
| Board | JSON snapshot per ticket for the side pane | `factory/board.py` |
| Ticket skill | interactive flow: ticket → checkout → plan → implement → gate → push → hand over | `.claude/skills/ticket/` |
| Phase runner | approved plan → ready-to-push, unattended, one fresh headless run per phase | `factory/runner.py` |
| Jobs | the orchestrator's long work, detached; results through the inbox | `factory/jobs.py` |
| Project pack | per-project lessons, generated tools, reviewer rules, QA notes | `project/` |

## Ticket layout

```
tickets/<KEY>-<slug>/<repo>/     one fresh clone per repo the ticket touches
notes/<KEY>/                     ticket.md decisions.md plan.md progress.md
notes/<KEY>/review/<repo>/       round-N.json, replies.json, pr-threads.json, posted.json
notes/<KEY>/state/<repo>.json    babysitter state per repo (flock + atomic write)
notes/<KEY>/worker.log           one line per worker run (summary, cost)
notes/<KEY>/jobs/                the ticket's jobs: <name>.brief.md .job.json .log .exit .md
notes/archived/<KEY>/            an archived ticket: the whole notes dir, moved once the work is over (`factory notes restore`)
```

Everything per repo is keyed by repo name: a ticket that touches two repos never mixes their PRs, findings or notes.

## Push rule

A commit may be pushed by Claude only when `<git common dir>/factory-stamps/review/<sha>` (gate CLEAN) and
`.../suite/<sha>` (full suite green) exist for **the tip commit of every pushed ref** (the pre-push hook reads the real refs
from git, so `cd x && git push`, `bash -c`, `git -C "$R"` all hit it). Force pushes and remote deletes are refused.
The hook only acts when `CLAUDECODE=1` is in the environment: the owner pushes from their own terminal freely.
`guard.py` (PreToolUse) blocks the bypasses: `--no-verify`, `core.hooksPath`, editing `.git/hooks`, writing stamps.
Claude Code's built-in `/ship` and `/steward` push with git hooks switched off, so `.claude/settings.json` sets
`CLAUDE_CODE_DISABLE_SHIP=1` for every session and worker in the factory folder.

## Babysitter

One daemon per workspace (`fcntl.flock` on `.factory/daemon.lock`: no heartbeat, the lock dies with the process).
Each tick, per ticket repo, for free (git + REST):

| Event | Action | Model |
|---|---|---|
| new/changed PR threads | worker `comments`: fix or answer, gate, suite, push, reply | `babysitter.model` |
| failed pipeline on HEAD | worker `build`: fix, or rerun once when flaky/infra | `babysitter.model` |
| conflicts with default branch | worker `conflicts`: merge, resolve both intents, test, gate, suite, push | `babysitter.model` |
| behind default branch (daily) | script merges and pushes when clean; conflict → worker `conflicts` | none |
| PR merged | worker `merged`: draft the tracker comment (criteria → tests) | `babysitter.cheap_model` |
| new `deploy_ref` head, per repo with `deployed` (not per ticket) | prod check: live → info item and `deployed` on the merged tickets; failed pipeline, lag past `deploy_minutes` or a failing check → important item, once | none |
| ticket done/dropped in tracker | stop watching | none |
| work over: merged + comment posted (+ live with `deployed`), or done/dropped with no checkout | archive: `notes/<KEY>` → `notes/archived/<KEY>`; never with unsaved work, a held lock, a fresh `.active` or open inbox items; check and move under the ticket lock | none |
| approved, idle pre-PR ticket (opt-in `resume`) | the phase runner | `babysitter.model` |

A paused ticket (Phase runner, Pause) gets no worker and no runner. A ticket is skipped while an interactive session works on it (`notes/<KEY>/.active` touched by a PostToolUse hook
within `babysitter.idle_minutes`), while its worker runs (`notes/<KEY>/.worker.lock` held), or with uncommitted or
unpushed work. An event is marked handled only when the worker succeeded; a failed worker is retried once, then goes
to the inbox as `important`. Each worker has `--max-budget-usd`; a daily budget pauses all workers and raises one item.

## Prod check

For projects where a merge deploys to prod. Per `[[repos]]`: `deployed` is a shell command (prelude and env of the
repo, 30 s timeout) that prints the commit sha prod runs; the first word counts, 7+ hex chars; exit ≠ 0 means prod is
unreachable or unhealthy. `deploy_ref` is the branch that deploys (default: `default_branch`), `deploy_minutes`
(30) how long prod may lag a new head. Empty `deployed` = off; the board then has no "Live on prod" step.

Each tick the babysitter reads the `deploy_ref` head (`git ls-remote`), the host's pipeline for it and the command's
output; state in `.factory/deploy-<repo>.json` (sha, first seen, status, what was reported). Every message goes out
once per head; a failing command once per failure streak. Live → the merged checkouts whose merge commit (or branch
head) is in the live sha get `deployed=<sha>` in their state, which ticks the board step.

Finding the command: setup reads the repo's CI config (`.github/workflows`, `bitbucket-pipelines.yml`,
`.gitlab-ci.yml`, `Jenkinsfile`). No deploy job → OK, check off. A deploy job → WARN; Claude proposes a command from
what the job deploys to, runs it once, checks the output against the `deploy_ref` head, and only then writes it.
Typical commands:

| Prod | `deployed` |
|---|---|
| HTTP endpoint with build info | `curl -fsS https://app.example.com/actuator/info \| jq -r .git.commit.id` |
| Kubernetes | `kubectl get deploy app -o jsonpath='{.spec.template.spec.containers[0].image}' \| sed 's/.*://'` |
| Docker on a server | `ssh deploy-host docker inspect -f '{{ index .Config.Labels "org.opencontainers.image.revision" }}' app` |
| Platform CLI | the platform's "current release" command, piped to the sha |

Tokens the command needs live in files the owner makes (`$(cat ~/.app.token)`), never in factory.toml.

## Phase runner

`factory ticket run <KEY> [--detach]` (`factory/runner.py`) takes a ticket from the approved plan to ready-to-push
without a session: every phase is a fresh `claude -p` run (or a script), and only the notes carry over, so no context
grows across phases and nobody has to `/clear`. It holds `notes/<KEY>/.worker.lock`, so the babysitter leaves the
ticket alone while it runs.

| Phase | What | LLM |
|---|---|---|
| acceptance (opt-in) | one run writes the plan's `## Acceptance` scenarios as tests (it sees the ticket and decisions, not the plan's steps); the script checks they fail, then locks them in `notes/<KEY>/acceptance.json` | one run |
| implement | one run per plan step until the worker reports none left | one per step |
| accept | locked tests unchanged (sha256), the ticket's acceptance tests green, timed against `acceptance.max_seconds` | only to fix |
| gate | review gate until CLEAN, then the full suite, until both stamps sit on HEAD | reviewer + one per fix |
| retro | drafts rule, tool and lesson edits into `notes/<KEY>/retro.md`, applied later only after the owner's OK | none when all rounds were clean |
| ready | one important inbox item: review, push and hand over in a session | none |

It never pushes: pushing stays the owner's yes. It stops with an inbox item on a blocking worker question, a run that
failed twice, the gate past `review.max_rounds`, `runner.budget_usd`, the daily budget, or a pause; a rerun continues
from the progress markers and the stamps. A worker's structured output keeps `questions` (blocking: the owner must
decide; important items, the run stops) apart from `notes` (FYI: a decision it took within the plan and the rules and
recorded in `decisions.md`; info items, the run goes on). Workers read `decisions.md` and `plan.md` before asking.

**Pause.** `factory ticket pause <KEY>` (the board's ⏸ button) writes `notes/<KEY>/.paused` (archived notes too). The
runner checks it before every phase (each worker run, review gate round, suite run, acceptance check), so the running
phase finishes; then it logs `paused after <phase>` in `run.log`, sets progress.md's `Next:` line, records `stopped`
in the marker and files an info item `<KEY> paused after <phase>`. While paused the babysitter starts no worker and
no runner on the ticket (it still watches; an event stays unhandled until resume) and `factory job worker` refuses
it. `factory ticket resume <KEY>` removes the marker and those items, and restarts `ticket run <KEY> --detach` when
the runner had stopped for the pause; a pause lifted while the phase still runs lets the run go on. The board shows
⏸ paused, or "pausing" while a phase still runs. Locked acceptance tests: `guard.py` denies edits to them, the hash check is the hard
gate. Acceptance tests run at the repo's integration-test tier (for Spring: MockMvc on one shared test context),
never through a browser.

## Jobs

The orchestrator never runs long work inside its session, so `/clear` is safe at any moment. A job runs detached
(`setsid`, like the phase runner) and outlives the session: `factory job run <KEY> <name> [--cleanup C] -- <command>`
runs a command in the current folder without the Claude session markers; `factory job worker <KEY> <name> <brief>`
runs one headless worker on a brief file (`notes/<KEY>/jobs/<name>.brief.md`), role and model from
`.claude/agents/<agent>.md` (`--agent ticket-worker` Sonnet, `ticket-chore` Haiku; `--model` overrides), from the
factory folder with `--add-dir` on `--cwd`, under the same deny list, budget, cost record and question handling as
every worker. Files in `notes/<KEY>/jobs/`: `<name>.job.json` (what), `.log`, `.exit` (written after the cleanup),
`.md` (a worker's report). On the end one inbox item: info when it passed, important when it failed or asked.
A job holds `<name>.lock` from its start (the starter claims it and hands it to the detached child, so a second job
of the same name is refused): the board shows 🔄, the babysitter leaves the ticket alone and counts job workers
against `max_workers`, and the ticket is not archived. Key `factory` is factory work that is no ticket.
A failing cleanup fails the job; whatever goes wrong, the job ends with `.exit` and an inbox item. A job that died
without one (killed, reboot) is found by the babysitter each tick: `.exit` "died" and one important item.
`factory job list [<KEY>]` shows running and finished jobs, archived tickets' too.

## Reconcile

`factory reconcile` compares the tracker status, the PR state the babysitter last saw and what is on disk, without
an LLM: tickets done in the tracker with a checkout left, merged PRs on tickets the tracker still shows as open,
tickets assigned to someone else, missing or stale pre-push hooks (e.g. after the factory folder moved), clones still
on the default branch with progress notes, missing `copy_files`, stray folders. `--fix` repairs the safe ones (hooks,
stale inbox items). The babysitter runs it once a day and files the rest as info items.

## Side pane (ticket board)

A Claude Code mod beside the chat, fed by `factory board --json` (no LLM). Layout:

```
⏸ pause ⏳ ▾ 6037 Ready for review…group-proforma  ← pause button (⏸ pause · ⏸ pausing… · ▶ resume); who must act: ❓ open question · 👉 you · 🔄 working (session/worker/CI) · ⏳ others · ✔ approved · ⏸ paused
      ✓ 1 Setup                                      steps: ✓ done · ▶ current · · open · ! needs action · - skipped
      ✓ 4 Implement
        ✓ 4.1 proforma lets group row through (548be…)   sub-steps from progress.md, with commit sha
      ▶ 10 Hand over to babysitter
      ci #698 ok                                     latest pipeline of the branch
👉 ▾ 6388 Ready to Imp…prepayment-fields
      ...
      5 uncommitted                                  alerts in red: dirty tree, open questions, inbox items
      ⚑ answer grilling question
  ▸ Unassigned (2)                                   folded groups: tickets assigned to others / nobody
updated 10:46 · /tickets · ❓ question · 👉 you · 🔄 working · ⏳ others · ✔ approved
```

Ordering: ❓ first, then 👉, 🔄, ⏳, ✔, ⏸. One click on a ticket folds it; the copy row copies its resume command. The
pause button runs `factory ticket pause|resume <KEY>`.

## Cost rules

- Polling, merges, pushes, posting replies, suite runs: scripts, never an LLM.
- Worker = one fresh `claude -p` per event or runner phase, no session persistence, its own budget cap.
- Gate: first round full review on `review.full_model`, later rounds re-check only the delta on `review.delta_model`.
- Every worker's cost lands in `.factory/costs.jsonl`; `factory cost` reports per worker kind (`job` for job workers)
  and per ticket.
- Self-improving: the PostToolUse hook logs every Bash call of sessions, subagents and headless runs to
  `.factory/calls.jsonl` (ticket from `FACTORY_KEY`, a ticket path, or the session's one ticket). `factory tools
  candidates` normalizes them (paths, keys, shas, quoted text) and counts commands and 2-3 command sequences across
  tickets, without an LLM; the retro turns the mechanical ones into a script under `project/tools/` (with a test) and a
  `project/TOOLS.md` row with a Replaces regex. Every prompt, brief and session start lists the tools inline, so they
  are seen without a file read. `factory tools usage` and the daily reconcile report tools that nobody runs and work
  done by hand that a tool replaces.
