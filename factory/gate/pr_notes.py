"""Post the gate's outcome on the PR, signed for the owner.

Usage: python3 -m factory.gate.pr_notes <repo path> [--key KEY] [--dry-run]

- Gate finding R<n>-<m> judged ANSWERED (deliberately not changed) → new PR comment with the reason, inline at path:line
  when that line is in the PR diff (vs the merge-base with origin/<default>), else a general comment naming path:line.
- PR-<id> thread judged FIXED → reply + resolve. PR-<id> judged ANSWERED → reply; the thread stays open.
The reason is the item's entry in replies.json; posted ids go to posted.json, so a rerun never posts twice.
Refused while HEAD differs from origin/<branch> (a "fixed" reply must point at a pushed commit).
Exit: 0 ok, 2 usage/state error, 4 host API error.
"""
from __future__ import annotations

import argparse
import re
import sys
from dataclasses import dataclass
from pathlib import Path

from .. import config, workspace
from ..config import Config
from ..host import make
from ..host.base import CodeHost, PullRequest, Thread
from ..util import ApiError, git, git_ok, read_json, run, write_json
from . import threads
from .common import GateError, locate, ticket_key
from .review import load_rounds

PROG = "pr-notes"
HUNK = re.compile(r"^@@ -\S+ \+(\d+)(?:,(\d+))? @@", re.MULTILINE)


def say(message: str) -> None:
    print(f"{PROG}: {message}", file=sys.stderr)


@dataclass(frozen=True)
class Note:
    item: dict
    reason: str

    @property
    def id(self) -> str:
        return self.item["id"]

    @property
    def is_thread(self) -> bool:
        return self.id.startswith("PR-")


def pending(rounds: list[dict], replies: dict[str, str], posted: list[str]) -> list[Note]:
    """Items whose latest verdict calls for a note, with a reason in replies.json, not posted yet."""
    latest: dict[str, dict] = {}
    for r in sorted(rounds, key=lambda r: r["round"]):
        latest.update({i["id"]: i for i in r["earlier"]})
    return [Note(i, replies[i["id"]]) for i in latest.values()
            if (i["status"] == "ANSWERED" or (i["status"] == "FIXED" and i["id"].startswith("PR-")))
            and i["id"] in replies and i["id"] not in posted]


def in_diff(repo: Path, base: str, path: str, line: int) -> bool:
    out = run(["git", "-C", str(repo), "diff", "-U0", base, "HEAD", "--", path]).stdout
    return any(int(m.group(1)) <= line < int(m.group(1)) + int(m.group(2) or 1) for m in HUNK.finditer(out))


class Poster:
    def __init__(self, cfg: Config, host: CodeHost, slug: str, pr: PullRequest, repo: Path, base: str, dry: bool):
        self.host, self.slug, self.pr, self.repo, self.base, self.dry = host, slug, pr, repo, base, dry
        self.by_id = {threads.item_id(t): t for t in host.threads(slug, pr.id)}
        self.reply_sign = f"\n\n*— Claude on behalf of {cfg.owner.name}*"
        self.note_sign = (f"\n\n*— pre-push review gate (Claude) on behalf of {cfg.owner.name}: raised by the local "
                          f"reviewer and deliberately not changed*")

    def post(self, note: Note) -> bool:
        """True when posted (or shown, in a dry run)."""
        return self._thread(note) if note.is_thread else self._finding(note)

    def _thread(self, note: Note) -> bool:
        thread = self.by_id.get(note.id)
        if thread is None:
            say(f"{note.id}: thread no longer on the PR, skipped")
            return False
        resolve = note.item["status"] == "FIXED"
        body = note.reason + self.reply_sign
        if self.dry:
            return self._show(note, f"reply in thread {note.id}{' + resolve' if resolve else ''}", body)
        self.host.reply(self.slug, self.pr.id, thread, body)
        if resolve:
            self._resolve(note, thread)
        return True

    def _resolve(self, note: Note, thread: Thread) -> None:
        try:
            self.host.resolve(self.slug, self.pr.id, thread)
        except ApiError as e:
            say(f"replied to {note.id} but resolving it failed: {e}")

    def _finding(self, note: Note) -> bool:
        i = note.item
        text = f"**Considered, not changed** ({i['severity']}): {i['text']}\n\n**Reason:** {note.reason}{self.note_sign}"
        inline = i["path"] != "general" and in_diff(self.repo, self.base, i["path"], i["line"])
        if not inline:
            text = f"`{i['path']}:{i['line']}` {text}"
        where = f"inline {i['path']}:{i['line']}" if inline else "general comment"
        if self.dry:
            return self._show(note, where, text)
        if inline:
            self.host.comment(self.slug, self.pr.id, text, i["path"], i["line"])
        else:
            self.host.comment(self.slug, self.pr.id, text)
        return True

    @staticmethod
    def _show(note: Note, where: str, body: str) -> bool:
        print(f"would post {note.id} as {where}:\n{body}\n")
        return True


