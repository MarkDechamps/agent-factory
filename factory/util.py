"""Small shared helpers: subprocess, git, HTTP with token files, atomic JSON with flock, ticket keys."""
from __future__ import annotations

import base64
import fcntl
import json
import os
import subprocess
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from contextlib import contextmanager
from pathlib import Path
from typing import IO, Any, Iterator

from .config import expand


class ApiError(Exception):
    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


# ---------- processes and git

def run(args: list[str], cwd: str | Path | None = None, check: bool = True, timeout: int = 120,
        env: dict | None = None, input: str | None = None) -> subprocess.CompletedProcess:
    r = subprocess.run(args, cwd=cwd, capture_output=True, text=True, timeout=timeout, env=env, input=input)
    if check and r.returncode != 0:
        raise subprocess.CalledProcessError(r.returncode, args, r.stdout, r.stderr)
    return r


def git(repo: str | Path, *args: str, check: bool = True, timeout: int = 120) -> str:
    return run(["git", "-C", str(repo), *args], check=check, timeout=timeout).stdout.strip()


def git_ok(repo: str | Path, *args: str, timeout: int = 120) -> bool:
    return run(["git", "-C", str(repo), *args], check=False, timeout=timeout).returncode == 0


def git_common_dir(repo: str | Path) -> Path:
    return Path(git(repo, "rev-parse", "--path-format=absolute", "--git-common-dir"))


def git_path(repo: str | Path, name: str) -> Path:
    """Absolute path of a file in the git dir (e.g. MERGE_HEAD), also for worktrees."""
    return Path(git(repo, "rev-parse", "--path-format=absolute", "--git-path", name))


def merge_in_progress(repo: str | Path) -> bool:
    return git_path(repo, "MERGE_HEAD").exists()


def is_dirty(repo: str | Path) -> bool:
    return bool(git(repo, "status", "--porcelain", "--untracked-files=no"))


def current_branch(repo: str | Path) -> str:
    return git(repo, "rev-parse", "--abbrev-ref", "HEAD")


