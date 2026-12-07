Job: the full suite of $repo_name failed. Log: $suite_log
Read the end of the log and only the failures. Known flaky tests and setup quirks: $lessons.
A real failure → reproduce it with the targeted test, fix it, commit. A flaky test or an infra problem, code not at
fault → 'questions' (say which test and why you think so), and add a new flaky test to $lessons.
