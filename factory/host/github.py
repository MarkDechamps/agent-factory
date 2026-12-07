"""GitHub code host: pull requests, review threads (GraphQL), GitHub Actions."""
from __future__ import annotations

import re
from typing import Any

from ..config import Config
from ..util import ApiError, Http, github_api, github_http, github_server
from .base import Pipeline, PullRequest, Thread, ThreadComment

_FAILED = {"failure", "timed_out", "startup_failure"}
_RERUNNABLE = _FAILED | {"cancelled"}
LOG_TAIL = 200_000

_THREADS_QUERY = """
query($owner: String!, $name: String!, $pr: Int!, $after: String) {
  repository(owner: $owner, name: $name) {
    pullRequest(number: $pr) {
      reviewThreads(first: 50, after: $after) {
        pageInfo { hasNextPage endCursor }
        nodes {
          id isResolved isOutdated path line originalLine
          comments(first: 100) { nodes { databaseId author { login } createdAt body } }
        }
      }
    }
  }
}"""

_RESOLVE_MUTATION = """
mutation($id: ID!) { resolveReviewThread(input: {threadId: $id}) { thread { isResolved } } }"""


class GitHubHost:
    def __init__(self, cfg: Config, http: Http | None = None):
        self.server = github_server(cfg.host.server)
        self.http = http or github_http(cfg.host.token_file, self.server)
        self._graphql_url = github_api(self.server)[1]
        self._slug = re.compile(rf"^(?:https://(?:[^@/]+@)?|ssh://(?:[\w.-]+@)?|[\w.-]+@){re.escape(self.server)}"
                                rf"(?::[0-9]+)?[:/]([\w.-]+)/([\w.-]+?)(?:\.git)?/?$", re.IGNORECASE)
        self._thread_nodes: dict[tuple[str, int, int], str] = {}   # (slug, pr, root comment id) → thread node id

    def repo_slug(self, origin_url: str) -> str:
        m = self._slug.match(origin_url.strip())
        if not m:
            raise ValueError(f"{origin_url} is not a {self.server} repo URL ([host] server in factory.toml)")
        return f"{m.group(1)}/{m.group(2)}"

    # ---------- pull requests

    def pr_for_branch(self, slug: str, branch: str) -> PullRequest | None:
        owner = slug.split("/")[0]
        prs = self.http.get(f"repos/{slug}/pulls", {"head": f"{owner}:{branch}", "state": "all", "sort": "created",
                                                    "direction": "desc", "per_page": 30})
        if not prs:
            return None
        pr = next((p for p in prs if p.get("state") == "open"), prs[0])
        return self._pull_request(slug, pr)

    def _pull_request(self, slug: str, pr: dict) -> PullRequest:
        state = "OPEN" if pr.get("state") == "open" else "MERGED" if pr.get("merged_at") else "DECLINED"
        return PullRequest(
            id=pr["number"],
            state=state,
            url=pr.get("html_url", ""),
            source_branch=pr["head"]["ref"],
            target_branch=pr["base"]["ref"],
            source_sha=pr["head"]["sha"],
            target_sha=pr["base"]["sha"],
            merge_sha=(pr.get("merge_commit_sha") or "") if state == "MERGED" else "",
            approved=state == "OPEN" and self._approved(slug, pr["number"]),
            author=(pr.get("user") or {}).get("login", ""),
        )

    def _approved(self, slug: str, pr: int) -> bool:
        """Some reviewer's latest decisive review (comment-only reviews do not count) is an approval."""
        latest: dict[str, str] = {}
        for review in self.http.get_pages(f"repos/{slug}/pulls/{pr}/reviews", {"per_page": 100}):
            if review.get("state") in ("APPROVED", "CHANGES_REQUESTED", "DISMISSED"):
                latest[(review.get("user") or {}).get("login", "")] = review["state"]
        return "APPROVED" in latest.values()

    # ---------- threads

    def threads(self, slug: str, pr: int) -> list[Thread]:
        return self._review_threads(slug, pr) + self._issue_comment_threads(slug, pr)

    def _review_threads(self, slug: str, pr: int) -> list[Thread]:
        owner, name = slug.split("/", 1)
        threads, after = [], None
        while True:
            data = self._graphql(_THREADS_QUERY, {"owner": owner, "name": name, "pr": pr, "after": after})
            page = data["repository"]["pullRequest"]["reviewThreads"]
            for node in page["nodes"]:
                thread = _review_thread(node)
                if thread:
                    self._thread_nodes[(slug, pr, thread.id)] = node["id"]
                    threads.append(thread)
            if not page["pageInfo"]["hasNextPage"]:
                return threads
            after = page["pageInfo"]["endCursor"]

    def _issue_comment_threads(self, slug: str, pr: int) -> list[Thread]:
        comments = self.http.get_pages(f"repos/{slug}/issues/{pr}/comments", {"per_page": 100})
        return [Thread(id=c["id"], path="", line=0, resolved=False, outdated=False,
                       comments=(_comment(c["id"], c.get("user"), c.get("created_at", ""), c.get("body")),),
                       can_reply=False)
                for c in comments]

    def reply(self, slug: str, pr: int, thread: Thread, body: str) -> None:
        if thread.can_reply:
            self.http.post(f"repos/{slug}/pulls/{pr}/comments/{thread.id}/replies", {"body": body})
            return
        root = thread.comments[0]
        first_line = root.body.strip().splitlines()[0] if root.body.strip() else ""
        self.http.post(f"repos/{slug}/issues/{pr}/comments", {"body": f"> @{root.author}: {first_line}\n\n{body}"})

    def resolve(self, slug: str, pr: int, thread: Thread) -> None:
        if not thread.can_reply:
            return
        key = (slug, pr, thread.id)
        if key not in self._thread_nodes:
            self._review_threads(slug, pr)
        if key not in self._thread_nodes:
            raise ApiError(f"review thread {thread.id} not found on {slug}#{pr}: deleted, or not a review thread")
        self._graphql(_RESOLVE_MUTATION, {"id": self._thread_nodes[key]})

    def comment(self, slug: str, pr: int, body: str, path: str = "", line: int = 0) -> None:
        if not path:
            self.http.post(f"repos/{slug}/issues/{pr}/comments", {"body": body})
            return
        head = self.http.get(f"repos/{slug}/pulls/{pr}")["head"]["sha"]
        self.http.post(f"repos/{slug}/pulls/{pr}/comments",
                       {"body": body, "commit_id": head, "path": path, "line": line, "side": "RIGHT"})

    def _graphql(self, query: str, variables: dict[str, Any]) -> dict:
        result = self.http.post(self._graphql_url, {"query": query, "variables": variables})
        if result.get("errors"):
            messages = "; ".join(e.get("message", "?") for e in result["errors"])
            raise ApiError(f"GitHub GraphQL: {messages}")
        return result["data"]

    # ---------- GitHub Actions

    def pipeline(self, slug: str, branch: str) -> Pipeline | None:
        """All workflow runs on the newest head sha of the branch, as one pipeline."""
        runs = self.http.get(f"repos/{slug}/actions/runs", {"branch": branch, "per_page": 50}).get("workflow_runs", [])
        if not runs:
            return None
        head = runs[0]["head_sha"]
        latest: dict[Any, dict] = {}
        for run in runs:
            if run["head_sha"] == head:
                latest.setdefault(run.get("workflow_id"), run)   # newest first: the first per workflow is its latest
        return _aggregate(list(latest.values()))

    def pipeline_logs(self, slug: str, pipeline: Pipeline) -> dict[str, str]:
        logs: dict[str, str] = {}
        for run_id in pipeline.id.split(","):
            jobs = self.http.get_pages(f"repos/{slug}/actions/runs/{run_id}/jobs", {"filter": "latest", "per_page": 100},
                                       key="jobs")
            for job in jobs:
                if job.get("conclusion") in _FAILED:
                    name = f"{job.get('workflow_name') or run_id} / {job.get('name', job['id'])}"
                    logs[name] = self._job_log(slug, job["id"])
        return logs

    def _job_log(self, slug: str, job_id: int) -> str:
        try:
            return self.http.get(f"repos/{slug}/actions/jobs/{job_id}/logs", raw=True, accept="*/*")[-LOG_TAIL:]
        except ApiError as e:
            return f"(log not available: {e})"

    def rerun(self, slug: str, pipeline: Pipeline) -> str:
        rerun = []
        for run_id in pipeline.id.split(","):
            run = self.http.get(f"repos/{slug}/actions/runs/{run_id}")
            if run.get("conclusion") in _RERUNNABLE:
                self.http.post(f"repos/{slug}/actions/runs/{run_id}/rerun-failed-jobs")
                rerun.append(f"{run.get('name', run_id)} #{run.get('run_number', '?')}")
        if not rerun:
            raise ApiError(f"nothing failed or cancelled in pipeline {pipeline.number} of {slug}: nothing to rerun")
        return "re-ran failed jobs of " + ", ".join(rerun)

    # ---------- check

    def check(self, slug: str) -> str:
        try:
            login = self.http.get("user").get("login", "?")
        except ApiError as e:
            raise ApiError(f"GitHub login failed: run `gh auth login` or fix [host] token_file ({e})", e.status) from None
        try:
            repo = self.http.get(f"repos/{slug}")
        except ApiError as e:
            raise ApiError(f"{login} cannot read {slug}: check the origin URL and the token's repo access ({e})",
                           e.status) from None
        push = (repo.get("permissions") or {}).get("push")
        return f"{login} on {slug}" + ("" if push else " (read-only: pushing and replying may fail)")


