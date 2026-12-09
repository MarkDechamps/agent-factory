"""Paused tickets: the owner pauses a ticket "after this step"; the runner, the babysitter and jobs respect it."""
import io
import json
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest import mock

from factory import archive, board, inbox, jobs, pause, runner, workspace
from factory.babysitter import daemon, worker
from factory.util import locked

from helpers import FakeHost, FakeTracker, clone_ticket, make_root
from test_runner import PLAN, Fakes


class PauseMarkerTest(unittest.TestCase):
    def setUp(self):
        self.cfg, _ = make_root()
        clone_ticket(self.cfg, "GH-9", "api", "gh-9-x")

    def test_pause_writes_a_marker_and_resume_clears_it(self):
        self.assertEqual(pause.state(self.cfg, "GH-9"), pause.RUNNING)
        pause.pause(self.cfg, "GH-9")
        marker = workspace.notes(self.cfg, "GH-9") / pause.MARKER
        self.assertIn("since", json.loads(marker.read_text()))
        self.assertTrue(pause.is_paused(self.cfg, "GH-9"))
        self.assertEqual(pause.state(self.cfg, "GH-9"), pause.PAUSED)
        with mock.patch.object(runner, "detach") as detach:
            self.assertFalse(pause.resume(self.cfg, "GH-9"))      # idle when paused: nothing to restart
        detach.assert_not_called()
        self.assertFalse(marker.exists())

    def test_requested_while_a_phase_still_runs(self):
        pause.pause(self.cfg, "GH-9")
        with locked(workspace.notes(self.cfg, "GH-9") / ".worker"):
            self.assertEqual(pause.state(self.cfg, "GH-9"), pause.REQUESTED)
        self.assertEqual(pause.state(self.cfg, "GH-9"), pause.PAUSED)

    def test_the_marker_follows_an_archived_ticket(self):
        pause.pause(self.cfg, "GH-9")
        archive.archive(self.cfg, "GH-9")
        self.assertTrue(pause.is_paused(self.cfg, "GH-9"))
        self.assertFalse((self.cfg.notes_dir / "GH-9").exists())


class RunnerPauseTest(unittest.TestCase):
    def setUp(self):
        self.cfg, _ = make_root()
        self.path = clone_ticket(self.cfg, "GH-9", "api", "gh-9-x")
        self.notes = workspace.notes(self.cfg, "GH-9")
        (self.notes / "plan.md").write_text(PLAN)
        (self.notes / "progress.md").write_text("- [x] plan approved 2026-12-07\nNext: 4\n")

    def run_with(self, fakes: Fakes) -> int:
        with mock.patch.object(worker, "invoke", fakes.invoke), \
                mock.patch.object(runner.Runner, "script", lambda run, *a, **kw: fakes.script(run, *a, **kw)):
            return runner.Runner(self.cfg, "GH-9").run()

    def test_pressed_during_a_phase_stops_after_it_and_resume_continues(self):
        fakes = Fakes(self)
        real = fakes.invoke

        def invoke_and_pause(cfg, co, job, args, env=None):
            out = real(cfg, co, job, args, env)
            pause.pause(self.cfg, "GH-9")          # the owner presses pause while the implement run works
            return out

        gate_runs = []
        script = fakes.script
        fakes.script = lambda run, args, *a, **kw: (gate_runs.append(args), script(run, args, *a, **kw))[1]
        with mock.patch.object(fakes, "invoke", invoke_and_pause):
            self.assertEqual(self.run_with(fakes), runner.STOPPED)
        self.assertEqual(fakes.jobs, ["implement"])
        self.assertEqual(gate_runs, [])                                   # the gate never started
        log = (self.notes / "run.log").read_text()
        self.assertIn("paused after api: implement", log)
        progress = (self.notes / "progress.md").read_text()
        self.assertIn("- [x] implemented", progress)
        self.assertIn("factory ticket resume GH-9", progress.splitlines()[-1])
        items = [(i.level, i.text) for i in inbox.open_items(self.cfg, "GH-9")]
        self.assertTrue(any(level == inbox.INFO and t.startswith("GH-9 paused") for level, t in items), items)
        self.assertEqual(pause.state(self.cfg, "GH-9"), pause.PAUSED)

        with mock.patch.object(runner, "detach") as detach:
            self.assertTrue(pause.resume(self.cfg, "GH-9"))
        detach.assert_called_once_with(self.cfg, "GH-9")
        self.assertFalse(pause.is_paused(self.cfg, "GH-9"))
        self.assertFalse(any(i.text.startswith("GH-9 paused") for i in inbox.open_items(self.cfg, "GH-9")))
        fakes = Fakes(self, steps=0)
        self.assertEqual(self.run_with(fakes), runner.READY)              # continues at the gate
        self.assertEqual(fakes.jobs, [])

    def test_paused_before_the_first_phase_runs_nothing(self):
        pause.pause(self.cfg, "GH-9")
        fakes = Fakes(self)
        self.assertEqual(self.run_with(fakes), runner.STOPPED)
        self.assertEqual(fakes.jobs, [])
        self.assertIn("paused before api: implement", (self.notes / "run.log").read_text())

    def test_a_pause_lifted_mid_phase_lets_the_run_go_on(self):
        pause.pause(self.cfg, "GH-9")
        with locked(self.notes / ".worker"), mock.patch.object(runner, "detach") as detach:
            self.assertFalse(pause.resume(self.cfg, "GH-9"))              # the run still holds the ticket
        detach.assert_not_called()
        self.assertEqual(self.run_with(Fakes(self)), runner.READY)


