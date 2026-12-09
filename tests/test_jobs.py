"""Jobs: detached commands and worker runs whose results come back through the inbox."""
import json
import subprocess
import unittest
from unittest import mock

from factory import archive, board, costs, inbox, jobs, workspace
from factory.babysitter import daemon, worker
from factory.util import json_update, locked

from helpers import FakeHost, FakeTracker, clone_ticket, make_root


def texts(cfg, key):
    return [(i.level, i.text) for i in inbox.open_items(cfg, key)]


class JobRunTest(unittest.TestCase):
    def setUp(self):
        self.cfg, self.root = make_root()
        self.marker = self.root / "cleaned"

    def run_job(self, script, key="GH-1", cleanup=None):
        cleanup = cleanup if cleanup is not None else f"echo cleanup >> {self.marker}"
        claim = jobs.prepare(self.cfg, key, "tests", {"kind": jobs.RUN, "command": ["bash", "-c", script],
                                                     "cleanup": cleanup, "cwd": str(self.root)})
        return jobs.execute(self.cfg, key, "tests", claim)

    def test_pass_writes_log_and_exit_runs_cleanup_and_files_info(self):
        self.assertEqual(self.run_job("echo hello; pwd"), 0)
        d = self.cfg.notes_dir / "GH-1" / "jobs"
        self.assertEqual((d / "tests.exit").read_text().strip(), "0")
        self.assertIn("hello", (d / "tests.log").read_text())
        self.assertIn(str(self.root), (d / "tests.log").read_text())          # cwd from where it was started
        self.assertEqual(self.marker.read_text(), "cleanup\n")
        self.assertEqual(texts(self.cfg, "GH-1"), [(inbox.INFO, "job tests passed")])
        self.assertEqual(inbox.open_items(self.cfg, "GH-1")[0].action, "look at it in a session: /ticket GH-1")

    def test_failure_files_important_with_last_line_and_still_cleans_up(self):
        self.assertEqual(self.run_job("echo start; echo boom >&2; exit 3"), 3)
        self.assertEqual((self.cfg.notes_dir / "GH-1" / "jobs" / "tests.exit").read_text().strip(), "3")
        self.assertEqual(self.marker.read_text(), "cleanup\n")
        self.assertEqual(texts(self.cfg, "GH-1"), [(inbox.IMPORTANT, "job tests failed (exit 3): boom")])

    def test_cleanup_output_does_not_hide_the_failing_line(self):
        self.run_job("echo the real error; exit 1", cleanup="echo cleanup chatter")
        self.assertIn("job tests failed (exit 1): the real error", texts(self.cfg, "GH-1")[0][1])

    def test_a_gone_cwd_still_writes_exit_and_files_the_failure(self):
        claim = jobs.prepare(self.cfg, "GH-1", "x", {"kind": jobs.RUN, "command": ["true"], "cleanup": "true",
                                                     "cwd": str(self.root / "gone")})
        self.assertNotEqual(jobs.execute(self.cfg, "GH-1", "x", claim), 0)
        self.assertNotEqual((self.cfg.notes_dir / "GH-1" / "jobs" / "x.exit").read_text().strip(), "0")
        self.assertEqual([lvl for lvl, _ in texts(self.cfg, "GH-1")], [inbox.IMPORTANT])

    def test_a_failing_cleanup_fails_the_job(self):
        self.assertEqual(self.run_job("echo fine", cleanup="echo cannot stop it; exit 4"), 4)
        self.assertEqual(texts(self.cfg, "GH-1"),
                         [(inbox.IMPORTANT, "job tests failed: cleanup failed (exit 4): cannot stop it")])

    def test_a_crash_in_the_job_machinery_is_still_reported(self):
        with mock.patch.object(jobs, "execute_run", side_effect=RuntimeError("bug")):
            self.assertEqual(self.run_job("true"), jobs.FAILED)
        self.assertEqual((self.cfg.notes_dir / "GH-1" / "jobs" / "tests.exit").read_text().strip(), str(jobs.FAILED))
        self.assertEqual(texts(self.cfg, "GH-1"), [(inbox.IMPORTANT, "job tests failed: RuntimeError: bug")])

    def test_the_babysitter_reports_a_job_that_died_once(self):
        jobs.prepare(self.cfg, "GH-1", "t", {"kind": jobs.RUN, "command": ["true"]}).close()   # killed: no .exit
        b = daemon.Babysitter(self.cfg, FakeHost(), FakeTracker())
        b.tick()
        b.tick()
        items = inbox.open_items(self.cfg, "GH-1")
        self.assertEqual([(i.level, i.text) for i in items],
                         [(inbox.IMPORTANT, "job t died without a result (killed, or a reboot?): (no output)")])
        inbox.done(self.cfg, items[0].id)
        b.tick()
        self.assertEqual(inbox.open_items(self.cfg, "GH-1"), [])
        self.assertTrue(any("t " in x and "died" in x for x in jobs.listing(self.cfg, "GH-1")))

    def test_a_running_job_is_not_reported_dead(self):
        claim = jobs.prepare(self.cfg, "GH-1", "t", {"kind": jobs.RUN, "command": ["true"]})
        daemon.Babysitter(self.cfg, FakeHost(), FakeTracker()).tick()
        claim.close()
        self.assertEqual(inbox.open_items(self.cfg, "GH-1"), [])

    def test_a_missing_program_fails_with_127(self):
        claim = jobs.prepare(self.cfg, "GH-1", "x", {"kind": jobs.RUN, "command": ["/no/such/program"],
                                                     "cwd": str(self.root)})
        self.assertEqual(jobs.execute(self.cfg, "GH-1", "x", claim), 127)

    def test_factory_key_is_no_ticket(self):
        self.assertEqual(self.run_job("true", key=workspace.FACTORY_KEY), 0)
        self.assertTrue((self.cfg.notes_dir / "factory" / "jobs" / "tests.exit").exists())
        self.assertNotIn("factory", archive.keys(self.cfg))
        self.assertEqual(board.cards(self.cfg), [])

    def test_a_job_brings_an_archived_ticket_back(self):
        workspace.notes(self.cfg, "GH-1")
        archive.archive(self.cfg, "GH-1")
        self.run_job("true")
        self.assertFalse(workspace.is_archived(self.cfg, "GH-1"))

    def test_bad_name_and_running_job_are_refused(self):
        with self.assertRaises(ValueError):
            jobs.prepare(self.cfg, "GH-1", "../x", {"kind": jobs.RUN, "command": ["true"]})
        jobs.prepare(self.cfg, "GH-1", "t", {"kind": jobs.RUN, "command": ["true"]}).close()
        with locked(self.cfg.notes_dir / "GH-1" / "jobs" / "t"):
            with self.assertRaises(FileExistsError):
                jobs.prepare(self.cfg, "GH-1", "t", {"kind": jobs.RUN, "command": ["true"]})
            self.assertEqual(jobs.execute(self.cfg, "GH-1", "t"), jobs.BUSY)

    def test_a_starting_job_is_claimed_at_once(self):
        claim = jobs.prepare(self.cfg, "GH-1", "t", {"kind": jobs.RUN, "command": ["true"]})
        with self.assertRaises(FileExistsError):                  # a second `job run` with the same name
            jobs.prepare(self.cfg, "GH-1", "t", {"kind": jobs.RUN, "command": ["true"]})
        self.assertEqual(workspace.running_jobs(self.cfg, "GH-1"), ["t"])
        self.assertIn("job t runs", archive.blockers(self.cfg, "GH-1"))
        claim.close()
        self.assertEqual(workspace.running_jobs(self.cfg, "GH-1"), [])

    def test_the_claim_is_handed_to_the_detached_child(self):
        claim = jobs.prepare(self.cfg, "GH-1", "t", {"kind": jobs.RUN, "command": ["true"]})
        children, real_popen = [], subprocess.Popen

        def stand_in(args, **kw):                         # a child that only holds what it was handed
            self.assertIn(str(claim.fileno()), args)
            children.append(real_popen(["sleep", "0.5"], **kw))
            return children[-1]

        with mock.patch.object(jobs.subprocess, "Popen", stand_in):
            jobs.detach(self.cfg, "GH-1", "t", claim)
        self.assertTrue(claim.closed)
        self.assertEqual(workspace.running_jobs(self.cfg, "GH-1"), ["t"])     # the child holds the lock now
        children[0].wait()
        self.assertEqual(workspace.running_jobs(self.cfg, "GH-1"), [])

    def test_list_shows_running_and_finished(self):
        self.run_job("true")
        claim = jobs.prepare(self.cfg, "GH-1", "long", {"kind": jobs.RUN, "command": ["sleep", "9"]})
        lines = jobs.listing(self.cfg, "GH-1")
        claim.close()
        self.assertTrue(any("long" in x and "running" in x for x in lines), lines)
        self.assertTrue(any("tests" in x and "exit 0" in x for x in lines), lines)


