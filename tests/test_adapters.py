"""Tracker and host adapters against recorded-looking API payloads. No network: FakeHttp replaces Http._open."""
from __future__ import annotations

import json
import sys
import unittest
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from factory.config import parse  # noqa: E402
from factory.host.base import Pipeline, Thread, ThreadComment  # noqa: E402
from factory.host.bitbucket import BitbucketHost  # noqa: E402
from factory.host.github import GitHubHost  # noqa: E402
from factory.tracker import adf  # noqa: E402
from factory.tracker.github import GitHubTracker  # noqa: E402
from factory.tracker.jira import JiraTracker  # noqa: E402
from factory.util import ApiError, Http, _DropAuthOnRedirect, github_api  # noqa: E402


class FakeHttp(Http):
    """Routes (method, path, query subset) → JSON or text. Everything above _open (paging, errors) is the real code."""

    def __init__(self, base: str):
        super().__init__(base, "Bearer test")
        self.routes: list[tuple[str, str, dict, Any, int, dict]] = []
        self.calls: list[tuple[str, str, dict, Any]] = []

    def route(self, method: str, path: str, response: Any = None, query: dict | None = None, status: int = 200,
              headers: dict | None = None) -> FakeHttp:
        self.routes.append((method, path, query or {}, response, status, headers or {}))
        return self

    def _open(self, method, url, body=None, accept=None):
        parts = urllib.parse.urlsplit(url)
        path = parts.path.removeprefix(urllib.parse.urlsplit(self.base).path).lstrip("/")
        query = {k: v if len(v) > 1 else v[0] for k, v in urllib.parse.parse_qs(parts.query).items()}
        self.calls.append((method, path, query, body))
        for r_method, r_path, r_query, response, status, headers in self.routes:
            if r_method == method and r_path == path and all(query.get(k) == v for k, v in r_query.items()):
                if status >= 400:
                    raise ApiError(f"{method} {path}: HTTP {status}", status)
                payload = response if isinstance(response, str) else json.dumps(response)
                return payload.encode(), headers
        raise AssertionError(f"unrouted {method} {path} {query}")

    def posted(self, path: str) -> list[Any]:
        return [body for method, p, _, body in self.calls if method == "POST" and p == path]


def config(tracker: dict, host: dict | None = None):
    return parse({
        "owner": {"name": "Alex", "display_names": ["Alex Example"], "email": "alex@example.com"},
        "tracker": tracker,
        "host": host or {"type": "github"},
        "repos": [{"name": "shop-api", "clone_url": "git@github.com:alex/shop-api.git"}],
    })


JIRA_CFG = {"type": "jira", "url": "https://example.atlassian.net", "project": "SHOP", "email": "a@example.com",
            "token_file": "~/x", "dropped_statuses": ["Won't Do"], "done_statuses": ["Released"]}
GH_TRACKER_CFG = {"type": "github", "repo": "alex/shop-api", "key_prefix": "GH"}


# ---------- ADF

class AdfToTextTest(unittest.TestCase):
    def test_blocks_and_marks(self):
        doc = {"type": "doc", "version": 1, "content": [
            {"type": "heading", "attrs": {"level": 2}, "content": [{"type": "text", "text": "Goal"}]},
            {"type": "paragraph", "content": [
                {"type": "text", "text": "Ask "},
                {"type": "mention", "attrs": {"id": "1", "text": "@Sam"}},
                {"type": "text", "text": " about "},
                {"type": "text", "text": "this", "marks": [{"type": "strong"}]},
                {"type": "text", "text": " and "},
                {"type": "text", "text": "docs", "marks": [{"type": "link", "attrs": {"href": "https://x.test"}}]},
                {"type": "hardBreak"},
                {"type": "text", "text": "run", "marks": [{"type": "code"}]}]},
            {"type": "bulletList", "content": [
                {"type": "listItem", "content": [
                    {"type": "paragraph", "content": [{"type": "text", "text": "one"}]},
                    {"type": "orderedList", "attrs": {"order": 3}, "content": [
                        {"type": "listItem", "content": [{"type": "paragraph", "content": [{"type": "text", "text": "deep"}]}]}]}]},
                {"type": "listItem", "content": [{"type": "paragraph", "content": [{"type": "text", "text": "two"}]}]}]},
            {"type": "codeBlock", "attrs": {"language": "sql"}, "content": [{"type": "text", "text": "select 1"}]},
            {"type": "table", "content": [{"type": "tableRow", "content": [
                {"type": "tableHeader", "content": [{"type": "paragraph", "content": [{"type": "text", "text": "a"}]}]},
                {"type": "tableCell", "content": [{"type": "paragraph", "content": [{"type": "text", "text": "b"}]}]}]}]},
        ]}
        self.assertEqual(adf.to_text(doc), "\n\n".join([
            "## Goal",
            "Ask @Sam about **this** and [docs](https://x.test)\n`run`",
            "- one\n  3. deep\n- two",
            "```sql\nselect 1\n```",
            "| a | b |",
        ]))

    def test_empty_and_plain(self):
        self.assertEqual(adf.to_text(None), "")
        self.assertEqual(adf.to_text("plain"), "plain")


