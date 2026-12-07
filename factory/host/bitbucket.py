"""Bitbucket Cloud code host: pull requests, comment threads, Pipelines. REST 2.0, basic auth (Atlassian email + API token)."""
from __future__ import annotations

import re
import urllib.parse

from ..config import Config
from ..util import ApiError, Http, basic_auth, read_token
from .base import Pipeline, PullRequest, Thread, ThreadComment

_SLUG = re.compile(r"^(?:https://(?:[^@/]+@)?|ssh://git@|git@)bitbucket\.org[:/]([\w.-]+)/([\w.-]+?)(?:\.git)?/?$")
_PR_FIELDS = ",".join(["next"] + [f"values.{f}" for f in (
    "id", "state", "links.html.href", "source.branch.name", "source.commit.hash", "destination.branch.name",
    "destination.commit.hash", "merge_commit.hash", "participants.approved", "author.display_name")])
_PR_STATES = {"OPEN": "OPEN", "MERGED": "MERGED", "DECLINED": "DECLINED", "SUPERSEDED": "DECLINED"}
_PIPELINE_STATES = {"PENDING": "PENDING", "IN_PROGRESS": "RUNNING", "COMPLETED": "COMPLETED"}
_FAILED_STEP = {"FAILED", "ERROR"}
LOG_TAIL = 200_000


class BitbucketHost:
    def __init__(self, cfg: Config, http: Http | None = None):
        self.http = http or _login(cfg.host.email, cfg.host.token_file)

    def repo_slug(self, origin_url: str) -> str:
        m = _SLUG.match(origin_url.strip())
        if not m:
            raise ValueError(f"{origin_url} is not a bitbucket.org repo URL")
        return f"{m.group(1)}/{m.group(2)}"

    # ---------- pull requests

    def pr_for_branch(self, slug: str, branch: str) -> PullRequest | None:
        """An open PR wins over a newer merged one (same branch, PR again after a revert)."""
        prs = self.http.get_pages(f"repositories/{slug}/pullrequests", {
            "q": f'source.branch.name="{_quote(branch)}"', "state": list(_PR_STATES), "sort": "-updated_on",
            "fields": _PR_FIELDS, "pagelen": 50})
        if not prs:
            return None
        return _pull_request(next((p for p in prs if p.get("state") == "OPEN"), prs[0]))

    # ---------- threads

    def threads(self, slug: str, pr: int) -> list[Thread]:
        comments = self.http.get_pages(f"repositories/{slug}/pullrequests/{pr}/comments", {"pagelen": 100})
        return group_threads(comments)

    def reply(self, slug: str, pr: int, thread: Thread, body: str) -> None:
        self.http.post(f"repositories/{slug}/pullrequests/{pr}/comments",
                       {"content": {"raw": body}, "parent": {"id": thread.id}})

    def resolve(self, slug: str, pr: int, thread: Thread) -> None:
        try:
            self.http.post(f"repositories/{slug}/pullrequests/{pr}/comments/{thread.id}/resolve")
        except ApiError as e:
            if e.status != 409:      # already resolved
                raise

    def comment(self, slug: str, pr: int, body: str, path: str = "", line: int = 0) -> None:
        payload: dict = {"content": {"raw": body}}
        if path:
            payload["inline"] = {"path": path, "to": line}
        self.http.post(f"repositories/{slug}/pullrequests/{pr}/comments", payload)

    # ---------- pipelines

    def pipeline(self, slug: str, branch: str) -> Pipeline | None:
        page = self.http.get(f"repositories/{slug}/pipelines/",
                             {"target.branch": branch, "sort": "-created_on", "pagelen": 1})
        values = page.get("values", [])
        return _pipeline(slug, values[0]) if values else None

    def pipeline_logs(self, slug: str, pipeline: Pipeline) -> dict[str, str]:
        base = f"repositories/{slug}/pipelines/{_uuid(pipeline.id)}/steps/"
        logs: dict[str, str] = {}
        for step in self.http.get_pages(base, {"pagelen": 100}):
            if ((step.get("state") or {}).get("result") or {}).get("name") in _FAILED_STEP:
                logs[step.get("name") or "step"] = self._step_log(base + f"{_uuid(step['uuid'])}/log")
        return logs

    def _step_log(self, path: str) -> str:
        try:
            return self.http.get(path, raw=True, accept="*/*")[-LOG_TAIL:]
        except ApiError as e:
            return f"(log not available: {e})"

    def rerun(self, slug: str, pipeline: Pipeline) -> str:
        """A new run on the pipeline's branch (Bitbucket has no rerun of failed steps over the API)."""
        old = self.http.get(f"repositories/{slug}/pipelines/{_uuid(pipeline.id)}")
        branch = (old.get("target") or {}).get("ref_name")
        if not branch:
            raise ApiError(f"pipeline #{pipeline.number} of {slug} did not run on a branch: start it in Bitbucket")
        new = self.http.post(f"repositories/{slug}/pipelines/",
                             {"target": {"type": "pipeline_ref_target", "ref_type": "branch", "ref_name": branch}})
        return f"started pipeline #{new.get('build_number', '?')} on {branch}"

    # ---------- check

    def check(self, slug: str) -> str:
        try:
            me = self.http.get("user").get("display_name", "?")
            self.http.get(f"repositories/{slug}")
        except ApiError as e:
            raise ApiError(f"Bitbucket access to {slug} failed: [host] email must be your Atlassian login and "
                           f"token_file an API token with account read, PR read/write and pipeline read/write "
                           f"scopes ({e})", e.status) from None
        return f"{me} on {slug}"