def _pushed(repo: Path, branch: str) -> bool:
    git_ok(repo, "fetch", "-q", "origin", branch, timeout=180)
    return git(repo, "rev-parse", "HEAD") == git(repo, "rev-parse", f"origin/{branch}", check=False)


def _pr_notes(cfg: Config, repo_path: str | Path, key: str | None, dry: bool, host: CodeHost | None) -> int:
    top, repo = locate(cfg, repo_path)
    review_dir = workspace.review_dir(cfg, ticket_key(cfg, top, key), repo.name)
    posted_file = review_dir / "posted.json"
    posted: list[str] = read_json(posted_file, [])
    notes = pending(load_rounds(review_dir), read_json(review_dir / "replies.json", {}), posted)
    if not notes:
        print(f"{PROG}: nothing to post")
        return 0
    branch = git(top, "rev-parse", "--abbrev-ref", "HEAD")
    if not _pushed(top, branch):
        if not dry:
            raise GateError(f"HEAD of {branch} is not pushed (or differs from origin/{branch}): push first")
        say(f"HEAD of {branch} differs from origin/{branch}: a real run would refuse")
    if not git_ok(top, "fetch", "-q", "origin", repo.default_branch, timeout=180):
        raise GateError(f"git fetch origin {repo.default_branch} failed")
    host = host or make(cfg)
    try:
        slug, pr = threads.open_pr(host, top, branch)
    except ValueError as e:
        raise GateError(f"origin is not a {cfg.host.type} repo: {e}") from None
    if pr is None:
        print(f"{PROG}: no open PR for {branch}, nothing posted")
        return 0
    poster = Poster(cfg, host, slug, pr, top, git(top, "merge-base", f"origin/{repo.default_branch}", "HEAD"), dry)
    count = 0
    for note in notes:
        if not poster.post(note):
            continue
        count += 1
        if not dry:
            posted.append(note.id)
            write_json(posted_file, posted)
            print(f"posted {note.id}")
    print(f"{PROG}: {slug}#{pr.id}: {count} note(s) {'to post (dry run)' if dry else 'posted'}")
    return 0


def pr_notes(cfg: Config, repo_path: str | Path, key: str | None = None, dry_run: bool = False,
             host: CodeHost | None = None) -> int:
    """Exit 0 ok, 2 usage/state error, 4 host API error."""
    try:
        return _pr_notes(cfg, repo_path, key, dry_run, host)
    except GateError as e:
        say(str(e))
        return e.code
    except ApiError as e:
        say(f"{cfg.host.type} API: {e}")
        return 4


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="factory gate pr-notes", description="Post gate replies on the PR.")
    p.add_argument("repo", help="ticket checkout")
    p.add_argument("--key", help="ticket key (default: from the tickets/ dir or the branch)")
    p.add_argument("--dry-run", action="store_true", help="print every note instead of posting")
    a = p.parse_args(argv)
    try:
        cfg = config.load()
    except config.ConfigError as e:
        say(str(e))
        return 2
    return pr_notes(cfg, a.repo, a.key, a.dry_run)


if __name__ == "__main__":
    sys.exit(main())
