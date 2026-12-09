import dataclasses
import json
import os
import time
import unittest
from unittest import mock

from factory import board, deploy, inbox, repo_skills, workspace
from factory.babysitter import daemon, worker
from factory.config import ConfigError, parse
from factory.host.base import Pipeline, Thread, ThreadComment
from factory.tracker.base import Status
from factory.util import json_update, read_json

from helpers import FakeHost, FakeTracker, clone_ticket, commit, make_root, pr, sh


class Spy(daemon.Babysitter):
    """Records worker starts instead of spawning processes."""

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.started: list[tuple[str, str, dict, dict]] = []

    def start(self, co, job, args, marks):
        self.started.append((co.key, job, args, marks))


def thread(tid: int, *comments: tuple[int, str], resolved=False) -> Thread:
    return Thread(tid, "app.txt", 2, resolved, False,
                  tuple(ThreadComment(cid, author, "2026-12-01T10:00:00Z", f"text {cid}") for cid, author in comments))


class ConfigTest(unittest.TestCase):
    def test_unknown_key_is_rejected(self):
        cfg, _ = make_root()
        with self.assertRaises(ConfigError):
            parse({"owner": {"name": "x", "display_names": [], "email": ""}, "tracker": {"type": "github", "typo": 1},
                   "host": {"type": "github"}, "repos": [{"name": "a", "clone_url": "u"}]})

    def test_repo_lookup_and_paths(self):
        cfg, root = make_root(("api", "web"))
        self.assertEqual(cfg.repo("web").default_branch, "main")
        self.assertEqual(cfg.tickets_dir, root / "tickets")


class WorkspaceTest(unittest.TestCase):
    def test_checkouts_and_from_path(self):
        cfg, _ = make_root(("api", "web"))
        clone_ticket(cfg, "GH-12", "api", "gh-12-x")
        web = clone_ticket(cfg, "GH-12", "web")
        self.assertEqual([(c.key, c.repo_name) for c in workspace.checkouts(cfg)], [("GH-12", "api"), ("GH-12", "web")])
        co = workspace.from_path(cfg, web / "src" / "x.py")
        self.assertEqual((co.key, co.repo_name), ("GH-12", "web"))
        self.assertIsNone(workspace.from_path(cfg, cfg.root / "notes"))


