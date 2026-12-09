"""The babysitter: an unattended daemon that watches every ticket checkout until its PR is merged.

Polling is git + REST only (free). Only a real event starts a headless worker (worker.py). See docs/DESIGN.md.

python3 -m factory.babysitter.daemon run | once [--dry-run] | ensure | stop | status
"""
from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

from .. import archive, costs, deploy, gitops, inbox, jobs, pause, workspace
from ..config import Config, Repo, load
from ..host import CodeHost, PullRequest, Thread, make as make_host
from ..tracker import Tracker, make as make_tracker
from ..util import (ApiError, current_branch, env_without_claude, git, git_ok, is_dirty, is_locked, json_update,
                    locked, merge_in_progress, read_json, run, write_json)

TRACKER_SYNC_SECONDS = 900
MAX_FAILURES = 2


class Babysitter:
    def __init__(self, cfg: Config, host: CodeHost, tracker: Tracker, dry_run: bool = False):
        self.cfg, self.host, self.tracker, self.dry_run = cfg, host, tracker, dry_run
        self.log_file = cfg.state_dir / "daemon.log"

    # ---------- plumbing

    def say(self, text: str) -> None:
        self.cfg.state_dir.mkdir(parents=True, exist_ok=True)
        if self.log_file.exists() and self.log_file.stat().st_size > 5_000_000:
            self.log_file.replace(self.log_file.with_suffix(".log.1"))
        with self.log_file.open("a") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {text}\n")
        if sys.stdout.isatty():
            print(text)

    def state(self, co: workspace.Checkout) -> dict:
        return read_json(workspace.state_file(self.cfg, co.key, co.repo_name), {})

    def set_state(self, co: workspace.Checkout, **values) -> None:
        with json_update(workspace.state_file(self.cfg, co.key, co.repo_name)) as st:
            st.update(values)

    def ticket(self, key: str) -> dict:
        return read_json(workspace.ticket_state_file(self.cfg, key), {})

    # ---------- tick

    def tick(self) -> int:
        """One pass over every checkout; returns the number of open PRs."""
        self.sync_tracker()
        self.daily_reconcile()
        open_prs = 0
        for co in workspace.checkouts(self.cfg):
            try:
                if self.watch(co):
                    open_prs += 1
            except (ApiError, subprocess.CalledProcessError, subprocess.TimeoutExpired, gitops.MergeError) as e:
                self.say(f"{co.key}/{co.repo_name}: {type(e).__name__}: {str(e)[:300]}")
        for repo in self.cfg.repos:
            if not repo.deployed:
                continue
            try:
                self.check_deploy(repo)
            except (ApiError, OSError, ValueError, subprocess.CalledProcessError, subprocess.TimeoutExpired) as e:
                self.say(f"{repo.name}: prod check: {type(e).__name__}: {str(e)[:300]}")
        if not self.dry_run:
            for job in jobs.sweep_dead(self.cfg):
                self.say(f"{job}: job died without a result")
        self.archive_finished()
        return open_prs

    def archive_finished(self) -> None:
        """Move the notes of every ticket whose work is over to notes/archived/ (factory/archive.py)."""
        for key in archive.keys(self.cfg):
            if workspace.is_split(self.cfg, key) and (self.dry_run or not workspace.merge_split(self.cfg, key)):
                if not self.dry_run:
                    inbox.add(self.cfg, key, inbox.IMPORTANT, archive.split_text(key),
                              action=f"merge them by hand, then `factory notes restore {key}`")
                continue
            if self.dry_run:
                if why := archive.ready(self.cfg, key):
                    self.say(f"{key}: would archive its notes ({why})")
                continue
            try:
                if why := archive.archive_if_ready(self.cfg, key):
                    self.say(f"{key}: notes archived ({why})")
            except OSError as e:
                self.say(f"{key}: archiving failed: {e}")

    def daily_reconcile(self) -> None:
        """Once a day: repair what is safe (hooks, stale inbox items), file the rest as info items."""
        stamp = self.cfg.state_dir / "reconcile"
        if stamp.exists() and time.time() - stamp.stat().st_mtime < 86400:
            return
        from .. import reconcile
        stamp.parent.mkdir(parents=True, exist_ok=True)
        stamp.touch()
        found = reconcile.findings(self.cfg)
        if self.dry_run:
            return
        for line in reconcile.fix(self.cfg, found):
            self.say(f"reconcile: {line}")
        for f in reconcile.findings(self.cfg):
            inbox.add(self.cfg, f.key, inbox.INFO, f.text)

    def sync_tracker(self, force: bool = False) -> None:
        stamp = self.cfg.state_dir / "tracker-sync"
        if not force and stamp.exists() and time.time() - stamp.stat().st_mtime < TRACKER_SYNC_SECONDS:
            return
        keys = archive.keys(self.cfg)     # tickets with notes but no checkout too: (b) of the archive needs their status
        if not keys:
            return
        try:
            statuses = self.tracker.statuses(keys)
        except ApiError as e:
            self.say(f"tracker: status lookup failed: {e}")
            return
        stamp.parent.mkdir(parents=True, exist_ok=True)
        stamp.touch()
        for key, s in statuses.items():
            with json_update(workspace.ticket_state_file(self.cfg, key)) as t:
                if t.get("status") != s.status:
                    self.say(f"{key}: tracker status '{s.status}'")
                t.update(status=s.status, category=s.category, assignee=s.assignee, assignee_is_me=s.assignee_is_me)
            if s.category in ("done", "dropped") and workspace.ticket_dir(self.cfg, key):
                inbox.add(self.cfg, key, inbox.INFO, f"{key} is {s.status} in the tracker; its checkout can go.",
                          action=f"factory ticket close {key}")

    def watch(self, co: workspace.Checkout) -> bool:
        """Watch one ticket repo; True when it has an open PR."""
        category = self.ticket(co.key).get("category", "")
        if category == "dropped" or workspace.is_archived(self.cfg, co.key):
            return False
        repo = self.cfg.repo(co.repo_name)
        branch = current_branch(co.path)
        if branch in (repo.default_branch, "HEAD"):
            return False
        slug = self.host.repo_slug(git(co.path, "remote", "get-url", "origin"))
        pr = self.host.pr_for_branch(slug, branch)
        self.set_state(co, branch=branch, pr=pr.id if pr else None, pr_state=pr.state if pr else "",
                       pr_url=pr.url if pr else "", approved=bool(pr and pr.approved),
                       merge_sha=pr.merge_sha if pr else "")
        if pr and pr.state == "MERGED":
            if category != "done":
                self.after_merge(co, slug, pr)
            return False
        if pr and pr.state != "OPEN":
            return False
        if self.busy(co):
            return bool(pr)
        if not self.up_to_date_with_origin(co, branch):
            return bool(pr)
        if pr:
            self.handle_open_pr(co, slug, pr)
        elif self.cfg.babysitter.resume:
            self.maybe_resume(co)
        self.sync_default(co, branch, pr)
        return bool(pr)

    # ---------- guards

    def busy(self, co: workspace.Checkout) -> bool:
        notes = workspace.notes(self.cfg, co.key)
        if is_locked(notes / ".worker") or workspace.running_jobs(self.cfg, co.key):
            return True
        active = notes / ".active"
        if active.exists() and time.time() - active.stat().st_mtime < self.cfg.babysitter.idle_minutes * 60:
            return True
        return claude_session_in(co.ticket_dir) is not None

    def up_to_date_with_origin(self, co: workspace.Checkout, branch: str) -> bool:
        if merge_in_progress(co.path):
            self.say(f"{co.key}/{co.repo_name}: a merge is in progress, aborted it")
            gitops.abort_merge(co.path)
        if is_dirty(co.path):
            return False
        git_ok(co.path, "fetch", "-q", "origin", branch, timeout=180)   # fails harmlessly while the branch is local only
        if not git_ok(co.path, "rev-parse", "-q", "--verify", f"origin/{branch}"):
            return True                                   # not pushed yet: nothing remote to compare
        ahead, behind = map(int, git(co.path, "rev-list", "--left-right", "--count", f"HEAD...origin/{branch}").split())
        if ahead:
            return False                                  # unpushed local work: the owner's, leave it
        if behind and not self.dry_run:
            git(co.path, "merge", "-q", "--ff-only", f"origin/{branch}")
            self.say(f"{co.key}/{co.repo_name}: fast-forwarded {behind} commit(s) from origin")
        return True

    # ---------- open PR: conflicts, comments, CI

    def handle_open_pr(self, co: workspace.Checkout, slug: str, pr: PullRequest) -> None:
        st = self.state(co)
        repo = self.cfg.repo(co.repo_name)
        head = git(co.path, "rev-parse", "HEAD")
        gitops.fetch(co.path, repo.default_branch)
        files = gitops.conflicting_files(co.path, repo.default_branch)
        if files and st.get("conflicts_handled") != head:
            self.say(f"{co.key}/{co.repo_name}: conflicts with {repo.default_branch}: {' '.join(files)}")
            self.start(co, "conflicts", {"pr_url": pr.url}, {"conflicts_handled": head})
            return
        threads = self.host.threads(slug, pr.id)
        new = self.new_threads(threads, st)
        if new:
            handled = {**json.loads(st.get("comments_handled") or "{}"),
                       **{str(t.id): t.comments[-1].id for t in new}}
            self.write_threads(co, threads, new)
            self.say(f"{co.key}/{co.repo_name}: {len(new)} new or changed PR thread(s)")
            self.start(co, "comments", {"pr_url": pr.url}, {"comments_handled": json.dumps(handled)})
            return
        ci = self.host.pipeline(slug, pr.source_branch)
        if ci and ci.result in ("FAILED", "ERROR") and ci.sha == head and st.get("ci_handled") != ci.id:
            logs = self.save_ci_logs(co, slug, ci)
            self.say(f"{co.key}/{co.repo_name}: CI #{ci.number} {ci.result}")
            self.start(co, "build", {"pr_url": pr.url, "pipeline": f"#{ci.number} {ci.url}", "logs": logs},
                       {"ci_handled": ci.id})
        if ci:
            self.set_state(co, ci=f"#{ci.number} {ci.result or ci.state}".strip(), ci_on_head=ci.sha == head)

    def is_mine(self, author: str) -> bool:
        return author in self.cfg.owner.display_names and author not in self.cfg.host.bots

    def new_threads(self, threads: list[Thread], st: dict) -> list[Thread]:
        """Unresolved threads whose last comment is by someone else and newer than what a worker already handled."""
        handled = json.loads(st.get("comments_handled") or "{}")
        return [t for t in threads
                if t.comments and not t.resolved and not self.is_mine(t.comments[-1].author)
                and t.comments[-1].id > handled.get(str(t.id), 0)]

    def write_threads(self, co: workspace.Checkout, threads: list[Thread], new: list[Thread]) -> None:
        from ..gate.threads import to_item
        from ..util import write_json
        items = [{**to_item(t), "new": t in new}
                 for t in threads if not t.resolved and t.comments and not self.is_mine(t.comments[-1].author)]
        write_json(workspace.review_dir(self.cfg, co.key, co.repo_name) / "pr-threads.json", {"items": items})

    def save_ci_logs(self, co: workspace.Checkout, slug: str, ci) -> str:
        out = workspace.notes(self.cfg, co.key) / f"ci-{co.repo_name}-{ci.number}"
        out.mkdir(parents=True, exist_ok=True)
        paths = []
        for step, text in self.host.pipeline_logs(slug, ci).items():
            p = out / ("".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in step) + ".log")
            p.write_text(text)
            paths.append(f"{p} ({text.count(chr(10))} lines, step '{step}')")
        return "\n" + "\n".join(paths) if paths else " (no failed step logs available: read the CI page)"

    # ---------- default branch sync (no LLM)

    def sync_default(self, co: workspace.Checkout, branch: str, pr: PullRequest | None) -> None:
        st = self.state(co)
        repo = self.cfg.repo(co.repo_name)
        if time.time() - st.get("synced_at", 0) < self.cfg.babysitter.sync_hours * 3600:
            return
        if not git_ok(co.path, "rev-parse", "-q", "--verify", f"origin/{branch}") or (pr and pr.approved):
            return
        gitops.fetch(co.path, repo.default_branch)
        behind = gitops.behind(co.path, repo.default_branch)
        if not behind:
            self.set_state(co, synced_at=time.time())
            return
        if self.dry_run:
            self.say(f"{co.key}/{co.repo_name}: {behind} behind {repo.default_branch}, would merge it in")
            return
        with locked(workspace.notes(self.cfg, co.key) / ".worker", blocking=False) as got:
            if not got:
                return
            code, files = gitops.start_merge(co.path, repo.default_branch)
            if code == gitops.CONFLICTS:
                gitops.abort_merge(co.path)
                self.say(f"{co.key}/{co.repo_name}: sync: conflicts with {repo.default_branch} in {' '.join(files)}")
                if not pr:
                    inbox.add(self.cfg, co.key, inbox.INFO,
                              f"{co.repo_name} conflicts with {repo.default_branch} in {', '.join(files)}; "
                              f"no PR yet, so the babysitter leaves the merge to the session.")
            elif run(["git", "-C", str(co.path), "push", "-q", "origin", f"HEAD:{branch}"], check=False,
                     env=env_without_claude()).returncode == 0:
                self.say(f"{co.key}/{co.repo_name}: merged {repo.default_branch} in ({behind} commit(s)) and pushed")
            else:
                git(co.path, "reset", "-q", "--keep", f"origin/{branch}")
                self.say(f"{co.key}/{co.repo_name}: sync push failed, merge undone, retry next time")
                return
        self.set_state(co, synced_at=time.time())

    # ---------- after merge

    def after_merge(self, co: workspace.Checkout, slug: str, pr: PullRequest) -> None:
        st = self.state(co)
        notes = workspace.notes(self.cfg, co.key)
        comment = notes / "merged-comment.md"
        if st.get("merged_drafted") != str(pr.id):
            if self.busy(co):
                return
            diff, teammates = self.merged_diff(co, pr)
            if diff is None:
                return
            comment.unlink(missing_ok=True)
            self.start(co, "merged", {"pr_url": pr.url, "diff_file": str(diff), "teammates": teammates},
                       {"merged_drafted": str(pr.id)})
            return
        if st.get("merged_posted") == str(pr.id) or not comment.exists():
            return
        if self.cfg.tracker.write == "auto" and not self.dry_run:
            url = self.tracker.comment(co.key, comment.read_text())
            self.set_state(co, merged_posted=str(pr.id))
            self.say(f"{co.key}: merged comment posted: {url}")
        else:
            inbox.add(self.cfg, co.key, inbox.INFO, f"PR #{pr.id} merged; the tracker comment is drafted in {comment}.",
                      action=f"factory tracker post-comment {co.key} {comment}")

    def merged_diff(self, co: workspace.Checkout, pr: PullRequest) -> tuple[Path | None, str]:
        out = workspace.notes(self.cfg, co.key) / f"pr-{co.repo_name}-{pr.id}.diff"
        repo = self.cfg.repo(co.repo_name)
        gitops.fetch(co.path, repo.default_branch)
        if pr.source_sha and git_ok(co.path, "cat-file", "-e", f"{pr.source_sha}^{{commit}}"):
            base = git(co.path, "merge-base", pr.source_sha, pr.target_sha or f"origin/{repo.default_branch}")
            out.write_text(git(co.path, "diff", base, pr.source_sha))
            return out, self.teammates(co, base, pr.source_sha)
        if pr.merge_sha and git_ok(co.path, "cat-file", "-e", f"{pr.merge_sha}^{{commit}}"):
            out.write_text(git(co.path, "diff", f"{pr.merge_sha}^1", pr.merge_sha))
            return out, ""
        self.say(f"{co.key}/{co.repo_name}: PR #{pr.id} merged, but neither its source nor merge commit is here")
        return None, ""

    def teammates(self, co: workspace.Checkout, base: str, src: str) -> str:
        me = git(co.path, "config", "user.email", check=False).lower()
        lines = [line for line in git(co.path, "log", "--no-merges", "--format=%h%x09%ae%x09%an: %s", f"{base}..{src}").splitlines()
                 if line.split("\t")[1].lower() != me]
        if not lines:
            return ""
        inbox.add(self.cfg, co.key, inbox.INFO,
                  f"Teammates pushed {len(lines)} commit(s) on the {co.repo_name} PR before merge: worth a retro on "
                  f"what conventions they show.", action=f"retro in a session: /ticket {co.key}")
        return "Commits by teammates on the PR (mention what they changed where it matters):\n" + \
            "\n".join("  " + line.split("\t", 2)[2] for line in lines)

    # ---------- prod deploy (repos with `deployed`): once per tick per repo, not per checkout

    def check_deploy(self, repo: Repo) -> None:
        """Is the newest prod_ref head running in prod? Each finding goes to the inbox once per head."""
        path = self.cfg.state_dir / f"deploy-{repo.name}.json"
        st = read_json(path, {})
        head = deploy.head(repo)
        if not head:
            self.say(f"{repo.name}: prod check: no branch '{repo.prod_ref}' on origin")
            return
        if st.get("sha") != head:
            st = {"sha": head, "seen_at": time.time(), "status": "pending", "reported": [],
                  "check_down": st.get("check_down", False)}
            self.say(f"{repo.name}: new {repo.prod_ref} head {head[:8]}, waiting for prod")
        reported, short = set(st["reported"]), head[:8]
        ci = self.host.pipeline(self.host.repo_slug(repo.clone_url), repo.prod_ref)
        ci = ci if ci and ci.sha == head else None
        if ci and ci.result in ("FAILED", "ERROR") and "failed" not in reported:
            st["status"] = "failed"
            self.report(repo, inbox.IMPORTANT, f"{repo.name} {short} build/deploy failed: {ci.url}",
                        "look at it in a session")
            reported.add("failed")
        ok, out = deploy.prod_sha(repo)
        if not ok:
            if not st.get("check_down"):
                self.report(repo, inbox.IMPORTANT, f"{repo.name}: the prod check (`deployed`) failed: {out}",
                            "look at prod, or fix [[repos]] deployed in factory.toml")
            st["check_down"] = True
        elif deploy.matches(out, head):
            st.update(check_down=False, status="live")
            keys = self.mark_deployed(repo, head)
            if "live" not in reported:
                self.report(repo, inbox.INFO, f"{repo.name} {short} is live on prod"
                            + (f" ({', '.join(keys)})" if keys else ""))
                reported.add("live")
            elif keys:
                self.say(f"{repo.name}: {', '.join(keys)} live on prod")
        else:
            st["check_down"] = False
            late = time.time() - st["seen_at"] > repo.deploy_minutes * 60
            building = ci is not None and ci.state in ("PENDING", "RUNNING")
            if late and not building and not reported & {"failed", "late"}:
                st["status"] = "late"
                since = time.strftime("%H:%M", time.localtime(st["seen_at"]))
                self.report(repo, inbox.IMPORTANT, f"{repo.name}: prod runs {out[:8]}, expected {short} since {since}",
                            "look at it in a session")
                reported.add("late")
        st["reported"] = sorted(reported)
        if not self.dry_run:
            write_json(path, st)

    def report(self, repo: Repo, level: str, text: str, action: str = "") -> None:
        if self.dry_run:
            self.say(f"would add {level} inbox item: {text}")
            return
        self.say(text)
        inbox.add(self.cfg, "", level, text, action=action)

    def mark_deployed(self, repo: Repo, live: str) -> list[str]:
        """Tickets of the repo whose merged work is in the live sha: mark each checkout `deployed=<sha>` once."""
        keys = []
        for co in workspace.checkouts(self.cfg):
            st = self.state(co)
            if co.repo_name != repo.name or st.get("pr_state") != "MERGED" or st.get("deployed"):
                continue
            if not git_ok(co.path, "cat-file", "-e", f"{live}^{{commit}}"):
                git_ok(co.path, "fetch", "-q", "origin", repo.prod_ref, timeout=180)
            tips = [t for t in (st.get("merge_sha"), git(co.path, "rev-parse", "HEAD")) if t]
            if any(git_ok(co.path, "merge-base", "--is-ancestor", t, live) for t in tips):
                if not self.dry_run:
                    self.set_state(co, deployed=live)
                keys.append(co.key)
        return keys

    # ---------- resume (opt-in): the phase runner on approved, idle, pre-PR tickets

    def maybe_resume(self, co: workspace.Checkout) -> None:
        progress = workspace.notes(self.cfg, co.key) / "progress.md"
        if not progress.exists():
            return
        t = self.ticket(co.key)
        if (pause.is_paused(self.cfg, co.key) or "plan approved" not in progress.read_text().lower()
                or t.get("category") != "in_progress" or not t.get("assignee_is_me")
                or inbox.open_items(self.cfg, co.key)
                or progress.stat().st_mtime <= float(self.state(co).get("resumed_at", 0))):
            return
        if self.dry_run:
            self.say(f"{co.key}: would start the phase runner")
            return
        if not self.can_start(co, "runner"):
            return
        for c in workspace.checkouts(self.cfg, co.key):   # one runner per ticket, not one per repo
            self.set_state(c, resumed_at=time.time())
        from .. import runner
        runner.detach(self.cfg, co.key)
        self.say(f"{co.key}: phase runner started on the approved plan")

    # ---------- starting workers

    def start(self, co: workspace.Checkout, job: str, args: dict[str, str], marks: dict[str, str]) -> None:
        if pause.is_paused(self.cfg, co.key):     # the owner paused it: the event stays unhandled until resume
            return
        st = self.state(co)
        fails = st.get("failures", {}).get(job, 0)
        if fails >= MAX_FAILURES:
            inbox.add(self.cfg, co.key, inbox.IMPORTANT,
                      f"The babysitter's '{job}' job failed {fails} times on {co.repo_name}; it stopped trying. "
                      f"See notes/{co.key}/worker-{co.repo_name}-{job}.stderr and worker.log.",
                      action=f"look at it in a session: /ticket {co.key}")
            self.set_state(co, **marks, failures={**st.get("failures", {}), job: 0})
            return
        if self.dry_run:
            self.say(f"{co.key}/{co.repo_name}: would start worker '{job}'")
            return
        if not self.can_start(co, job):
            return
        cmd = [sys.executable, "-m", "factory.babysitter.worker", job, str(co.path)]
        cmd += [f"--arg={k}={v}" for k, v in args.items()] + [f"--mark={k}={v}" for k, v in marks.items()]
        with self.log_file.open("a") as log:
            subprocess.Popen(cmd, cwd=self.cfg.root, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                             start_new_session=True, env=env_without_claude())
        self.say(f"{co.key}/{co.repo_name}: worker '{job}' started")

    def can_start(self, co: workspace.Checkout, job: str) -> bool:
        if self.running_workers() >= self.cfg.babysitter.max_workers:
            self.say(f"{co.key}/{co.repo_name}: '{job}' waits for a free slot")
            return False
        spent = costs.spent_today(self.cfg)
        if spent >= self.cfg.babysitter.daily_budget_usd:
            inbox.add(self.cfg, "", inbox.IMPORTANT,
                      f"Daily babysitter budget reached (${spent:.2f} of ${self.cfg.babysitter.daily_budget_usd:.2f}) "
                      f"on {time.strftime('%Y-%m-%d')}: workers pause until tomorrow.",
                      action="raise babysitter.daily_budget_usd in factory.toml, or wait")
            return False
        return True

    def running_workers(self) -> int:
        return sum(is_locked(workspace.notes(self.cfg, k) / ".worker") for k in workspace.ticket_keys(self.cfg)) + \
            jobs.running_workers(self.cfg)


