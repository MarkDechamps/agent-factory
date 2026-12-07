"""GitHub Issues tracker: the issues of one repo, keyed <key_prefix>-<number>."""
from __future__ import annotations

import re

from ..config import Config
from ..util import ApiError, Http, github_http, github_server
from ..workspace import key_regex
from .base import Comment, Status, Ticket, find_keys

_IN_PROGRESS_LABEL = "in progress"


class GitHubTracker:
    def __init__(self, cfg: Config, http: Http | None = None):
        if not cfg.tracker.repo:
            raise ApiError("[tracker] repo = \"owner/name\" is missing in factory.toml")
        self.repo = cfg.tracker.repo
        self.prefix = (cfg.tracker.key_prefix or "GH").upper()
        self.key_regex = key_regex(cfg)
        server = re.escape(github_server(cfg.tracker.server))
        self._url = re.compile(rf"{server}/{re.escape(self.repo)}/issues/([0-9]+)", re.IGNORECASE)
        self._any_url = re.compile(rf"{server}/[\w.-]+/[\w.-]+/issues/[0-9]+", re.IGNORECASE)
        self._hash = re.compile(r"(?<![\w/#])#([0-9]+)(?![0-9])")
        self.http = http or github_http(cfg.tracker.token_file, cfg.tracker.server)
        self._me: str | None = None

    # ---------- keys

    def parse_key(self, text: str) -> str:
        foreign = [u for u in self._any_url.findall(text) if not self._url.search(u)]
        if foreign:
            raise ValueError(f"{foreign[0]} is not an issue of {self.repo} (tracker.repo)")
        numbers = [k.split("-")[-1] for k in find_keys(self.key_regex, text)]
        numbers += self._url.findall(text) + self._hash.findall(text)
        if text.strip().isdigit():
            numbers.append(text.strip())
        keys = {self._key(int(n)) for n in numbers}
        if len(keys) != 1:
            found = ", ".join(sorted(keys)) or "none"
            raise ValueError(f"expected exactly one issue ({self.prefix}-12, #12, 12 or an issue URL) in '{text}', "
                             f"found {found}")
        return keys.pop()

    def _key(self, number: int) -> str:
        return f"{self.prefix}-{number}"

    def _number(self, key: str) -> int:
        if not self.key_regex.fullmatch(key):
            raise ValueError(f"'{key}' is not a {self.prefix}-<n> key")
        return int(key.rsplit("-", 1)[1])

    # ---------- reads

    def get(self, key: str, comments: bool = True) -> Ticket:
        n = self._number(key)
        issue = self.http.get(f"repos/{self.repo}/issues/{n}")
        if "pull_request" in issue:
            raise ApiError(f"{key} is a pull request in {self.repo}, not an issue")
        notes = self._comments(n) if comments else ()
        return self._ticket(issue, self._parent(n), notes)

    def children(self, key: str) -> list[Ticket]:
        """Sub-issues in this repo (sub-issues in other repos have no key here and are left out)."""
        subs = self.http.get_pages(f"repos/{self.repo}/issues/{self._number(key)}/sub_issues", {"per_page": 100})
        return [self._ticket(i, key, ()) for i in subs if self._in_repo(i)]

    def statuses(self, keys: list[str]) -> dict[str, Status]:
        out: dict[str, Status] = {}
        for key in keys:
            try:
                issue = self.http.get(f"repos/{self.repo}/issues/{self._number(key)}")
            except ApiError as e:
                if e.status in (404, 410):
                    continue
                raise
            assignee = _assignee(issue)
            out[key] = Status(key, _status(issue), _category(issue), assignee, self._is_me(assignee))
        return out

    def _comments(self, n: int) -> tuple[Comment, ...]:
        pages = self.http.get_pages(f"repos/{self.repo}/issues/{n}/comments", {"per_page": 100})
        return tuple(Comment((c.get("user") or {}).get("login", ""), c.get("created_at", ""), c.get("body") or "")
                     for c in pages)

    def _parent(self, n: int) -> str:
        try:
            parent = self.http.get(f"repos/{self.repo}/issues/{n}/parent")
        except ApiError as e:
            if e.status == 404:
                return ""
            raise
        if self._in_repo(parent):
            return self._key(parent["number"])
        return parent.get("html_url", "")

    def _in_repo(self, issue: dict) -> bool:
        return issue.get("repository_url", "").lower().endswith(f"/repos/{self.repo.lower()}")

    # ---------- mapping

    def _ticket(self, issue: dict, parent: str, comments: tuple[Comment, ...]) -> Ticket:
        assignee = _assignee(issue)
        return Ticket(
            key=self._key(issue["number"]),
            title=issue.get("title", ""),
            body=issue.get("body") or "",
            status=_status(issue),
            category=_category(issue),
            url=issue.get("html_url", ""),
            type=(issue.get("type") or {}).get("name", "issue"),
            is_subtask=bool(parent),
            parent=parent,
            assignee=assignee,
            assignee_is_me=self._is_me(assignee),
            labels=_labels(issue),
            comments=comments,
        )

    def _is_me(self, login: str) -> bool:
        if not login:
            return False
        if self._me is None:
            self._me = self.http.get("user").get("login", "")
        return login.lower() == self._me.lower()

    # ---------- writes and checks

    def comment(self, key: str, markdown: str) -> str:
        posted = self.http.post(f"repos/{self.repo}/issues/{self._number(key)}/comments", {"body": markdown})
        return posted.get("html_url", "")

    def check(self) -> str:
        try:
            login = self.http.get("user").get("login", "?")
        except ApiError as e:
            raise ApiError(f"GitHub login failed: run `gh auth login` or fix [tracker] token_file ({e})", e.status) from None
        try:
            self.http.get(f"repos/{self.repo}")
        except ApiError as e:
            raise ApiError(f"{login} cannot read {self.repo}: check [tracker] repo and the token's repo access ({e})",
                           e.status) from None
        return f"{login} on {self.repo} issues"


def _labels(issue: dict) -> tuple[str, ...]:
    return tuple(label.get("name", "") for label in issue.get("labels", []))


def _assignee(issue: dict) -> str:
    assignees = issue.get("assignees") or ([issue["assignee"]] if issue.get("assignee") else [])
    return assignees[0].get("login", "") if assignees else ""


def _status(issue: dict) -> str:
    if issue.get("state") == "closed" and issue.get("state_reason") == "not_planned":
        return "closed (not planned)"
    return issue.get("state", "")


def _category(issue: dict) -> str:
    if issue.get("state") == "closed":
        return "dropped" if issue.get("state_reason") == "not_planned" else "done"
    in_progress = _assignee(issue) or _IN_PROGRESS_LABEL in {label.lower() for label in _labels(issue)}
    return "in_progress" if in_progress else "todo"