class BabysitterTest(unittest.TestCase):
    def setUp(self):
        self.cfg, self.root = make_root(("api", "web"), idle_minutes=30)
        self.host, self.tracker = FakeHost(), FakeTracker()
        self.b = Spy(self.cfg, self.host, self.tracker)
        self.path = clone_ticket(self.cfg, "GH-1", "api", "gh-1-feature")
        commit(self.path, "app.txt", "one\nTWO\nthree\n")
        sh("git", "push", "-q", "-u", "origin", "gh-1-feature", cwd=self.path)

    def test_new_thread_starts_comments_job_once(self):
        self.host.prs["gh-1-feature"] = pr("gh-1-feature")
        self.host.thread_list = [thread(10, (10, "Reviewer"))]
        self.b.tick()
        self.assertEqual([s[1] for s in self.b.started], ["comments"])
        marks = self.b.started[0][3]
        # the worker applies the marks on success; simulate that
        with mock.patch.object(worker, "load", return_value=self.cfg):
            from factory.util import json_update
            with json_update(workspace.state_file(self.cfg, "GH-1", "api")) as st:
                st.update(marks)
        self.b.started.clear()
        self.b.tick()
        self.assertEqual(self.b.started, [])
        threads = read_json(workspace.review_dir(self.cfg, "GH-1", "api") / "pr-threads.json", {})
        self.assertEqual(threads["items"][0]["id"], "PR-10")

    def test_owner_reply_and_resolved_threads_do_not_trigger(self):
        self.host.prs["gh-1-feature"] = pr("gh-1-feature")
        self.host.thread_list = [thread(10, (10, "Reviewer"), (11, "Me Myself")), thread(20, (20, "Reviewer"), resolved=True)]
        self.b.tick()
        self.assertEqual(self.b.started, [])

    def test_bot_comment_counts_as_reviewer(self):
        self.host.prs["gh-1-feature"] = pr("gh-1-feature")
        self.host.thread_list = [thread(10, (10, "review-bot"))]
        self.b.tick()
        self.assertEqual([s[1] for s in self.b.started], ["comments"])

    def test_failed_ci_on_head_starts_build_job(self):
        head = sh("git", "rev-parse", "HEAD", cwd=self.path)
        self.host.prs["gh-1-feature"] = pr("gh-1-feature")
        self.host.ci = Pipeline("run-1", "41", "COMPLETED", "FAILED", head, "https://ci/41")
        self.b.tick()
        self.assertEqual([s[1] for s in self.b.started], ["build"])
        self.assertIn("build.log", self.b.started[0][2]["logs"])

    def test_conflict_with_default_branch_starts_conflicts_job(self):
        other = clone_ticket(self.cfg, "GH-99", "api")
        commit(other, "app.txt", "one\nOTHER\nthree\n")
        sh("git", "push", "-q", "origin", "main", cwd=other)
        self.host.prs["gh-1-feature"] = pr("gh-1-feature")
        self.b.tick()
        self.assertEqual([s[1] for s in self.b.started if s[0] == "GH-1"], ["conflicts"])

    def test_active_session_and_dirty_tree_are_left_alone(self):
        self.host.prs["gh-1-feature"] = pr("gh-1-feature")
        self.host.thread_list = [thread(10, (10, "Reviewer"))]
        (workspace.notes(self.cfg, "GH-1") / ".active").touch()
        self.b.tick()
        self.assertEqual(self.b.started, [])
        os.utime(workspace.notes(self.cfg, "GH-1") / ".active", (0, 0))
        (self.path / "app.txt").write_text("dirty\n")
        self.b.tick()
        self.assertEqual(self.b.started, [])

    def test_daily_sync_merges_default_branch_and_pushes(self):
        other = clone_ticket(self.cfg, "GH-99", "api")
        commit(other, "other.txt", "x\n")
        sh("git", "push", "-q", "origin", "main", cwd=other)
        self.b.tick()       # no PR: only the sync runs
        self.assertEqual(sh("git", "rev-list", "--count", "HEAD..origin/main", cwd=self.path), "0")
        self.assertEqual(sh("git", "rev-parse", "HEAD", cwd=self.path),
                         sh("git", "rev-parse", "origin/gh-1-feature", cwd=self.path))

    def test_merged_pr_drafts_comment_then_raises_info_item(self):
        src = sh("git", "rev-parse", "HEAD", cwd=self.path)
        base = sh("git", "rev-parse", "origin/main", cwd=self.path)
        self.host.prs["gh-1-feature"] = pr("gh-1-feature", "MERGED", source_sha=src, target_sha=base)
        self.b.tick()
        self.assertEqual([s[1] for s in self.b.started], ["merged"])
        diff = self.b.started[0][2]["diff_file"]
        self.assertIn("+TWO", open(diff).read())
        from factory.util import json_update
        with json_update(workspace.state_file(self.cfg, "GH-1", "api")) as st:
            st.update(self.b.started[0][3])
        (workspace.notes(self.cfg, "GH-1") / "merged-comment.md").write_text("**GH-1**")
        self.b.tick()
        items = inbox.open_items(self.cfg, "GH-1")
        self.assertTrue(any("drafted" in i.text for i in items))
        self.assertEqual(self.tracker.comments, [])

    def test_dropped_ticket_is_not_watched(self):
        self.tracker.status_map["GH-1"] = Status("GH-1", "closed", "dropped", "", False)
        self.host.prs["gh-1-feature"] = pr("gh-1-feature")
        self.host.thread_list = [thread(10, (10, "Reviewer"))]
        self.b.tick()
        self.assertEqual(self.b.started, [])

    def test_repeated_failures_stop_retrying_and_raise_important_item(self):
        b = daemon.Babysitter(self.cfg, self.host, self.tracker)
        co = workspace.checkouts(self.cfg, "GH-1")[0]
        from factory.util import json_update
        with json_update(workspace.state_file(self.cfg, "GH-1", "api")) as st:
            st["failures"] = {"comments": 2}
        b.start(co, "comments", {}, {"comments_handled": "{}"})
        self.assertTrue(any(i.level == inbox.IMPORTANT for i in inbox.open_items(self.cfg, "GH-1")))
        self.assertEqual(read_json(workspace.state_file(self.cfg, "GH-1", "api"), {})["comments_handled"], "{}")


