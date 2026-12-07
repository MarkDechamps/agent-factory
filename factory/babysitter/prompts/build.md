Job: CI failed on HEAD (run $pipeline). Logs of the failed steps (tail): $logs
Read the end of each log first, then find the cause. Known flaky tests and infra issues: $lessons.
- A real failure → reproduce locally, fix (test first), commit, push steps.
- Infra or a known flaky test, code not at fault → $factory ci rerun $repo (allowed once per commit), and add the flaky
  test to $lessons when it is new.
- Unclear cause, or the fix touches scope or other teams' code → 'questions'.
