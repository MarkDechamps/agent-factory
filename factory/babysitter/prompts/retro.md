Job: draft the retro (goal: zero review remarks on the next ticket). Draft only: change no rule, skill or tool file.
Read every round file under $notes/review/ and the fix runs in $notes/worker.log. For every finding: which rule in the
repo's skills, CLAUDE.md or reviewer agent should have prevented it? Missing or vague → the smallest rule edit (with a
short example when abstract). Exists but ignored → a process slip, no edit. Mechanical work done twice → a script for
project/tools/ (describe it; do not write it). Recurring environment fact (flaky test, setup quirk) → a line for
$lessons. A domain term missing or wrong in the repo's GLOSSARY.md → the entry.
Write $retro_file: a table remark → file → proposed change, then nothing else. No findings → write "No remarks."
Commit nothing (the notes folder is not a repo).