def with_prod_check(cfg, command: str, **extra):
    """The config with `deployed` (and other keys) set on its first repo."""
    first = dataclasses.replace(cfg.repos[0], deployed=command, **extra)
    return dataclasses.replace(cfg, repos=(first, *cfg.repos[1:]))


def settle(cfg) -> list:
    """Open inbox items, then mark them done, so a repeat shows up as a new item."""
    items = inbox.open_items(cfg)
    for i in items:
        inbox.done(cfg, i.id)
    return items


class DeployTest(unittest.TestCase):
    """A merged ticket on main; prod is a file the `deployed` command prints."""

    def setUp(self):
        cfg, self.root = make_root(("api",))
        self.prod = self.root / "prod-sha"
        self.cfg = with_prod_check(cfg, f"cat {self.prod}")
        self.repo = self.cfg.repo("api")
        self.host = FakeHost()
        self.b = Spy(self.cfg, self.host, FakeTracker())
        self.path = clone_ticket(self.cfg, "GH-1", "api", "gh-1-feature")
        self.old = sh("git", "rev-parse", "HEAD", cwd=self.path)
        commit(self.path, "app.txt", "one\nTWO\nthree\n")
        sh("git", "push", "-q", "-u", "origin", "gh-1-feature", cwd=self.path)
        main = clone_ticket(self.cfg, "GH-99", "api")
        sh("git", "merge", "-q", "--no-ff", "-m", "merge", "origin/gh-1-feature", cwd=main)
        sh("git", "push", "-q", "origin", "main", cwd=main)
        self.head = sh("git", "rev-parse", "HEAD", cwd=main)
        with json_update(workspace.state_file(self.cfg, "GH-1", "api")) as st:
            st.update(pr=7, pr_state="MERGED")
        self.prod.write_text(self.old + "\n")

    def test_pending_then_live_reports_once_with_the_ticket_and_marks_it(self):
        self.b.check_deploy(self.repo)
        self.assertEqual(settle(self.cfg), [])
        self.prod.write_text(self.head[:12] + "\n")
        self.b.check_deploy(self.repo)
        items = settle(self.cfg)
        self.assertEqual([(i.level, i.text) for i in items], [(inbox.INFO, f"api {self.head[:8]} is live on prod (GH-1)")])
        self.assertEqual(read_json(workspace.state_file(self.cfg, "GH-1", "api"), {})["deployed"], self.head)
        self.b.check_deploy(self.repo)
        self.assertEqual(settle(self.cfg), [])

    def test_failed_pipeline_on_the_head_raises_one_important_item(self):
        self.host.ci = Pipeline("run-9", "9", "COMPLETED", "FAILED", self.head, "https://ci/9")
        self.b.check_deploy(self.repo)
        items = settle(self.cfg)
        self.assertEqual([(i.level, i.text) for i in items],
                         [(inbox.IMPORTANT, f"api {self.head[:8]} build/deploy failed: https://ci/9")])
        self.b.check_deploy(self.repo)
        self.assertEqual(settle(self.cfg), [])

    def test_prod_lagging_past_deploy_minutes_raises_one_important_item(self):
        self.b.check_deploy(self.repo)
        state = self.cfg.state_dir / "deploy-api.json"
        st = read_json(state, {})
        st["seen_at"] -= 31 * 60
        state.write_text(json.dumps(st))
        self.host.ci = Pipeline("run-9", "9", "RUNNING", "", self.head, "https://ci/9")
        self.b.check_deploy(self.repo)
        self.assertEqual(settle(self.cfg), [], "a running pipeline excuses the lag")
        self.host.ci = Pipeline("run-9", "9", "COMPLETED", "SUCCESSFUL", self.head, "https://ci/9")
        self.b.check_deploy(self.repo)
        items = settle(self.cfg)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].level, inbox.IMPORTANT)
        self.assertIn(f"prod runs {self.old[:8]}, expected {self.head[:8]} since", items[0].text)
        self.b.check_deploy(self.repo)
        self.assertEqual(settle(self.cfg), [])

    def test_failing_check_raises_once_per_streak(self):
        self.b.cfg = with_prod_check(self.cfg, "echo prod is down >&2; exit 3")
        repo = self.b.cfg.repo("api")
        self.b.check_deploy(repo)
        items = settle(self.cfg)
        self.assertEqual([i.level for i in items], [inbox.IMPORTANT])
        self.assertIn("exit 3: prod is down", items[0].text)
        self.b.check_deploy(repo)
        self.assertEqual(settle(self.cfg), [])
        self.b.check_deploy(self.repo)                     # works again: the streak ends
        self.assertEqual(settle(self.cfg), [])
        self.b.check_deploy(repo)
        self.assertEqual(len(settle(self.cfg)), 1)

    def test_dry_run_writes_nothing(self):
        self.prod.write_text(self.head + "\n")
        Spy(self.cfg, self.host, FakeTracker(), dry_run=True).check_deploy(self.repo)
        self.assertEqual(inbox.open_items(self.cfg), [])
        self.assertFalse((self.cfg.state_dir / "deploy-api.json").exists())
        self.assertNotIn("deployed", read_json(workspace.state_file(self.cfg, "GH-1", "api"), {}))

    def test_repo_without_deployed_runs_no_check(self):
        b = Spy(dataclasses.replace(self.cfg, repos=(dataclasses.replace(self.repo, deployed=""),)),
                self.host, FakeTracker())
        b.tick()
        self.assertFalse((self.cfg.state_dir / "deploy-api.json").exists())
        self.assertFalse(any("prod" in i.text for i in inbox.open_items(self.cfg)))

    def test_deploy_ref_is_the_branch_watched(self):
        repo = dataclasses.replace(self.repo, deploy_ref="release")
        self.assertEqual(deploy.head(repo), "")
        sh("git", "push", "-q", "origin", f"{self.old}:refs/heads/release", cwd=self.path)
        self.assertEqual(deploy.head(repo), self.old)

    def test_sha_match_and_output_contract(self):
        self.assertTrue(deploy.matches("abcdef1", "abcdef1234"))
        self.assertTrue(deploy.matches("ABCDEF1234", "abcdef1"))
        self.assertFalse(deploy.matches("abcdef", "abcdef1234"))
        self.assertEqual(deploy.prod_sha(dataclasses.replace(self.repo, deployed="echo v1.2")),
                         (False, "printed 'v1.2', not a commit sha"))


