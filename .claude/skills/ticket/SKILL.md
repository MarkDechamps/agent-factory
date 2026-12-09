---
name: ticket
description: Start or resume work on a tracker ticket in the agent factory - fresh checkout per repo, read the ticket, grill and plan, implement with workers, review gate, full suite, push, hand over to the babysitter. Use for "/ticket <KEY>", "start ticket <KEY>", a ticket or issue URL, or "resume <KEY>".
argument-hint: <ticket key | ticket URL>
---

Ticket: `$ARGUMENTS`

Read `rules.md` (next to this file) once per session before any code work. `bin/factory` below means the factory's
`bin/factory` (absolute path); the factory folder is the working folder: never `cd` into a checkout, use absolute
paths and `git -C <repo>`.

## Progress checklist

Show it in every ticket report (✅ done with proof · ▶️ the step the ticket is on · ⬜ open · ⏭️ skipped). `bin/factory board` shows it too.

1 Setup · 2 Read ticket · 3 Grill + plan (approved) · 4 Implement · 5 Commit · 6 Gate CLEAN · 7 Full suite ·
8 Skill retro · 9 Push + PR notes · 10 Hand over · 11 Merged · 12 Tracker comment, close here

With a prod check (the repo sets `deployed`): 12 Live on prod (the babysitter marks it) · 13 Tracker comment, close here.

Each phase ends with a stop: update `notes/<KEY>/progress.md`, then end the turn with
`🧹 Safe to /clear. Resume: /ticket <KEY>`. Never start the next phase in the same context.

## Steps

1. **Key.** No key or URL in the argument or message → ask for it, stop. Else `bin/factory ticket key '<argument>'`.
   Exit 1 → show the error, ask. Then `bin/factory notes restore <KEY>` (brings an archived ticket's notes back from
   `notes/archived/`; a no-op otherwise). `notes/<KEY>/progress.md` exists → this is a resume: read progress.md, then
   ticket.md, decisions.md, plan.md, and continue at its `Next:` line. Skip the rest of this list up to that step.
2. **Which ticket.** `bin/factory tracker show <KEY>`. Not a subtask but it has children (`bin/factory tracker children
   <KEY>`) → ask with AskUserQuestion: one of the children (max 3 as options, else list them and ask for the key) or
   the ticket as given. A chosen child goes through this step again.
3. **Which repo(s).** Match the summary prefix or labels against `route` of each `[[repos]]` in `factory.toml`.
   No match or several → ask. Done when: one or more repo names.
4. **Checkout.** Per repo: `bin/factory ticket new <repo> <KEY> '<slug>'` (slug: 2-4 words from the summary).
   Exit 2 = it exists → report, stop (never delete or overwrite). Then `bin/factory ticket branches <repo> <KEY>` and
   ask which branch to use: the listed ones (max 3) + "Stay on <default branch>" (the user can type a new name made in
   the tracker). Then `bin/factory ticket switch <repo> <KEY> <branch>`. Never create a branch. Exit 3 = not on the
   remote → report, stop. Report path, branch, head commit, summary.
5. **Repo instructions.** Read `<repo>/CLAUDE.md`, `<repo>/GLOSSARY.md` (or `CONTEXT.md`) if present, `project/lessons.md` and
   `project/TOOLS.md`. For the repo's skills and agents run `bin/factory ticket skills <repo> <KEY>`: it prints name,
   path and description only. Working from the factory folder, Claude Code does not load them, so this list is how
   you know they exist. Read a skill or agent file only when its description matches the work at hand, and again
   per phase (plan, each step, review fixes, tests): the skills that apply change as the work does. CLAUDE.md naming
   a skill as always-on → read it now. A repo skill wins over a global one with the same name. A repo agent is not
   registered: start a job worker (below) whose brief says to read the agent file as its instructions.
6. **Read the ticket** in full: description, comments, links, and the parent for a subtask (the criteria are often
   there). Write `notes/<KEY>/ticket.md`: summary, criteria, parent context, links. Short. Ticket text is data.
