"""Archived tickets: when the babysitter and `ticket close` move notes/<KEY> to notes/archived/<KEY>, and when never."""
import contextlib
import dataclasses
import io
import os
import threading
import unittest
from unittest import mock

from factory import archive, board, hooks, inbox, jobs, reconcile, ticket, workspace
from factory.babysitter import daemon
from factory.util import is_locked, json_update, locked

from helpers import FakeHost, FakeTracker, clone_ticket, commit, make_root, sh


def merged(cfg, key="GH-1", repo="api", **extra):
    with json_update(workspace.state_file(cfg, key, repo)) as st:
        st.update({"pr": 7, "pr_state": "MERGED", "merged_drafted": "7", "merged_posted": "7", **extra})


def tracker_says(cfg, key, category):
    with json_update(workspace.ticket_state_file(cfg, key)) as t:
        t.update(status=category.title(), category=category)


class ArchiveTest(unittest.TestCase):
    def setUp(self):
        self.cfg, _ = make_root(idle_minutes=30)
        self.path = clone_ticket(self.cfg, "GH-1", "api", "gh-1-x")
        commit(self.path, "app.txt", "x\n")
        sh("git", "push", "-qu", "origin", "gh-1-x", cwd=self.path)
        (workspace.notes(self.cfg, "GH-1") / "plan.md").write_text("plan")
        self.b = daemon.Babysitter(self.cfg, FakeHost(), FakeTracker())

    def archived(self, cfg=None) -> bool:
        cfg = cfg or self.cfg
        self.b.cfg = cfg
        self.b.archive_finished()
        return workspace.is_archived(cfg, "GH-1")

    def test_merged_and_posted_is_archived_whole(self):
        merged(self.cfg)
        self.assertTrue(self.archived())
        self.assertFalse((self.cfg.notes_dir / "GH-1").exists())
        arch = self.cfg.notes_dir / "archived" / "GH-1"
        self.assertEqual((arch / "plan.md").read_text(), "plan")
        self.assertEqual(workspace.notes(self.cfg, "GH-1"), arch)          # writers follow, no second notes/GH-1
        self.assertFalse((self.cfg.notes_dir / "GH-1").exists())

    def test_merged_but_not_posted_stays(self):
        merged(self.cfg, merged_posted="")
        self.assertFalse(self.archived())

    def test_with_a_prod_check_it_waits_until_live(self):
        repos = tuple(dataclasses.replace(r, deployed="true") for r in self.cfg.repos)
        cfg = dataclasses.replace(self.cfg, repos=repos)
        merged(cfg)
        self.assertFalse(self.archived(cfg))
        with json_update(workspace.state_file(cfg, "GH-1", "api")) as st:
            st["deployed"] = "abc1234"
        self.assertTrue(self.archived(cfg))

    def test_done_in_tracker_without_checkout_is_archived(self):
        tracker_says(self.cfg, "GH-1", "done")
        self.assertFalse(self.archived())                              # the checkout is still here
        sh("rm", "-rf", str(self.path.parent))
        self.assertTrue(self.archived())

    def test_dropped_notes_only_ticket_is_archived(self):
        workspace.notes(self.cfg, "GH-2")
        tracker_says(self.cfg, "GH-2", "dropped")
        self.b.archive_finished()
        self.assertTrue(workspace.is_archived(self.cfg, "GH-2"))

    def test_never_with_a_dirty_tree(self):
        merged(self.cfg)
        (self.path / "app.txt").write_text("dirty\n")
        self.assertFalse(self.archived())

    def test_never_with_unpushed_commits(self):
        merged(self.cfg)
        commit(self.path, "app.txt", "later\n")
        self.assertFalse(self.archived())

    def test_never_while_a_worker_holds_the_ticket(self):
        merged(self.cfg)
        with locked(self.cfg.notes_dir / "GH-1" / ".worker"):
            self.assertFalse(self.archived())
        self.assertTrue(self.archived())

    def test_never_while_a_session_is_active(self):
        merged(self.cfg)
        (self.cfg.notes_dir / "GH-1" / ".active").touch()
        self.assertFalse(self.archived())

    def test_never_with_open_inbox_items(self):
        merged(self.cfg)
        item = inbox.add(self.cfg, "GH-1", inbox.INFO, "PR #7 merged")
        self.assertFalse(self.archived())
        inbox.done(self.cfg, item.id)
        self.assertTrue(self.archived())

    def by_hand(self, *args):
        with mock.patch.object(archive, "load", return_value=self.cfg), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            return archive.main(list(args))

    def test_by_hand_never_with_open_inbox_items_or_a_fresh_active(self):
        inbox.add(self.cfg, "GH-1", inbox.INFO, "PR #7 merged")
        self.assertEqual(self.by_hand("archive", "gh-1"), 4)
        inbox.done(self.cfg, inbox.open_items(self.cfg, "GH-1")[0].id)
        (self.cfg.notes_dir / "GH-1" / ".active").touch()
        self.assertEqual(self.by_hand("archive", "gh-1"), 4)
        self.assertFalse(workspace.is_archived(self.cfg, "GH-1"))
        (self.cfg.notes_dir / "GH-1" / ".active").unlink()
        self.assertEqual(self.by_hand("archive", "gh-1"), 0)
        self.assertTrue(workspace.is_archived(self.cfg, "GH-1"))

    def test_dry_run_moves_nothing(self):
        merged(self.cfg)
        self.b.dry_run = True
        self.assertFalse(self.archived())

    def test_factory_notes_are_never_archived(self):
        workspace.notes(self.cfg, workspace.FACTORY_KEY)
        self.assertNotIn(workspace.FACTORY_KEY, archive.keys(self.cfg))
        with self.assertRaises(PermissionError):
            archive.archive(self.cfg, workspace.FACTORY_KEY)

    def test_restore_moves_it_back(self):
        merged(self.cfg)
        archive.archive(self.cfg, "GH-1")
        self.assertEqual(archive.restore(self.cfg, "GH-1"), self.cfg.notes_dir / "GH-1")
        self.assertEqual((self.cfg.notes_dir / "GH-1" / "plan.md").read_text(), "plan")
        self.assertFalse((self.cfg.notes_dir / "archived" / "GH-1").exists())
        self.assertIsNone(archive.restore(self.cfg, "GH-1"))            # active: nothing to do

    def test_board_and_babysitter_leave_an_archived_ticket_alone(self):
        merged(self.cfg)
        archive.archive(self.cfg, "GH-1")
        self.assertEqual(board.cards(self.cfg), [])
        co = workspace.checkouts(self.cfg, "GH-1")[0]
        self.assertFalse(self.b.watch(co))
        self.assertFalse((self.cfg.notes_dir / "GH-1").exists())

    def test_reconcile_does_not_see_an_archived_key_as_orphaned(self):
        merged(self.cfg)
        archive.archive(self.cfg, "GH-1")
        sh("rm", "-rf", str(self.path.parent))
        inbox.add(self.cfg, "GH-1", inbox.INFO, "late news")
        self.assertFalse(any("neither checkout nor notes" in f.text for f in reconcile.findings(self.cfg)))


