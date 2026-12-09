"""Phase runner: once the owner approved the plan, run the rest of a ticket unattended and stop at ready-to-push.

factory ticket run <KEY> [--detach]

Each phase is a fresh headless Claude run (factory/babysitter/worker.py) or a script; nothing is carried between runs
but the notes. Progress lives in notes/<KEY>/progress.md and the gate stamps, so a rerun continues where it stopped.

  acceptance  opt-in ([acceptance] enabled): one run writes the plan's '## Acceptance' scenarios as tests; the script
              checks they fail, then locks them (sha256 in notes/<KEY>/acceptance.json; guard.py blocks edits)
  implement   one run per plan step, until the worker reports no step left
  accept      per repo: locked tests unchanged, the ticket's acceptance tests green (a fix run when red), within
              acceptance.max_seconds (slower → info item)
  gate        per repo with commits: review gate until CLEAN (a fix run per round), then the full suite (a fix run when
              red), until both stamps sit on HEAD
  retro       one run drafts rule, tool and lesson edits into notes/<KEY>/retro.md, from the review rounds and the
              repeated hand work `factory tools candidates` counted (not applied; no run when every review round was
              clean and nothing repeated)
  ready       an important inbox item: review, push and hand over in a session (pushing needs the owner's yes)

Stops early, with an inbox item: a blocking question from a worker (its FYI notes go to the inbox as info, the run
goes on), a paused ticket (factory/pause.py: checked before every phase, so the running one finishes), a run that
failed twice, the gate past review.max_rounds,
runner.budget_usd spent on this ticket since the run started, the daily budget.
Exit: 0 ready, 1 stopped (see the inbox), 2 usage/state error, 4 another worker holds the ticket.
"""
from __future__ import annotations

import argparse
import hashlib
import re
import subprocess
import sys
import time
from pathlib import Path

from . import calls, costs, inbox, pause, workspace
from .babysitter import worker
from .config import Config, load
from .gate.common import REVIEW, SUITE, has_stamp
from .gate.guard import LOCK_FILE
from .util import env_without_claude, git, is_dirty, json_update, locked, read_json, write_json

READY, STOPPED, USAGE, BUSY = 0, 1, 2, 4
FIX_ATTEMPTS = 2


class Stop(Exception):
    """The run stops; the reason is in the inbox."""


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else ""


def section(markdown: str, title: str) -> str:
    """Body of the '## <title>' section, '' when there is none."""
    m = re.search(rf"^##\s+{re.escape(title)}\s*$(.*?)(?=^##\s|\Z)", markdown, re.M | re.S | re.I)
    return m.group(1).strip() if m else ""