class MarkdownToAdfTest(unittest.TestCase):
    def test_document(self):
        md = ("## Result\n\nAll **green** now, see [PR](https://x.test/1).\nSecond line\n\n"
              "- top\n  - nested `code`\n- next\n\n1. first\n2. second\n\n"
              "| Criterion | Test |\n|---|---|\n| a | b |\n\n```\nx = 1\n```")
        content = adf.from_markdown(md)["content"]
        self.assertEqual([b["type"] for b in content],
                         ["heading", "paragraph", "bulletList", "orderedList", "paragraph", "codeBlock"])
        self.assertEqual(content[0], {"type": "heading", "attrs": {"level": 2},
                                      "content": [{"type": "text", "text": "Result"}]})
        para = content[1]["content"]
        self.assertEqual(para[1], {"type": "text", "text": "green", "marks": [{"type": "strong"}]})
        self.assertEqual(para[3]["marks"], [{"type": "link", "attrs": {"href": "https://x.test/1"}}])
        self.assertIn({"type": "hardBreak"}, para)
        top = content[2]["content"]
        self.assertEqual(len(top), 2)
        nested = top[0]["content"][1]
        self.assertEqual(nested["type"], "bulletList")
        self.assertEqual(nested["content"][0]["content"][0]["content"][1],
                         {"type": "text", "text": "code", "marks": [{"type": "code"}]})
        self.assertEqual(content[3]["attrs"], {"order": 1})
        table_text = [n.get("text") for n in content[4]["content"] if n["type"] == "text"]
        self.assertEqual(table_text, ["Criterion | Test", "a | b"])
        self.assertEqual(content[5]["content"], [{"type": "text", "text": "x = 1"}])

    def test_round_trip_is_readable(self):
        md = "# Title\n\n- a\n  - b\n\nPlain *em* and snake_case_name."
        self.assertEqual(adf.to_text(adf.from_markdown(md)), "# Title\n\n- a\n  - b\n\nPlain _em_ and snake_case_name.")


# ---------- Jira

def jira(http: FakeHttp) -> JiraTracker:
    return JiraTracker(config(JIRA_CFG), http)


def jira_http() -> FakeHttp:
    return FakeHttp("https://example.atlassian.net/rest/api/3").route("GET", "myself", {"accountId": "me-1"})


def jira_issue(key: str, status: str = "In Progress", category: str = "indeterminate", **fields) -> dict:
    return {"key": key, "fields": {"summary": f"{key} summary", "status": {"name": status, "statusCategory": {"key": category}},
                                   **fields}}


