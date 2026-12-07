Job: handle the open comment threads on the PR, listed in $threads_file (id PR-<n>, path:line, whole thread oldest first).
Per thread:
- a change request that is right → make the change (test first), commit;
- a question → answer it;
- a remark that is wrong or out of scope → a short reason the commenter would accept;
- needs $owner → 'questions', no reply.
Write one reply per handled thread in $replies_file as {"PR-<n>": "text"}: a fix → "Fixed in <short sha>: <what changed>",
else the answer or reason. Address the commenter, short and self-contained, no internal ids.
Then the push steps (the gate also judges your replies). After the push run $factory gate notes $repo: it posts the
replies, resolves fixed threads and posts the gate's notes. No code change needed → skip the push, still run the notes.
