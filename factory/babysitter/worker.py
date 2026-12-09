"""One babysitter job for one ticket repo, as a fresh headless Claude run (nothing carried between jobs).

python3 -m factory.babysitter.worker <job> <repo path> [--arg NAME=VALUE ...] [--mark FIELD=VALUE ...] [--dry-run]

Holds notes/<KEY>/.worker.lock for the whole run, so the daemon never starts a second worker on the ticket.
On success: the --mark fields go into the repo's state file (the event counts as handled), questions go to the inbox
(important: they block), notes go there as info (FYI: a decision the worker took that the owner may revisit).
On failure: state.failures[<job>] += 1; the daemon retries once, then raises an important inbox item.
Exit: 0 done, 3 worker failed, 4 another worker holds the ticket.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from string import Template

from .. import calls, costs, inbox, repo_skills, workspace
from ..config import ROOT, Config, load
from ..util import current_branch, expand, git_ok, json_update, locked

PROMPTS = Path(__file__).parent / "prompts"
JOBS = ("comments", "build", "conflicts", "merged")
# Jobs of the phase runner (factory/runner.py): they never push; the runner runs the gate, the suite and the checks.
RUNNER_JOBS = ("acceptance", "implement", "fix-review", "fix-suite", "fix-acceptance", "retro")
TIMEOUT = {"implement": 3 * 3600}

SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "summary": {"type": "string", "description": "what you did, 1-3 lines"},
        "pushed": {"type": "string", "description": "short sha pushed, or empty"},
        "questions": {"type": "array", "items": {"type": "string"},
                      "description": "only what blocks you: you cannot go on without the owner (business or scope "
                                     "the plan and decisions.md leave open, a secret, an outward or irreversible "
                                     "action); each self-contained. A question stops the run"},
        "notes": {"type": "array", "items": {"type": "string"},
                  "description": "FYI: decisions you took yourself within the plan and the rules (recorded in "
                                 "decisions.md) that the owner may want to revisit; each self-contained. The run goes "
                                 "on"},
    },
    "required": ["summary", "pushed", "questions", "notes"],
}
EXTRA_FIELDS = {
    "implement": {"remaining": {"type": "integer", "description": "plan steps still unticked after this run"}},
    "acceptance": {"files": {"type": "array", "items": {"type": "string"},
                             "description": "absolute paths of the acceptance test files you wrote"}},
}


def schema(job: str) -> dict:
    extra = EXTRA_FIELDS.get(job, {})
    return {**SCHEMA, "properties": {**SCHEMA["properties"], **extra}, "required": SCHEMA["required"] + list(extra)}

# Guardrails against mistakes and prompt injection (not a sandbox: the pre-push hook is the hard gate).
DENY = [
    "WebFetch", "WebSearch",
    "Bash(curl*)", "Bash(wget*)", "Bash(nc *)", "Bash(ncat*)", "Bash(ssh*)", "Bash(scp*)", "Bash(sftp*)",
    "Bash(printenv*)", "Bash(env)", "Bash(env *)", "Bash(gh *)",
    "Bash(git*push*--force*)", "Bash(git*push* -f*)", "Bash(git*push*+*)", "Bash(git*push*--delete*)",
    "Bash(git*--no-verify*)", "Bash(git*reset --hard*)", "Bash(git*rebase*)", "Bash(git*merge *)",
    "Bash(rm -rf*)",
    "Read(**/.env)", "Read(**/*.token)", "Bash(*.token*)", "Bash(*/.env*)",
]


def model_for(cfg: Config, job: str) -> str:
    return cfg.babysitter.cheap_model if job == "merged" else cfg.babysitter.model


def secret_denies(cfg: Config, co: workspace.Checkout | None) -> list[str]:
    """Token files, factory.toml and the repo's copied secret files; without a checkout, those of every repo."""
    repos = [cfg.repo(co.repo_name)] if co else list(cfg.repos)
    paths = [cfg.tracker.token_file, cfg.host.token_file, str(cfg.root / "factory.toml")]
    paths += [spec.split(":", 1)[0] for r in repos for spec in r.copy_files]
    out = []
    for p in filter(None, paths):
        full = expand(p)
        out += [f"Read({full})", f"Bash(*{Path(full).name}*)"]
    if co:   # copied secret files inside the clone
        out += [f"Read({co.path}/{spec.split(':', 1)[1]})" for spec in repos[0].copy_files if ":" in spec]
    return out


