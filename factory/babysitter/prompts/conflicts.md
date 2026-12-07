Job: the branch conflicts with $default_branch, so the PR cannot be merged. Merge $default_branch in and resolve it.
1. $factory git merge-default $repo. Exit 0 = merged without conflicts after all: go to step 4. Exit 1 = merge in progress,
   it lists the conflicting files. Exit 2 = error: 'questions', stop.
2. Per file: read both sides (git -C $repo diff <file>) and the commits on $default_branch that touched it
   (git -C $repo log --oneline HEAD..MERGE_HEAD -- <file>, then git -C $repo show <sha> -- <file>). Resolve so that both
   intents survive. Never take one side just to make it compile. Remove every marker, then git -C $repo add <file>.
3. Not sure (both sides change the same behaviour incompatibly, a business rule, another team's code) →
   $factory git merge-default $repo --abort, one question per file (what each side changed, the choice to make), stop.
4. git -C $repo commit --no-edit. Prove it: compile, run the tests of the resolved files and of the code from
   $default_branch that this branch calls, and the format check. A failure caused by the merge → fix (test first), commit.
5. Push steps (the gate does a full review after a merge). Put the pushed short sha in 'pushed'.
