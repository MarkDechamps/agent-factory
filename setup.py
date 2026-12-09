#!/usr/bin/env python3
"""First-start setup of the agent factory. Claude runs it (CLAUDE.md, First start); rerunning is safe.

Without factory.toml: writes one from the options (edit it afterwards for anything the options do not cover).
With factory.toml: leaves it alone and only checks. Then prints one OK / WARN / FAIL line per check, with a hint.
Never prints a secret: tokens stay in their files.

  python3 setup.py --tracker github --host github --owner-name Alex --email alex@example.com \\
      --tracker-repo alex/shop-api --repo name=shop-api,url=git@github.com:alex/shop-api.git,branch=main,suite='./gradlew build'
  python3 setup.py --tracker jira --jira-url https://example.atlassian.net --jira-project SHOP \\
      --jira-token-file ~/.jira.token --host bitbucket --bb-workspace example --bb-token-file ~/.bitbucket.token ...
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

if sys.version_info < (3, 11):
    sys.exit("setup: Python 3.11 or newer is needed (tomllib)")

from factory.config import ConfigError, expand, load  # noqa: E402
from factory import deploy, toolchain  # noqa: E402
from factory.util import github_server  # noqa: E402

CERTS_HINT = "docker/certs/ (Docker) or the system CA store"
REPO_KEYS = {"name": "name", "url": "clone_url", "branch": "default_branch", "suite": "suite", "test": "test",
             "format": "format_check", "route": "route", "prelude": "prelude", "docker": "needs_docker"}


def q(value) -> str:
    return json.dumps(value, ensure_ascii=False)


def git_value(key: str) -> str:
    r = subprocess.run(["git", "config", "--global", key], capture_output=True, text=True)
    return r.stdout.strip()


def unquote(value: str) -> str:
    """Strip one pair of matching surrounding quotes: a quoted --repo arg keeps suite='..' quotes literally."""
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
        return value[1:-1]
    return value


def parse_repo(spec: str) -> dict:
    out: dict = {}
    for part in spec.split(","):
        k, _, v = part.partition("=")
        v = unquote(v)
        if k not in REPO_KEYS:
            raise SystemExit(f"setup: --repo: unknown key {k!r} (known: {', '.join(REPO_KEYS)})")
        field = REPO_KEYS[k]
        out[field] = [r.strip() for r in v.split("|")] if field == "route" else (v.lower() in ("1", "true", "yes") if field == "needs_docker" else v)
    if "name" not in out or "clone_url" not in out:
        raise SystemExit("setup: --repo needs at least name=...,url=...")
    return out


def url_host(url: str) -> str:
    """Host of a clone URL: git@h:o/r.git, ssh://git@h/o/r, https://[user@]h/o/r."""
    m = re.match(r"^(?:[a-z+]+://)?(?:[^@/]+@)?([^:/]+)", url.strip())
    return m.group(1).lower() if m else ""


def default_github_server(a: argparse.Namespace) -> str:
    """--github-server, else $GH_HOST, else the host of the first clone URL."""
    if a.github_server:
        return github_server(a.github_server)
    if os.environ.get("GH_HOST"):
        return github_server(os.environ["GH_HOST"])
    hosts = [url_host(parse_repo(spec)["clone_url"]) for spec in a.repo]
    return hosts[0] if hosts and hosts[0] else "github.com"


def add_toolchains(repos: list[dict]) -> None:
    """Install each repo's JDK/Node/Maven under ~/.toolchains and source it in the repo's prelude."""
    for r in repos:
        try:
            with tempfile.TemporaryDirectory() as tmp:
                src = toolchain.shallow_clone(r["clone_url"], r.get("default_branch", "main"), Path(tmp) / r["name"])
                needed = toolchain.setup_repo(r["name"], src)
        except Exception as e:  # no clone access or no download yet: the checks report it later
            print(f"setup: {r['name']}: toolchain not installed now ({type(e).__name__}: {str(e)[:160]})")
            continue
        if needed:
            line = toolchain.prelude_line(r["name"])
            r["prelude"] = f"{line} && {r['prelude']}" if r.get("prelude") else line
            print(f"setup: {r['name']}: installed {', '.join(f'{t} {v}' for t, v in needed.items())}")


