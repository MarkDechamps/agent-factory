"""Jira Cloud tracker: REST API v3 with basic auth (Atlassian email + API token)."""
from __future__ import annotations

import re
from typing import Any, Iterator

from ..config import Config
from ..util import ApiError, Http, basic_auth, read_token
from ..workspace import key_regex, normalize_key
from . import adf
from .base import Comment, Status, Ticket, find_keys

_FIELDS = "summary,description,status,issuetype,parent,assignee,labels,issuelinks"
_STATUS_FIELDS = "status,assignee"
_CATEGORIES = {"new": "todo", "indeterminate": "in_progress", "done": "done"}
_BATCH = 50
_SELECTED = re.compile(r"selectedIssue=([A-Za-z][A-Za-z0-9_]*-[0-9]+)")


class JiraTracker:
    def __init__(self, cfg: Config, http: Http | None = None):
        t = cfg.tracker
        self.site = "https://" + re.sub(r"^https?://", "", t.url).rstrip("/")
        self.project = t.project
        self.key_regex = key_regex(cfg)
        self.done = {s.lower() for s in t.done_statuses}
        self.dropped = {s.lower() for s in t.dropped_statuses}
        self.http = http or self._login(t.email, t.token_file)
        self._me: str | None = None

    def _login(self, email: str, token_file: str) -> Http:
        if not (email and token_file):
            raise ApiError("[tracker] needs email (Atlassian login) and token_file (Jira API token) in factory.toml")
        return Http(f"{self.site}/rest/api/3", basic_auth(email, read_token(token_file)))

    # ---------- keys

    def parse_key(self, text: str) -> str:
        selected = _SELECTED.search(text)
        if selected and self.key_regex.fullmatch(selected.group(1)):
            return normalize_key(selected.group(1))
        keys = {normalize_key(k) for k in find_keys(self.key_regex, text)}
        if len(keys) != 1:
            found = ", ".join(sorted(keys)) or "none"
            raise ValueError(f"expected exactly one {self.project}-<n> key in '{text}', found {found}")
        return keys.pop()

    # ---------- reads

    def get(self, key: str, comments: bool = True) -> Ticket:
        issue = self.http.get(f"issue/{key}", {"fields": _FIELDS})
        return self._ticket(issue, self._comments(key) if comments else ())

    def children(self, key: str) -> list[Ticket]:
        return [self._ticket(issue, ()) for issue in self._search(f"parent = {key} ORDER BY key ASC", _FIELDS)]

    def statuses(self, keys: list[str]) -> dict[str, Status]:
        out: dict[str, Status] = {}
        for start in range(0, len(keys), _BATCH):
            for issue in self._status_batch(keys[start:start + _BATCH]):
                status = self._status(issue)
                out[status.key] = status
        return out

    def _status_batch(self, keys: list[str]) -> list[dict]:
        """One JQL query; a 400 (some key does not exist) → one GET per key, dropping the 404s."""
        try:
            return list(self._search(f"key in ({','.join(keys)})", _STATUS_FIELDS))
        except ApiError as e:
            if e.status != 400:
                raise
        issues = []
        for key in keys:
            try:
                issues.append(self.http.get(f"issue/{key}", {"fields": _STATUS_FIELDS}))
            except ApiError as e:
                if e.status != 404:
                    raise
        return issues

    def _search(self, jql: str, fields: str) -> Iterator[dict]:
        params: dict[str, Any] = {"jql": jql, "fields": fields, "maxResults": 100}
        while True:
            page = self.http.get("search/jql", params)
            yield from page.get("issues", [])
            token = page.get("nextPageToken")
            if not token or page.get("isLast"):
                return
            params = {**params, "nextPageToken": token}

    def _comments(self, key: str) -> tuple[Comment, ...]:
        out: list[Comment] = []
        start = 0
        while True:
            page = self.http.get(f"issue/{key}/comment", {"startAt": start, "maxResults": 100, "orderBy": "created"})
            values = page.get("comments", [])
            out += [Comment((c.get("author") or {}).get("displayName", ""), c.get("created", ""), adf.to_text(c.get("body")))
                    for c in values]
            start += len(values)
            if not values or start >= page.get("total", 0):
                return tuple(out)

    # ---------- mapping

    def _ticket(self, issue: dict, comments: tuple[Comment, ...]) -> Ticket:
        f = issue.get("fields", {})
        status, category = self._category(f)
        assignee = f.get("assignee") or {}
        itype = f.get("issuetype") or {}
        return Ticket(
            key=issue["key"],
            title=f.get("summary", ""),
            body=adf.to_text(f.get("description")),
            status=status,
            category=category,
            url=f"{self.site}/browse/{issue['key']}",
            type=itype.get("name", ""),
            is_subtask=bool(itype.get("subtask")),
            parent=(f.get("parent") or {}).get("key", ""),
            assignee=assignee.get("displayName", ""),
            assignee_is_me=self._is_me(assignee),
            labels=tuple(f.get("labels", [])),
            comments=comments,
            links=tuple(_link(link) for link in f.get("issuelinks", [])),
        )

    def _status(self, issue: dict) -> Status:
        f = issue.get("fields", {})
        status, category = self._category(f)
        assignee = f.get("assignee") or {}
        return Status(issue["key"], status, category, assignee.get("displayName", ""), self._is_me(assignee))

    def _category(self, fields: dict) -> tuple[str, str]:
        status = fields.get("status") or {}
        name = status.get("name", "")
        if name.lower() in self.dropped:
            return name, "dropped"
        if name.lower() in self.done:
            return name, "done"
        return name, _CATEGORIES.get((status.get("statusCategory") or {}).get("key", ""), "todo")

    def _is_me(self, user: dict) -> bool:
        return bool(user.get("accountId")) and user["accountId"] == self._account_id()

    def _account_id(self) -> str:
        if self._me is None:
            self._me = self.http.get("myself").get("accountId", "")
        return self._me

    # ---------- writes and checks

    def comment(self, key: str, markdown: str) -> str:
        posted = self.http.post(f"issue/{key}/comment", {"body": adf.from_markdown(markdown)})
        return f"{self.site}/browse/{key}?focusedCommentId={posted['id']}"

    def check(self) -> str:
        try:
            me = self.http.get("myself")
        except ApiError as e:
            raise ApiError(f"Jira login at {self.site} failed: check [tracker] url, email and the API token in "
                           f"token_file ({e})", e.status) from None
        return f"{me.get('displayName', '?')} ({me.get('emailAddress', 'no email visible')}) on {self.site}"


def _link(link: dict) -> str:
    kind = link.get("type", {})
    if "outwardIssue" in link:
        relation, other = kind.get("outward", ""), link["outwardIssue"]
    else:
        relation, other = kind.get("inward", ""), link.get("inwardIssue", {})
    return f"{relation} {other.get('key', '')} {other.get('fields', {}).get('summary', '')}".strip()