def _login(email: str, token_file: str) -> Http:
    if not (email and token_file):
        raise ApiError("[host] needs email (Atlassian login) and token_file (Bitbucket API token) in factory.toml")
    return Http("https://api.bitbucket.org/2.0", basic_auth(email, read_token(token_file)))


def _quote(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"')


def _uuid(uuid: str) -> str:
    """Pipeline and step uuids are '{...}': the braces must be URL-encoded in paths."""
    return urllib.parse.quote(uuid, safe="")


def _pull_request(pr: dict) -> PullRequest:
    state = _PR_STATES.get(pr.get("state", ""), "DECLINED")
    return PullRequest(
        id=pr["id"],
        state=state,
        url=pr.get("links", {}).get("html", {}).get("href", ""),
        source_branch=pr["source"]["branch"]["name"],
        target_branch=pr["destination"]["branch"]["name"],
        source_sha=(pr["source"].get("commit") or {}).get("hash", ""),
        target_sha=(pr["destination"].get("commit") or {}).get("hash", ""),
        merge_sha=(pr.get("merge_commit") or {}).get("hash", ""),
        approved=state == "OPEN" and any(p.get("approved") for p in pr.get("participants", [])),
        author=(pr.get("author") or {}).get("display_name", ""),
    )


def group_threads(comments: list[dict]) -> list[Thread]:
    """Comments → threads by following parent chains to the root. A deleted root drops the thread, deleted replies
    are left out; a resolution on the root marks the thread resolved. Threads in root id order."""
    by_id = {c["id"]: c for c in comments}

    def root_of(c: dict) -> dict:
        seen = set()
        while (c.get("parent") or {}).get("id") in by_id and c["id"] not in seen:
            seen.add(c["id"])
            c = by_id[c["parent"]["id"]]
        return c

    members: dict[int, list[dict]] = {}
    for c in comments:
        members.setdefault(root_of(c)["id"], []).append(c)
    threads = []
    for root_id in sorted(members):
        root = by_id[root_id]
        if root.get("deleted"):
            continue
        live = sorted((c for c in members[root_id] if not c.get("deleted")), key=lambda c: c.get("created_on", ""))
        inline = root.get("inline") or {}
        threads.append(Thread(
            id=root_id,
            path=inline.get("path", ""),
            line=inline.get("to") or inline.get("from") or 0,
            resolved=root.get("resolution") is not None,
            outdated=bool(inline.get("outdated")),
            comments=tuple(ThreadComment(c["id"], (c.get("user") or {}).get("display_name", ""),
                                         c.get("created_on", ""), (c.get("content") or {}).get("raw") or "")
                           for c in live),
        ))
    return threads


def _pipeline(slug: str, run: dict) -> Pipeline:
    state = run.get("state") or {}
    mapped = _PIPELINE_STATES.get(state.get("name", ""), "RUNNING")
    return Pipeline(
        id=run["uuid"],
        number=str(run.get("build_number", "")),
        state=mapped,
        result=(state.get("result") or {}).get("name", "") if mapped == "COMPLETED" else "",
        sha=((run.get("target") or {}).get("commit") or {}).get("hash", ""),
        url=f"https://bitbucket.org/{slug}/pipelines/results/{run.get('build_number', '')}",
    )