def claude_session_in(directory: Path) -> int | None:
    """pid of an interactive Claude Code process whose cwd is in the directory (Linux /proc; elsewhere None)."""
    proc = Path("/proc")
    if not proc.is_dir():
        return None
    target = str(directory.resolve())
    for p in proc.iterdir():
        if not p.name.isdigit():
            continue
        try:
            cwd = os.readlink(p / "cwd")
            if cwd != target and not cwd.startswith(target + "/"):
                continue
            argv = (p / "cmdline").read_bytes().split(b"\0")
            comm = (p / "comm").read_text().strip()
            is_claude = comm == "claude" or argv[0].endswith(b"/claude") or argv[0] == b"claude" or \
                (comm == "node" and any(b"claude-code" in a for a in argv))
            if is_claude and b"FACTORY_WORKER=1" not in (p / "environ").read_bytes():
                return int(p.name)
        except OSError:
            continue
    return None


# ---------- daemon control

def _lock(cfg: Config) -> Path:
    return cfg.state_dir / "daemon"


def running(cfg: Config) -> bool:
    return is_locked(_lock(cfg))


def run_forever(cfg: Config) -> int:
    b = Babysitter(cfg, make_host(cfg), make_tracker(cfg))
    with locked(_lock(cfg), blocking=False) as got:
        if not got:
            print("babysitter: another daemon runs in this workspace", file=sys.stderr)
            return 1
        (cfg.state_dir / "daemon.pid").write_text(str(os.getpid()))
        b.say(f"daemon {os.getpid()} started, every {cfg.babysitter.interval_seconds}s")
        signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
        try:
            while True:
                try:
                    b.tick()
                except Exception as e:   # one bad tick must not kill an unattended daemon
                    b.say(f"tick failed: {type(e).__name__}: {e}")
                time.sleep(cfg.babysitter.interval_seconds)
        finally:
            b.say(f"daemon {os.getpid()} stopped")


