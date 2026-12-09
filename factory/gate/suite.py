"""Full test suite of a checkout; stamps a green HEAD for the pre-push hook.

Usage: python3 -m factory.gate.suite <repo path> [--log FILE] [--detach]

Runs the repo's `suite` command from factory.toml (with its prelude and env) on a clean tree. Output goes to the log
(default <git common dir>/factory-suite.log), the exit code to <log>.exit. Only exit 0 with HEAD unchanged and the tree
still clean writes <git common dir>/factory-stamps/suite/<sha>. A suite takes minutes: start it with --detach (or in
the background) and poll until <log>.exit exists.
Exit: the suite's exit code; 2 usage/state error; 3 HEAD or tree changed during the run.
"""
from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

from .. import config
from ..config import ROOT, Config
from ..util import git, git_common_dir, is_dirty, write_atomic
from .common import SUITE, GateError, locate, remove_stamp, write_stamp

PROG = "suite"


def default_log(repo: Path) -> Path:
    return git_common_dir(repo) / "factory-suite.log"


def exit_file(log: Path) -> Path:
    return log.with_name(log.name + ".exit")


def _finish(log: Path, rc: int) -> int:
    write_atomic(exit_file(log), f"{rc}\n")
    return rc


def restore_lf(top: Path) -> list[str]:
    """Files the repo stores with LF but the tree holds with CRLF (a global core.autocrlf=true on WSL: mvnw then fails
    with /bin/sh^M) get the repo's endings back; the checkout keeps core.autocrlf=input from now on."""
    git(top, "config", "core.autocrlf", "input")
    paths = [line.split("\t", 1)[1] for line in git(top, "ls-files", "--eol").splitlines()
             if "\t" in line and line.split()[:2] == ["i/lf", "w/crlf"]]
    for path in paths:
        (top / path).unlink()
    if paths:
        git(top, "checkout", "--", *paths)
    return paths


def suite(cfg: Config, repo_path: str | Path, log: Path | None = None) -> int:
    top, repo = locate(cfg, repo_path)
    log = (log or default_log(top)).resolve()
    log.parent.mkdir(parents=True, exist_ok=True)
    exit_file(log).unlink(missing_ok=True)
    sha = git(top, "rev-parse", "HEAD")
    remove_stamp(top, SUITE, sha)
    problem = ""
    if not repo.suite:
        problem = f"no suite command for repo {repo.name} in factory.toml"
    elif is_dirty(top):
        problem = "working tree dirty, commit first"
    if problem:
        log.write_text(f"{PROG}: {problem}\n")
        print(f"{PROG}: {problem}", file=sys.stderr)
        return _finish(log, 2)
    restored = restore_lf(top)
    with log.open("w") as out:
        if restored:
            out.write(f"{PROG}: restored LF endings of {len(restored)} file(s) (core.autocrlf): {' '.join(restored[:5])}\n")
            out.flush()
        rc = subprocess.run(["bash", "-c", repo.shell(repo.suite)], cwd=top, env=repo.environ(),
                            stdout=out, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL).returncode
    if rc == 0 and git(top, "rev-parse", "HEAD") == sha and not is_dirty(top):
        write_stamp(top, SUITE, sha, str(log))
    elif rc == 0:
        rc = 3
        print(f"{PROG}: HEAD or the working tree changed during the run: not stamped", file=sys.stderr)
    print(f"{PROG}: {repo.name} {sha[:12]} exit {rc}, log {log}")
    return _finish(log, rc)


def detach(repo_path: str, log: Path) -> None:
    """Start the suite in its own session; it outlives the caller."""
    exit_file(log).unlink(missing_ok=True)
    subprocess.Popen([sys.executable, "-m", "factory.gate.suite", repo_path, "--log", str(log)], cwd=ROOT,
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     start_new_session=True)
    print(f"{PROG}: started in the background; log {log}; done when {exit_file(log)} exists (it holds the exit code)")


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="factory gate suite", description="Full suite; stamps a green HEAD.")
    p.add_argument("repo", help="ticket checkout")
    p.add_argument("--log", type=Path, help="log file (default <git common dir>/factory-suite.log)")
    p.add_argument("--detach", action="store_true", help="run in the background and return at once")
    a = p.parse_args(argv)
    try:
        cfg = config.load()
        if a.detach:
            top, _ = locate(cfg, a.repo)
            detach(str(top), (a.log or default_log(top)).resolve())
            return 0
        return suite(cfg, a.repo, a.log)
    except (config.ConfigError, GateError) as e:
        print(f"{PROG}: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
