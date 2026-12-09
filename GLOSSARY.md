# Agent factory

The language of the factory: how a tracker ticket travels from plan to merge and prod, who does the work, and what
the owner sees. Implementation lives in `docs/DESIGN.md`; this file only fixes the words.

## People and roles

**Owner**:
The one person the factory works for: approves plans, answers questions, says yes to pushes and posts.
_Avoid_: user, developer, me

**Orchestrator**:
The interactive Claude session: decides, coordinates and reports, but hands long work to others.
_Avoid_: main agent, session (for the role)

**Worker**:
One fresh headless run that does exactly one task (a plan step, a fix round, a diagnosis) and ends with a report.
The babysitter starts one per event, by kind (`comments`, `build`, `conflicts`, `merged`).
_Avoid_: subagent, bot

**Job**:
Long work the orchestrator hands off detached (`factory job run` for a command, `factory job worker` for a brief): it
outlives the session, holds a lock while it runs and reports back through the inbox, so `/clear` is always safe.
_Avoid_: background task, subagent; "job" for a babysitter worker (say worker, of a kind)

**Job worker**:
A worker started as a job (`factory job worker`): one headless run of a brief file, its report in
`notes/<KEY>/jobs/<name>.md`; it counts against the babysitter's worker cap.
_Avoid_: background agent

**Babysitter**:
The unattended daemon that watches tickets, PRs and prod, and starts workers only on a real event.
_Avoid_: watcher, cron

**Phase runner**:
The unattended run that takes a ticket with an approved plan to ready-to-push, one phase at a time.
_Avoid_: autopilot, pipeline

## Tickets

**Ticket**:
One tracker item the factory takes from plan to merge, named by its key (`GH-1`, `PROJ-123`).
_Avoid_: issue, task, story (for the factory's unit of work)

**Checkout**:
The fresh clone of one repo for one ticket, on the ticket's branch.
_Avoid_: worktree, workspace, clone

**Notes**:
The ticket's working memory outside the repo: what was asked, the plan, the decisions, progress and run logs.
_Avoid_: docs, log

**Archived ticket**:
A ticket whose work is over (merged, commented and live, or done/dropped with no checkout left): its notes moved whole
to `notes/archived/<KEY>/`, off the board; restoring brings them back.
_Avoid_: deleted, closed (closing removes the checkout)

**Paused ticket**:
A ticket the owner paused "after this step" (the board's pause button, `factory ticket pause`): the running phase
finishes, then the phase runner stops; no babysitter worker or job worker starts on it until it is resumed, and
resuming continues where it stopped.
_Avoid_: stopped, suspended, on hold

**Plan**:
The owner-approved list of steps for a ticket; nothing is implemented before the approval.
_Avoid_: design, spec

**Decision**:
One recorded choice on a ticket, with who made it and why.
_Avoid_: note, assumption

**Step**:
One stage of a ticket's checklist (setup, plan, implement, commit, gate, suite, retro, push, merge, live, close).
_Avoid_: phase (that is the runner's word), stage

**Current step**:
The step the ticket is on now; the board's arrow points at it.
_Avoid_: first open step, next step

**Skipped step**:
A step a later step outran, so it no longer needs doing.

**Ready to push**:
Gate clean and suite green on the final commit, retro done: only the owner's yes is missing.
_Avoid_: done, finished

**Live on prod**:
The ticket's merged work is the version prod runs, as the prod check confirmed.
_Avoid_: deployed (alone), released, shipped

## Quality

**Review gate**:
The automated review of every commit before a push; it repeats in rounds until no blocking finding is open.
_Avoid_: code review (for the gate), PR review

**Clean**:
The review gate's verdict when no blocking finding is open on the current commit.
_Avoid_: approved, passed

**Full suite**:
The repo's complete test command, run once on the final commit before a push.
_Avoid_: CI, all tests, build

**Stamp**:
The proof that the gate or the suite passed on one exact commit; a new commit voids it.
_Avoid_: check, badge

**Fix round**:
One worker run that fixes what the gate, the suite or a review asked for, then commits.
_Avoid_: iteration, retry

**Retro**:
The end-of-ticket look back that turns review remarks and repeated hand work into rules, lessons and tools.
_Avoid_: retrospective, postmortem

**Rule**:
An engineering instruction every worker follows, for every project.
_Avoid_: guideline, lesson

**Lesson**:
A fact about one project's environment that every worker should know (a flaky test, a setup quirk).
_Avoid_: rule, tip

**Project tool**:
A script the retro wrote for mechanical work that was done by hand twice.
_Avoid_: helper, utility

## Owner's view

**Inbox**:
Everything that needs the owner, as items: important first, info after.
_Avoid_: notifications, alerts

**Question**:
An important inbox item a worker raised that only the owner can answer and that blocks it (business or scope the plan
and decisions leave open, a secret, an outward or irreversible action); the ticket waits for it.
_Avoid_: blocker, alert

**FYI note**:
An info inbox item for a decision a worker took itself within the plan and the rules (recorded in `decisions.md`),
which the owner may want to revisit; the run goes on.
_Avoid_: question (for something that does not block)

**Board**:
The per-ticket overview in the side pane: who must act, the steps, CI and inbox items.
_Avoid_: dashboard, status page

**Who must act**:
The board's verdict per ticket: question, you, working, others, approved, paused or idle.

## Deploy

**Deploy ref**:
The branch whose head should end up running in prod.
_Avoid_: release branch (unless it is one), main

**Prod check**:
The project's own command that prints the commit prod runs; the babysitter compares it with the deploy ref.
_Avoid_: health check, smoke test