def _review_thread(node: dict) -> Thread | None:
    comments = tuple(_comment(c["databaseId"], c.get("author"), c.get("createdAt", ""), c.get("body"))
                     for c in node["comments"]["nodes"])
    if not comments:
        return None
    return Thread(id=comments[0].id, path=node.get("path") or "", line=node.get("line") or node.get("originalLine") or 0,
                  resolved=bool(node.get("isResolved")), outdated=bool(node.get("isOutdated")), comments=comments)


def _comment(comment_id: int, user: dict | None, created: str, body: str | None) -> ThreadComment:
    return ThreadComment(id=comment_id, author=(user or {}).get("login", "ghost"), created=created, body=body or "")


def _aggregate(runs: list[dict]) -> Pipeline:
    conclusions = {r.get("conclusion") for r in runs}
    if conclusions & _FAILED:
        state, result = "COMPLETED", "FAILED"
    elif any(r.get("status") != "completed" for r in runs):
        state, result = "RUNNING", ""
    elif "cancelled" in conclusions:
        state, result = "COMPLETED", "STOPPED"
    else:
        state, result = "COMPLETED", "SUCCESSFUL"
    first = runs[0]
    return Pipeline(id=",".join(str(r["id"]) for r in runs), number=str(first.get("run_number", "")), state=state,
                    result=result, sha=first["head_sha"], url=first.get("html_url", ""))