def prompt(cfg: Config, co: workspace.Checkout, job: str, args: dict[str, str]) -> str:
    repo = cfg.repo(co.repo_name)
    notes = workspace.notes(cfg, co.key)
    branch = current_branch(co.path)
    review = workspace.review_dir(cfg, co.key, co.repo_name)
    values = {
        "key": co.key, "repo": str(co.path), "repo_name": co.repo_name, "branch": branch,
        "default_branch": repo.default_branch, "notes": str(notes), "owner": cfg.owner.name,
        "factory": str(cfg.root / "bin" / "factory"), "rules": str(cfg.root / ".claude/skills/ticket/rules.md"),
        "lessons": str(cfg.root / "project/lessons.md"), "tools": str(cfg.root / "project/TOOLS.md"),
        "max_rounds": str(cfg.review.max_rounds), "suite_exit": str(notes / f"suite-{co.repo_name}.log.exit"),
        "test_hint": _test_hint(repo), "pr_url": args.get("pr_url", "(none yet)"),
        "threads_file": str(review / "pr-threads.json"), "replies_file": str(review / "replies.json"),
        "comment_file": str(notes / "merged-comment.md"), "example": str(cfg.root / "project/merged-comment-example.md"),
        "on_origin": "yes" if git_ok(co.path, "rev-parse", "-q", "--verify", f"origin/{branch}") else "no",
        "skills": repo_skills.index(co.path) or "(none)",
        "teammates": "", "pipeline": "", "logs": "", "diff_file": "",
        "repos": "\n".join(f"  {c.repo_name}: {c.path}" for c in workspace.checkouts(cfg, co.key)) or f"  {co.path}",
        "scenarios": "", "acceptance_style": "", "acceptance_log": "", "round_file": "", "suite_log": "",
        "retro_file": str(notes / "retro.md"), "tools_table": calls.table(cfg), "candidates": "(none)",
        "by_hand": "(none)",
    }
    values.update(args)
    common_file = "run-common.md" if job in RUNNER_JOBS else "common.md"
    common = Template((PROMPTS / common_file).read_text()).safe_substitute(values)
    task = Template((PROMPTS / f"{job}.md").read_text()).safe_substitute(values)
    return f"{common}\n\n{task}"


def _test_hint(repo) -> str:
    parts = []
    if repo.test:
        parts.append(f"targeted: {repo.shell(repo.test)}")
    if repo.format_check:
        parts.append(f"format: {repo.shell(repo.format_check)}")
    if repo.needs_docker:
        parts.append("integration tests need Docker; Docker down → 'questions'")
    return "; ".join(parts) or "see the repo's CLAUDE.md"


def claude_command(cfg: Config, co: workspace.Checkout, job: str, text: str) -> list[str]:
    return [
        "claude", "-p", text,
        "--model", model_for(cfg, job),
        "--permission-mode", "dontAsk",
        "--allowedTools", "Read", "Edit", "Write", "Grep", "Glob", "Bash", "StructuredOutput",
        "--disallowedTools", *DENY, *secret_denies(cfg, co),
        "--add-dir", str(co.path),
        "--no-session-persistence",
        "--max-budget-usd", str(cfg.babysitter.job_budget_usd),
        "--output-format", "json", "--json-schema", json.dumps(schema(job)),
    ]


def run_claude(cmd: list[str], cwd: Path, env: dict, out, err, timeout: int) -> int:
    return subprocess.run(cmd, cwd=cwd, env=env, stdout=out, stderr=err, timeout=timeout).returncode