class JiraTest(unittest.TestCase):
    def test_parse_key(self):
        t = jira(jira_http())
        self.assertEqual(t.parse_key("SHOP-12"), "SHOP-12")
        self.assertEqual(t.parse_key("shop-12"), "SHOP-12")
        self.assertEqual(t.parse_key("https://example.atlassian.net/browse/SHOP-12"), "SHOP-12")
        self.assertEqual(t.parse_key("https://example.atlassian.net/jira/software/c/projects/SHOP/boards/1"
                                     "?selectedIssue=SHOP-7"), "SHOP-7")
        self.assertEqual(t.parse_key("SHOP-12 and again shop-12"), "SHOP-12")
        for bad in ("nothing here", "SHOP-1 SHOP-2", "OTHER-1", "XSHOP-1"):
            with self.assertRaises(ValueError, msg=bad):
                t.parse_key(bad)

    def test_get_maps_fields_and_pages_comments(self):
        http = jira_http().route("GET", "issue/SHOP-5", jira_issue(
            "SHOP-5", description={"type": "doc", "content": [{"type": "paragraph", "content": [{"type": "text", "text": "Do it"}]}]},
            issuetype={"name": "Sub-task", "subtask": True}, parent={"key": "SHOP-1"},
            assignee={"accountId": "me-1", "displayName": "Alex Example"}, labels=["backend"],
            issuelinks=[{"type": {"inward": "is blocked by", "outward": "blocks"},
                         "outwardIssue": {"key": "SHOP-9", "fields": {"summary": "Later"}}}]))
        comment = {"author": {"displayName": "Sam"}, "created": "2026-01-01T10:00:00.000+0000",
                   "body": {"type": "doc", "content": [{"type": "paragraph", "content": [{"type": "text", "text": "hi"}]}]}}
        http.route("GET", "issue/SHOP-5/comment", {"comments": [comment], "total": 2}, query={"startAt": "0"})
        http.route("GET", "issue/SHOP-5/comment", {"comments": [comment], "total": 2}, query={"startAt": "1"})
        ticket = jira(http).get("SHOP-5")
        self.assertEqual((ticket.title, ticket.body, ticket.category, ticket.type), ("SHOP-5 summary", "Do it", "in_progress", "Sub-task"))
        self.assertTrue(ticket.is_subtask and ticket.assignee_is_me)
        self.assertEqual(ticket.parent, "SHOP-1")
        self.assertEqual(ticket.links, ("blocks SHOP-9 Later",))
        self.assertEqual(ticket.url, "https://example.atlassian.net/browse/SHOP-5")
        self.assertEqual([c.body for c in ticket.comments], ["hi", "hi"])

    def test_categories(self):
        t = jira(jira_http())
        cases = [("To Do", "new", "todo"), ("Doing", "indeterminate", "in_progress"), ("Closed", "done", "done"),
                 ("won't do", "done", "dropped"), ("Released", "indeterminate", "done")]
        for name, key, expected in cases:
            self.assertEqual(t._category({"status": {"name": name, "statusCategory": {"key": key}}})[1], expected, name)

    def test_children_follow_next_page_token(self):
        http = jira_http()
        http.route("GET", "search/jql", {"issues": [jira_issue("SHOP-3")], "isLast": True}, query={"nextPageToken": "t2"})
        http.route("GET", "search/jql", {"issues": [jira_issue("SHOP-2")], "nextPageToken": "t2"},
                   query={"jql": "parent = SHOP-1 ORDER BY key ASC"})
        self.assertEqual([c.key for c in jira(http).children("SHOP-1")], ["SHOP-2", "SHOP-3"])

    def test_statuses_fall_back_per_key_on_400(self):
        http = jira_http()
        http.route("GET", "search/jql", status=400)
        http.route("GET", "issue/SHOP-1", jira_issue("SHOP-1", "Done", "done"))
        http.route("GET", "issue/SHOP-404", status=404)
        http.route("GET", "issue/SHOP-2", jira_issue("SHOP-2", "Won't Do", "done", assignee={"accountId": "x", "displayName": "Sam"}))
        statuses = jira(http).statuses(["SHOP-1", "SHOP-404", "SHOP-2"])
        self.assertEqual(sorted(statuses), ["SHOP-1", "SHOP-2"])
        self.assertEqual(statuses["SHOP-1"].category, "done")
        self.assertEqual((statuses["SHOP-2"].category, statuses["SHOP-2"].assignee), ("dropped", "Sam"))
        self.assertFalse(statuses["SHOP-2"].assignee_is_me)

    def test_statuses_batch_by_50(self):
        http = jira_http().route("GET", "search/jql", {"issues": []})
        jira(http).statuses([f"SHOP-{n}" for n in range(120)])
        self.assertEqual(len([c for c in http.calls if c[1] == "search/jql"]), 3)

    def test_comment_posts_adf(self):
        http = jira_http().route("POST", "issue/SHOP-5/comment", {"id": "100"})
        url = jira(http).comment("SHOP-5", "- done")
        self.assertEqual(url, "https://example.atlassian.net/browse/SHOP-5?focusedCommentId=100")
        self.assertEqual(http.posted("issue/SHOP-5/comment")[0]["body"]["content"][0]["type"], "bulletList")


# ---------- GitHub tracker

def gh_issue(n: int, state: str = "open", **extra) -> dict:
    return {"number": n, "title": f"Issue {n}", "body": "text", "state": state, "html_url": f"https://github.com/alex/shop-api/issues/{n}",
            "repository_url": "https://api.github.com/repos/alex/shop-api", "labels": [], "assignees": [], **extra}


