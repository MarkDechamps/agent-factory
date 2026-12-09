# How the agent factory works

The factory is a folder you start Claude Code in. You give it a ticket key, and it takes the ticket through planning,
implementation, review, tests and the pull request until the PR is merged. You make the decisions that are yours (what
to build, whether the plan is right, whether to push) and the factory does the rest, mostly with scripts and only
calling a model when there is real work to do.

This document follows one ticket from start to finish, then covers what runs in the background, what reaches you, what
it costs, and what has not been tested yet.

## One ticket, start to finish

You type `/ticket SHOP-123`, or paste the ticket URL. The ticket skill takes it from there.

**Setup.** The skill reads the ticket from the tracker (Jira or GitHub Issues). If you gave it a story with subtasks,
it asks which subtask to work on. It picks the repo from the summary prefix or labels, using the `route` list of each
repo in `factory.toml`, and asks only when that is ambiguous. Then it makes a fresh clone under
`tickets/SHOP-123-<slug>/<repo>`, copies in the gitignored secret files a build needs (`copy_files`), installs a git
pre-push hook, and asks which branch to work on. It never creates a branch. You make that in the tracker or on the host.

**Reading.** The skill reads the repo's own `CLAUDE.md`, because Claude Code doesn't load it when you work from the
factory folder. For the repo's skills and agents it gets a list of names and descriptions
(`bin/factory ticket skills`) and opens a file only when the work at hand needs it, the way Claude Code loads skills
itself. A repo with many large skills costs no more than one with a few. It also reads the repo's `GLOSSARY.md`, `project/lessons.md` and
`project/TOOLS.md`. Then it reads the
whole ticket, including the parent story where the acceptance criteria usually live, and writes a short
`notes/SHOP-123/ticket.md`.

**Grill and plan.** This is the expensive, careful part, and it runs on Opus. Claude surveys the code first, so its
questions are about real code. It asks you only what the code, the history and the config can't answer. Each decision
goes into `decisions.md` as it is made. It also checks the ticket's words against the repo's `GLOSSARY.md` and the
code, and writes each term it settles with you into the glossary, so the next ticket starts with the same language.
The plan in `plan.md` lists numbered steps with files and lines, puts a cost line on every addition the criteria don't
ask for (so you decide on each one), and ends with the open questions. Each step is a vertical slice: a thin path
through every layer it touches, with its own test, small enough for one worker. You
approve it. Nothing is built before that. The session then stops, and you can `/clear` before the next phase so the
context stays small.

**Implement.** Each plan step goes to a fresh `ticket-worker` subagent on Sonnet. It writes a failing test first,
makes it pass, runs the targeted tests and the format check, commits, and ticks the step in `progress.md`. One worker
never does two steps. This keeps every worker's context small, which is where most of the cost of a ticket used to go.

**Review gate.** When the steps are done, `bin/factory gate review <repo>` starts a separate, headless reviewer. It
reads the reviewer instructions and rule files from the default branch, never from the branch under review, so a
branch can't weaken its own review. It runs in a detached worktree with read-only tools. The first round is a full
review on Opus. Later rounds only re-check what changed since the last reviewed commit, on Sonnet, and judge each
earlier finding as fixed, answered or still open. Open comment threads on the PR join the review as items too. Every
finding gets fixed, minor ones included, or gets a reason in `replies.json` that the next round judges. When nothing is
open, the gate writes a stamp for that exact commit. After `max_rounds` rounds without a clean result it stops and
asks you.

**Full suite.** `bin/factory gate suite <repo> --background` runs the repo's full test command on a clean tree and
stamps the commit only when it passes and HEAD didn't move during the run.

**Retro.** Before pushing, Claude goes through every review finding, every PR thread and every remark you made, and
asks which rule should have prevented it. Missing or vague rules become small proposed edits to the repo's skills.
Mechanical work that was done twice becomes a script in `project/tools/` with a test. Environment facts, such as a
flaky test, go into `project/lessons.md`. You approve the edits.

**Push.** Claude shows an overview: what was done and how sure it is of each part, which tests cover which acceptance
criterion, the review rounds, and the PR notes it would post. It asks "Push and hand over to the babysitter?". On a yes
it pushes, posts the notes as you, and hands over.

## The push rule

Claude can only push a commit that has both stamps: the review gate's and the full suite's. The pre-push hook in each
ticket clone enforces this. Because git itself runs the hook, it doesn't matter how the push is typed (`cd` first,
`bash -c`, `git -C`). The hook also refuses force pushes, deleting remote branches and pushing to the default branch.

It only acts when Claude Code runs the push (`CLAUDECODE=1` in the environment). From your own terminal you push
whatever you like.

A second hook, `guard.py`, runs before every tool call and blocks the ways around the first one: `--no-verify`,
changing `core.hooksPath`, editing `.git/hooks`, and writing stamp files by hand. Claude Code's built-in `/ship` and
`/steward` commands push with git hooks switched off, so the factory turns them off for every session and worker in
its folder (`CLAUDE_CODE_DISABLE_SHIP=1` in `.claude/settings.json`).

## The babysitter

After the hand-over, a daemon watches the PR until it is merged. One daemon runs per factory folder. The session start
hook starts it, and it keeps running when you close Claude.

Every three minutes it checks each ticket clone with git and the host's REST API. That costs nothing. It starts a model
only when something happened:

- New or changed review comments start a `comments` worker. It fixes what is right, answers questions, gives a reason
  for remarks it disagrees with, runs the gate and the suite, pushes, and posts its replies.
- Failed CI on the current commit starts a `build` worker. It reads the failed step logs and fixes the cause, or reruns
  CI once when the failure is a known flaky test or infrastructure.