def toml_text(a: argparse.Namespace) -> str:
    name = a.owner_name or git_value("user.name").split(" ")[0]
    display = a.display_name or [git_value("user.name")]
    email = a.email or git_value("user.email")
    server = default_github_server(a)
    repos = [parse_repo(spec) for spec in a.repo]
    add_toolchains(repos)
    lines = ["# Written by setup.py; edit freely. Reference: factory.example.toml", "",
             "[owner]", f"name = {q(name)}", f"display_names = {q(display)}", f"email = {q(email)}", "",
             "[tracker]", f"type = {q(a.tracker)}"]
    if a.tracker == "github":
        lines += [f"server = {q(server)}", f"repo = {q(a.tracker_repo)}", f"key_prefix = {q(a.key_prefix)}",
                  f"token_file = {q(a.gh_token_file)}"]
    else:
        lines += [f"url = {q(a.jira_url)}", f"project = {q(a.jira_project)}", f"email = {q(a.jira_email or email)}",
                  f"token_file = {q(a.jira_token_file)}", 'write = "manual"']
    lines += ["", "[host]", f"type = {q(a.host)}"]
    if a.host == "github":
        lines += [f"server = {q(server)}", f"token_file = {q(a.gh_token_file)}"]
    else:
        lines += [f"workspace = {q(a.bb_workspace)}", f"email = {q(a.bb_email or email)}",
                  f"token_file = {q(a.bb_token_file)}"]
    lines += ["bots = []"]
    for r in repos:
        lines += ["", "[[repos]]"] + [f"{k} = {q(v)}" for k, v in r.items()]
    lines += [""]
    return "\n".join(lines)


class Checks:
    def __init__(self):
        self.failed = False

    def line(self, level: str, what: str, hint: str = "") -> None:
        print(f"{level:<5} {what}" + (f"  → {hint}" if hint and level != "OK" else ""))
        if level == "FAIL":
            self.failed = True

    def check(self, what: str, fn, hint: str, level_on_fail: str = "FAIL") -> object:
        try:
            result = fn()
        except Exception as e:  # each check reports its own failure; setup goes on with the next
            if "CERTIFICATE_VERIFY_FAILED" in str(e):
                hint = (f"a proxy or firewall replaces TLS certificates: put its CA certificate (.crt) in {CERTS_HINT} "
                        "and restart")
            self.line(level_on_fail, what, f"{hint} ({type(e).__name__}: {str(e)[:160]})")
            return None
        if result is False:
            self.line(level_on_fail, what, hint)
            return None
        self.line("OK", what + (f": {result}" if isinstance(result, str) and result else ""))
        return result


def git_version_ok() -> str:
    out = subprocess.run(["git", "--version"], capture_output=True, text=True).stdout.split()[-1]
    major, minor = (int(x) for x in out.split(".")[:2])
    return out if (major, minor) >= (2, 38) else False


