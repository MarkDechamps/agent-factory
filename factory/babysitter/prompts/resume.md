Job: the interactive session on this ticket stopped after the plan was approved, before the PR. Continue it headless:
do only the remaining pre-PR steps, all in this run (no subagents).
1. Read $notes/progress.md (the 'Next:' line and step notes), decisions.md and the approved plan.md. Then
   git -C $repo log --oneline origin/$default_branch..HEAD and git -C $repo status. Uncommitted changes you did not
   expect → 'questions', stop.
2. Implement the remaining plan steps (failing test first, targeted tests, one commit per step). After each step tick it in
   progress.md: '- [x] step N <text> (<short sha>)' and rewrite the 'Next:' line.
3. Push steps. Only when origin/$branch exists ($on_origin): push. Otherwise do not push; put "push branch $branch and
   open the PR" in 'questions'. Never open a PR, never change the tracker.
A business or scope question, or an unclear plan step → 'questions', stop. Put the pushed short sha in 'pushed'.
