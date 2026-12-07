Job: draft the retro (goal: zero review remarks and no repeated hand work on the next ticket). Draft only: change no
rule, skill or tool file.
1. Review findings. Read every round file under $notes/review/ and the fix runs in $notes/worker.log. For every finding:
   which rule in the repo's skills, CLAUDE.md or reviewer agent should have prevented it? Missing or vague → the
   smallest rule edit (with a short example when abstract). Exists but ignored → a process slip, no edit.
2. Hand work. Commands and command sequences that agents ran by hand on this ticket and on others (counted by script,
   paths and ids normalized):
$candidates
   For each: worth a script? Yes when it is mechanical (no judgement), recurs, and a script is shorter to run than to
   redo. Then propose it for project/tools/: name, one-line what, usage, a Replaces regex that matches the normalized
   commands above, the full script (bash or python3, stdlib only) and its test. No → one line why.
3. Tools that exist but were not used on this ticket:
$by_hand
   For each: why it was missed (not in the brief, unclear row, wrong regex) and the fix (a clearer TOOLS.md row, a line
   in a brief or skill).
4. Recurring environment fact (flaky test, setup quirk) → a line for $lessons. A domain term missing or wrong in the
   repo's GLOSSARY.md → the entry.
Write $retro_file: a table remark → file → proposed change, then the proposed scripts in full. Nothing found →
"No remarks." Commit nothing (the notes folder is not a repo).