class Runner:
    def __init__(self, cfg: Config, key: str):
        self.cfg, self.key = cfg, key
        self.notes = workspace.notes(cfg, key)
        self.cos = workspace.checkouts(cfg, key)
        self.started = time.time()
        self.last = ""            # the last phase that finished, for "paused after <phase>"

    # ---------- plumbing

    def say(self, text: str) -> None:
        line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} {text}"
        with (self.notes / "run.log").open("a") as f:
            f.write(line + "\n")
        if sys.stdout.isatty():
            print(line, flush=True)

    def stop(self, text: str, level: str = inbox.IMPORTANT, action: str = "") -> Stop:
        inbox.add(self.cfg, self.key, level, text, action=action or f"look at it in a session: /ticket {self.key}")
        self.say(f"stopped: {text}")
        return Stop(text)

    @property
    def progress_file(self) -> Path:
        return self.notes / "progress.md"

    def progress(self) -> str:
        return self.progress_file.read_text() if self.progress_file.exists() else ""

    def done(self, marker: str) -> bool:
        return f"- [x] {marker}" in self.progress()

    def tick(self, marker: str) -> None:
        text = self.progress()
        self.progress_file.write_text(text + ("" if not text or text.endswith("\n") else "\n") + f"- [x] {marker}\n")

    def set_next(self, line: str) -> None:
        lines = [x for x in self.progress().splitlines() if not x.startswith("Next:")]
        self.progress_file.write_text("\n".join(lines + [f"Next: {line}"]) + "\n")

    def spent(self) -> float:
        return sum(e["usd"] for e in costs.entries(self.cfg) if e["key"] == self.key and e["ts"] >= self.started)

    def check_budget(self) -> None:
        if self.spent() >= self.cfg.runner.budget_usd:
            raise self.stop(f"The runner spent ${self.spent():.2f} on {self.key} (limit runner.budget_usd "
                            f"${self.cfg.runner.budget_usd:.2f}); it stopped. Rerun to continue where it stopped.",
                            action=f"factory ticket run {self.key} --detach (or raise runner.budget_usd)")
        today = costs.spent_today(self.cfg)
        if today >= self.cfg.babysitter.daily_budget_usd:
            raise self.stop(f"Daily budget reached (${today:.2f} of ${self.cfg.babysitter.daily_budget_usd:.2f}): "
                            f"the runner on {self.key} paused.", action="raise babysitter.daily_budget_usd, or wait")

    def check_pause(self, phase: str) -> None:
        """Before every phase: the owner paused the ticket → stop cleanly, and resume continues from here."""
        if not pause.is_paused(self.cfg, self.key):
            return
        where = f"after {self.last}" if self.last else f"before {phase}"
        pause.stopped(self.cfg, self.key, where)
        self.set_next(f"runner paused {where}: factory ticket resume {self.key} continues")
        inbox.add(self.cfg, self.key, inbox.INFO, f"{self.key} paused {where}",
                  action=f"factory ticket resume {self.key}")
        self.say(f"paused {where}")
        raise Stop("paused")

    def job(self, co: workspace.Checkout, job: str, args: dict[str, str] | None = None) -> dict:
        """One headless run, retried once when it fails; stops on blocking questions or a dirty tree; FYI notes
        (filed as info by worker.invoke) do not stop it."""
        self.check_pause(f"{co.repo_name}: {job}")
        so = None
        for _ in range(2):
            self.check_budget()
            self.say(f"{co.repo_name}: {job}")
            so = worker.invoke(self.cfg, co, job, args or {})
            if so is not None:
                break
        if so is None:
            raise self.stop(f"The runner's '{job}' run failed twice on {co.repo_name}. See notes/{self.key}/"
                            f"worker-{co.repo_name}-{job}.stderr and worker.log.")
        self.say(f"{co.repo_name}: {job}: {' '.join(so['summary'].split())} (${so['usd']:.2f})")
        dirty = [c.repo_name for c in self.cos if is_dirty(c.path)]
        if dirty:
            raise self.stop(f"The runner's '{job}' run left uncommitted changes in {', '.join(dirty)}.")
        self.last = f"{co.repo_name}: {job}"
        if so.get("notes"):
            self.say(f"{len(so['notes'])} FYI note(s) in the inbox; the run goes on")
        if so.get("questions"):
            self.say(f"stopped: {len(so['questions'])} question(s) in the inbox")
            raise Stop("questions")
        return so

    def script(self, args: list[str], log: Path, cwd: Path | None = None, env: dict | None = None) -> int:
        with log.open("w") as out:
            return subprocess.run(args, cwd=cwd or self.cfg.root, env=env, stdout=out, stderr=subprocess.STDOUT,
                                  stdin=subprocess.DEVNULL).returncode

    # ---------- the run

    def run(self) -> int:
        if not self.cos:
            print(f"run: no checkout for {self.key} under {self.cfg.tickets_dir}", file=sys.stderr)
            return USAGE
        if "plan approved" not in self.progress().lower():
            print(f"run: the plan of {self.key} is not approved: finish it in a session (/ticket {self.key})",
                  file=sys.stderr)
            return USAGE
        self.say(f"run {self.key} started")
        try:
            self.write_acceptance()
            self.implement()
            for co in self.cos:
                self.accept(co)
            for co in self.cos:
                self.gate(co)
            self.retro()
        except Stop:
            return STOPPED
        finally:
            self.say(f"run {self.key} ended, ${self.spent():.2f}")
            for co in self.cos:
                with json_update(workspace.state_file(self.cfg, self.key, co.repo_name)) as st:
                    st["resumed_at"] = time.time()
        self.ready()
        return READY

    # ---------- acceptance tests

    def write_acceptance(self) -> None:
        if not self.cfg.acceptance.enabled or self.done("acceptance tests written"):
            return
        plan = self.notes / "plan.md"
        scenarios = section(plan.read_text() if plan.exists() else "", "Acceptance")
        if not scenarios:
            inbox.add(self.cfg, self.key, inbox.INFO, f"plan.md of {self.key} has no '## Acceptance' section: "
                                                      f"no acceptance tests written.")
            self.tick("acceptance tests written (none: no scenarios in plan.md)")
            return
        style = self.cfg.root / self.cfg.acceptance.style
        if not style.is_file():
            raise self.stop(f"[acceptance] is on, but {style} (how this project writes acceptance tests) is missing.",
                            action=f"write {self.cfg.acceptance.style}, then: factory ticket run {self.key} --detach")
        (self.notes / LOCK_FILE).unlink(missing_ok=True)
        so = self.job(self.cos[0], "acceptance", {"scenarios": scenarios, "acceptance_style": str(style)})
        lock: dict[str, dict] = {}
        for f in map(Path, so.get("files", [])):
            co = workspace.from_path(self.cfg, f)
            if not co or co.key != self.key or not f.is_file():
                raise self.stop(f"The acceptance writer reported {f}, which is not a file in a {self.key} checkout.")
            entry = lock.setdefault(co.repo_name, {"path": str(co.path), "files": {}})
            entry["files"][str(f.relative_to(co.path))] = sha256(f)
        if not lock:
            raise self.stop("The acceptance writer reported no test files.")
        for co in self.cos:
            if co.repo_name in lock:
                rc, _, log = self.run_acceptance(co, lock[co.repo_name])
                if rc == 0:
                    raise self.stop(f"The acceptance tests of {co.repo_name} pass before any implementation, so they "
                                    f"prove nothing. Log: {log}.")
        write_json(self.notes / LOCK_FILE, lock)
        self.tick(f"acceptance tests written ({sum(len(e['files']) for e in lock.values())} files, locked)")

    def run_acceptance(self, co: workspace.Checkout, entry: dict) -> tuple[int, float, Path]:
        repo = self.cfg.repo(co.repo_name)
        if not repo.acceptance:
            raise self.stop(f"Repo {co.repo_name} has no 'acceptance' command in factory.toml.",
                            action=f"add it, then: factory ticket run {self.key} --detach")
        files = list(entry["files"])
        command = (repo.acceptance.replace("{classes}", ",".join(Path(f).stem for f in files))
                   .replace("{files}", " ".join(files)))
        log = self.notes / f"acceptance-{co.repo_name}.log"
        started = time.time()
        rc = self.script(["bash", "-c", repo.shell(command)], log, cwd=co.path, env=repo.environ())
        seconds = time.time() - started
        self.say(f"{co.repo_name}: acceptance tests exit {rc} in {seconds:.0f} s")
        return rc, seconds, log

    def check_lock(self, co: workspace.Checkout, entry: dict) -> None:
        changed = [rel for rel, h in entry["files"].items() if sha256(co.path / rel) != h]
        if changed:
            raise self.stop(f"Locked acceptance tests changed in {co.repo_name}: {', '.join(changed)}. Restore them, "
                            f"or accept the change by deleting notes/{self.key}/{LOCK_FILE} (unlocks all).",
                            action=f"then: factory ticket run {self.key} --detach")

    def accept(self, co: workspace.Checkout) -> None:
        entry = read_json(self.notes / LOCK_FILE, {}).get(co.repo_name)
        if not entry:
            return
        state = workspace.state_file(self.cfg, self.key, co.repo_name)
        head = git(co.path, "rev-parse", "HEAD")
        if read_json(state, {}).get("acceptance_green") == head:
            return
        for attempt in range(FIX_ATTEMPTS + 1):
            self.check_lock(co, entry)
            self.check_pause(f"{co.repo_name}: acceptance tests")
            rc, seconds, log = self.run_acceptance(co, entry)
            self.last = f"{co.repo_name}: acceptance tests"
            if rc == 0:
                break
            if attempt == FIX_ATTEMPTS:
                raise self.stop(f"The acceptance tests of {co.repo_name} still fail after {FIX_ATTEMPTS} fix runs. "
                                f"Log: {log}.")
            self.job(co, "fix-acceptance", {"acceptance_log": str(log)})
        if seconds > self.cfg.acceptance.max_seconds:
            inbox.add(self.cfg, self.key, inbox.INFO,
                      f"The acceptance tests of {self.key} on {co.repo_name} took {seconds:.0f} s (limit "
                      f"{self.cfg.acceptance.max_seconds} s): make them faster or raise acceptance.max_seconds.")
        with json_update(state) as st:
            st["acceptance_green"] = git(co.path, "rev-parse", "HEAD")

    # ---------- implement

    def implement(self) -> None:
        if self.done("implemented"):
            return
        for _ in range(self.cfg.runner.max_steps):
            before = self.progress()
            so = self.job(self.cos[0], "implement")
            if so.get("remaining", 1) <= 0:
                self.tick("implemented")
                return
            if self.progress() == before:
                raise self.stop("An implement run ticked no plan step in progress.md and reports steps left.")
        raise self.stop(f"{self.cfg.runner.max_steps} implement runs and plan steps are still left "
                        f"(runner.max_steps).")

    # ---------- gate and suite

    def gate(self, co: workspace.Checkout) -> None:
        default = self.cfg.repo(co.repo_name).default_branch
        if git(co.path, "rev-list", "--count", f"origin/{default}..HEAD") == "0":
            return
        rounds = suite_fixes = gate_errors = 0
        review_dir = workspace.review_dir(self.cfg, self.key, co.repo_name)
        while True:
            head = git(co.path, "rev-parse", "HEAD")
            if not has_stamp(co.path, REVIEW, head):
                self.check_pause(f"{co.repo_name}: review gate")
                self.check_budget()
                rc = self.script([sys.executable, "-m", "factory.gate.review", str(co.path), "--key", self.key],
                                 self.notes / f"gate-{co.repo_name}.log", env=env_without_claude())
                self.say(f"{co.repo_name}: review gate exit {rc}")
                self.last = f"{co.repo_name}: review gate"
                if rc == 1:
                    rounds += 1
                    if rounds > self.cfg.review.max_rounds:
                        raise self.stop(f"The review gate of {co.repo_name} is not CLEAN after "
                                        f"{self.cfg.review.max_rounds} fix rounds. Open items: "
                                        f"{_latest_round(review_dir)}.")
                    self.job(co, "fix-review", {"round_file": str(_latest_round(review_dir))})
                elif rc == 0 and not has_stamp(co.path, REVIEW, head):
                    raise self.stop(f"The review gate of {co.repo_name} said CLEAN but stamped nothing on {head[:12]} "
                                    f"(HEAD moved during the review?).")
                elif rc != 0:
                    gate_errors += 1
                    if gate_errors > 1:
                        raise self.stop(f"The review gate of {co.repo_name} failed twice (exit {rc}). See "
                                        f"notes/{self.key}/gate-{co.repo_name}.log.")
                continue
            if has_stamp(co.path, SUITE, head):
                return
            log = self.notes / f"suite-{co.repo_name}.log"
            self.check_pause(f"{co.repo_name}: full suite")
            rc = self.script([sys.executable, "-m", "factory.gate.suite", str(co.path), "--log", str(log)],
                             self.notes / f"suite-{co.repo_name}.out", env=env_without_claude())
            self.say(f"{co.repo_name}: full suite exit {rc}")
            self.last = f"{co.repo_name}: full suite"
            if rc == 0:
                continue
            suite_fixes += 1
            if suite_fixes > FIX_ATTEMPTS:
                raise self.stop(f"The full suite of {co.repo_name} still fails after {FIX_ATTEMPTS} fix runs. "
                                f"Log: {log}.")
            self.job(co, "fix-suite", {"suite_log": str(log)})

    # ---------- retro and hand-over

    def retro(self) -> None:
        if self.done("retro drafted"):
            return
        rounds = [r for co in self.cos
                  for r in _rounds(workspace.review_dir(self.cfg, self.key, co.repo_name))]
        found = calls.candidates(self.cfg, self.key)
        missed = calls.by_hand(self.cfg, self.key)
        if found or missed or any(r.get("new") or r.get("earlier") for r in rounds):
            self.job(self.cos[0], "retro", {"candidates": calls.candidates_text(found),
                                            "by_hand": "\n".join(f"- {x}" for x in missed) or "(none)"})
        else:
            (self.notes / "retro.md").write_text("No remarks.\n")
        self.tick("retro drafted")

    def ready(self) -> None:
        repos = ", ".join(co.repo_name for co in self.cos)
        self.set_next("11 Retro: show notes/retro.md drafts; then 12 Report and push")
        inbox.add(self.cfg, self.key, inbox.IMPORTANT,
                  f"{self.key} is ready to push: gate CLEAN and full suite green on HEAD ({repos}). "
                  f"Retro drafts: notes/{self.key}/retro.md.",
                  action=f"/ticket {self.key}: review, push and hand over")
        self.say(f"ready to push ({repos})")


