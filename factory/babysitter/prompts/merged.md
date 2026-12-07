Job: the PR was merged. Draft the hand-over comment for ticket $key: each acceptance criterion and the tests that prove it.
Change nothing in the repo; write only $comment_file. Merged diff: $diff_file (read it in parts).
1. Criteria: $notes/ticket.md (and decisions.md, plan.md). For a subtask the criteria are often in the parent: ticket.md
   says so. Need the live ticket? $factory tracker show $key.
2. Per criterion: find in the diff the code and the tests that prove it. Read the test: it must really assert the
   behaviour; a matching name is not enough.
3. Write $comment_file in Markdown, in the layout of $example (layout, not content): first line **$key**; then
   **Implemented in <repo> PR #<nr> (merged).** and one or two sentences; a table '#', 'Acceptance criterion', 'Status'
   (✅ Covered, 🟡 <part> covered, ⚪ Not covered); per criterion '### <n>. <title> <emoji>', one to three sentences
   stating the behaviour, then one '**Covered by:**' line and the tests as bullets grouped by class; last line
   **Not in this PR:** ... when parts are missing. No code fences.
$teammates
'pushed' stays empty. 'questions' only when a criterion is unclear or the change seems to miss one.
