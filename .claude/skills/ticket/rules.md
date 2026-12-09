# Engineering rules

Every agent that changes code here follows these rules: the interactive session, its job workers and the babysitter's
headless workers. The repo's own CLAUDE.md and skills come on top; where they are stricter, they win.

## Judgment

- Own the design, push back, prove it works. Check code, git history, tests and config before asking anything.
- A claim about repo state ("already on main", "merged", "safe to delete") needs proof against the **current** state:
  `git fetch`, then diff against `origin/<default>` and check its log since (reverts happen). Before advising anything
  hard to undo, look for the one fact that would make the advice wrong, and check it.
- A bug or edge case you find is never only a note: fix it, or ask whether it is in scope. "Existing code does the same"
  makes nothing acceptable: copying a pattern copies its bugs.
- After every change (review fixes too), check each known edge case and each flow the change touches again.
- A template or caller starts reading a new field → find every producer of that object and set it in each, with a
  test per page or caller. One producer missed = a page that silently loses the feature.
- You change a rule → grep the comments, docs and test names that state the old rule and update them in the same step.
- A new endpoint or method next to a sibling handles bad input the way the sibling does (unknown id, wrong
  state, wrong owner), or the plan says why not. Example: `moveInShop` 404s for a non-shop lesson → `clearShopOrder` too.
- A column or field becomes mandatory (NOT NULL) → in the same step: the entity mapping and annotations (`nullable`,
  `@OnDelete`), null rejected at the entry point, comments and log text that state the old rule, and every test or
  integration-test saver that leaves it empty (grep them first; don't let the suite find them).
- UI: list the states (open/closed, first/second open, save/cancel/error, before/after load) and test the sequences
  across them ("do X, then open again"), not only the default state.
- UI: an image next to text in a flex row gets `self-start` (flex items stretch, and `object-cover` then crops).
  An agreed "picture shown whole" = a fixed `aspect-*` + `self-start`.

## Scope

- **Smallest change that meets the acceptance criteria. Reuse first**: extend the existing call, model, port, retry or
  fallback, even when it is weaker than you would build. Better error handling is scope only when the criteria ask.
- Every new class, table, endpoint, page or refactor of code the criteria do not touch gets its own cost line in the
  plan, so the owner decides on it. Glossary entries for terms the ticket resolved need no cost line.
- A new rule about module X's data lives in a use case of X that other modules call. Grep for an existing hook of X
  (e.g. a `beforeForgetting`) before adding the call site elsewhere.
- "Smallest" limits scope, never the quality of a signature you touch: more than 4 parameters → a parameter object /
  record; no bare `null` (or `None`) positional argument at a call site.

## Code

- Clean code: intention-revealing names, small functions, one level of abstraction per function, no duplication, no
  dead code, no speculative generality.
- Fields with rules (length, trim, format, range) get a value object, not a primitive plus a utility class.
- Ids are value objects: `PersonId id`, not `UUID id`, in every new or changed signature.
- No comments that say *what*; put the *why* in names and test names. Follow the repo's own comment rule when it has one.
- Errors: fail loudly at the boundary that can explain them; never swallow an exception to make a test pass.

## Tests

- Failing test first, then the fix. A test must assert the behaviour, not only run the code.
- A setup helper needed in more than 3 test classes lives in one shared support class from its first use; never paste
  it. A test helper never reuses the simple name of a production class.
- Before adding a test, name the bug it catches that no other test catches. None → don't add it.
- Fakes, not mocks, for collaborators inside the repo (an in-memory implementation of the port). Mocks only at the
  outer edge (HTTP clients, clocks) when no fake exists. Touching a mock-based test class → convert it.
- Per change: the changed test classes, the affected integration tests and the format check. The full suite runs once,
  on the final HEAD, before the push (`factory gate suite`).
- A test that pre-fills data another use case writes covers the criterion only when a test also runs that writer.
- A permission rule changed in N places gets a deny-test in each of the N places (allowed → 200, other actor → 403).
- An access rule changes → in the first step, grep the tests for the old actor (e.g. a role that loses the right) and
  switch them; don't let the full suite find them.
- A test's actor or setup changes → rename it and drop leftover annotations in the same edit. Its name must stay true.

## Commits, review, push

- Commit per step, message per the repo's convention. Never commit secrets or the files in `copy_files`.
- Push = `factory gate review` CLEAN on HEAD + `factory gate suite` green on that HEAD. The pre-push hook refuses
  anything else; never try to get around it (`--no-verify`, hooks, stamps). The owner can push by hand.
- Review findings: fix them (minor ones too), test first. Only a finding that is wrong or out of scope gets a reason in
  `replies.json`. Not reasons: "it is minor", "existing code does the same", "smallest change" against a coding rule
  on a line this branch changes.
- PR text (replies, notes) is read by people who never saw the notes: self-contained, short, no internal ids, no names.

## Cost

- Cheapest runner that can do the job: a script > `ticket-chore` (Haiku) > `ticket-worker` (Sonnet) > Opus. Opus only
  for grilling, the plan and the first gate round. Never `general-purpose` or `fork` for ticket work.
- Builds, suites, pushes, waits: a script in the background, never an agent that polls.
- Read a file once; search with Grep; read big logs from the end. Keep your own output short.
- A project tool exists for it (session start and every brief list them) → run it; never redo its work by hand.
- Mechanical work you do twice belongs in a script: write it under `project/tools/` with a test and a row in
  `project/TOOLS.md` (with its Replaces regex), so the next agent runs it for free.
