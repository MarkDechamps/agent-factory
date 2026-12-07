import json
import os
import time
import unittest
from unittest import mock

from factory import calls, hooks, workspace
from factory.babysitter import worker
from factory.util import append_jsonl

from helpers import clone_ticket, make_root

TOOLS_MD = """# Project tools

| Script | What it does | Usage | Replaces |
|---|---|---|---|
| `seed-db.sh` | loads the test fixtures | `project/tools/seed-db.sh <repo>` | `^docker exec \\S+ psql` |
"""


def log(cfg, key, command, session="s1", job="implement", ts=None):
    append_jsonl(calls.path(cfg), {"ts": ts or time.time(), "session": session, "key": key, "job": job,
                                   "command": command})


class NormalizeTest(unittest.TestCase):
    def test_replaces_what_changes_per_ticket(self):
        cfg, root = make_root()
        cmd = (f"cd {cfg.tickets_dir}/GH-12-thing/api && git -C {cfg.tickets_dir}/GH-12-thing/api log abc1234 "
               f"&& cp {cfg.notes_dir}/GH-12/plan.md {root}/x \"GH-12 msg\" --port 54321")
        self.assertEqual(calls.normalize(cfg, cmd),
                         "git log <sha> && cp <notes>/plan.md <factory>/x <s> --port <n>")

    def test_heredoc_body_is_dropped(self):
        cfg, _ = make_root()
        self.assertEqual(calls.normalize(cfg, "python3 - <<'EOF'\nprint(1)\nEOF"), "python3 - <<heredoc")


class RecordTest(unittest.TestCase):
    def test_hook_records_bash_with_the_ticket_of_the_path(self):
        cfg, _ = make_root()
        path = clone_ticket(cfg, "GH-4", "api")
        with mock.patch.object(hooks, "load", return_value=cfg), mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("FACTORY_KEY", None)
            hooks.activity({"tool_name": "Bash", "session_id": "s", "tool_input": {"command": f"ls {path}"}})
            hooks.activity({"tool_name": "Read", "session_id": "s", "tool_input": {"file_path": str(path)}})
        recorded = calls.load(cfg)
        self.assertEqual([(c.key, c.job) for c in recorded], [("GH-4", "session")])

    def test_headless_runs_record_their_key_and_job(self):
        cfg, _ = make_root()
        with mock.patch.dict(os.environ, {"FACTORY_KEY": "GH-9", "FACTORY_JOB": "fix-suite"}):
            calls.record(cfg, {"tool_name": "Bash", "session_id": "h", "tool_input": {"command": "make x"}}, set())
        self.assertEqual([(c.key, c.job) for c in calls.load(cfg)], [("GH-9", "fix-suite")])

    def test_keyless_call_gets_the_one_ticket_of_its_session(self):
        cfg, _ = make_root()
        log(cfg, "GH-1", "a", session="s1")
        log(cfg, "", "b", session="s1")
        log(cfg, "", "c", session="dev")
        self.assertEqual([c.key for c in calls.load(cfg)], ["GH-1", "GH-1", ""])


class CandidatesTest(unittest.TestCase):
    def setUp(self):
        self.cfg, _ = make_root()

    def hand_work(self, key, session):
        d = f"{self.cfg.tickets_dir}/{key}-x/api"
        log(self.cfg, key, f"cat {d}/pom.xml", session)                          # reading: ignored
        log(self.cfg, key, f"docker compose -f {d}/dc.yml up -d db", session)
        log(self.cfg, key, f"docker exec db psql -f {d}/fixtures.sql", session)

    def test_a_sequence_repeated_on_two_tickets_is_one_candidate(self):
        for key, session in (("GH-1", "a"), ("GH-2", "b"), ("GH-2", "c")):
            self.hand_work(key, session)
        found = calls.candidates(self.cfg)
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]["pattern"], ["docker compose -f <repo:api>/dc.yml up -d db",
                                               "docker exec db psql -f <repo:api>/fixtures.sql"])
        self.assertEqual((found[0]["count"], found[0]["tickets"]), (3, ["GH-1", "GH-2"]))
        self.assertEqual(calls.candidates(self.cfg, key="GH-7"), [])

    def test_one_ticket_is_not_enough(self):
        for session in ("a", "b", "c"):
            self.hand_work("GH-1", session)
        self.assertEqual(calls.candidates(self.cfg), [])

    def test_work_a_tool_replaces_is_no_candidate_but_counts_as_by_hand(self):
        (self.cfg.root / "project" / "tools").mkdir(parents=True)
        (self.cfg.root / "project" / "TOOLS.md").write_text(TOOLS_MD)
        for key, session in (("GH-1", "a"), ("GH-2", "b"), ("GH-2", "c")):
            self.hand_work(key, session)
        self.assertEqual([e["pattern"] for e in calls.candidates(self.cfg)],
                         [["docker compose -f <repo:api>/dc.yml up -d db"]])
        self.assertEqual(len(calls.by_hand(self.cfg, "GH-2")), 2)


class ToolsTest(unittest.TestCase):
    def setUp(self):
        self.cfg, _ = make_root()
        self.tools = self.cfg.root / "project" / "tools"
        self.tools.mkdir(parents=True)
        (self.cfg.root / "project" / "TOOLS.md").write_text(TOOLS_MD)

    def test_table_lists_tools_for_prompts(self):
        self.assertEqual(calls.table(self.cfg),
                         "- project/tools/seed-db.sh: loads the test fixtures (usage: project/tools/seed-db.sh <repo>)")

    def test_prompts_inline_the_table(self):
        path = clone_ticket(self.cfg, "GH-3", "api", "gh-3-x")
        co = workspace.from_path(self.cfg, path)
        for job in ("build", "implement"):
            self.assertIn("project/tools/seed-db.sh: loads the test fixtures", worker.prompt(self.cfg, co, job, {}))

    def test_usage_runs_by_hand_and_unused(self):
        (self.tools / "seed-db.sh").write_text("#!/bin/sh\n")
        old = time.time() - 10
        os.utime(self.tools / "seed-db.sh", (old, old))
        log(self.cfg, "GH-1", "project/tools/seed-db.sh api")
        log(self.cfg, "GH-2", "docker exec db psql -f x.sql")
        u = calls.usage(self.cfg)[0]
        self.assertEqual((u["runs"], u["by_hand"], u["tickets_since"], u["unused"]), (1, 1, 2, False))
        self.cfg.state_dir.joinpath("calls.jsonl").unlink()
        for i in range(calls.UNUSED_AFTER_TICKETS):
            log(self.cfg, f"GH-{i + 10}", "make")
        self.assertTrue(calls.usage(self.cfg)[0]["unused"])
        self.assertTrue(any("ran on none" in f for f in calls.findings(self.cfg)))

    def test_missing_script_is_a_finding(self):
        self.assertTrue(any("does not exist" in f for f in calls.findings(self.cfg)))


if __name__ == "__main__":
    unittest.main()