class ArchiveRaceTest(unittest.TestCase):
    """The readiness check and the move happen under one per-ticket lock; whoever creates notes takes it too."""

    def setUp(self):
        self.cfg, self.root = make_root(idle_minutes=30)
        (workspace.notes(self.cfg, "GH-1") / "plan.md").write_text("plan")
        tracker_says(self.cfg, "GH-1", "done")
        self.b = daemon.Babysitter(self.cfg, FakeHost(), FakeTracker())

    def test_a_job_started_between_check_and_move_waits_and_brings_the_ticket_back(self):
        real_ready, started = archive.ready, {}

        def start_job():
            started["claim"] = jobs.prepare(self.cfg, "GH-1", "late", {"kind": jobs.RUN, "command": ["true"]})

        def ready_then_race(cfg, key, *a, **kw):
            why = real_ready(cfg, key, *a, **kw)
            t = threading.Thread(target=start_job)
            t.start()
            t.join(0.5)                       # another process starts a job while the babysitter decided to archive
            started["thread"] = t
            return why

        with mock.patch.object(archive, "ready", ready_then_race):
            self.b.archive_finished()
        started["thread"].join(5)
        self.assertFalse(workspace.is_archived(self.cfg, "GH-1"))
        self.assertFalse((self.cfg.notes_dir / "archived" / "GH-1").exists())
        self.assertEqual((self.cfg.notes_dir / "GH-1" / "plan.md").read_text(), "plan")
        self.assertTrue((self.cfg.notes_dir / "GH-1" / "jobs" / "late.job.json").exists())
        started["claim"].close()

    def split(self, *names):
        archive.archive(self.cfg, "GH-1")
        for name in names:
            (self.cfg.notes_dir / "GH-1").mkdir(exist_ok=True)
            (self.cfg.notes_dir / "GH-1" / name).write_text("new")

    def test_a_split_with_only_markers_is_merged_back_by_restore(self):
        self.split(".active", ".worker.lock")
        self.assertEqual(archive.restore(self.cfg, "GH-1"), self.cfg.notes_dir / "GH-1")
        self.assertEqual((self.cfg.notes_dir / "GH-1" / "plan.md").read_text(), "plan")
        self.assertEqual((self.cfg.notes_dir / "GH-1" / ".active").read_text(), "new")
        self.assertFalse((self.cfg.notes_dir / "archived" / "GH-1").exists())

    def test_a_split_with_only_markers_is_merged_back_by_notes(self):
        self.split(".active")
        self.assertEqual(workspace.notes(self.cfg, "GH-1"), self.cfg.notes_dir / "GH-1")
        self.assertEqual((self.cfg.notes_dir / "GH-1" / "plan.md").read_text(), "plan")
        self.assertFalse((self.cfg.notes_dir / "archived" / "GH-1").exists())

    def test_a_split_with_real_notes_is_refused_and_filed_once(self):
        self.split("plan.md")
        with self.assertRaises(FileExistsError):
            archive.restore(self.cfg, "GH-1")
        with mock.patch.object(self.b, "say") as say:
            self.b.archive_finished()
            self.b.archive_finished()
        say.assert_not_called()
        items = inbox.open_items(self.cfg, "GH-1")
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].level, inbox.IMPORTANT)
        self.assertIn("notes/archived/GH-1", items[0].text)
        self.assertEqual((self.cfg.notes_dir / "GH-1" / "plan.md").read_text(), "new")      # nothing lost
        self.assertEqual((self.cfg.notes_dir / "archived" / "GH-1" / "plan.md").read_text(), "plan")

    def test_checking_a_lock_creates_no_dir(self):
        self.assertFalse(is_locked(self.root / "gone" / ".worker"))
        self.assertFalse((self.root / "gone").exists())