def env_without_claude() -> dict:
    """The environment without the Claude session markers: what the factory starts detached (the babysitter, its
    workers, the phase runner, jobs) is no Claude session, even when a hook or a session started it."""
    return {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDECODE", "CLAUDE_CODE_"))}


# ---------- secrets and HTTP

def read_token(token_file: str) -> str:
    path = Path(expand(token_file))
    try:
        token = path.read_text().strip()
    except OSError as e:
        raise ApiError(f"token file {path} not readable: {e.strerror}") from None
    if not token:
        raise ApiError(f"token file {path} is empty")
    return token


def gh_token(server: str = "github.com") -> str:
    r = run(["gh", "auth", "token", "--hostname", server], check=False, timeout=20)
    if r.returncode != 0 or not r.stdout.strip():
        raise ApiError(f"no GitHub token for {server}: run `gh auth login --hostname {server}`, "
                       "or set token_file in factory.toml")
    return r.stdout.strip()


def basic_auth(user: str, token: str) -> str:
    return "Basic " + base64.b64encode(f"{user}:{token}".encode()).decode()


def github_server(server: str) -> str:
    """Bare host name of a GitHub server as written in factory.toml ("https://x.ghe.com/" → "x.ghe.com")."""
    return server.strip().lower().removeprefix("https://").removeprefix("http://").strip("/") or "github.com"


def github_api(server: str) -> tuple[str, str]:
    """(REST base, GraphQL URL) of a GitHub server.

    github.com (also Enterprise Cloud without data residency) → api.github.com; Enterprise Cloud with data residency
    (<name>.ghe.com) → api.<name>.ghe.com; anything else is an Enterprise Server → <host>/api/v3 and <host>/api/graphql.
    """
    host = github_server(server)
    if host == "github.com":
        return "https://api.github.com", "https://api.github.com/graphql"
    if host.endswith(".ghe.com"):
        return f"https://api.{host}", f"https://api.{host}/graphql"
    return f"https://{host}/api/v3", f"https://{host}/api/graphql"


def github_http(token_file: str, server: str = "github.com") -> "Http":
    """GitHub REST client for the server; token from token_file, else the gh CLI login for that host."""
    token = read_token(token_file) if token_file else gh_token(github_server(server))
    return Http(github_api(server)[0], f"Bearer {token}",
                {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"})


class _DropAuthOnRedirect(urllib.request.HTTPRedirectHandler):
    """Follows redirects, but never sends the Authorization header to another host (signed log/blob URLs)."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is not None and urllib.parse.urlsplit(newurl).hostname != urllib.parse.urlsplit(req.full_url).hostname:
            new.remove_header("Authorization")
        return new


_OPENER = urllib.request.build_opener(_DropAuthOnRedirect)


def _next_link(link_header: str) -> str | None:
    """URL of rel="next" in an RFC 8288 Link header (GitHub pagination)."""
    for part in link_header.split(","):
        url, _, rels = part.partition(";")
        if 'rel="next"' in rels:
            return url.strip().strip("<>")
    return None


class Http:
    """JSON over HTTPS. The token lives only in the Authorization header: never in argv, URLs or logs."""

    def __init__(self, base_url: str, auth_header: str, extra_headers: dict | None = None, timeout: int = 30):
        self.base = base_url.rstrip("/")
        self.headers = {"Authorization": auth_header, "Accept": "application/json", **(extra_headers or {})}
        self.timeout = timeout

    def url(self, path: str, params: dict | None = None) -> str:
        url = path if path.startswith("https://") else f"{self.base}/{path.lstrip('/')}"
        if params:
            url += ("&" if "?" in url else "?") + urllib.parse.urlencode(params, doseq=True)
        return url

    def _open(self, method: str, url: str, body: Any = None, accept: str | None = None) -> tuple[bytes, dict[str, str]]:
        """One HTTP exchange → (payload, headers with lower-case names). Raises ApiError. Tests override this."""
        data = json.dumps(body).encode() if body is not None else None
        headers = dict(self.headers)
        if accept:
            headers["Accept"] = accept
        if data is not None:
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, method=method, headers=headers)
        where = f"{method} {urllib.parse.urlsplit(url).path}"
        try:
            with _OPENER.open(req, timeout=self.timeout) as resp:
                return resp.read(), {k.lower(): v for k, v in resp.headers.items()}
        except urllib.error.HTTPError as e:
            detail = e.read()[:300].decode(errors="replace")
            raise ApiError(f"{where}: HTTP {e.code} {detail}", e.code) from None
        except (urllib.error.URLError, TimeoutError) as e:
            raise ApiError(f"{where}: {getattr(e, 'reason', e)}") from None

    def request(self, method: str, path: str, params: dict | None = None, body: Any = None,
                raw: bool = False, accept: str | None = None) -> Any:
        payload, _ = self._open(method, self.url(path, params), body, accept)
        if raw:
            return payload.decode(errors="replace")
        return json.loads(payload) if payload.strip() else None

    def get(self, path: str, params: dict | None = None, raw: bool = False, accept: str | None = None) -> Any:
        return self.request("GET", path, params, raw=raw, accept=accept)

    def post(self, path: str, body: Any = None, params: dict | None = None) -> Any:
        return self.request("POST", path, params, body if body is not None else {})

    def get_pages(self, path: str, params: dict | None = None, key: str = "values", max_pages: int = 50) -> list:
        """Every item of a paged GET. Items: the body when it is a list, else body[key]. Next page: the Link
        rel="next" header (GitHub) or a 'next' URL in the body (Bitbucket)."""
        items: list = []
        url: str | None = self.url(path, params)
        for _ in range(max_pages):
            payload, headers = self._open("GET", url)
            data = json.loads(payload) if payload.strip() else None
            items.extend(data if isinstance(data, list) else (data or {}).get(key) or [])
            url = _next_link(headers.get("link", "")) or (data.get("next") if isinstance(data, dict) else None)
            if not url:
                return items
        raise ApiError(f"GET {urllib.parse.urlsplit(self.url(path)).path}: more than {max_pages} pages, not reading on")


# ---------- files

def write_atomic(path: Path, text: str, mode: int | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(text)
        if mode is not None:
            os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        os.unlink(tmp)
        raise


def read_json(path: Path, default: Any) -> Any:
    try:
        text = path.read_text()
    except FileNotFoundError:
        return default
    return json.loads(text) if text.strip() else default


def write_json(path: Path, value: Any) -> None:
    write_atomic(path, json.dumps(value, indent=2, ensure_ascii=False) + "\n")


@contextmanager
def locked(path: Path, blocking: bool = True) -> Iterator[bool]:
    """flock on <path>.lock. Yields False (without the lock) when non-blocking and someone else holds it."""
    lock = path.with_name(path.name + ".lock")
    lock.parent.mkdir(parents=True, exist_ok=True)
    with lock.open("a") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))
        except BlockingIOError:
            yield False
            return
        try:
            yield True
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def hold_lock(path: Path) -> IO | None:
    """Take the flock on <path>.lock and keep it: the open file, None when someone else holds it. The lock lasts
    while any process holds that open file (it may be handed to a child with pass_fds); close it to release."""
    lock = path.with_name(path.name + ".lock")
    lock.parent.mkdir(parents=True, exist_ok=True)
    f = lock.open("a")
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        f.close()
        return None
    return f


def is_locked(path: Path) -> bool:
    """True when another process holds the flock on <path>.lock. Creates nothing: no lock file, nobody holds it (a
    check must not bring back a notes dir that was just archived)."""
    if not path.with_name(path.name + ".lock").exists():
        return False
    with locked(path, blocking=False) as got:
        return not got


@contextmanager
def json_update(path: Path) -> Iterator[dict]:
    """Read-modify-write a JSON object under flock; written atomically on exit."""
    with locked(path):
        data = read_json(path, {})
        yield data
        write_json(path, data)


def append_jsonl(path: Path, record: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with locked(path), path.open("a") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")


def read_jsonl(path: Path) -> list[dict]:
    try:
        return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
    except FileNotFoundError:
        return []