def ensure(cfg: Config) -> bool:
    """Start the daemon unless one runs. True when it was started now."""
    if running(cfg):
        return False
    cfg.state_dir.mkdir(parents=True, exist_ok=True)
    with (cfg.state_dir / "daemon.log").open("a") as log:
        subprocess.Popen([sys.executable, "-m", "factory.babysitter.daemon", "run"], cwd=cfg.root,
                         stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True,
                         env=env_without_claude())
    return True


def stop(cfg: Config) -> str:
    if not running(cfg):
        return "babysitter: not running"
    pid = int((cfg.state_dir / "daemon.pid").read_text())
    os.kill(pid, signal.SIGTERM)
    return f"babysitter: stopped {pid} (running workers finish their job)"


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    cmd = argv[0] if argv else ""
    cfg = load()
    if cmd == "run":
        return run_forever(cfg)
    if cmd == "once":
        b = Babysitter(cfg, make_host(cfg), make_tracker(cfg), dry_run="--dry-run" in argv)
        print(f"open PRs: {b.tick()}")
        return 0
    if cmd == "ensure":
        print("babysitter: started" if ensure(cfg) else "babysitter: running")
        return 0
    if cmd == "stop":
        print(stop(cfg))
        return 0
    if cmd == "status":
        print(f"babysitter: {'running' if running(cfg) else 'not running'}")
        print(f"spent today: ${costs.spent_today(cfg):.2f} of ${cfg.babysitter.daily_budget_usd:.2f}")
        log = cfg.state_dir / "daemon.log"
        if log.exists():
            print("".join(log.read_text().splitlines(keepends=True)[-10:]), end="")
        return 0
    print("usage: babysitter run | once [--dry-run] | ensure | stop | status", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
