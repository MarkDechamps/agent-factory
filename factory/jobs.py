"""Jobs: long work the orchestrator hands off detached, so its session can /clear at any moment. A job outlives the
session; its result comes back through the inbox.

factory job run <KEY> <name> [--cleanup '<cmd>'] -- <command...>
    run the command detached (cwd = current dir, env without the Claude session markers); output in
    notes/<KEY>/jobs/<name>.log, exit code in <name>.exit; --cleanup runs afterwards whatever the exit;
    then an inbox item: info "job <name> passed" or important "job <name> failed (exit N): <last log line>"
factory job worker <KEY> <name> <brief-file> [--agent ticket-worker|ticket-chore] [--model sonnet|haiku|opus] [--cwd DIR]
    one headless worker run of the brief (role and model from .claude/agents/<agent>.md, --model overrides; cost
    recorded, questions to the inbox); its final report goes to notes/<KEY>/jobs/<name>.md and an inbox item
    points to it (important when it failed or asked questions)
factory job list [<KEY>]
    running and finished jobs with exit and age

KEY `factory` is factory work that is no ticket (notes/factory/jobs/; never archived, not on the board).
A running job holds notes/<KEY>/jobs/<name>.lock: the board shows the ticket as working, the babysitter leaves the
ticket alone and counts job workers against babysitter.max_workers, and the ticket is not archived.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

from . import archive, inbox, workspace
from .config import Config, load
from .util import is_locked, locked, read_json, write_json

NAME_RX = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
RUN, WORKER = "run", "worker"
FAILED, BUSY, USAGE = 3, 4, 2
STARTING_SECONDS = 15


def jobs_dir(cfg: Config, key: str) -> Path:
    return workspace.notes(cfg, key) / "jobs"


def _key(raw: str) -> str:
    return raw if raw == workspace.FACTORY_KEY else workspace.normalize_key(raw)


def _meta_file(d: Path, name: str) -> Path:
    return d / f"{name}.job.json"


def running(cfg: Config, key: str) -> list[str]:
    """Names of the key's jobs that run now (their lock is held)."""
    d = workspace.notes_path(cfg, key) / "jobs"
    return sorted(m.name[:-len(".job.json")] for m in d.glob("*.job.json") if is_locked(d / m.name[:-len(".job.json")]))


def running_workers(cfg: Config) -> int:
    """Job workers running now, over every notes dir: the babysitter counts them against max_workers."""
    if not cfg.notes_dir.is_dir():
        return 0
    count = 0
    for meta in cfg.notes_dir.glob("*/jobs/*.job.json"):
        name = meta.name[:-len(".job.json")]
        if read_json(meta, {}).get("kind") == WORKER and is_locked(meta.parent / name):
            count += 1
    return count


# ---------- starting (the orchestrator's side: returns at once)

def prepare(cfg: Config, key: str, name: str, meta: dict) -> Path:
    """Check the name, bring an archived ticket back (a job is work on it), clear the last run's results, write the
    job's meta. Returns the jobs dir."""
    if not NAME_RX.fullmatch(name):
        raise ValueError(f"job name '{name}': letters, digits, '.', '_' and '-' only")
    if key != workspace.FACTORY_KEY:
        archive.restore(cfg, key)
    d = jobs_dir(cfg, key)
    d.mkdir(parents=True, exist_ok=True)
    if is_locked(d / name):
        raise FileExistsError(f"job {name} of {key} is still running (factory job list {key})")
    for suffix in (".exit", ".md", ".log"):
        (d / f"{name}{suffix}").unlink(missing_ok=True)
    write_json(_meta_file(d, name), {**meta, "name": name, "key": key, "started": time.time()})
    return d


def detach(cfg: Config, key: str, name: str) -> None:
    """Start `python -m factory.jobs _exec <KEY> <name>` in its own session (like runner.detach): it survives the
    orchestrator. The job's own cwd comes from its meta."""
    from .babysitter.daemon import _env_without_claude
    with (jobs_dir(cfg, key) / f"{name}.log").open("a") as log:
        subprocess.Popen([sys.executable, "-m", "factory.jobs", "_exec", key, name], cwd=cfg.root,
                         stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True,
                         env=_env_without_claude())