class SetupDeployCheckTest(unittest.TestCase):
    def setUp(self):
        self.cfg, self.root = make_root(("api",))
        self.path = clone_ticket(self.cfg, "GH-1", "api")
        self.old = sh("git", "rev-parse", "HEAD", cwd=self.path)
        self.head = commit(self.path, "app.txt", "new\n")
        sh("git", "push", "-q", "origin", "main", cwd=self.path)

    def lines(self, command: str):
        return deploy.setup_lines(dataclasses.replace(self.cfg.repo("api"), deployed=command))

    def test_prod_on_head_or_an_older_commit_is_ok(self):
        self.assertEqual([lv for lv, _, _ in self.lines(f"echo {self.head}")], ["OK"])
        level, what, _ = self.lines(f"echo {self.old[:7]}")[0]
        self.assertEqual(level, "OK")
        self.assertIn("deploy pending", what)

    def test_unknown_sha_or_failing_command_warns(self):
        self.assertEqual(self.lines("echo 0123456789abcdef")[0][0], "WARN")
        level, _, hint = self.lines("echo no route to prod >&2; exit 7")[0]
        self.assertEqual(level, "WARN")
        self.assertIn("exit 7: no route to prod", hint)

    def test_without_deployed_it_looks_for_a_deploy_job(self):
        self.assertEqual(self.lines(""), [("OK", "api: prod check: no auto-deploy found, prod check off", "")])
        wf = self.path / ".github/workflows/cd.yml"
        wf.parent.mkdir(parents=True)
        wf.write_text("on:\n  push:\n    branches: [release]\njobs:\n  deploy:\n    runs-on: x\n")
        commit(self.path, ".github/workflows/cd.yml", wf.read_text())
        sh("git", "push", "-q", "origin", "main", cwd=self.path)
        [(level, what, hint)] = self.lines("")
        self.assertEqual(level, "WARN")
        self.assertIn("deploys on push to release (.github/workflows/cd.yml)", what)
        self.assertIn('deploy_ref = "release"', hint)


