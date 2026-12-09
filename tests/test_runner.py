import dataclasses
import json
import unittest
from pathlib import Path
from unittest import mock

from factory import inbox, runner, workspace
from factory.babysitter import worker
from factory.config import Acceptance
from factory.gate import guard
from factory.gate.common import REVIEW, SUITE, has_stamp, write_stamp
from factory.util import git, read_json

from helpers import clone_ticket, commit, make_root

REAL_SCRIPT = runner.Runner.script
PLAN = "# Plan\n1. do it\n\n## Acceptance\n- given a thing, when done, then app.txt says done\n\n## QA checks\nnone\n"


class Fakes:
    """Stands in for the headless runs (worker.invoke) and the gate scripts (Runner.script)."""

    def __init__(self, test, steps=1, review_codes=(0,), edit_locked=False, questions=(), notes=()):
        self.test, self.steps, self.review_codes = test, steps, list(review_codes)
        self.edit_locked, self.questions, self.notes = edit_locked, list(questions), list(notes)
        self.jobs: list[str] = []
        self.args: list[dict] = []

    def invoke(self, cfg, co, job, args, env=None):
        self.jobs.append(job)
        self.args.append(args)
        out = {"summary": f"{job} done", "pushed": "", "questions": [], "usd": 0.1}
        if job == "acceptance":
            test = co.path / "AcceptanceTest.txt"
            commit(co.path, test.name, "scenario\n", "test: acceptance")
            out["files"] = [str(test)]
        elif job == "implement":
            if self.notes:      # filed by worker.invoke, like a real run
                out["notes"] = [self.notes.pop(0)]
                inbox.add(cfg, co.key, inbox.INFO, worker.fyi_text(out["notes"][0]))
            if self.questions:
                out["questions"] = [self.questions.pop(0)]
                return out
            if self.steps:
                self.steps -= 1
                commit(co.path, "app.txt", "done\n", "step")
                if self.edit_locked:
                    commit(co.path, "AcceptanceTest.txt", "weakened\n", "oops")
                progress = workspace.notes(cfg, co.key) / "progress.md"
                progress.write_text(progress.read_text() + "- [x] step 1 do it (abc)\n")
            out["remaining"] = self.steps
        elif job == "fix-review":
            commit(co.path, "fix.txt", f"{len(self.jobs)}\n", "fix")
        return out

    def script(self, run, args, log, cwd=None, env=None):
        if "factory.gate.review" in args:
            code = self.review_codes.pop(0) if self.review_codes else 0
            if code == 0:
                write_stamp(Path(args[3]), REVIEW, git(args[3], "rev-parse", "HEAD"), "test")
            return code
        if "factory.gate.suite" in args:
            write_stamp(Path(args[3]), SUITE, git(args[3], "rev-parse", "HEAD"), "test")
            return 0
        return REAL_SCRIPT(run, args, log, cwd, env)