class GitHubTrackerTest(unittest.TestCase):
    def tracker(self, http: FakeHttp | None = None) -> GitHubTracker:
        return GitHubTracker(config(GH_TRACKER_CFG), http or FakeHttp("https://api.github.com"))

    def test_parse_key(self):
        t = self.tracker()
        for text in ("GH-12", "gh-12", "#12", "12", " 12 ", "https://github.com/alex/shop-api/issues/12",
                     "https://github.com/alex/shop-api/issues/12#issuecomment-5", "see #12 and GH-12"):
            self.assertEqual(t.parse_key(text), "GH-12", text)
        for bad in ("", "nothing", "#1 #2", "https://github.com/other/repo/issues/12", "GH-1 #2", "PR-12"):
            with self.assertRaises(ValueError, msg=bad):
                t.parse_key(bad)

    def test_categories(self):
        http = FakeHttp("https://api.github.com").route("GET", "user", {"login": "alex"})
        http.route("GET", "repos/alex/shop-api/issues/1", gh_issue(1))
        http.route("GET", "repos/alex/shop-api/issues/2", gh_issue(2, assignees=[{"login": "Alex"}]))
        http.route("GET", "repos/alex/shop-api/issues/3", gh_issue(3, labels=[{"name": "In Progress"}]))
        http.route("GET", "repos/alex/shop-api/issues/4", gh_issue(4, "closed", state_reason="completed"))
        http.route("GET", "repos/alex/shop-api/issues/5", gh_issue(5, "closed", state_reason="not_planned"))
        http.route("GET", "repos/alex/shop-api/issues/6", status=404)
        got = self.tracker(http).statuses([f"GH-{n}" for n in range(1, 7)])
        self.assertEqual({k: s.category for k, s in got.items()},
                         {"GH-1": "todo", "GH-2": "in_progress", "GH-3": "in_progress", "GH-4": "done", "GH-5": "dropped"})
        self.assertTrue(got["GH-2"].assignee_is_me)

    def test_get_with_parent_and_paged_comments(self):
        http = FakeHttp("https://api.github.com")
        http.route("GET", "repos/alex/shop-api/issues/7", gh_issue(7))
        http.route("GET", "repos/alex/shop-api/issues/7/parent", gh_issue(3))
        next_page = "https://api.github.com/repositories/1/issues/7/comments?page=2"
        http.route("GET", "repositories/1/issues/7/comments", [{"user": {"login": "b"}, "created_at": "t2", "body": "two"}])
        http.route("GET", "repos/alex/shop-api/issues/7/comments", [{"user": {"login": "a"}, "created_at": "t1", "body": "one"}],
                   headers={"link": f'<{next_page}>; rel="next", <{next_page}>; rel="last"'})
        ticket = self.tracker(http).get("GH-7")
        self.assertEqual((ticket.parent, ticket.is_subtask), ("GH-3", True))
        self.assertEqual([c.body for c in ticket.comments], ["one", "two"])

    def test_no_parent_on_404(self):
        http = FakeHttp("https://api.github.com")
        http.route("GET", "repos/alex/shop-api/issues/7", gh_issue(7))
        http.route("GET", "repos/alex/shop-api/issues/7/parent", status=404)
        ticket = self.tracker(http).get("GH-7", comments=False)
        self.assertEqual((ticket.parent, ticket.is_subtask, ticket.category), ("", False, "todo"))

    def test_children_skip_other_repos(self):
        other = gh_issue(9, repository_url="https://api.github.com/repos/other/repo")
        http = FakeHttp("https://api.github.com").route("GET", "repos/alex/shop-api/issues/1/sub_issues", [gh_issue(8), other])
        self.assertEqual([(c.key, c.parent) for c in self.tracker(http).children("GH-1")], [("GH-8", "GH-1")])


# ---------- GitHub host

def gh_pr(n: int, state: str, merged: bool = False, created: str = "") -> dict:
    return {"number": n, "state": state, "merged_at": "2026-01-02" if merged else None, "html_url": f"https://github.com/alex/shop-api/pull/{n}",
            "head": {"ref": "feat", "sha": f"head{n}"}, "base": {"ref": "main", "sha": "base"},
            "merge_commit_sha": f"merge{n}", "user": {"login": "alex"}, "created_at": created}


def gh_run(run_id: int, workflow: int, sha: str, status: str = "completed", conclusion: str | None = "success") -> dict:
    return {"id": run_id, "workflow_id": workflow, "head_sha": sha, "status": status, "conclusion": conclusion,
            "run_number": run_id * 10, "name": f"wf{workflow}", "html_url": f"https://github.com/x/runs/{run_id}"}