class JobKeyTest(unittest.TestCase):
    def test_one_key_normaliser_keeps_the_factory_key(self):
        self.assertEqual(workspace.normalize_key("gh-1"), "GH-1")
        self.assertEqual(workspace.normalize_key(workspace.FACTORY_KEY), workspace.FACTORY_KEY)


class JobWorkerTest(unittest.TestCase):
    def setUp(self):
        self.cfg, self.root = make_root()
        self.path = clone_ticket(self.cfg, "GH-3", "api", "gh-3-x")
        self.brief = workspace.notes(self.cfg, "GH-3") / "jobs" / "step1.brief.md"
        self.brief.parent.mkdir(parents=True)
        self.brief.write_text("Do step 1.")
        self.seen = {}

    def start(self, output, rc=0, agent="ticket-worker"):
        model = worker.agent(agent)[0]
        claim = jobs.prepare(self.cfg, "GH-3", "step1", {"kind": jobs.WORKER, "brief": str(self.brief),
                                                         "agent": agent, "model": model, "cwd": str(self.path)})

        def fake_run(cmd, cwd, env, stdout, stderr, timeout):
            self.seen.update(cmd=cmd, env=env)
            if output is not None:
                stdout.write(json.dumps(output))
            return rc

        with mock.patch.object(worker, "run_claude", fake_run):
            return jobs.execute(self.cfg, "GH-3", "step1", claim)

    def test_report_file_info_item_and_cost(self):
        out = {"total_cost_usd": 0.3, "num_turns": 4, "structured_output": {
            "summary": "step 1 done (abc123)", "pushed": "", "questions": [], "report": "## Step 1\ncommitted abc123"}}
        self.assertEqual(self.start(out), 0)
        d = self.cfg.notes_dir / "GH-3" / "jobs"
        self.assertEqual((d / "step1.md").read_text(), "## Step 1\ncommitted abc123\n")
        self.assertEqual((d / "step1.exit").read_text().strip(), "0")
        self.assertEqual(texts(self.cfg, "GH-3"),
                         [(inbox.INFO, "job step1 done: step 1 done (abc123). Report: notes/GH-3/jobs/step1.md")])
        self.assertEqual([(e["kind"], e["key"], e["repo"], e["job"], e["usd"]) for e in costs.entries(self.cfg)],
                         [("job", "GH-3", "api", "step1", 0.3)])
        cmd = self.seen["cmd"]
        self.assertEqual(cmd[cmd.index("--model") + 1], "sonnet")
        self.assertIn(str(self.path), cmd)                           # --add-dir the cwd
        self.assertIn(str(self.brief), cmd[2])                       # the prompt names the brief
        self.assertEqual((self.seen["env"]["FACTORY_WORKER"], self.seen["env"]["FACTORY_KEY"]), ("1", "GH-3"))

    def test_chore_runs_on_the_chore_model(self):
        out = {"structured_output": {"summary": "ok", "pushed": "", "questions": [], "report": "ok"}}
        self.start(out, agent="ticket-chore")
        self.assertEqual(self.seen["cmd"][self.seen["cmd"].index("--model") + 1], "haiku")

    def test_questions_go_to_the_inbox_and_the_item_is_important(self):
        out = {"structured_output": {"summary": "stuck", "pushed": "", "questions": ["Round up or down?"],
                                     "report": "need a decision"}}
        self.assertEqual(self.start(out), 0)
        got = texts(self.cfg, "GH-3")
        self.assertIn((inbox.IMPORTANT, "Round up or down?"), got)
        self.assertTrue(any(level == inbox.IMPORTANT and "asked 1 question(s)" in t for level, t in got))

    def test_a_factory_job_question_points_to_its_report_not_to_a_ticket(self):
        out = {"structured_output": {"summary": "stuck", "pushed": "", "questions": ["Which?"], "report": "r"}}
        claim = jobs.prepare(self.cfg, "factory", "f1", {"kind": jobs.WORKER, "brief": str(self.brief),
                                                         "agent": "ticket-worker", "model": "sonnet",
                                                         "cwd": str(self.root)})
        with mock.patch.object(worker, "run_claude", lambda cmd, cwd, env, stdout, stderr, timeout:
                               stdout.write(json.dumps(out)) and 0):
            jobs.execute(self.cfg, "factory", "f1", claim)
        actions = {i.action for i in inbox.open_items(self.cfg, "factory")}
        self.assertTrue(actions, actions)
        self.assertFalse(any("/ticket" in a for a in actions), actions)
        self.assertIn("answer in a session: notes/factory/jobs/f1.md", actions)
        self.assertEqual([(e["kind"], e["repo"]) for e in costs.entries(self.cfg)], [("job", "")])

    def test_failed_run_is_important_and_writes_no_report(self):
        self.assertEqual(self.start(None, rc=1), jobs.FAILED)
        self.assertFalse((self.cfg.notes_dir / "GH-3" / "jobs" / "step1.md").exists())
        self.assertEqual(texts(self.cfg, "GH-3")[0][0], inbox.IMPORTANT)
        self.assertIn("job step1 failed", texts(self.cfg, "GH-3")[0][1])

    def test_brief_prompt_fills_every_placeholder(self):
        for agent in worker.AGENTS:
            text = worker.brief_prompt(self.cfg, "GH-3", "step1", self.brief, agent, self.path)
            self.assertNotRegex(text, r"\$[a-z_]+\b", agent)