def invoke(cfg: Config, co: workspace.Checkout, job: str, args: dict[str, str],
           env: dict[str, str] | None = None) -> dict | None:
    """One headless run: logs it, records its cost, files its questions in the inbox.
    The structured output plus 'usd', or None when the run failed."""
    notes = workspace.notes(cfg, co.key)
    out_file = notes / f"worker-{co.repo_name}-{job}.json"
    err_file = notes / f"worker-{co.repo_name}-{job}.stderr"
    run_env = {**cfg.repo(co.repo_name).environ(), **(env or {}), "FACTORY_WORKER": "1",
               "FACTORY_KEY": co.key, "FACTORY_JOB": job}
    started = time.time()
    with out_file.open("w") as out, err_file.open("w") as err:
        try:
            rc = run_claude(claude_command(cfg, co, job, prompt(cfg, co, job, args)), cfg.root, run_env, out, err,
                            TIMEOUT.get(job, 7200))
        except subprocess.TimeoutExpired:
            rc = 124
    return _finish(cfg, co.key, co.repo_name, job, model_for(cfg, job), out_file, rc, started)


def fyi_text(note: str) -> str:
    """The inbox text of a worker's FYI note."""
    return f"FYI, decided by a worker: {note}"


def _finish(cfg: Config, key: str, where: str, job: str, model: str, out_file: Path, rc: int,
            started: float, job_name: str = "", repo: str = "") -> dict | None:
    """After a headless run: record its cost, log it, file its questions (important) and notes (info). The structured
    output plus 'usd', or None.
    With `job_name` it was a job worker: cost kind "job" with that name and `repo` (the checkout's, or "")."""
    result = _parse(out_file) or {}
    usd = result.get("total_cost_usd", 0.0)
    if result:
        if job_name:
            costs.record(cfg, "job", key, repo, model, usd, result.get("num_turns", 0), job=job_name)
        else:
            costs.record(cfg, job, key, where, model, usd, result.get("num_turns", 0))
    so = result.get("structured_output") or {}
    if not so.get("summary"):
        _log(cfg, key, where, f"{job}: worker failed (exit {rc}, {int(time.time() - started)} s), see {out_file.name}")
        return None
    pushed = f" [pushed {so['pushed']}]" if so.get("pushed") else ""
    _log(cfg, key, where, f"{job}: {' '.join(so['summary'].split())}{pushed} (${usd:.2f})")
    action = f"answer in a session: /ticket {key}" if key != workspace.FACTORY_KEY else \
        f"answer in a session: notes/{key}/jobs/{job_name}.md"          # factory work is no ticket
    for q in so.get("questions", []):
        inbox.add(cfg, key, inbox.IMPORTANT, q, action=action)
    review = f"review later: /ticket {key}" if key != workspace.FACTORY_KEY else action.replace("answer", "review")
    for n in so.get("notes", []):
        inbox.add(cfg, key, inbox.INFO, fyi_text(n), action=review)
    return {**so, "usd": usd}


# ---------- a job worker (factory/jobs.py): one brief from the orchestrator, run detached

BRIEF_SCHEMA = {**SCHEMA, "properties": {**SCHEMA["properties"], "report": {
    "type": "string", "description": "your final report for the orchestrator, markdown, as you would answer it"}},
    "required": SCHEMA["required"] + ["report"]}
AGENTS = ("ticket-worker", "ticket-chore")


def agent(name: str) -> tuple[str, str]:
    """(model, instructions) of a factory agent definition, .claude/agents/<name>.md of the factory's own folder."""
    text = (ROOT / ".claude" / "agents" / f"{name}.md").read_text()
    head, _, body = text.partition("\n---\n") if text.startswith("---") else ("", "", text)
    model = next((line.split(":", 1)[1].strip() for line in head.splitlines() if line.startswith("model:")), "sonnet")
    return model, body.strip()


def brief_prompt(cfg: Config, key: str, name: str, brief: Path, agent_name: str, cwd: Path) -> str:
    values = {
        "key": key, "job": name, "agent": agent_name, "instructions": agent(agent_name)[1], "brief": str(brief),
        "cwd": str(cwd), "owner": cfg.owner.name, "factory": str(cfg.root / "bin" / "factory"),
        "rules": str(cfg.root / ".claude/skills/ticket/rules.md"), "lessons": str(cfg.root / "project/lessons.md"),
        "tools": str(cfg.root / "project/TOOLS.md"), "tools_table": calls.table(cfg),
        "notes": str(workspace.notes(cfg, key)),
    }
    return Template((PROMPTS / "brief.md").read_text()).safe_substitute(values)


