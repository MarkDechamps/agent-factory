"""factory: one entry point for sessions, workers, hooks and the pane.

  factory ticket key|new|branches|switch|close ...     ticket checkouts (see factory/ticket.py)
  factory ticket run <KEY> [--detach]                  approved plan → unattended to ready-to-push (factory/runner.py)
  factory ticket pause|resume <KEY>                    pause after the running phase / continue (factory/pause.py)
  factory job run <KEY> <name> [--cleanup C] -- CMD    detached command; result in the inbox (factory/jobs.py)
  factory job worker <KEY> <name> <brief> [--agent A]  detached headless worker run of a brief; report in the inbox
  factory job list [<KEY>]                             running and finished jobs
  factory notes archive|restore <KEY>                  archive a finished ticket's notes / bring them back
  factory tracker show <KEY>                           ticket as text (title, status, body, comments)
  factory tracker children <KEY>                       subtasks / sub-issues
  factory tracker post-comment <KEY> <file.md>         post as the owner (only after their yes)
  factory gate review <repo> [--key K] [--full]        pre-push review gate
  factory gate suite <repo> [--background]             full suite, stamps a green HEAD
  factory gate notes <repo> [--dry-run]                post gate notes and PR replies (as the owner)
  factory ci status|rerun <repo>                       latest CI run of the branch / rerun it (once per commit)
  factory git merge-default <repo> [--abort|--check]   merge the default branch in (conflicts job)
  factory babysitter run|once|ensure|stop|status       the unattended daemon
  factory inbox [done <id>]                            what needs the owner
  factory board [--json]                               ticket board (the side pane)
  factory reconcile [--live] [--fix]                   drift between tracker, PR state and disk (no LLM)
  factory tools table|candidates|usage               project tools and repeated hand work (factory/calls.py)
  factory cost [days]                                  headless spend per job type and ticket
  factory wait <file> [--timeout S]                    wait until a file exists and print it (e.g. suite exit code)
  factory toolchain <repo> [--dir D]                   install the repo's JDK/Node/Maven under ~/.toolchains (no root)
  factory hook session-start|activity                  Claude Code hooks
"""
from __future__ import annotations

import sys
import time
from pathlib import Path


def _tracker(argv: list[str]) -> int:
    from .config import load
    from .tracker import make
    cfg = load()
    t = make(cfg)
    cmd, rest = (argv[0], argv[1:]) if argv else ("", [])
    if cmd == "show" and len(rest) == 1:
        tk = t.get(t.parse_key(rest[0]))
        print(f"{tk.key} [{tk.type}] {tk.title}\nstatus: {tk.status} ({tk.category})  assignee: {tk.assignee or '-'}"
              f"{'  parent: ' + tk.parent if tk.parent else ''}\n{tk.url}\n\n{tk.body}")
        if tk.links:
            print("\nlinks:\n" + "\n".join(f"  {link}" for link in tk.links))
        for c in tk.comments:
            print(f"\n--- {c.author}, {c.created[:16]}\n{c.body}")
        return 0
    if cmd == "children" and len(rest) == 1:
        for c in t.children(t.parse_key(rest[0])):
            print(f"{c.key}\t{c.status}\t{c.title}")
        return 0
    if cmd == "post-comment" and len(rest) == 2:
        key = t.parse_key(rest[0])
        print(t.comment(key, Path(rest[1]).read_text()))
        from . import workspace
        from .util import json_update
        for co in workspace.checkouts(cfg, key):
            with json_update(workspace.state_file(cfg, key, co.repo_name)) as st:
                if st.get("merged_drafted"):
                    st["merged_posted"] = st["merged_drafted"]
        return 0
    print(__doc__, file=sys.stderr)
    return 2


def _ci(argv: list[str]) -> int:
    from . import workspace
    from .config import load
    from .host import make
    from .util import current_branch, git, read_json, write_json
    if len(argv) != 2 or argv[0] not in ("status", "rerun"):
        print("usage: factory ci status|rerun <repo>", file=sys.stderr)
        return 2
    cfg = load()
    host = make(cfg)
    repo = Path(argv[1]).resolve()
    slug = host.repo_slug(git(repo, "remote", "get-url", "origin"))
    run = host.pipeline(slug, current_branch(repo))
    if not run:
        print("no CI run for this branch")
        return 0 if argv[0] == "status" else 1
    if argv[0] == "status":
        print(f"#{run.number} {run.state} {run.result} {run.sha[:12]} {run.url}")
        return 0
    head = git(repo, "rev-parse", "HEAD")
    co = workspace.from_path(cfg, repo)
    marker = workspace.notes(cfg, co.key) / "state" / f"{co.repo_name}-reruns.json" if co else None
    done = read_json(marker, []) if marker else []
    if head in done:
        print(f"already re-ran CI for {head[:12]}: not again; fix the cause or ask the owner")
        return 5
    print(host.rerun(slug, run))
    if marker:
        write_json(marker, done + [head])
    return 0