class JobLockTest(unittest.TestCase):
    def setUp(self):
        self.cfg, _ = make_root(max_workers=1)
        clone_ticket(self.cfg, "GH-5", "api", "gh-5-x")
        jobs.prepare(self.cfg, "GH-5", "w", {"kind": jobs.WORKER, "brief": "b", "agent": "ticket-worker",
                                             "model": "sonnet"}).close()
        self.lock = self.cfg.notes_dir / "GH-5" / "jobs" / "w"

    def test_running_job_shows_working_and_counts_against_the_worker_cap(self):
        b = daemon.Babysitter(self.cfg, FakeHost(), FakeTracker())
        co = workspace.checkouts(self.cfg, "GH-5")[0]
        self.assertNotEqual(board.card(self.cfg, "GH-5").who, board.WORKING)
        with locked(self.lock):
            self.assertEqual(workspace.running_jobs(self.cfg, "GH-5"), ["w"])
            self.assertEqual(board.card(self.cfg, "GH-5").who, board.WORKING)
            self.assertEqual(b.running_workers(), 1)
            self.assertFalse(b.can_start(co, "build"))
            self.assertTrue(b.busy(co))
        self.assertEqual(b.running_workers(), 0)

    def test_jobs_of_archived_tickets_are_listed_counted_and_swept(self):
        claim = jobs.prepare(self.cfg, "GH-6", "w", {"kind": jobs.WORKER, "brief": "b", "agent": "ticket-worker",
                                                     "model": "sonnet"})
        archive.archive(self.cfg, "GH-6")                 # moved while it runs (by hand, before this fix round)
        self.assertEqual(jobs.running_workers(self.cfg), 1)
        self.assertTrue(any(x.startswith("GH-6") and "running" in x for x in jobs.listing(self.cfg)))
        claim.close()
        self.assertIn("GH-6/w", jobs.sweep_dead(self.cfg))

    def test_running_job_blocks_the_archive(self):
        with json_update(workspace.ticket_state_file(self.cfg, "GH-5")) as t:
            t["category"] = "done"
        with json_update(workspace.state_file(self.cfg, "GH-5", "api")) as st:
            st.update(pr=7, pr_state="MERGED", merged_posted="7")
        with locked(self.lock):
            self.assertIn("job w runs", archive.blockers(self.cfg, "GH-5"))
            self.assertEqual(archive.ready(self.cfg, "GH-5"), "")


if __name__ == "__main__":
    unittest.main()