class RunnerTest(unittest.TestCase):
    def setUp(self):
        self.cfg, _ = make_root()
        self.path = clone_ticket(self.cfg, "GH-9", "api", "gh-9-x")
        self.notes = workspace.notes(self.cfg, "GH-9")
        (self.notes / "plan.md").write_text(PLAN)
        (self.notes / "progress.md").write_text("- [x] plan approved 2026-12-07\nNext: 4\n")

    def run_with(self, fakes: Fakes, cfg=None) -> int:
        r = runner.Runner(cfg or self.cfg, "GH-9")
        with mock.patch.object(worker, "invoke", fakes.invoke), \
                mock.patch.object(runner.Runner, "script", lambda run, *a, **kw: fakes.script(run, *a, **kw)):
            return r.run()

    def with_acceptance(self):
        repo = dataclasses.replace(self.cfg.repo("api"), acceptance="grep -q done app.txt # {classes} {files}")
        style = self.cfg.root / "project" / "acceptance.md"
        style.parent.mkdir(parents=True, exist_ok=True)
        style.write_text("MockMvc, controller level\n")
        return dataclasses.replace(self.cfg, repos=(repo,), acceptance=Acceptance(enabled=True))

    def items(self) -> list[str]:
        return [i.text for i in inbox.open_items(self.cfg, "GH-9")]

    def test_refuses_an_unapproved_plan(self):
        (self.notes / "progress.md").write_text("- [ ] plan\n")
        self.assertEqual(self.run_with(Fakes(self)), runner.USAGE)

    def test_runs_to_ready_with_stamps_on_head(self):
        fakes = Fakes(self)
        self.assertEqual(self.run_with(fakes), runner.READY)
        head = git(self.path, "rev-parse", "HEAD")
        self.assertTrue(has_stamp(self.path, REVIEW, head) and has_stamp(self.path, SUITE, head))
        self.assertEqual(fakes.jobs, ["implement"])          # clean first round: no retro run
        progress = (self.notes / "progress.md").read_text()
        self.assertIn("- [x] implemented", progress)
        self.assertIn("- [x] retro drafted", progress)
        self.assertTrue(progress.rstrip().splitlines()[-1].startswith("Next: 11"))
        self.assertTrue(any("ready to push" in t for t in self.items()))

    def test_a_rerun_after_ready_starts_no_llm_run(self):
        self.run_with(Fakes(self))
        fakes = Fakes(self)
        self.assertEqual(self.run_with(fakes), runner.READY)
        self.assertEqual(fakes.jobs, [])

    def test_review_findings_get_a_fix_run_then_a_retro(self):
        (workspace.review_dir(self.cfg, "GH-9", "api") / "round-1.json").write_text(
            json.dumps({"new": [{"id": "R1-1"}], "earlier": [], "open": [{"id": "R1-1"}]}))
        fakes = Fakes(self, review_codes=(1, 0))
        self.assertEqual(self.run_with(fakes), runner.READY)
        self.assertEqual(fakes.jobs, ["implement", "fix-review", "retro"])
        self.assertTrue(fakes.args[1]["round_file"].endswith("round-1.json"))

    def test_repeated_hand_work_gets_a_retro_run_with_the_candidates(self):
        from factory import calls
        from factory.util import append_jsonl
        for key, session in (("GH-8", "a"), ("GH-9", "b"), ("GH-9", "c")):
            append_jsonl(calls.path(self.cfg), {"ts": 1, "session": session, "key": key, "job": "implement",
                                                "command": "docker exec db psql -f fixtures.sql"})
        fakes = Fakes(self)
        self.assertEqual(self.run_with(fakes), runner.READY)
        self.assertEqual(fakes.jobs, ["implement", "retro"])
        self.assertIn("docker exec db psql", fakes.args[1]["candidates"])

    def test_gate_past_max_rounds_stops(self):
        fakes = Fakes(self, review_codes=(1,) * 10)
        self.assertEqual(self.run_with(fakes), runner.STOPPED)
        self.assertEqual(fakes.jobs.count("fix-review"), self.cfg.review.max_rounds)
        self.assertTrue(any("not CLEAN" in t for t in self.items()))

    def test_a_question_stops_the_run(self):
        self.assertEqual(self.run_with(Fakes(self, questions=["Which rounding?"])), runner.STOPPED)
        self.assertNotIn("- [x] implemented", (self.notes / "progress.md").read_text())

    def test_an_fyi_note_does_not_stop_the_run(self):
        fyi = "Removed the H2-only guard in FooTest (H2 cannot run it); suite green. Revisit if prod needs it."
        self.assertEqual(self.run_with(Fakes(self, notes=[fyi])), runner.READY)
        infos = [i.text for i in inbox.open_items(self.cfg, "GH-9") if i.level == inbox.INFO]
        self.assertTrue(any(fyi in t for t in infos), infos)
        self.assertIn("FYI note(s) in the inbox; the run goes on", (self.notes / "run.log").read_text())

    def test_a_blocking_question_next_to_a_note_stops_the_run(self):
        fakes = Fakes(self, notes=["Took option A."], questions=["Charge VAT on the deposit?"])
        self.assertEqual(self.run_with(fakes), runner.STOPPED)

    def test_failed_run_is_retried_once_then_stops(self):
        calls = []
        with mock.patch.object(worker, "invoke", lambda *a, **kw: calls.append(1)):
            self.assertEqual(runner.Runner(self.cfg, "GH-9").run(), runner.STOPPED)
        self.assertEqual(len(calls), 2)
        self.assertTrue(any("failed twice" in t for t in self.items()))

    def test_runner_budget_stops_before_a_run(self):
        from factory import costs
        cfg = dataclasses.replace(self.cfg, runner=dataclasses.replace(self.cfg.runner, budget_usd=1.0))
        r = runner.Runner(cfg, "GH-9")
        costs.record(cfg, "implement", "GH-9", "api", "sonnet", 1.5)
        fakes = Fakes(self)
        with mock.patch.object(worker, "invoke", fakes.invoke):
            self.assertEqual(r.run(), runner.STOPPED)
        self.assertEqual(fakes.jobs, [])

    def test_acceptance_tests_written_red_locked_then_green(self):
        cfg = self.with_acceptance()
        fakes = Fakes(self)
        self.assertEqual(self.run_with(fakes, cfg), runner.READY)
        self.assertEqual(fakes.jobs[:2], ["acceptance", "implement"])
        self.assertIn("given a thing", fakes.args[0]["scenarios"])
        self.assertNotIn("QA checks", fakes.args[0]["scenarios"])
        lock = read_json(self.notes / "acceptance.json", {})
        self.assertEqual(list(lock["api"]["files"]), ["AcceptanceTest.txt"])

    def test_acceptance_tests_that_pass_before_implementation_stop(self):
        cfg = self.with_acceptance()
        commit(self.path, "app.txt", "done already\n")
        self.assertEqual(self.run_with(Fakes(self), cfg), runner.STOPPED)
        self.assertTrue(any("prove nothing" in t for t in self.items()))

    def test_a_changed_locked_test_stops_the_run(self):
        cfg = self.with_acceptance()
        self.assertEqual(self.run_with(Fakes(self, edit_locked=True), cfg), runner.STOPPED)
        self.assertTrue(any("Locked acceptance tests changed" in t for t in self.items()))

    def test_no_scenarios_skips_acceptance_with_an_info_item(self):
        cfg = self.with_acceptance()
        (self.notes / "plan.md").write_text("# Plan\n1. do it\n")
        fakes = Fakes(self)
        self.assertEqual(self.run_with(fakes, cfg), runner.READY)
        self.assertNotIn("acceptance", fakes.jobs)

    def test_section(self):
        self.assertEqual(runner.section(PLAN, "acceptance"),
                         "- given a thing, when done, then app.txt says done")
        self.assertEqual(runner.section(PLAN, "Missing"), "")