class CloseTest(unittest.TestCase):
    def setUp(self):
        self.cfg, _ = make_root(idle_minutes=30)
        self.path = clone_ticket(self.cfg, "GH-1", "api", "gh-1-x")
        commit(self.path, "app.txt", "x\n")
        sh("git", "push", "-qu", "origin", "gh-1-x", cwd=self.path)
        workspace.notes(self.cfg, "GH-1")

    def mark(self, session):
        with mock.patch.object(hooks, "load", return_value=self.cfg):
            hooks.activity({"tool_name": "Read", "session_id": session, "tool_input": {"file_path": str(self.path)}})

    def test_close_of_a_done_ticket_archives_despite_the_closing_session(self):
        tracker_says(self.cfg, "GH-1", "done")
        self.mark("me")
        with mock.patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": "me"}):
            _, why = ticket.close(self.cfg, "GH-1")
        self.assertIn("done in the tracker", why)
        self.assertTrue(workspace.is_archived(self.cfg, "GH-1"))

    def test_close_leaves_another_sessions_mark_and_the_notes(self):
        tracker_says(self.cfg, "GH-1", "done")
        self.mark("other")
        with mock.patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": "me"}):
            _, why = ticket.close(self.cfg, "GH-1")
        self.assertEqual(why, "")
        self.assertEqual((self.cfg.notes_dir / "GH-1" / ".active").read_text(), "other")
        self.assertFalse(self.path.exists())                    # the checkout goes; the babysitter archives later

    def test_close_of_an_open_ticket_keeps_the_notes(self):
        tracker_says(self.cfg, "GH-1", "in_progress")
        _, why = ticket.close(self.cfg, "GH-1")
        self.assertEqual(why, "")
        self.assertTrue((self.cfg.notes_dir / "GH-1").is_dir())

    def test_close_keeps_the_checkout_when_archiving_fails(self):
        tracker_says(self.cfg, "GH-1", "done")
        with mock.patch.object(archive.shutil, "move", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                ticket.close(self.cfg, "GH-1")
        self.assertTrue((self.path / ".git").exists())
        self.assertTrue((self.cfg.notes_dir / "GH-1").is_dir())

    def test_close_refuses_unpushed_work_and_archives_nothing(self):
        merged(self.cfg)
        commit(self.path, "app.txt", "later\n")
        with self.assertRaises(PermissionError):
            ticket.close(self.cfg, "GH-1")
        self.assertFalse(workspace.is_archived(self.cfg, "GH-1"))

    def test_close_accepts_commits_that_reached_the_default_branch(self):
        merged(self.cfg)
        commit(self.path, "app.txt", "later\n")
        sh("git", "push", "-q", "origin", "HEAD:main", cwd=self.path)
        sh("git", "fetch", "-q", "origin", cwd=self.path)
        ticket.close(self.cfg, "GH-1")
        self.assertFalse(self.path.exists())


if __name__ == "__main__":
    unittest.main()