def _rounds(review_dir: Path) -> list[dict]:
    return [read_json(p, {}) for p in sorted(review_dir.glob("round-*.json"))]


def _latest_round(review_dir: Path) -> Path:
    files = sorted(review_dir.glob("round-*.json"), key=lambda p: int(re.sub(r"\D", "", p.name) or 0))
    return files[-1] if files else review_dir


def detach(cfg: Config, key: str) -> None:
    notes = workspace.notes(cfg, key)
    with (notes / "run.log").open("a") as log:
        subprocess.Popen([sys.executable, "-m", "factory.runner", key], cwd=cfg.root, stdin=subprocess.DEVNULL,
                         stdout=log, stderr=log, start_new_session=True, env=env_without_claude())
    print(f"run: {key} started in the background; log notes/{key}/run.log; the inbox says when it is ready")


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="factory ticket run", description="Run an approved ticket to ready-to-push.")
    p.add_argument("key")
    p.add_argument("--detach", action="store_true", help="run in the background and return at once")
    a = p.parse_args(argv)
    cfg = load()
    key = workspace.normalize_key(a.key)
    if a.detach:
        detach(cfg, key)
        return 0
    with locked(workspace.notes(cfg, key) / ".worker", blocking=False) as got:
        if not got:
            print(f"run: another worker or run holds {key}", file=sys.stderr)
            return BUSY
        return Runner(cfg, key).run()


if __name__ == "__main__":
    sys.exit(main())