class DeployDiscoveryTest(unittest.TestCase):
    def test_finds_deploy_jobs_and_their_branch(self):
        import tempfile
        from pathlib import Path
        src = Path(tempfile.mkdtemp())
        (src / ".github/workflows").mkdir(parents=True)
        (src / ".github/workflows/ci.yml").write_text("on:\n  pull_request:\njobs:\n  test:\n    runs-on: x\n")
        (src / ".github/workflows/cd.yml").write_text(
            "on:\n  push:\n    branches:\n      - production\njobs:\n  deploy:\n    runs-on: x\n")
        (src / "bitbucket-pipelines.yml").write_text(
            "pipelines:\n  branches:\n    release:\n      - step:\n          deployment: production\n")
        self.assertEqual(deploy.find_jobs(src), [deploy.DeployJob(".github/workflows/cd.yml", "production"),
                                                 deploy.DeployJob("bitbucket-pipelines.yml", "release")])
        self.assertEqual(deploy.find_jobs(Path(tempfile.mkdtemp())), [])


class WorkerTest(unittest.TestCase):
    def test_prompt_fills_every_placeholder(self):
        cfg, _ = make_root()
        path = clone_ticket(cfg, "GH-3", "api", "gh-3-x")
        co = workspace.from_path(cfg, path)
        for job in worker.JOBS + worker.RUNNER_JOBS:
            text = worker.prompt(cfg, co, job, {"pr_url": "u"})
            self.assertNotRegex(text, r"\$[a-z_]+\b", job)

    def test_prompt_lists_repo_skills_by_description_not_body(self):
        cfg, _ = make_root()
        path = clone_ticket(cfg, "GH-3", "api", "gh-3-x")
        skill = path / ".claude/skills/testing/SKILL.md"
        skill.parent.mkdir(parents=True)
        skill.write_text("---\nname: testing\ndescription: >\n  How to write tests.\n  Use for any test.\n---\n\nBODY RULES\n")
        text = worker.prompt(cfg, worker.workspace.from_path(cfg, path), "build", {})
        self.assertIn(f"- testing ({skill}): How to write tests. Use for any test.", text)
        self.assertNotIn("BODY RULES", text)

    def test_skill_index_without_front_matter_uses_folder_name(self):
        cfg, _ = make_root()
        path = clone_ticket(cfg, "GH-3", "api", "gh-3-x")
        self.assertEqual(repo_skills.index(path), "")
        skill = path / ".claude/skills/style/SKILL.md"
        skill.parent.mkdir(parents=True)
        skill.write_text("# Style\n")
        self.assertEqual(repo_skills.index(path), f"- style ({skill}): (no description)")

    def test_agent_index_lists_repo_agents(self):
        cfg, _ = make_root()
        path = clone_ticket(cfg, "GH-3", "api", "gh-3-x")
        agent = path / ".claude/agents/reviewer.md"
        agent.parent.mkdir(parents=True)
        agent.write_text("---\nname: reviewer\ndescription: 'Reviews Java code.'\n---\nBODY\n")
        self.assertEqual(repo_skills.agents(path), f"- reviewer ({agent}): Reviews Java code.")

    def test_success_marks_state_and_files_questions(self):
        cfg, _ = make_root()
        path = clone_ticket(cfg, "GH-3", "api", "gh-3-x")
        co = workspace.from_path(cfg, path)
        out = {"total_cost_usd": 0.42, "num_turns": 3,
               "structured_output": {"summary": "fixed it", "pushed": "abc123", "questions": ["Which rounding?"]}}

        def fake_run(cmd, cwd, env, stdout, stderr, timeout):
            stdout.write(json.dumps(out))
            return 0

        with mock.patch.object(worker, "run_claude", fake_run):
            rc = worker.run_job(cfg, co, "comments", {}, {"comments_handled": '{"10": 10}'})
        self.assertEqual(rc, 0)
        self.assertEqual(read_json(workspace.state_file(cfg, "GH-3", "api"), {})["comments_handled"], '{"10": 10}')
        self.assertEqual([i.text for i in inbox.open_items(cfg, "GH-3")], ["Which rounding?"])
        self.assertIn("fixed it [pushed abc123] ($0.42)", (workspace.notes(cfg, "GH-3") / "worker.log").read_text())

    def test_fyi_notes_go_to_the_inbox_as_info_questions_as_important(self):
        cfg, _ = make_root()
        path = clone_ticket(cfg, "GH-3", "api", "gh-3-x")
        co = workspace.from_path(cfg, path)
        out = {"total_cost_usd": 0.1, "structured_output": {
            "summary": "fixed", "pushed": "", "questions": ["Which rounding?"],
            "notes": ["Removed the H2-only guard; recorded in decisions.md."]}}
        with mock.patch.object(worker, "run_claude", lambda cmd, cwd, env, stdout, stderr, timeout:
                               stdout.write(json.dumps(out)) and 0):
            so = worker.invoke(cfg, co, "fix-suite", {})
        self.assertEqual(so["notes"], out["structured_output"]["notes"])
        got = {(i.level, i.text) for i in inbox.open_items(cfg, "GH-3")}
        self.assertEqual(got, {(inbox.IMPORTANT, "Which rounding?"),
                               (inbox.INFO, worker.fyi_text("Removed the H2-only guard; recorded in decisions.md."))})
        self.assertIn("notes", worker.schema("fix-suite")["required"])
        self.assertIn("notes", worker.BRIEF_SCHEMA["properties"])

    def test_failure_counts_and_marks_nothing(self):
        cfg, _ = make_root()
        path = clone_ticket(cfg, "GH-3", "api", "gh-3-x")
        co = workspace.from_path(cfg, path)
        with mock.patch.object(worker, "run_claude", lambda *a: 1):
            rc = worker.run_job(cfg, co, "build", {}, {"ci_handled": "run-1"})
        st = read_json(workspace.state_file(cfg, "GH-3", "api"), {})
        self.assertEqual((rc, st.get("ci_handled"), st["failures"]["build"]), (3, None, 1))