class DaemonResumeTest(unittest.TestCase):
    def test_an_approved_idle_ticket_gets_one_runner(self):
        from factory.babysitter import daemon
        from factory.util import json_update
        from helpers import FakeHost, FakeTracker
        cfg, _ = make_root(("api", "web"), resume=True)
        for repo in ("api", "web"):
            clone_ticket(cfg, "GH-9", repo, "gh-9-x")
        (workspace.notes(cfg, "GH-9") / "progress.md").write_text("- [x] plan approved\n")
        with json_update(workspace.ticket_state_file(cfg, "GH-9")) as t:
            t.update(category="in_progress", assignee_is_me=True)
        b = daemon.Babysitter(cfg, FakeHost(), FakeTracker())
        started = []
        with mock.patch.object(runner, "detach", lambda c, key: started.append(key)):
            for co in workspace.checkouts(cfg, "GH-9"):
                b.maybe_resume(co)
        self.assertEqual(started, ["GH-9"])


class GuardLockTest(unittest.TestCase):
    def test_edit_of_a_locked_acceptance_test_is_denied(self):
        cfg, root = make_root()
        notes = workspace.notes(cfg, "GH-9")
        (notes / "acceptance.json").write_text(json.dumps({"api": {"path": str(root / "t/api"),
                                                                   "files": {"src/AccTest.java": "x"}}}))
        event = {"tool_name": "Edit", "cwd": str(root), "tool_input": {"file_path": str(root / "t/api/src/AccTest.java")}}
        with mock.patch.dict("os.environ", {"CLAUDE_PROJECT_DIR": ""}):
            self.assertIn("locked", guard.decide(event))
            event["tool_input"]["file_path"] = str(root / "t/api/src/Other.java")
            self.assertEqual(guard.decide(event), "")


if __name__ == "__main__":
    unittest.main()
