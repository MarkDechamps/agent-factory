"""factory.toml → typed config. Stdlib only."""
from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


class ConfigError(Exception):
    pass


def expand(path: str) -> str:
    return os.path.expandvars(os.path.expanduser(path)) if path else path


@dataclass(frozen=True)
class Owner:
    name: str
    display_names: tuple[str, ...]
    email: str


@dataclass(frozen=True)
class Tracker:
    type: str
    repo: str = ""
    key_prefix: str = ""
    url: str = ""
    project: str = ""
    email: str = ""
    token_file: str = ""
    done_statuses: tuple[str, ...] = ()
    dropped_statuses: tuple[str, ...] = ()
    write: str = "manual"
    server: str = "github.com"   # github: github.com, <name>.ghe.com (Enterprise Cloud with data residency) or a GHE Server host


@dataclass(frozen=True)
class Host:
    type: str
    workspace: str = ""
    email: str = ""
    token_file: str = ""
    bots: tuple[str, ...] = ()
    server: str = "github.com"   # github: see Tracker.server


@dataclass(frozen=True)
class Repo:
    name: str
    clone_url: str
    default_branch: str = "main"
    route: tuple[str, ...] = ()
    env: dict[str, str] = field(default_factory=dict)
    prelude: str = ""
    test: str = ""
    suite: str = ""
    format_check: str = ""
    acceptance: str = ""          # runs the ticket's acceptance tests; {classes} = comma-separated class names, {files} = paths
    needs_docker: bool = False
    copy_files: tuple[str, ...] = ()
    reviewer: str = ""
    rules: tuple[str, ...] = ("CLAUDE.md",)
    deployed: str = ""            # prints the commit sha running in prod; exit != 0 = prod unreachable; "" = no prod check
    deploy_ref: str = ""          # branch whose head should end up in prod; "" = default_branch
    deploy_minutes: int = 30      # how long prod may lag a new deploy_ref head before it is a problem
    push_default: bool = False    # Claude may push stamped commits to default_branch (finished tickets merge into it)

    @property
    def prod_ref(self) -> str:
        return self.deploy_ref or self.default_branch

    def shell(self, command: str) -> str:
        """Command with the repo's prelude, for bash -c."""
        return f"{self.prelude} && {command}" if self.prelude else command

    def environ(self) -> dict[str, str]:
        env = dict(os.environ)
        env.update({k: expand(v) for k, v in self.env.items()})
        return env


@dataclass(frozen=True)
class Review:
    full_model: str = "opus"
    delta_model: str = "sonnet"
    repeat_full_model: str = "sonnet"
    delta_max_lines: int = 400
    max_rounds: int = 3
    budget_usd: float = 4.0


@dataclass(frozen=True)
class Babysitter:
    interval_seconds: int = 180
    max_workers: int = 2
    model: str = "sonnet"
    cheap_model: str = "haiku"
    job_budget_usd: float = 3.0
    daily_budget_usd: float = 20.0
    idle_minutes: int = 30
    sync_hours: int = 24
    resume: bool = False


@dataclass(frozen=True)
class Runner:
    budget_usd: float = 15.0      # all headless runs of one `factory ticket run` together
    max_steps: int = 20           # implement runs before the runner stops and asks


@dataclass(frozen=True)
class Acceptance:
    enabled: bool = False
    max_seconds: int = 60         # wall time of one ticket's acceptance run, build tool start-up included
    style: str = "project/acceptance.md"   # how this project writes acceptance tests (tier, base class, what to mock)


@dataclass(frozen=True)
class Config:
    root: Path
    owner: Owner
    tracker: Tracker
    host: Host
    repos: tuple[Repo, ...]
    review: Review
    babysitter: Babysitter
    runner: Runner = Runner()
    acceptance: Acceptance = Acceptance()

    def repo(self, name: str) -> Repo:
        for r in self.repos:
            if r.name == name:
                return r
        raise ConfigError(f"no repo '{name}' in factory.toml (known: {', '.join(r.name for r in self.repos)})")

    # paths
    @property
    def tickets_dir(self) -> Path:
        return self.root / "tickets"

    @property
    def notes_dir(self) -> Path:
        return self.root / "notes"

    @property
    def state_dir(self) -> Path:
        return self.root / ".factory"


def _tuple(d: dict, key: str) -> tuple:
    v = d.get(key, ())
    return tuple(v) if isinstance(v, list) else ((v,) if v else ())


def _section(cls, raw: dict, name: str, tuples: tuple[str, ...] = ()):
    known = set(cls.__dataclass_fields__)
    unknown = set(raw) - known
    if unknown:
        raise ConfigError(f"[{name}]: unknown key(s) {', '.join(sorted(unknown))}")
    values = dict(raw)
    for t in tuples:
        if t in values:
            values[t] = _tuple(values, t)
    try:
        return cls(**values)
    except TypeError as e:
        raise ConfigError(f"[{name}]: {e}") from None


def parse(raw: dict, root: Path = ROOT) -> Config:
    for required in ("owner", "tracker", "host", "repos"):
        if required not in raw:
            raise ConfigError(f"factory.toml: missing [{required}]")
    tracker = _section(Tracker, raw["tracker"], "tracker", ("done_statuses", "dropped_statuses"))
    host = _section(Host, raw["host"], "host", ("bots",))
    if tracker.type not in ("github", "jira"):
        raise ConfigError(f"[tracker] type must be github or jira, not '{tracker.type}'")
    if host.type not in ("github", "bitbucket"):
        raise ConfigError(f"[host] type must be github or bitbucket, not '{host.type}'")
    if tracker.write not in ("manual", "auto"):
        raise ConfigError("[tracker] write must be manual or auto")
    repos = tuple(_section(Repo, r, f"repos.{i}", ("route", "copy_files", "rules")) for i, r in enumerate(raw["repos"]))
    if not repos:
        raise ConfigError("factory.toml: at least one [[repos]] block is needed")
    names = [r.name for r in repos]
    if len(set(names)) != len(names):
        raise ConfigError("factory.toml: repo names must be unique")
    return Config(
        root=root,
        owner=_section(Owner, raw["owner"], "owner", ("display_names",)),
        tracker=tracker,
        host=host,
        repos=repos,
        review=_section(Review, raw.get("review", {}), "review"),
        babysitter=_section(Babysitter, raw.get("babysitter", {}), "babysitter"),
        runner=_section(Runner, raw.get("runner", {}), "runner"),
        acceptance=_section(Acceptance, raw.get("acceptance", {}), "acceptance"),
    )


def load(root: Path = ROOT) -> Config:
    path = root / "factory.toml"
    if not path.exists():
        raise ConfigError(f"{path} missing: run setup (see CLAUDE.md, First start)")
    with path.open("rb") as f:
        try:
            raw = tomllib.load(f)
        except tomllib.TOMLDecodeError as e:
            raise ConfigError(f"{path}: {e}") from None
    return parse(raw, root)