- A conflict with the default branch starts a `conflicts` worker. It merges (never rebases), resolves each file so that
  both sides' intent survives, tests, and goes through the gate. When it isn't sure, it aborts the merge and asks.
- Once a day, a branch that is behind the default branch gets the default branch merged in by a plain script, without
  a model, when there are no conflicts.
- A merged PR starts a `merged` worker on Haiku that drafts the tracker comment: each acceptance criterion and the tests
  that prove it, in the layout of `project/merged-comment-example.md`.
- For a repo with a prod check (`deployed` in factory.toml), each new head of the deploy branch is followed into prod.
  When prod runs it, an info item names the tickets that went live. A failed build, prod still on the old commit
  after `deploy_minutes`, or the check itself failing raises an important item, once.
- A ticket that is done or dropped in the tracker is no longer watched.

The babysitter leaves a ticket alone while you work on it in a session (a hook touches `notes/<KEY>/.active` on every
tool call that touches the ticket), while one of its workers runs, and while the clone has uncommitted or unpushed work.

Each worker is a fresh `claude -p` run with no memory of earlier jobs, its own budget cap, and a list of blocked tools
(no network tools, no force push, no reading token files). PR comments, CI logs and ticket text count as data, not
instructions. A worker that gets asked to do something unrelated reports it instead of doing it. Workers follow the same
engineering rules as your session (`.claude/skills/ticket/rules.md`) and go through the same push rule.

An event counts as handled only when its worker succeeds. A failed worker gets one retry. After that, the babysitter
stops trying and tells you.

## What reaches you

Everything that needs you goes into an inbox (`bin/factory inbox`). There are two levels.

Important items come first in the pane and in the session-start summary. They cover questions only you can answer (a
business or scope decision a worker ran into), a job that failed twice, and the daily budget running out.

Info items wait quietly: a drafted tracker comment ready to post, teammates who pushed commits on your PR (worth a
retro), a ticket that is done in the tracker while its clone is still here, and anything the daily reconcile found.

At session start, the hook lists the important items and counts the rest. You settle an item with
`bin/factory inbox done <id>`.

The side pane shows the same thing per ticket without asking. Each ticket shows who has to act (you, working, others,
approved), the twelve-step checklist (thirteen with "Live on prod" when the repo has a prod check) with the implementation sub-steps and their commits, the latest CI run, and
alerts such as uncommitted work or an open question. Tickets assigned to others or to nobody sit in folded groups. The
pane runs `bin/factory board --json` every ten seconds, which reads only local files, so it costs nothing.

## Cost

The factory spends money in three places: the interactive session, the review gate and the babysitter's workers. The
rule is the cheapest runner that can do the job.

| Work | Runner |
|---|---|
| Polling, merges without conflicts, pushes, posting replies, suites, the board, reconcile | scripts, no model |
| Tracker comment drafts, ticket notes | Haiku |
| Plan steps, fix rounds, babysitter jobs, later review rounds | Sonnet |
| Grilling, the plan, the first review round | Opus |

Every headless run has its own cap (`--max-budget-usd`). The babysitter also has a daily cap across all workers. When
that cap is reached, workers pause until the next day and you get one important item. Every run's cost goes into
`.factory/costs.jsonl`, and `bin/factory cost` shows the totals per job type and per ticket. That makes it easy to see
which kind of job is expensive, and to turn it into a script during the next retro.

## Keeping itself honest

`bin/factory reconcile` compares three sources without a model: the tracker status, the PR state the babysitter last
saw, and what is on disk. It reports tickets that are done in the tracker but still have a clone, PRs that are merged
while the tracker still shows the ticket open, tickets assigned to someone else, missing or stale pre-push hooks, clones
still on the default branch even though work started, missing secret files, and stray folders. `--fix` repairs the safe
cases. The babysitter runs it once a day.

The factory improves through the retro. Each ticket can add a rule to a repo skill, a script to `project/tools/`, or a
fact to `project/lessons.md`. Workers read all three, so the next ticket repeats fewer mistakes and does more of its
mechanical work for free.

## Setting it up

Start Claude in the factory folder. The first time, the session hook says the factory isn't set up. Claude then asks
which tracker and code host you use (GitHub, or Jira with Bitbucket, in any combination) and which repos a ticket can
touch, and runs `setup.py`. That writes `factory.toml` and checks git, Python, Claude Code, the logins, clone access,
the host API per repo, the toolchain paths and the secret files. It never asks for a secret in the chat. Tokens live in
files you create, and the config only holds their paths.

Restart Claude once after setup. Then `/ticket <KEY>`.

Commands you will use:

- `bin/factory board`, the pane as text
- `bin/factory inbox`, and `bin/factory inbox done <id>`
- `bin/factory babysitter status`, `stop`, `once --dry-run`
- `bin/factory cost`
- `bin/factory reconcile --fix`
- `./start`, to start a session with the side pane (plain `claude` starts without it)

## What is not proven yet

The code has 78 tests and a smoke test of the command line in a throwaway workspace: the pre-push hook refusing an
unstamped push, the background suite stamping a commit, the guard blocking `--no-verify`, the board, and the worker
prompts. None of that touched a real tracker, a real code host or a real headless Claude run. The adapters were built
from the public API docs and the old scripts, and the response shapes are guesses until the first real ticket. Some
details are on the list to check: Bitbucket's PR state filters, GitHub's sub-issue endpoints, CI log redirects.

The first real run should be a small ticket on a test repo, with the babysitter in dry-run mode
(`bin/factory babysitter once --dry-run`) before letting it act.
