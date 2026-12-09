"""Archived tickets: when the babysitter and `ticket close` move notes/<KEY> to notes/archived/<KEY>, and when never."""
import dataclasses
import unittest

from factory import archive, board, inbox, reconcile, ticket, workspace
from factory.babysitter import daemon
from factory.util import json_update, locked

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


class CloseTest(unittest.TestCase):
    def setUp(self):
        self.cfg, _ = make_root(idle_minutes=30)
        self.path = clone_ticket(self.cfg, "GH-1", "api", "gh-1-x")
        commit(self.path, "app.txt", "x\n")
        sh("git", "push", "-qu", "origin", "gh-1-x", cwd=self.path)
        workspace.notes(self.cfg, "GH-1")

    def test_close_of_a_done_ticket_archives_despite_the_closing_session(self):
        tracker_says(self.cfg, "GH-1", "done")
        (self.cfg.notes_dir / "GH-1" / ".active").touch()
        _, why = ticket.close(self.cfg, "GH-1")
        self.assertIn("done in the tracker", why)
        self.assertTrue(workspace.is_archived(self.cfg, "GH-1"))

    def test_close_of_an_open_ticket_keeps_the_notes(self):
        tracker_says(self.cfg, "GH-1", "in_progress")
        _, why = ticket.close(self.cfg, "GH-1")
        self.assertEqual(why, "")
        self.assertTrue((self.cfg.notes_dir / "GH-1").is_dir())

    def test_close_refuses_unpushed_work_and_archives_nothing(self):
        merged(self.cfg)
        commit(self.path, "app.txt", "later\n")
        with self.assertRaises(PermissionError):
            ticket.close(self.cfg, "GH-1")
        self.assertFalse(workspace.is_archived(self.cfg, "GH-1"))


if __name__ == "__main__":
    unittest.main()
