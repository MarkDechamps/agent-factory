Job: one round of review-gate findings for $repo_name: $round_file
Each OPEN item: fix it (failing test first when it is about behaviour) or, when it is wrong or conflicts with
decisions.md, answer it in $replies_file ({"<item id>": "<reason>"}). A finding against decisions.md is answered, not
applied. A finding that is a business or scope question → 'questions'. One commit for the fixes. Do not rerun the gate.