class BoardTest(unittest.TestCase):
    def test_card_steps_and_who(self):
        cfg, _ = make_root()
        path = clone_ticket(cfg, "GH-5", "api", "gh-5-x")
        notes = workspace.notes(cfg, "GH-5")
        (notes / "ticket.md").write_text("t")
        (notes / "plan.md").write_text("p")
        (notes / "progress.md").write_text("- [x] plan approved\n- [x] step 1 domain (abc)\n- [ ] step 2 adapter\nNext: 2\n")
        commit(path, "app.txt", "x\n")
        c = board.card(cfg, "GH-5")
        marks = {s.num: s.mark for s in c.steps}
        self.assertEqual((marks["3"], marks["4"]), ("done", "current"))
        self.assertEqual([(s.num, s.mark) for s in c.steps[3].sub], [("4.1", "done"), ("4.2", "current")])
        (path / "app.txt").write_text("dirty\n")
        c = board.card(cfg, "GH-5")
        self.assertEqual(c.who, board.YOU)
        self.assertIn("1 uncommitted", c.alerts)
        self.assertIn("GH-5", board.render(cfg, board.cards(cfg)))

    def test_fresh_pushed_branch_is_not_push_done(self):
        cfg, _ = make_root()
        path = clone_ticket(cfg, "GH-5", "api", "gh-5-x")
        sh("git", "push", "-qu", "origin", "gh-5-x", cwd=path)
        marks = {s.num: s.mark for s in board.card(cfg, "GH-5").steps}
        self.assertEqual(marks["9"], "open")
        commit(path, "app.txt", "x\n")
        sh("git", "push", "-q", cwd=path)
        marks = {s.num: s.mark for s in board.card(cfg, "GH-5").steps}
        self.assertEqual(marks["9"], "done")

    def test_half_made_checkout_does_not_break_the_board(self):
        cfg, _ = make_root()
        clone_ticket(cfg, "GH-5", "api", "gh-5-x")
        half = cfg.tickets_dir / "GH-6-new" / "api"
        half.mkdir(parents=True)
        sh("git", "init", "-q", cwd=half)        # a clone in progress: .git exists, HEAD has no commit yet
        cs = board.cards(cfg)
        self.assertEqual(sorted(c.key for c in cs), ["GH-5", "GH-6"])
        six = next(c for c in cs if c.key == "GH-6")
        self.assertIn("checkout not ready", six.alerts)