class GitHubHostTest(unittest.TestCase):
    def setUp(self):
        self.http = FakeHttp("https://api.github.com")
        self.host = GitHubHost(config(GH_TRACKER_CFG), self.http)

    def test_repo_slug(self):
        for url in ("git@github.com:alex/shop-api.git", "https://github.com/alex/shop-api", "https://github.com/alex/shop-api.git",
                    "ssh://git@github.com/alex/shop-api.git", "https://token@github.com/alex/shop-api.git"):
            self.assertEqual(self.host.repo_slug(url), "alex/shop-api", url)
        with self.assertRaises(ValueError):
            self.host.repo_slug("git@bitbucket.org:alex/shop-api.git")

    def test_open_pr_wins_and_approval_is_latest_decisive_review(self):
        self.http.route("GET", "repos/alex/shop-api/pulls", [gh_pr(9, "closed", merged=True), gh_pr(5, "open")],
                        query={"head": "alex:feat", "state": "all"})
        self.http.route("GET", "repos/alex/shop-api/pulls/5/reviews", [
            {"user": {"login": "sam"}, "state": "CHANGES_REQUESTED"}, {"user": {"login": "sam"}, "state": "APPROVED"},
            {"user": {"login": "sam"}, "state": "COMMENTED"}, {"user": {"login": "kim"}, "state": "COMMENTED"}])
        pr = self.host.pr_for_branch("alex/shop-api", "feat")
        self.assertEqual((pr.id, pr.state, pr.merge_sha, pr.approved), (5, "OPEN", "", True))

    def test_not_approved_when_approval_withdrawn(self):
        self.http.route("GET", "repos/alex/shop-api/pulls", [gh_pr(5, "open")])
        self.http.route("GET", "repos/alex/shop-api/pulls/5/reviews", [
            {"user": {"login": "sam"}, "state": "APPROVED"}, {"user": {"login": "sam"}, "state": "CHANGES_REQUESTED"}])
        self.assertFalse(self.host.pr_for_branch("alex/shop-api", "feat").approved)

    def test_closed_prs(self):
        self.http.route("GET", "repos/alex/shop-api/pulls", [gh_pr(9, "closed", merged=True), gh_pr(4, "closed")])
        pr = self.host.pr_for_branch("alex/shop-api", "feat")
        self.assertEqual((pr.id, pr.state, pr.merge_sha, pr.approved), (9, "MERGED", "merge9", False))
        self.http.routes.clear()
        self.http.route("GET", "repos/alex/shop-api/pulls", [gh_pr(4, "closed")])
        self.assertEqual(self.host.pr_for_branch("alex/shop-api", "feat").state, "DECLINED")
        self.http.routes.clear()
        self.http.route("GET", "repos/alex/shop-api/pulls", [])
        self.assertIsNone(self.host.pr_for_branch("alex/shop-api", "feat"))

    def graphql_page(self, nodes: list, more: bool, cursor: str | None = None) -> dict:
        return {"data": {"repository": {"pullRequest": {"reviewThreads": {
            "pageInfo": {"hasNextPage": more, "endCursor": cursor}, "nodes": nodes}}}}}

    def thread_node(self, node_id: str, root: int, resolved: bool = False) -> dict:
        return {"id": node_id, "isResolved": resolved, "isOutdated": False, "path": "src/a.py", "line": None, "originalLine": 12,
                "comments": {"nodes": [{"databaseId": root, "author": {"login": "sam"}, "createdAt": "t1", "body": "why?"},
                                       {"databaseId": root + 1, "author": None, "createdAt": "t2", "body": "because"}]}}

    def route_threads(self):
        pages = iter([self.graphql_page([self.thread_node("T1", 100)], True, "c1"),
                      self.graphql_page([self.thread_node("T2", 200, resolved=True)], False)])
        original = self.http._open

        def graphql(method, url, body=None, accept=None):
            if url.endswith("/graphql") and "resolveReviewThread" not in body["query"]:
                self.http.calls.append((method, "graphql", {}, body))
                return json.dumps(next(pages)).encode(), {}
            return original(method, url, body, accept)
        self.http._open = graphql
        self.http.route("GET", "repos/alex/shop-api/issues/5/comments",
                        [{"id": 300, "user": {"login": "kim"}, "created_at": "t3", "body": "Looks good\nmore"}])

    def test_threads(self):
        self.route_threads()
        threads = self.host.threads("alex/shop-api", 5)
        self.assertEqual([(t.id, t.resolved, t.can_reply) for t in threads], [(100, False, True), (200, True, True), (300, False, False)])
        self.assertEqual((threads[0].path, threads[0].line), ("src/a.py", 12))
        self.assertEqual([c.author for c in threads[0].comments], ["sam", "ghost"])
        self.assertEqual(self.http.calls[1][3]["variables"]["after"], "c1")

    def test_reply_and_resolve(self):
        self.route_threads()
        self.http.route("POST", "graphql", {"data": {"resolveReviewThread": {"thread": {"isResolved": True}}}})
        self.http.route("POST", "repos/alex/shop-api/pulls/5/comments/200/replies", {})
        self.http.route("POST", "repos/alex/shop-api/issues/5/comments", {})
        _, review, general = self.host.threads("alex/shop-api", 5)
        self.host.reply("alex/shop-api", 5, review, "fixed")
        self.host.resolve("alex/shop-api", 5, review)
        self.host.reply("alex/shop-api", 5, general, "thanks")
        self.host.resolve("alex/shop-api", 5, general)   # issue comments cannot be resolved: no call
        self.assertEqual(self.http.posted("repos/alex/shop-api/pulls/5/comments/200/replies"), [{"body": "fixed"}])
        self.assertEqual(self.http.posted("graphql")[-1]["variables"], {"id": "T2"})
        self.assertEqual(self.http.posted("repos/alex/shop-api/issues/5/comments"), [{"body": "> @kim: Looks good\n\nthanks"}])

    def test_inline_and_general_comment(self):
        self.http.route("GET", "repos/alex/shop-api/pulls/5", gh_pr(5, "open"))
        self.http.route("POST", "repos/alex/shop-api/pulls/5/comments", {})
        self.http.route("POST", "repos/alex/shop-api/issues/5/comments", {})
        self.host.comment("alex/shop-api", 5, "inline", "src/a.py", 3)
        self.host.comment("alex/shop-api", 5, "general")
        self.assertEqual(self.http.posted("repos/alex/shop-api/pulls/5/comments"),
                         [{"body": "inline", "commit_id": "head5", "path": "src/a.py", "line": 3, "side": "RIGHT"}])
        self.assertEqual(self.http.posted("repos/alex/shop-api/issues/5/comments"), [{"body": "general"}])

    def pipeline_for(self, runs: list[dict]) -> Pipeline | None:
        self.http.routes.clear()
        self.http.route("GET", "repos/alex/shop-api/actions/runs", {"workflow_runs": runs}, query={"branch": "feat"})
        return self.host.pipeline("alex/shop-api", "feat")

    def test_pipeline_aggregation(self):
        self.assertIsNone(self.pipeline_for([]))
        old_failure = gh_run(1, 1, "old", conclusion="failure")
        p = self.pipeline_for([gh_run(4, 1, "new"), gh_run(3, 2, "new"), gh_run(2, 1, "new", conclusion="failure"), old_failure])
        self.assertEqual((p.id, p.number, p.state, p.result, p.sha), ("4,3", "40", "COMPLETED", "SUCCESSFUL", "new"))
        p = self.pipeline_for([gh_run(4, 1, "new", "in_progress", None), gh_run(3, 2, "new"), old_failure])
        self.assertEqual((p.state, p.result), ("RUNNING", ""))
        p = self.pipeline_for([gh_run(4, 1, "new", "in_progress", None), gh_run(3, 2, "new", conclusion="failure")])
        self.assertEqual((p.state, p.result), ("COMPLETED", "FAILED"))
        p = self.pipeline_for([gh_run(4, 1, "new", conclusion="cancelled"), gh_run(3, 2, "new")])
        self.assertEqual(p.result, "STOPPED")

    def test_logs_and_rerun_only_failed(self):
        pipeline = Pipeline("4,3", "40", "COMPLETED", "FAILED", "new", "")
        self.http.route("GET", "repos/alex/shop-api/actions/runs/4/jobs", {"jobs": [
            {"id": 41, "name": "test", "workflow_name": "CI", "conclusion": "failure"},
            {"id": 42, "name": "lint", "workflow_name": "CI", "conclusion": "success"}]})
        self.http.route("GET", "repos/alex/shop-api/actions/runs/3/jobs", {"jobs": []})
        self.http.route("GET", "repos/alex/shop-api/actions/jobs/41/logs", "x" * 250_000 + "END")
        logs = self.host.pipeline_logs("alex/shop-api", pipeline)
        self.assertEqual(list(logs), ["CI / test"])
        self.assertEqual(len(logs["CI / test"]), 200_000)
        self.assertTrue(logs["CI / test"].endswith("END"))
        self.http.route("GET", "repos/alex/shop-api/actions/runs/4", gh_run(4, 1, "new", conclusion="failure"))
        self.http.route("GET", "repos/alex/shop-api/actions/runs/3", gh_run(3, 2, "new"))
        self.http.route("POST", "repos/alex/shop-api/actions/runs/4/rerun-failed-jobs", None)
        self.assertEqual(self.host.rerun("alex/shop-api", pipeline), "re-ran failed jobs of wf1 #40")
        self.assertFalse(any(c[1].endswith("runs/3/rerun-failed-jobs") for c in self.http.calls))


