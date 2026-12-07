Job: implement the next plan step, only that one.
1. Read $notes/progress.md, $notes/decisions.md and $notes/plan.md. The next step is the first one not ticked in
   progress.md ('- [x] step N ...'). None left → change nothing, set 'remaining' to 0 and stop.
2. Uncommitted changes you did not expect in a checkout → 'questions', stop.
3. Do that step: failing test first, then the change, the targeted tests and the format check. One commit.
   Acceptance tests (if $notes/acceptance.json exists) are locked: never edit them. They may stay red until the steps
   they need are done; a step the plan says makes one pass must make it pass.
4. Tick it in progress.md: '- [x] step N <text> (<short sha>)', and rewrite the 'Next:' line.
Set 'remaining' to the number of plan steps still unticked.