def _inbox(argv: list[str]) -> int:
    from . import inbox
    from .config import load
    cfg = load()
    if argv[:1] == ["done"] and len(argv) == 2:
        print("done" if inbox.done(cfg, argv[1]) else f"no open item {argv[1]}")
        return 0
    items = inbox.open_items(cfg)
    if not items:
        print("inbox empty")
    for i in items:
        print(f"[{i.id}] {i.level:<9} {i.key or '-':<10} {i.text}" + (f"\n{'':32}→ {i.action}" if i.action else ""))
    return 0


def _cost(argv: list[str]) -> int:
    from . import costs
    from .config import load
    print(costs.report(load(), int(argv[0]) if argv else 30))
    return 0


def _wait(argv: list[str]) -> int:
    if not argv:
        print("usage: factory wait <file> [--timeout S]", file=sys.stderr)
        return 2
    path = Path(argv[0])
    timeout = int(argv[argv.index("--timeout") + 1]) if "--timeout" in argv else 580
    end = time.time() + timeout
    while time.time() < end:
        if path.exists() and path.stat().st_size:
            print(path.read_text().strip())
            return 0
        time.sleep(10)
    print(f"still waiting for {path}: run the same command again")
    return 1


def _suite_log(repo: str) -> Path:
    """notes/<KEY>/suite-<repo>.log for a ticket checkout: the path the ticket skill and the workers wait on."""
    from . import workspace
    from .config import load
    cfg = load()
    co = workspace.from_path(cfg, repo)
    if not co:
        raise SystemExit(f"factory: {repo} is not a ticket checkout under {cfg.tickets_dir}")
    return workspace.notes(cfg, co.key) / f"suite-{co.repo_name}.log"


def _gate(argv: list[str]) -> int:
    cmd, rest = (argv[0], argv[1:]) if argv else ("", [])
    if cmd == "review":
        from .gate.review import main
        return main(rest)
    if cmd == "suite":
        from .gate.suite import main
        if "--background" in rest:
            rest = [a if a != "--background" else "--detach" for a in rest]
            if "--log" not in rest and rest:
                rest += ["--log", str(_suite_log(rest[0]))]
        return main(rest)
    if cmd == "notes":
        from .gate.pr_notes import main
        return main(rest)
    if cmd == "prepush":
        from .gate.prepush import main
        return main(rest)
    if cmd == "guard":
        from .gate.guard import main
        return main()
    print(__doc__, file=sys.stderr)
    return 2


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    group, rest = (argv[0], argv[1:]) if argv else ("", [])
    from .config import ConfigError
    from .util import ApiError
    try:
        if group == "ticket":
            from .ticket import main as m
            return m(rest)
        if group == "tracker":
            return _tracker(rest)
        if group == "job":
            from .jobs import main as m
            return m(rest)
        if group == "notes":
            from .archive import main as m
            return m(rest)
        if group == "gate":
            return _gate(rest)
        if group == "ci":
            return _ci(rest)
        if group == "git" and rest[:1] == ["merge-default"]:
            from .gitops import main as m
            return m(rest[1:])
        if group == "babysitter":
            from .babysitter.daemon import main as m
            return m(rest)
        if group == "inbox":
            return _inbox(rest)
        if group == "board":
            from .board import main as m
            return m(rest)
        if group == "reconcile":
            from .reconcile import main as m
            return m(rest)
        if group == "tools":
            from .calls import main as m
            return m(rest)
        if group == "cost":
            return _cost(rest)
        if group == "wait":
            return _wait(rest)
        if group == "toolchain":
            from .toolchain import main as m
            return m(rest)
        if group == "hook":
            from .hooks import main as m
            return m(rest)
    except (ConfigError, ApiError) as e:
        print(f"factory: {e}", file=sys.stderr)
        return 2
    print(__doc__, file=sys.stderr)
    return 2