def run_checks() -> int:
    c = Checks()
    print()
    c.check("python ≥ 3.11", lambda: sys.version.split()[0], "")
    c.check("git ≥ 2.38 (merge-tree)", git_version_ok, "upgrade git: the conflict check needs `git merge-tree --write-tree`")
    c.check("claude CLI", lambda: bool(shutil.which("claude")), "install Claude Code")
    try:
        cfg = load(ROOT)
    except ConfigError as e:
        c.line("FAIL", "factory.toml", str(e))
        return 1
    c.line("OK", "factory.toml parses")
    servers = {github_server(s.server) for s in (cfg.tracker, cfg.host) if s.type == "github" and not s.token_file}
    for server in sorted(servers):
        c.check(f"gh CLI logged in to {server}", lambda server=server: subprocess.run(
            ["gh", "auth", "status", "--hostname", server], capture_output=True).returncode == 0,
            f"run `gh auth login --hostname {server}` (or set token_file in factory.toml)")
    for f in filter(None, {cfg.tracker.token_file, cfg.host.token_file}):
        p = Path(expand(f))
        if c.check(f"token file {p}", lambda p=p: p.is_file() and p.stat().st_size > 0,
                   f"create {p} with an editor, put the API token in it, chmod 600"):
            p.chmod(0o600)
    from factory.host import make as make_host
    from factory.tracker import make as make_tracker
    c.check(f"tracker login ({cfg.tracker.type})", lambda: make_tracker(cfg).check(),
            "check url/project/repo, email and the token's scopes in factory.toml")
    host = make_host(cfg)
    for r in cfg.repos:
        c.check(f"{r.name}: clone access", lambda r=r: subprocess.run(
            ["git", "ls-remote", r.clone_url, "HEAD"], capture_output=True, timeout=60).returncode == 0,
            "add your ssh key to the code host, or fix clone_url")
        c.check(f"{r.name}: host API", lambda r=r: host.check(host.repo_slug(r.clone_url)),
                "the token needs PR read/write and CI read/write on this repo")
        for k, v in r.env.items():
            c.check(f"{r.name}: {k}={v}", lambda v=v: Path(expand(v)).exists(), "fix the path in [[repos]] env")
        tc = toolchain.prelude_path(r.name)
        if not tc.exists():
            c.line("WARN", f"{r.name}: toolchain not checked", f"run `bin/factory toolchain {r.name}` once clone access works")
        elif tc.read_text().count("export") and toolchain.prelude_line(r.name) not in r.prelude:
            c.line("WARN", f"{r.name}: toolchain not used",
                   f'add `{toolchain.prelude_line(r.name)} && ` in front of prelude in [[repos]] {r.name}')
        if r.prelude:
            c.check(f"{r.name}: prelude", lambda r=r: subprocess.run(["bash", "-c", r.prelude], capture_output=True,
                                                                      timeout=60).returncode == 0,
                    "the prelude command fails; fix it in factory.toml", "WARN")
        for spec in r.copy_files:
            src = Path(expand(spec.split(":", 1)[0]))
            c.check(f"{r.name}: secret file {src}", lambda src=src: src.is_file(),
                    "get this file from a teammate (it is not in git)")
        try:
            for level, what, hint in deploy.setup_lines(r):
                c.line(level, what, hint)
        except (OSError, subprocess.SubprocessError) as e:
            c.line("WARN", f"{r.name}: prod check not run", f"{type(e).__name__}: {str(e)[:160]}")
        if not r.suite:
            c.line("WARN", f"{r.name}: no suite command", "without it nothing can be pushed by Claude")
        if r.needs_docker:
            c.check(f"{r.name}: Docker", lambda: subprocess.run(["docker", "info"], capture_output=True,
                                                                 timeout=30).returncode == 0,
                    "start Docker (only needed while implementing)", "WARN")
    write_local_settings()
    print()
    print("setup: done" if not c.failed else "setup: fix the FAIL lines and run setup.py again")
    return 1 if c.failed else 0


def write_local_settings() -> None:
    """Allow the absolute bin/factory path (what agents call) without a prompt. settings.local.json is per machine."""
    path = ROOT / ".claude" / "settings.local.json"
    data = json.loads(path.read_text()) if path.exists() else {}
    allow = data.setdefault("permissions", {}).setdefault("allow", [])
    rule = f"Bash({ROOT}/bin/factory *)"
    if rule not in allow:
        allow.append(rule)
        path.write_text(json.dumps(data, indent=2) + "\n")


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--tracker", choices=["github", "jira"])
    p.add_argument("--host", choices=["github", "bitbucket"])
    p.add_argument("--owner-name")
    p.add_argument("--display-name", action="append", help="how the code host shows you (repeatable)")
    p.add_argument("--email")
    p.add_argument("--tracker-repo", default="", help="github tracker: owner/name of the issues repo")
    p.add_argument("--key-prefix", default="GH")
    p.add_argument("--gh-token-file", default="", help="empty = gh CLI login")
    p.add_argument("--github-server", default="",
                   help="github.com, <name>.ghe.com or a GHE Server host; default $GH_HOST, else the first clone URL's host")
    p.add_argument("--jira-url", default="")
    p.add_argument("--jira-project", default="")
    p.add_argument("--jira-email", default="")
    p.add_argument("--jira-token-file", default="~/.jira.token")
    p.add_argument("--bb-workspace", default="")
    p.add_argument("--bb-email", default="")
    p.add_argument("--bb-token-file", default="~/.bitbucket.token")
    p.add_argument("--repo", action="append", default=[],
                   help="name=..,url=..,branch=main,suite='..',test='..',format='..',route='[BE]|backend',docker=1")
    a = p.parse_args()
    toml = ROOT / "factory.toml"
    if not toml.exists():
        if not (a.tracker and a.host and a.repo):
            p.error("no factory.toml yet: --tracker, --host and at least one --repo are needed")
        old = os.umask(0o077)
        try:
            toml.write_text(toml_text(a))
        finally:
            os.umask(old)
        print(f"setup: wrote {toml}")
    elif a.tracker or a.host or a.repo:
        print(f"setup: {toml} exists, options ignored: edit it to change the config")
    (ROOT / "tickets").mkdir(exist_ok=True)
    (ROOT / "notes").mkdir(exist_ok=True)
    return run_checks()


if __name__ == "__main__":
    sys.exit(main())
