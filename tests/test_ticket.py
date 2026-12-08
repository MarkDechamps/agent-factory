"""ticket new: a fresh clone whose working tree keeps the repo's line endings."""
from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from factory import ticket  # noqa: E402
from helpers import make_root, sh  # noqa: E402


class TicketNewTest(unittest.TestCase):
    def test_clone_keeps_lf_despite_global_autocrlf_true(self):
        cfg, root = make_root()
        gitconfig = root / "gitconfig"
        gitconfig.write_text("[core]\n\tautocrlf = true\n")
        with mock.patch.dict(os.environ, {"GIT_CONFIG_GLOBAL": str(gitconfig)}):
            target = ticket.new(cfg, "api", "GH-1", "thing")
            self.assertEqual(sh("git", "config", "core.autocrlf", cwd=target), "input")
        self.assertEqual((target / "app.txt").read_bytes(), b"one\ntwo\nthree\n")


if __name__ == "__main__":
    unittest.main()