# ---------- Bitbucket host

BB_BASE = "https://api.bitbucket.org/2.0"
BB_CFG = {"type": "bitbucket", "email": "a@example.com", "token_file": "~/x", "bots": ["Review Bot"]}


def bb_comment(cid: int, created: str, parent: int | None = None, **extra) -> dict:
    c = {"id": cid, "created_on": created, "user": {"display_name": f"user{cid}"}, "content": {"raw": f"c{cid}"},
         "deleted": False, **extra}
    if parent:
        c["parent"] = {"id": parent}
    return c


def bb_pr(pid: int, state: str, approved: bool = False) -> dict:
    return {"id": pid, "state": state, "links": {"html": {"href": f"https://bitbucket.org/team/shop/pull-requests/{pid}"}},
            "source": {"branch": {"name": "feat"}, "commit": {"hash": f"src{pid}"}},
            "destination": {"branch": {"name": "main"}, "commit": {"hash": "dst"}},
            "merge_commit": {"hash": "m1"} if state == "MERGED" else None,
            "participants": [{"approved": False}, {"approved": approved}], "author": {"display_name": "Alex"}}


class GitHubEnterpriseTest(unittest.TestCase):
    def test_api_urls_per_server_kind(self):
        self.assertEqual(github_api("github.com"), ("https://api.github.com", "https://api.github.com/graphql"))
        self.assertEqual(github_api("https://Acme.ghe.com/"), ("https://api.acme.ghe.com", "https://api.acme.ghe.com/graphql"))
        self.assertEqual(github_api("git.acme.example"),
                         ("https://git.acme.example/api/v3", "https://git.acme.example/api/graphql"))

    def test_host_on_ghe_cloud(self):
        server = {"type": "github", "server": "acme.ghe.com"}
        http = FakeHttp("https://api.acme.ghe.com")
        host = GitHubHost(config({**GH_TRACKER_CFG, **server}, server), http)
        for url in ("git@acme.ghe.com:alex/shop-api.git", "https://acme.ghe.com/alex/shop-api",
                    "ssh://git@acme.ghe.com/alex/shop-api.git"):
            self.assertEqual(host.repo_slug(url), "alex/shop-api", url)
        with self.assertRaises(ValueError):
            host.repo_slug("git@github.com:alex/shop-api.git")
        http.route("POST", "graphql", {"data": {"resolveReviewThread": {"thread": {"isResolved": True}}}})
        host._graphql("query", {})
        self.assertEqual(http.calls[-1][:2], ("POST", "graphql"))

    def test_graphql_on_ghe_server_is_outside_the_rest_base(self):
        server = {"type": "github", "server": "git.acme.example"}
        http = FakeHttp("https://git.acme.example/api/v3")
        host = GitHubHost(config({**GH_TRACKER_CFG, **server}, server), http)
        urls = []
        http._open = lambda method, url, body=None, accept=None: (urls.append(url), (b'{"data": {}}', {}))[1]
        host._graphql("query", {})
        self.assertEqual(urls, ["https://git.acme.example/api/graphql"])

    def test_tracker_issue_urls_on_ghe_cloud(self):
        t = GitHubTracker(config({**GH_TRACKER_CFG, "server": "acme.ghe.com"}), FakeHttp("https://api.acme.ghe.com"))
        self.assertEqual(t.parse_key("https://acme.ghe.com/alex/shop-api/issues/12"), "GH-12")
        with self.assertRaises(ValueError):
            t.parse_key("https://acme.ghe.com/other/repo/issues/12")