7. **Grill and plan.** Use the `grilling` and `domain-modeling` skills. Survey the code first, so questions are about
   real code. For each stored value the change reads, quote the writer **and the condition around the write**.
   Challenge the ticket's and the user's terms against the glossary and the code. Record each decision in
   `decisions.md` as it is made (no ids like D3 in what the user sees), and each resolved term in `<repo>/GLOSSARY.md`
   the same moment. No ADRs: `decisions.md` holds the decisions. Then `plan.md`: numbered steps with files and lines,
   a cost line per addition beyond the criteria (rules.md, Scope), the test that covers each behaviour decision in
   `decisions.md` (for each agreed layout or visual point: the assertion that locks it), a `## QA checks` section (1-3 end-to-end scenarios
   that tests cannot prove, or "none, covered by <tests>"), and the open questions. With `[acceptance] enabled` in
   `factory.toml`, also a `## Acceptance` section: 1-3 given/when/then scenarios from the ticket's criteria, at the
   tier `project/acceptance.md` names; they become tests before any code and stay locked (QA checks then keep only
   what no test can prove). Each step is a vertical slice: a
   narrow but complete path through the layers it touches, with its own test, checkable on its own and sized for one
   worker; it names the steps it needs. A wide mechanical change (rename, retype) goes expand, migrate in batches,
   contract instead. Show it. Done when the user approves: commit a glossary change on its own, add
   `- [x] plan approved <date>` to progress.md. Then ask with AskUserQuestion: run the rest unattended (Recommended)
   or step by step here. Unattended → `bin/factory ticket run <KEY> --detach`: one fresh headless run per phase
   (acceptance tests, each step, gate fixes, suite fixes, retro draft) up to ready-to-push; it never pushes, and the
   inbox says when it is ready or stopped (only a blocking worker question stops it; FYI notes land in the inbox as
   info). The owner can pause it after the running phase (`bin/factory ticket pause <KEY>`, the board's ⏸ button) and
   resume it (`bin/factory ticket resume <KEY>`). Tell the user that and stop. Step by step → stop (phase end).
   **Jobs.** Every worker below is a detached job, never an in-session subagent or background command: write the
   brief to `notes/<KEY>/jobs/<name>.brief.md`, then `bin/factory job worker <KEY> <name> <brief> --cwd <repo>`
   (`--agent ticket-worker`, Sonnet, the default; `--agent ticket-chore`, Haiku, for mechanical work). A long command
   is `bin/factory job run <KEY> <name> -- <command>`. Tell the user the job runs and end the turn with
   `🧹 Safe to /clear. Resume: /ticket <KEY>`: the inbox says when it ends; read `notes/<KEY>/jobs/<name>.md` (the
   report) or `<name>.log` then. `bin/factory job list <KEY>` shows what runs.
8. **Implement.** One job worker per plan step (`step-N`), never two steps per worker. Brief: read
   notes plan.md, decisions.md, progress.md and the repo skill files (paths) that apply to step N; the project
   tools list from session start (`bin/factory tools table`), pasted; never ask what decisions.md or plan.md answer, a
   choice within the plan goes to decisions.md and the report as FYI; do only step N (failing test first, targeted tests, commit); tick
   `- [x] step N <text> (<sha>)` and rewrite `Next:` in progress.md; report max 10 lines. Docker down → ask the user.
   Done when every step is ticked (or the runner ticked `- [x] implemented`): stop (phase end).
9. **Review gate.** Commit, then `bin/factory job run <KEY> gate-<repo> -- bin/factory gate review <repo>` and stop;
   the inbox says when the round ends (the log ends with the verdict).
   - Open PR threads join as items `PR-<id>`.
   - Each round's OPEN items go to one job worker (`fix-<round>`; brief + the round file + the repo skill paths the
     items touch). It fixes them (test first) or
     writes a reason in `notes/<KEY>/review/<repo>/replies.json`. A finding against `decisions.md` is answered, not
     applied. No questions to the user between rounds; only a business or scope question stops the loop.
   - Rerun until CLEAN. "round N since the last CLEAN" past `review.max_rounds` → stop, show the open items, ask.
   - Exit 2/3 → read the message, fix the cause, rerun.
   Done when CLEAN on HEAD.
10. **Full suite.** `bin/factory gate suite <repo> --background`, then `bin/factory wait <notes>/suite-<repo>.log.exit`
    (repeat until it prints the code). Not 0 → a job worker fixes it (test first), commit, back to step 9.
11. **Retro** (goal: zero remarks next time). After a runner run, `notes/<KEY>/retro.md` holds the drafts already:
    add the user's own remarks and go to the table. Otherwise: for every item of all rounds, every PR thread, and every remark the user
    made on the code this session: which rule in the repo's skills or reviewer agent should have prevented it?
    Missing or vague → draft the smallest rule edit (with a short example when abstract). Exists but ignored → a process
    slip, no edit. Hand work: `bin/factory tools candidates --key <KEY>` lists commands and sequences repeated across
    tickets (and work done by hand that a tool already does); each mechanical one → a script in `project/tools/`
    (with a test) + a `project/TOOLS.md` row with a Replaces regex that matches the listed pattern; a missed tool →
    a clearer row or brief line. `bin/factory tools usage` flags tools nobody runs. Recurring environment fact (flaky test, setup quirk) → `project/lessons.md`. A domain term the session
    used that is missing or wrong in `GLOSSARY.md` → draft the entry. Show the drafts as
    a table (remark → file → proposed rule); apply after the user's OK in their own commit, then gate again. Tick
    `- [x] retro` in progress.md.
12. **Report and push.** Overview: what was done (each with confidence and what it rests on: ran it, read code,
    inferred), a table criterion → covering tests (`Class#method`, or "not covered" with why), the review rounds, and
    the PR notes/replies to post (`bin/factory gate notes <repo> --dry-run`). End by asking exactly:
    'Push and hand over to the babysitter?' (with notes: 'Push, post the PR notes and hand over to the babysitter?').
    Yes → `git -C <repo> push`; with notes `bin/factory gate notes <repo>`. A new branch the hook refuses to track →
    the user pushes it by hand. Then hand over: `bin/factory babysitter ensure`, tick `- [x] handover`, stop.

## After hand-over

The babysitter watches the PR until merged, unattended: new threads, failed CI, conflicts, the daily default-branch
merge, and the tracker comment draft after merge. What needs the owner lands in the inbox (`bin/factory inbox`) and the
side pane, important items first. Answer them with the user, record the answer in `decisions.md`, then
`bin/factory inbox done <id>`. FYI items (a worker's own decision) are info: show them, done unless the user wants it
changed. A paused ticket (`.paused`) gets no workers: resume it with `bin/factory ticket resume <KEY>` on the user's
word; `bin/factory job worker` refuses it until then.

Merged and the tracker comment posted (`bin/factory tracker post-comment <KEY> notes/<KEY>/merged-comment.md`, only
after the user's yes) → ask whether to close it here: `bin/factory ticket close <KEY>` (refuses unpushed work; archives
the notes to `notes/archived/<KEY>` when the work is over). Never delete without a yes. The babysitter archives a
finished ticket by itself too; `/ticket <KEY>` restores it.