class BoardDeployTest(unittest.TestCase):
    def setUp(self):
        self.cfg, _ = make_root()
        clone_ticket(self.cfg, "GH-5", "api", "gh-5-x")
        with json_update(workspace.state_file(self.cfg, "GH-5", "api")) as st:
            st.update(pr=7, pr_state="MERGED")

    def steps(self, cfg):
        return [(s.num, s.label, s.mark) for s in board.card(cfg, "GH-5").steps][10:]

    def test_without_deployed_the_board_has_no_prod_step(self):
        self.assertEqual(self.steps(self.cfg), [("11", "PR merged", "done"),
                                                ("12", "Tracker comment, close here", "current")])

    def test_with_deployed_live_on_prod_follows_the_merge(self):
        cfg = with_prod_check(self.cfg, "true")
        self.assertEqual(self.steps(cfg), [("11", "PR merged", "done"), ("12", "Live on prod", "current"),
                                           ("13", "Tracker comment, close here", "open")])
        self.assertEqual(board.card(cfg, "GH-5").who, board.OTHERS)
        with json_update(workspace.state_file(cfg, "GH-5", "api")) as st:
            st["deployed"] = "abc1234"
        self.assertEqual(self.steps(cfg)[1:], [("12", "Live on prod", "done"),
                                               ("13", "Tracker comment, close here", "current")])
        self.assertEqual(board.card(cfg, "GH-5").who, board.YOU)


class InboxTest(unittest.TestCase):
    def test_dedupe_and_done(self):
        cfg, _ = make_root()
        a = inbox.add(cfg, "GH-1", inbox.IMPORTANT, "decide X")
        inbox.add(cfg, "GH-1", inbox.IMPORTANT, "decide X")
        self.assertEqual(len(inbox.open_items(cfg)), 1)
        self.assertTrue(inbox.done(cfg, a.id))
        self.assertEqual(inbox.open_items(cfg), [])


if __name__ == "__main__":
    unittest.main()


class ReconcileTest(unittest.TestCase):
    def test_drift_found_and_hook_fixed(self):
        from factory import reconcile
        from factory.util import json_update
        cfg, _ = make_root()
        path = clone_ticket(cfg, "GH-8", "api", "gh-8-x")
        with json_update(workspace.ticket_state_file(cfg, "GH-8")) as t:
            t.update(status="Closed", category="done", assignee="Me", assignee_is_me=True)
        (cfg.tickets_dir / "stray").mkdir()
        texts = [f.text for f in reconcile.findings(cfg)]
        self.assertTrue(any("still here" in t for t in texts))
        self.assertTrue(any("pre-push hook missing" in t for t in texts))
        self.assertTrue(any("stray" in t for t in texts))
        done = reconcile.fix(cfg, reconcile.findings(cfg))
        self.assertTrue(any("reinstalled" in d for d in done))
        self.assertFalse(any("pre-push" in f.text for f in reconcile.findings(cfg)))
