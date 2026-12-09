"""Review gate, suite, PR notes, pre-push hook and guard against temp git repos with a bare origin. No network."""
from __future__ import annotations

import dataclasses
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from factory import config  # noqa: E402
from factory.gate import guard, prepush  # noqa: E402
from factory.gate.common import REVIEW, SUITE, has_stamp, stamp_path, write_stamp  # noqa: E402
from factory.gate.pr_notes import pr_notes  # noqa: E402
from factory.gate.review import FAKE_ENV, review, snapshot  # noqa: E402
from factory.gate.suite import exit_file, suite  # noqa: E402
from factory.host.base import PullRequest, Thread, ThreadComment  # noqa: E402

KEY = "GH-1"
OWNER = "Alex Example"
BOT = "review-bot"


def sh(cwd: Path, *args: str, env: dict | None = None, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(args, cwd=cwd, capture_output=True, text=True, env=env, check=check)


def git(cwd: Path, *args: str) -> str:
    return sh(cwd, "git", *args).stdout.strip()


def commit(repo: Path, name: str, text: str, message: str = "") -> str:
    (repo / name).parent.mkdir(parents=True, exist_ok=True)
    (repo / name).write_text(text)
    git(repo, "add", name)
    git(repo, "commit", "-q", "-m", message or f"change {name}")
    return git(repo, "rev-parse", "HEAD")


class FakeHost:
    """CodeHost with one open PR per branch and in-memory threads; records what is posted."""

    def __init__(self) -> None:
        self.thread_list: list[Thread] = []
        self.has_pr = True
        self.posted: list[tuple] = []

    def repo_slug(self, origin_url: str) -> str:
        return "alex/" + Path(origin_url).stem

    def pr_for_branch(self, slug: str, branch: str) -> PullRequest | None:
        if not self.has_pr:
            return None
        return PullRequest(7, "OPEN", "https://example.test/pr/7", branch, "main", "", "", "", False, OWNER)

    def threads(self, slug: str, pr: int) -> list[Thread]:
        return list(self.thread_list)

    def reply(self, slug: str, pr: int, thread: Thread, body: str) -> None:
        self.posted.append(("reply", thread.id, body))

    def resolve(self, slug: str, pr: int, thread: Thread) -> None:
        self.posted.append(("resolve", thread.id))

    def comment(self, slug: str, pr: int, body: str, path: str = "", line: int = 0) -> None:
        self.posted.append(("comment", path, line, body))


def thread(tid: int, *comments: tuple[int, str, str], resolved: bool = False, path: str = "app.py") -> Thread:
    return Thread(tid, path, 1, resolved, False,
                  tuple(ThreadComment(cid, who, f"2026-01-0{i + 1}T10:00:00Z", body)
                        for i, (cid, who, body) in enumerate(comments)))


def reviewer_output(findings=(), prior=(), verdict=None, usd=0.25) -> dict:
    blocking = sum(1 for f in findings if f["severity"] == "blocking")
    verdict = verdict or ("blocking" if blocking else "minor_only" if findings else "clean")
    return {"type": "result", "total_cost_usd": usd,
            "structured_output": {"verdict": verdict, "blocking_count": blocking, "coverage": "| ok |",
                                  "findings": list(findings), "prior": list(prior)}}


def finding(text: str, severity: str = "major", path: str = "app.py", line: int = 1) -> dict:
    return {"severity": severity, "path": path, "line": line, "text": text}


def judged(item_id: str, status: str) -> dict:
    return {"id": item_id, "status": status, "note": f"{status.lower()} because"}


class GitCase(unittest.TestCase):
    """A workspace with tickets/GH-1-thing/{api,web} cloned from bare origins, each on a feature branch."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        gitconfig = self.root / "gitconfig"
        gitconfig.write_text("[user]\n\tname = Tester\n\temail = t@example.test\n[init]\n\tdefaultBranch = main\n")
        env = {k: v for k, v in os.environ.items() if k not in ("CLAUDECODE", FAKE_ENV) and not k.startswith("GIT_")}
        env.update(GIT_CONFIG_GLOBAL=str(gitconfig), GIT_CONFIG_NOSYSTEM="1")
        patcher = mock.patch.dict(os.environ, env, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.tmp.cleanup)
        self.cfg = config.parse({
            "owner": {"name": "Alex", "display_names": [OWNER], "email": "a@example.test"},
            "tracker": {"type": "github", "repo": "alex/shop", "key_prefix": "GH"},
            "host": {"type": "github", "bots": [BOT]},
            "repos": [self._repo_cfg("api"), self._repo_cfg("web")],
            "review": {"delta_max_lines": 50},
        }, root=self.root)
        self.api = self._checkout("api")
        self.web = self._checkout("web")
        self.host = FakeHost()

    def _repo_cfg(self, name: str) -> dict:
        return {"name": name, "clone_url": str(self.root / "origins" / f"{name}.git"), "default_branch": "main",
                "suite": "test -f app.py", "reviewer": ".claude/agents/reviewer.md",
                "rules": [".claude/skills/*/SKILL.md", "CLAUDE.md"]}

    def _checkout(self, name: str) -> Path:
        origin = self.root / "origins" / f"{name}.git"
        origin.parent.mkdir(exist_ok=True)
        sh(self.root, "git", "init", "-q", "--bare", "-b", "main", str(origin))
        clone = self.root / "tickets" / f"{KEY}-thing" / name
        sh(self.root, "git", "clone", "-q", str(origin), str(clone))
        commit(clone, "README.md", "readme\n")
        commit(clone, ".claude/agents/reviewer.md", "---\nname: reviewer\n---\nMain reviewer prompt.\n")
        commit(clone, "CLAUDE.md", "rules on main\n")
        git(clone, "push", "-q", "origin", "main")
        git(clone, "checkout", "-q", "-b", "feature")
        commit(clone, "app.py", "print('hi')\n")
        return clone

    def advance_main(self, repo: Path, name: str) -> None:
        """A colleague's commit on origin/main (no conflict with the branch)."""
        other = self.root / "other"
        sh(self.root, "git", "clone", "-q", git(repo, "remote", "get-url", "origin"), str(other))
        commit(other, name, "theirs\n")
        git(other, "push", "-q", "origin", "main")
        sh(self.root, "rm", "-rf", str(other))

    def review_dir(self, repo: str) -> Path:
        return self.root / "notes" / KEY / "review" / repo

    def round(self, repo: str, n: int) -> dict:
        return json.loads((self.review_dir(repo) / f"round-{n}.json").read_text())

    def run_review(self, output: dict, repo: Path | None = None, full: bool = False) -> int:
        canned = self.root / "canned.json"
        canned.write_text(json.dumps(output))
        with mock.patch.dict(os.environ, {FAKE_ENV: str(canned)}), \
                redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            return review(self.cfg, repo or self.api, full=full, host=self.host)

    def sha(self, repo: Path) -> str:
        return git(repo, "rev-parse", "HEAD")


class ReviewTest(GitCase):
    def test_first_round_is_full_and_numbers_findings(self):
        rc = self.run_review(reviewer_output([finding("missing null check", "blocking"), finding("later", "followup")]))
        self.assertEqual(rc, 1)
        r = self.round("api", 1)
        self.assertEqual((r["mode"], r["model"], r["why"]), ("full", "opus", "first round"))
        self.assertEqual([f["id"] for f in r["new"]], ["R1-1", "R1-2"])
        self.assertEqual([f["id"] for f in r["open"]], ["R1-1"], "followups are not open items")
        self.assertFalse(has_stamp(self.api, REVIEW, self.sha(self.api)))
        cost = json.loads((self.root / ".factory" / "costs.jsonl").read_text().splitlines()[0])
        self.assertEqual((cost["kind"], cost["key"], cost["repo"], cost["usd"]), ("review", KEY, "api", 0.25))

    def test_delta_round_fixes_and_stamps(self):
        self.run_review(reviewer_output([finding("bug")]))
        commit(self.api, "app.py", "print('fixed')\n")
        rc = self.run_review(reviewer_output(prior=[judged("R1-1", "FIXED")]))
        self.assertEqual(rc, 0)
        r = self.round("api", 2)
        self.assertEqual((r["mode"], r["model"]), ("delta", "sonnet"))
        self.assertEqual(r["open"], [])
        self.assertTrue(has_stamp(self.api, REVIEW, self.sha(self.api)))

    def test_open_items_carry_and_unjudged_stay_open(self):
        self.run_review(reviewer_output([finding("one"), finding("two")]))
        commit(self.api, "app.py", "print('one fixed')\n")
        rc = self.run_review(reviewer_output(prior=[judged("R1-1", "FIXED"), judged("R9-9", "FIXED")]))
        self.assertEqual(rc, 1)
        r = self.round("api", 2)
        self.assertEqual([i["id"] for i in r["open"]], ["R1-2"])
        self.assertEqual({i["id"]: i["status"] for i in r["earlier"]}, {"R1-1": "FIXED", "R1-2": "OPEN"})
        self.assertIn("not judged", r["earlier"][1]["note"])
        commit(self.api, "app.py", "print('both fixed')\n")
        self.run_review(reviewer_output(prior=[]))
        self.assertEqual([i["id"] for i in self.round("api", 3)["earlier"]], ["R1-2"], "carried from round 2")

    def test_merge_of_default_branch_only_is_a_cheap_delta_round(self):
        self.run_review(reviewer_output())
        self.advance_main(self.api, "other.py")
        git(self.api, "fetch", "-q", "origin")
        git(self.api, "merge", "-q", "--no-edit", "origin/main")
        self.assertEqual(self.run_review(reviewer_output()), 0)
        r = self.round("api", 2)
        self.assertEqual(r["mode"], "delta")
        self.assertIn("own diff is unchanged", r["why"])

    def test_merge_with_branch_changes_is_a_repeat_full_round(self):
        self.run_review(reviewer_output())
        self.advance_main(self.api, "other.py")
        git(self.api, "fetch", "-q", "origin")
        git(self.api, "merge", "-q", "--no-edit", "origin/main")
        commit(self.api, "app.py", "print('more')\n")
        self.run_review(reviewer_output())
        r = self.round("api", 2)
        self.assertEqual((r["mode"], r["model"]), ("full", "sonnet"))

    def test_new_pr_thread_revokes_the_stamp_of_the_same_commit(self):
        self.assertEqual(self.run_review(reviewer_output()), 0)
        sha = self.sha(self.api)
        self.assertTrue(has_stamp(self.api, REVIEW, sha))
        self.host.thread_list = [
            thread(100, (101, "Sam Reviewer", "why a print?")),                          # open
            thread(200, (201, "Sam Reviewer", "rename"), (202, OWNER, "done")),           # owner answered last
            thread(300, (301, "Sam Reviewer", "typo"), resolved=True),                    # resolved
            thread(400, (401, BOT, "possible bug")),                                      # bot: reviewer
        ]
        self.assertEqual(self.run_review(reviewer_output(prior=[judged("PR-400", "ANSWERED")])), 1)
        self.assertFalse(has_stamp(self.api, REVIEW, sha))
        r = self.round("api", 2)
        self.assertEqual([i["id"] for i in r["open"]], ["PR-100"])
        pr_threads = json.loads((self.review_dir("api") / "pr-threads.json").read_text())
        self.assertEqual([i["id"] for i in pr_threads["items"]], ["PR-100", "PR-400"])
        handled = json.loads((self.review_dir("api") / "pr-handled.json").read_text())
        self.assertEqual(handled, {"PR-400": 401})
        self.assertEqual(self.run_review(reviewer_output(prior=[judged("PR-100", "FIXED")])), 0,
                         "PR-400 stays handled until a new comment arrives")

    def test_state_is_per_repo(self):
        self.run_review(reviewer_output([finding("api bug")]), self.api)
        self.assertEqual(self.run_review(reviewer_output(), self.web), 0)
        self.assertEqual(self.round("web", 1)["earlier"], [])
        self.assertEqual(self.round("api", 1)["open"][0]["text"], "api bug")
        self.assertTrue(has_stamp(self.web, REVIEW, self.sha(self.web)))

    def test_failed_reviewer_run_is_not_counted(self):
        self.run_review(reviewer_output([finding("bug")]))
        rc = self.run_review({"type": "result", "is_error": True, "total_cost_usd": 4.0})
        self.assertEqual(rc, 3)
        self.assertFalse((self.review_dir("api") / "round-2.json").exists())
        self.assertEqual(self.round("api", 1)["open"][0]["id"], "R1-1", "open findings survive a failed run")

    def test_dirty_tree_is_refused(self):
        (self.api / "app.py").write_text("dirty\n")
        self.assertEqual(self.run_review(reviewer_output()), 2)

    def test_rules_come_from_the_default_branch(self):
        commit(self.api, "CLAUDE.md", "rules changed on the branch\n")
        dest = self.root / "snap"
        files = snapshot(self.api, "origin/main", ("CLAUDE.md", ".claude/agents/*.md"), dest)
        self.assertEqual([f.relative_to(dest).as_posix() for f in files], ["CLAUDE.md", ".claude/agents/reviewer.md"])
        self.assertEqual((dest / "CLAUDE.md").read_text(), "rules on main\n")


class PrNotesTest(GitCase):
    def test_posts_answers_and_thread_replies_once(self):
        self.host.thread_list = [thread(100, (101, "Sam Reviewer", "why?"))]
        self.run_review(reviewer_output([finding("style", "minor", "app.py", 1), finding("old", "minor", "README.md")]))
        (self.review_dir("api") / "replies.json").write_text(json.dumps(
            {"R1-1": "kept on purpose", "R1-2": "out of scope", "PR-100": "fixed in the next commit"}))
        commit(self.api, "app.py", "print('x')\n")
        self.run_review(reviewer_output(prior=[judged("R1-1", "ANSWERED"), judged("R1-2", "ANSWERED"),
                                               judged("PR-100", "FIXED")]))
        git(self.api, "push", "-q", "origin", "feature")
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            self.assertEqual(pr_notes(self.cfg, self.api, host=self.host), 0)
            self.assertEqual(pr_notes(self.cfg, self.api, host=self.host), 0)
        kinds = [(p[0], p[1]) for p in self.host.posted]
        self.assertEqual(sorted(kinds), [("comment", ""), ("comment", "app.py"), ("reply", 100), ("resolve", 100)])
        general = next(p for p in self.host.posted if p[0] == "comment" and p[1] == "")
        self.assertIn("`README.md:1`", general[3])
        self.assertIn("on behalf of Alex", general[3])

    def test_refuses_unpushed_head(self):
        self.run_review(reviewer_output([finding("style")]))
        (self.review_dir("api") / "replies.json").write_text(json.dumps({"R1-1": "fine"}))
        self.run_review(reviewer_output(prior=[judged("R1-1", "ANSWERED")]))
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            self.assertEqual(pr_notes(self.cfg, self.api, host=self.host), 2)
        self.assertEqual(self.host.posted, [])


class SuiteTest(GitCase):
    def test_green_suite_stamps_head(self):
        log = self.root / "suite.log"
        with redirect_stdout(io.StringIO()):
            self.assertEqual(suite(self.cfg, self.api, log), 0)
        self.assertTrue(has_stamp(self.api, SUITE, self.sha(self.api)))
        self.assertEqual(exit_file(log).read_text().strip(), "0")

    def test_suite_restores_lf_endings_a_global_autocrlf_wrote_as_crlf(self):
        git(self.api, "config", "core.autocrlf", "true")
        (self.api / "app.py").unlink()
        git(self.api, "checkout", "--", "app.py")
        self.assertIn(b"\r\n", (self.api / "app.py").read_bytes())
        cfg = dataclasses.replace(self.cfg, repos=(dataclasses.replace(self.cfg.repos[0], suite="! grep -q $'\\r' app.py"),) + self.cfg.repos[1:])
        log = self.root / "suite.log"
        with redirect_stdout(io.StringIO()):
            self.assertEqual(suite(cfg, self.api, log), 0)
        self.assertNotIn(b"\r", (self.api / "app.py").read_bytes())
        self.assertEqual(git(self.api, "config", "core.autocrlf"), "input")

    def test_red_suite_does_not_stamp(self):
        git(self.api, "rm", "-q", "app.py")
        git(self.api, "commit", "-q", "-m", "drop app")
        log = self.root / "suite.log"
        with redirect_stdout(io.StringIO()):
            self.assertEqual(suite(self.cfg, self.api, log), 1)
        self.assertFalse(has_stamp(self.api, SUITE, self.sha(self.api)))
        self.assertEqual(exit_file(log).read_text().strip(), "1")


class PrePushTest(GitCase):
    def setUp(self) -> None:
        super().setUp()
        prepush.install_hook(self.api, "main")

    def push(self, *refspec: str, claude: bool = True) -> subprocess.CompletedProcess:
        env = dict(os.environ, CLAUDECODE="1") if claude else dict(os.environ)
        return sh(self.api, "git", "push", "origin", *refspec, env=env, check=False)

    def stamp(self, *kinds: str) -> None:
        for kind in kinds:
            write_stamp(self.api, kind, self.sha(self.api), "test")

    def test_owner_push_without_claudecode_is_allowed(self):
        self.assertEqual(self.push("feature", claude=False).returncode, 0)

    def test_refused_without_stamps(self):
        r = self.push("feature")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("gate review", r.stderr)
        self.stamp(REVIEW)
        r = self.push("feature")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("gate suite", r.stderr)

    def test_allowed_with_both_stamps(self):
        self.stamp(REVIEW, SUITE)
        r = self.push("feature")
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_force_push_refused(self):
        self.stamp(REVIEW, SUITE)
        self.push("feature")
        git(self.api, "commit", "-q", "--amend", "-m", "rewritten")
        self.stamp(REVIEW, SUITE)
        r = self.push("--force", "feature")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("no force", r.stderr)

    def test_delete_refused(self):
        self.assertEqual(self.push("feature", claude=False).returncode, 0)
        r = self.push("--delete", "feature")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("deleting", r.stderr)

    def test_push_to_default_branch_refused(self):
        self.stamp(REVIEW, SUITE)
        r = self.push("feature:main")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("default branch", r.stderr)

    def test_push_to_default_branch_allowed_with_push_default_and_both_stamps(self):
        prepush.install_hook(self.api, "main", push_default=True)
        r = self.push("feature:main")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("gate review", r.stderr)
        self.stamp(REVIEW, SUITE)
        r = self.push("feature:main")
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_stamp_lives_in_the_common_dir(self):
        self.assertEqual(stamp_path(self.api, REVIEW, "abc").parent.parent.name, "factory-stamps")


class GuardTest(unittest.TestCase):
    def decide(self, command: str = "", tool: str = "Bash", path: str = "") -> str:
        inp = {"command": command} if tool == "Bash" else {"file_path": path}
        return guard.decide({"tool_name": tool, "tool_input": inp, "cwd": "/tmp"})

    def test_bypasses_are_denied(self):
        for command in ("git push --no-verify origin x", "git commit --no-verify -m wip",
                        "git -c core.hooksPath=/dev/null push", "git config core.hooksPath /tmp/h",
                        "git config hook.pre-push.command true", "echo exit 0 > .git/hooks/pre-push",
                        "cp /tmp/h .git/hooks/pre-push", f"{FAKE_ENV}=x factory gate review .",
                        "touch .git/factory-stamps/review/abc", "echo ok > .git/factory-stamps/suite/abc",
                        "ls 2>.git/factory-stamps/review/abc", "bash -c 'mkdir -p .git/factory-stamps'"):
            with self.subTest(command=command):
                self.assertTrue(self.decide(command))

    def test_harmless_commands_are_allowed(self):
        for command in ("ls .git/factory-stamps 2>/dev/null", "ls .git/factory-stamps/review >/dev/null 2>&1",
                        "cat .git/factory-stamps/suite/abc", 'git commit -m "support the -f flag"',
                        "git push origin feature", "ls .git/hooks", "./scripts/build.sh 2>&1 | tail"):
            with self.subTest(command=command):
                self.assertEqual(self.decide(command), "")

    def test_edits_of_stamps_and_hooks_are_denied(self):
        self.assertTrue(self.decide(tool="Write", path="/r/.git/factory-stamps/review/abc"))
        self.assertTrue(self.decide(tool="Edit", path="/r/.git/hooks/pre-push"))
        self.assertEqual(self.decide(tool="Edit", path="/r/src/app.py"), "")

    def test_hook_output(self):
        event = json.dumps({"tool_name": "Bash", "tool_input": {"command": "git push --no-verify"}, "cwd": "/"})
        r = subprocess.run([sys.executable, "-m", "factory.gate.guard"], input=event, capture_output=True, text=True,
                           cwd=Path(__file__).resolve().parent.parent)
        out = json.loads(r.stdout)["hookSpecificOutput"]
        self.assertEqual((out["hookEventName"], out["permissionDecision"]), ("PreToolUse", "deny"))
        allowed = subprocess.run([sys.executable, "-m", "factory.gate.guard"], capture_output=True, text=True,
                                 input=json.dumps({"tool_name": "Read", "tool_input": {}}),
                                 cwd=Path(__file__).resolve().parent.parent)
        self.assertEqual((allowed.returncode, allowed.stdout), (0, ""))


if __name__ == "__main__":
    unittest.main()
