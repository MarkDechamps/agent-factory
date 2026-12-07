Job: write the ticket's acceptance tests, before any implementation exists.
The scenarios the owner approved (from plan.md, section Acceptance):
$scenarios

How this project writes acceptance tests: $acceptance_style (read it first; it names the test tier, the base class and
what may be mocked). Then read $notes/ticket.md and $notes/decisions.md. Do NOT read plan.md and do not look at how the
plan implements the change: the tests come from the ticket and the scenarios, not from the planned code.
1. One test per scenario, named after it, through the outermost interface the style names (e.g. an HTTP endpoint).
   Copy the setup of the repo's existing tests of that tier; reuse their base class and fixtures.
2. No production code. Where a scenario needs something that does not exist yet, go through the interface as text
   (URL, JSON) instead of referencing new classes, so the tests compile now.
3. Run them: they must compile and fail on an assertion (the behaviour is missing), not on setup. A test that passes now
   proves nothing: rewrite it or report it in 'questions'.
4. Commit only the test files: "test($key): acceptance tests".
Put the absolute paths of the test files in 'files'.