class BitbucketHostTest(unittest.TestCase):
    def setUp(self):
        self.http = FakeHttp(BB_BASE)
        self.host = BitbucketHost(config(GH_TRACKER_CFG, BB_CFG), self.http)

    def test_repo_slug(self):
        for url in ("git@bitbucket.org:team/shop-api.git", "https://alex@bitbucket.org/team/shop-api.git",
                    "https://bitbucket.org/team/shop-api", "ssh://git@bitbucket.org/team/shop-api.git"):
            self.assertEqual(self.host.repo_slug(url), "team/shop-api", url)
        with self.assertRaises(ValueError):
            self.host.repo_slug("git@github.com:team/shop-api.git")

    def test_open_pr_wins_over_newer_merged_across_pages(self):
        self.http.route("GET", "repositories/team/shop/pullrequests", {"values": [bb_pr(2, "OPEN", approved=True)]},
                        query={"page": "2"})
        self.http.route("GET", "repositories/team/shop/pullrequests",
                        {"values": [bb_pr(3, "MERGED")], "next": f"{BB_BASE}/repositories/team/shop/pullrequests?page=2"})
        pr = self.host.pr_for_branch("team/shop", "feat")
        self.assertEqual((pr.id, pr.state, pr.approved, pr.source_sha, pr.merge_sha), (2, "OPEN", True, "src2", ""))
        query = self.http.calls[0][2]
        self.assertEqual(query["q"], 'source.branch.name="feat"')
        self.assertEqual(query["state"], ["OPEN", "MERGED", "DECLINED", "SUPERSEDED"])
        self.assertIn("next", query["fields"].split(","))

    def test_merged_and_none(self):
        self.http.route("GET", "repositories/team/shop/pullrequests", {"values": [bb_pr(3, "MERGED", approved=True), bb_pr(1, "DECLINED")]})
        pr = self.host.pr_for_branch("team/shop", "feat")
        self.assertEqual((pr.id, pr.state, pr.approved, pr.merge_sha), (3, "MERGED", False, "m1"))
        self.http.routes.clear()
        self.http.route("GET", "repositories/team/shop/pullrequests", {"values": []})
        self.assertIsNone(self.host.pr_for_branch("team/shop", "feat"))

    def test_threads_nested_deleted_resolved_paged(self):
        page1 = [bb_comment(10, "2026-01-01T10", inline={"path": "src/a.py", "to": None, "from": 7}),
                 bb_comment(12, "2026-01-01T12", parent=11),           # reply to a reply: same thread as 10
                 bb_comment(20, "2026-01-02", resolution={"type": "comment_resolution"}),
                 bb_comment(30, "2026-01-03", deleted=True)]
        page2 = [bb_comment(11, "2026-01-01T11", parent=10),
                 bb_comment(13, "2026-01-01T13", parent=12, deleted=True),
                 bb_comment(31, "2026-01-03T01", parent=30),
                 bb_comment(40, "2026-01-04", inline={"path": "b.py", "to": 5, "outdated": True})]
        self.http.route("GET", "repositories/team/shop/pullrequests/7/comments", {"values": page2}, query={"page": "2"})
        self.http.route("GET", "repositories/team/shop/pullrequests/7/comments",
                        {"values": page1, "next": f"{BB_BASE}/repositories/team/shop/pullrequests/7/comments?page=2"})
        threads = self.host.threads("team/shop", 7)
        self.assertEqual([t.id for t in threads], [10, 20, 40])
        first = threads[0]
        self.assertEqual([c.id for c in first.comments], [10, 11, 12])
        self.assertEqual((first.path, first.line, first.resolved), ("src/a.py", 7, False))
        self.assertEqual(first.comments[1].author, "user11")
        self.assertEqual((threads[1].path, threads[1].line, threads[1].resolved), ("", 0, True))
        self.assertEqual((threads[2].line, threads[2].outdated), (5, True))

    def test_reply_resolve_comment(self):
        path = "repositories/team/shop/pullrequests/7/comments"
        self.http.route("POST", path, {}).route("POST", f"{path}/10/resolve", status=409)
        thread = Thread(10, "a.py", 3, False, False, (ThreadComment(10, "Sam", "t", "x"),))
        self.host.reply("team/shop", 7, thread, "done")
        self.host.resolve("team/shop", 7, thread)
        self.host.comment("team/shop", 7, "inline", "a.py", 4)
        self.host.comment("team/shop", 7, "general")
        self.assertEqual(self.http.posted(path), [
            {"content": {"raw": "done"}, "parent": {"id": 10}},
            {"content": {"raw": "inline"}, "inline": {"path": "a.py", "to": 4}},
            {"content": {"raw": "general"}}])

    def test_pipeline_logs_and_rerun(self):
        run = {"uuid": "{p-1}", "build_number": 698, "state": {"name": "COMPLETED", "result": {"name": "FAILED"}},
               "target": {"ref_name": "feat", "commit": {"hash": "abc"}}}
        self.http.route("GET", "repositories/team/shop/pipelines/", {"values": [run]}, query={"target.branch": "feat", "sort": "-created_on"})
        p = self.host.pipeline("team/shop", "feat")
        self.assertEqual((p.id, p.number, p.state, p.result, p.sha), ("{p-1}", "698", "COMPLETED", "FAILED", "abc"))
        self.assertEqual(p.url, "https://bitbucket.org/team/shop/pipelines/results/698")

        steps = "repositories/team/shop/pipelines/%7Bp-1%7D/steps/"
        self.http.route("GET", steps, {"values": [
            {"uuid": "{s-1}", "name": "Build", "state": {"result": {"name": "FAILED"}}},
            {"uuid": "{s-2}", "name": "Lint", "state": {"result": {"name": "SUCCESSFUL"}}},
            {"uuid": "{s-3}", "name": "Deploy", "state": {"name": "PENDING"}}]})
        self.http.route("GET", steps + "%7Bs-1%7D/log", "boom")
        self.assertEqual(self.host.pipeline_logs("team/shop", p), {"Build": "boom"})

        self.http.route("GET", "repositories/team/shop/pipelines/%7Bp-1%7D", run)
        self.http.route("POST", "repositories/team/shop/pipelines/", {"build_number": 699})
        self.assertEqual(self.host.rerun("team/shop", p), "started pipeline #699 on feat")
        self.assertEqual(self.http.posted("repositories/team/shop/pipelines/"),
                         [{"target": {"type": "pipeline_ref_target", "ref_type": "branch", "ref_name": "feat"}}])

    def test_running_pipeline_has_no_result(self):
        run = {"uuid": "{p-2}", "build_number": 7, "state": {"name": "IN_PROGRESS", "stage": {"name": "RUNNING"}},
               "target": {"commit": {"hash": "abc"}}}
        self.http.route("GET", "repositories/team/shop/pipelines/", {"values": [run]})
        p = self.host.pipeline("team/shop", "feat")
        self.assertEqual((p.state, p.result), ("RUNNING", ""))


class HttpTest(unittest.TestCase):
    def test_redirect_to_other_host_drops_authorization(self):
        handler = _DropAuthOnRedirect()
        req = urllib.request.Request("https://api.github.com/repos/a/b/actions/jobs/1/logs", headers={"Authorization": "Bearer t"})
        same = handler.redirect_request(req, None, 302, "Found", {}, "https://api.github.com/other")
        other = handler.redirect_request(req, None, 302, "Found", {}, "https://blob.example.net/log?sig=1")
        self.assertEqual(same.get_header("Authorization"), "Bearer t")
        self.assertIsNone(other.get_header("Authorization"))

    def test_refuses_endless_paging(self):
        http = FakeHttp(BB_BASE).route("GET", "x", {"values": [1], "next": f"{BB_BASE}/x"})
        with self.assertRaises(ApiError):
            http.get_pages("x", max_pages=3)


if __name__ == "__main__":
    unittest.main()