class BabysitterPauseTest(unittest.TestCase):
    def setUp(self):
        self.cfg, _ = make_root(resume=True)
        clone_ticket(self.cfg, "GH-1", "api", "gh-1-x")
        self.co = workspace.checkouts(self.cfg, "GH-1")[0]
        self.b = daemon.Babysitter(self.cfg, FakeHost(), FakeTracker())
        pause.pause(self.cfg, "GH-1")

    def test_no_worker_for_a_paused_ticket_and_no_noise(self):
        with mock.patch.object(daemon.subprocess, "Popen") as popen:
            self.b.start(self.co, "build", {}, {"ci_handled": "run-1"})
        popen.assert_not_called()
        from factory.util import read_json
        self.assertNotIn("ci_handled", read_json(workspace.state_file(self.cfg, "GH-1", "api"), {}))
        with mock.patch.object(daemon.subprocess, "Popen") as popen:     # past the failure limit: still silent
            from factory.util import json_update
            with json_update(workspace.state_file(self.cfg, "GH-1", "api")) as st:
                st["failures"] = {"build": daemon.MAX_FAILURES}
            self.b.start(self.co, "build", {}, {})
        popen.assert_not_called()
        self.assertEqual(inbox.open_items(self.cfg, "GH-1"), [])

    def test_no_runner_resume_for_a_paused_ticket(self):
        from factory.util import json_update
        (workspace.notes(self.cfg, "GH-1") / "progress.md").write_text("- [x] plan approved\n")
        with json_update(workspace.ticket_state_file(self.cfg, "GH-1")) as t:
            t.update(category="in_progress", assignee_is_me=True)
        with mock.patch.object(runner, "detach") as detach:
            self.b.maybe_resume(self.co)
        detach.assert_not_called()


class JobPauseTest(unittest.TestCase):
    def test_job_worker_is_refused_on_a_paused_ticket(self):
        cfg, root = make_root()
        clone_ticket(cfg, "GH-3", "api", "gh-3-x")
        brief = root / "brief.md"
        brief.write_text("Do it.")
        pause.pause(cfg, "GH-3")
        err = io.StringIO()
        with mock.patch.object(jobs, "load", return_value=cfg), redirect_stderr(err), \
                mock.patch.object(jobs, "detach") as detach:
            rc = jobs.main(["worker", "GH-3", "w1", str(brief)])
        self.assertEqual(rc, jobs.BUSY)
        self.assertIn("paused", err.getvalue())
        self.assertIn("factory ticket resume GH-3", err.getvalue())
        detach.assert_not_called()
        self.assertFalse(Path(workspace.jobs_path(cfg, "GH-3") / "w1.job.json").exists())


class BoardPauseTest(unittest.TestCase):
    def test_board_shows_paused_and_requested(self):
        cfg, _ = make_root()
        clone_ticket(cfg, "GH-5", "api", "gh-5-x")
        self.assertEqual(board.card(cfg, "GH-5").pause, pause.RUNNING)
        pause.pause(cfg, "GH-5")
        c = board.card(cfg, "GH-5")
        self.assertEqual((c.who, c.pause), (board.PAUSED, pause.PAUSED))
        self.assertIn("GH-5", board.render(cfg, board.cards(cfg)))
        self.assertIn("⏸", board.render(cfg, board.cards(cfg)))
        with locked(workspace.notes(cfg, "GH-5") / ".worker"):
            c = board.card(cfg, "GH-5")
            self.assertEqual((c.who, c.pause), (board.WORKING, pause.REQUESTED))


class CliPauseTest(unittest.TestCase):
    def test_ticket_pause_and_resume(self):
        from factory import ticket
        cfg, _ = make_root()
        clone_ticket(cfg, "GH-7", "api", "gh-7-x")
        out = io.StringIO()
        with mock.patch.object(ticket, "load", return_value=cfg), mock.patch("sys.stdout", out):
            self.assertEqual(ticket.main(["pause", "gh-7"]), 0)
            self.assertTrue(pause.is_paused(cfg, "GH-7"))
            self.assertEqual(ticket.main(["resume", "GH-7"]), 0)
        self.assertFalse(pause.is_paused(cfg, "GH-7"))
        self.assertIn("paused", out.getvalue())


if __name__ == "__main__":
    unittest.main()