def brief_command(cfg: Config, co: workspace.Checkout | None, model: str, cwd: Path, text: str) -> list[str]:
    return [
        "claude", "-p", text,
        "--model", model,
        "--permission-mode", "dontAsk",
        "--allowedTools", "Read", "Edit", "Write", "Grep", "Glob", "Bash", "StructuredOutput",
        "--disallowedTools", *DENY, *secret_denies(cfg, co),
        "--add-dir", str(cwd),
        "--no-session-persistence",
        "--max-budget-usd", str(cfg.babysitter.job_budget_usd),
        "--output-format", "json", "--json-schema", json.dumps(BRIEF_SCHEMA),
    ]


def invoke_brief(cfg: Config, key: str, name: str, brief: Path, agent_name: str, model: str, cwd: Path,
                 out_file: Path, err_file: Path) -> dict | None:
    """One headless run of a brief, from the factory folder (its settings and guard hooks apply) on `cwd`.
    Cost recorded under the agent's name, questions to the inbox, like every worker."""
    co = workspace.from_path(cfg, cwd)
    base = cfg.repo(co.repo_name).environ() if co else {}
    run_env = {**base, "FACTORY_WORKER": "1", "FACTORY_KEY": key, "FACTORY_JOB": name}
    started = time.time()
    with out_file.open("w") as out, err_file.open("a") as err:
        try:
            rc = run_claude(brief_command(cfg, co, model, cwd, brief_prompt(cfg, key, name, brief, agent_name, cwd)),
                            cfg.root, {**os.environ, **run_env}, out, err, TIMEOUT["implement"])
        except subprocess.TimeoutExpired:
            rc = 124
    return _finish(cfg, key, f"job {name}", agent_name, model, out_file, rc, started, job_name=name,
                   repo=co.repo_name if co else "")


def run_job(cfg: Config, co: workspace.Checkout, job: str, args: dict[str, str], marks: dict[str, str]) -> int:
    so = invoke(cfg, co, job, args)
    with json_update(workspace.state_file(cfg, co.key, co.repo_name)) as st:
        failures = st.setdefault("failures", {})
        if so is None:
            failures[job] = failures.get(job, 0) + 1
            return 3
        st.update(marks)
        failures.pop(job, None)
    return 0


def _parse(path: Path) -> dict | None:
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _log(cfg: Config, key: str, where: str, line: str) -> None:
    with (workspace.notes(cfg, key) / "worker.log").open("a") as f:
        f.write(f"{time.strftime('%Y-%m-%d %H:%M')} {where} {line}\n")


def _pairs(items: list[str]) -> dict[str, str]:
    out = {}
    for item in items:
        name, sep, value = item.partition("=")
        if not sep:
            raise SystemExit(f"expected NAME=VALUE, got {item!r}")
        out[name] = value
    return out


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="worker")
    p.add_argument("job", choices=JOBS + RUNNER_JOBS)
    p.add_argument("repo")
    p.add_argument("--arg", action="append", default=[])
    p.add_argument("--mark", action="append", default=[])
    p.add_argument("--dry-run", action="store_true", help="print the prompt and command, run nothing")
    a = p.parse_args(argv)
    cfg = load()
    co = workspace.from_path(cfg, a.repo)
    if not co:
        print(f"worker: {a.repo} is not a ticket checkout under {cfg.tickets_dir}", file=sys.stderr)
        return 2
    args, marks = _pairs(a.arg), _pairs(a.mark)
    if a.dry_run:
        print(prompt(cfg, co, a.job, args))
        print("\n" + " ".join(claude_command(cfg, co, a.job, "<prompt>")[3:]))
        return 0
    with locked(workspace.notes(cfg, co.key) / ".worker", blocking=False) as got:
        if not got:
            print(f"worker: another worker holds {co.key}", file=sys.stderr)
            return 4
        return run_job(cfg, co, a.job, args, marks)


if __name__ == "__main__":
    sys.exit(main())