# ---------- running (the detached side)

def _action(key: str, name: str) -> str:
    if key == workspace.FACTORY_KEY:
        return f"look at it in a session: notes/{key}/jobs/{name}.log"
    return f"look at it in a session: /ticket {key}"


def _last_line(log: Path) -> str:
    lines = [x.strip() for x in log.read_text(errors="replace").splitlines() if x.strip()] if log.exists() else []
    return lines[-1][:200] if lines else "(no output)"


def execute(cfg: Config, key: str, name: str) -> int:
    """Run the job described by its meta file, holding its lock; write .exit, then raise the inbox item."""
    d = jobs_dir(cfg, key)
    meta = read_json(_meta_file(d, name), {})
    with locked(d / name, blocking=False) as got:
        if not got:
            return BUSY
        rc = execute_worker(cfg, key, name, meta) if meta.get("kind") == WORKER else execute_run(cfg, key, name, meta)
        (d / f"{name}.exit").write_text(f"{rc}\n")
        return rc


def execute_run(cfg: Config, key: str, name: str, meta: dict) -> int:
    d = jobs_dir(cfg, key)
    log = d / f"{name}.log"
    cwd = meta.get("cwd") or str(Path.cwd())
    with log.open("a") as out:
        try:
            rc = subprocess.run(meta["command"], cwd=cwd, stdin=subprocess.DEVNULL, stdout=out,
                                stderr=subprocess.STDOUT).returncode
        except OSError as e:
            out.write(f"job: {e}\n")
            rc = 127
    last = _last_line(log)
    if meta.get("cleanup"):
        with log.open("a") as out:
            out.write(f"--- cleanup: {meta['cleanup']}\n")
            out.flush()
            subprocess.run(["bash", "-c", meta["cleanup"]], cwd=cwd, stdin=subprocess.DEVNULL, stdout=out,
                           stderr=subprocess.STDOUT)
    if rc == 0:
        inbox.add(cfg, key, inbox.INFO, f"job {name} passed", action=_action(key, name))
    else:
        inbox.add(cfg, key, inbox.IMPORTANT, f"job {name} failed (exit {rc}): {last}", action=_action(key, name))
    return rc


def execute_worker(cfg: Config, key: str, name: str, meta: dict) -> int:
    from .babysitter import worker
    d = jobs_dir(cfg, key)
    report = d / f"{name}.md"
    so = worker.invoke_brief(cfg, key, name, Path(meta["brief"]), meta["agent"], meta["model"],
                             Path(meta.get("cwd") or cfg.root), d / f"{name}.out.json", d / f"{name}.log")
    where = f"notes/{key}/jobs/{name}"
    if so is None:
        inbox.add(cfg, key, inbox.IMPORTANT, f"job {name} failed: the worker gave no report (see {where}.log and "
                                             f"{where}.out.json)", action=_action(key, name))
        return FAILED
    report.write_text((so.get("report") or so["summary"]).rstrip() + "\n")
    summary = " ".join(so["summary"].split())[:200]
    if so.get("questions"):
        inbox.add(cfg, key, inbox.IMPORTANT, f"job {name} asked {len(so['questions'])} question(s): {summary}. "
                                             f"Report: {where}.md", action=_action(key, name))
    else:
        inbox.add(cfg, key, inbox.INFO, f"job {name} done: {summary}. Report: {where}.md", action=_action(key, name))
    return 0


# ---------- list

def _age(seconds: float) -> str:
    s = int(max(seconds, 0))
    return f"{s}s" if s < 120 else f"{s // 60}m" if s < 7200 else f"{s // 3600}h" if s < 172800 else f"{s // 86400}d"


def listing(cfg: Config, key: str | None = None) -> list[str]:
    if not cfg.notes_dir.is_dir():
        return []
    dirs = [workspace.notes_path(cfg, key) / "jobs"] if key else sorted(cfg.notes_dir.glob("*/jobs"))
    now, out = time.time(), []
    for d in dirs:
        for meta_file in sorted(d.glob("*.job.json")):
            meta = read_json(meta_file, {})
            name = meta_file.name[:-len(".job.json")]
            exit_file = d / f"{name}.exit"
            if is_locked(d / name):
                status, age = "running", now - meta.get("started", now)
            elif exit_file.exists():
                status, age = f"exit {exit_file.read_text().strip()}", now - exit_file.stat().st_mtime
            elif now - meta.get("started", 0) < STARTING_SECONDS:
                status, age = "starting", now - meta.get("started", now)
            else:
                status, age = "died", now - meta.get("started", now)
            what = meta.get("brief", "") if meta.get("kind") == WORKER else " ".join(meta.get("command", []))
            out.append(f"{d.parent.name:<10} {name:<20} {meta.get('kind', '?'):<6} {status:<9} {_age(age):>4}  "
                       f"{what[:80]}")
    return out


# ---------- CLI

def _opt(args: list[str], flag: str, default: str = "") -> str:
    if flag not in args:
        return default
    i = args.index(flag)
    if i + 1 >= len(args):
        raise ValueError(f"{flag} needs a value")
    value = args[i + 1]
    del args[i:i + 2]
    return value


def main(argv: list[str]) -> int:
    cmd, rest = (argv[0], list(argv[1:])) if argv else ("", [])
    if cmd == "_exec" and len(rest) == 2:
        return execute(load(), rest[0], rest[1])
    try:
        if cmd == "run" and "--" in rest:
            head, command = rest[:rest.index("--")], rest[rest.index("--") + 1:]
            cleanup = _opt(head, "--cleanup")
            if len(head) != 2 or not command:
                raise ValueError("usage: factory job run <KEY> <name> [--cleanup '<cmd>'] -- <command...>")
            cfg, key, name = load(), _key(head[0]), head[1]
            prepare(cfg, key, name, {"kind": RUN, "command": command, "cleanup": cleanup, "cwd": os.getcwd()})
            detach(cfg, key, name)
            print(f"job {name} started: log notes/{key}/jobs/{name}.log, exit code in {name}.exit; "
                  f"the inbox says when it ends")
            return 0
        if cmd == "worker":
            agent_name = _opt(rest, "--agent", "ticket-worker")
            model_opt, cwd = _opt(rest, "--model"), Path(_opt(rest, "--cwd", os.getcwd())).resolve()
            if len(rest) != 3:
                raise ValueError("usage: factory job worker <KEY> <name> <brief-file> [--agent A] [--model M] [--cwd D]")
            from .babysitter import worker
            if agent_name not in worker.AGENTS:
                raise ValueError(f"--agent: one of {', '.join(worker.AGENTS)}")
            if model_opt and model_opt not in ("sonnet", "haiku", "opus"):
                raise ValueError("--model: sonnet, haiku or opus")
            brief = Path(rest[2]).resolve()
            if not brief.is_file():
                raise ValueError(f"no brief file {brief}")
            cfg, key, name = load(), _key(rest[0]), rest[1]
            model = model_opt or worker.agent(agent_name)[0]
            prepare(cfg, key, name, {"kind": WORKER, "brief": str(brief), "agent": agent_name, "model": model,
                                     "cwd": str(cwd)})
            detach(cfg, key, name)
            print(f"job {name} started ({agent_name}, {model}): report notes/{key}/jobs/{name}.md; "
                  f"the inbox says when it ends")
            return 0
        if cmd == "list" and len(rest) <= 1:
            lines = listing(load(), _key(rest[0]) if rest else None)
            print("\n".join(lines) if lines else "no jobs")
            return 0
    except ValueError as e:
        print(f"job: {e}", file=sys.stderr)
        return USAGE
    except FileExistsError as e:
        print(f"job: {e}", file=sys.stderr)
        return BUSY
    print(__doc__.split("\n\n", 1)[1].split("\n\nKEY", 1)[0], file=sys.stderr)
    return USAGE


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
