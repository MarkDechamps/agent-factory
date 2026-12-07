"""Toolchains without root: detect what a repo builds with, install it under ~/.toolchains, write a prelude script.

For machines where nothing may be installed system-wide (the Docker image, a locked laptop). Detects Java (Gradle
toolchain, sourceCompatibility, Maven release, .java-version, .sdkmanrc, .tool-versions), Node (.nvmrc, .node-version,
package.json engines, .tool-versions) and Maven (pom.xml without mvnw). Downloads are checksum-verified: Temurin from
the Adoptium API, Node from nodejs.org, Maven from Maven Central. The prelude ~/.toolchains/<repo>.sh sets JAVA_HOME
and PATH; a repo's `prelude` sources it.

  factory toolchain <repo> [--dir D]   detect (in D, else a shallow clone of the default branch) and install
"""
from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
from pathlib import Path
from typing import Callable

HOME = Path(os.environ.get("FACTORY_TOOLCHAINS", Path.home() / ".toolchains"))

_GRADLE = ("build.gradle", "build.gradle.kts")
_GRADLE_JAVA = (re.compile(r"JavaLanguageVersion\.of\(\s*[\"']?(\d+)"),
                re.compile(r"(?:source|target)Compatibility\s*=\s*(?:JavaVersion\.VERSION_(?:1_)?|[\"']?)(\d+)"),
                re.compile(r"jvmToolchain\(\s*(\d+)"))
_POM_JAVA = re.compile(r"<(?:maven\.compiler\.release|maven\.compiler\.source|java\.version|release)>\s*(?:1\.)?(\d+)\s*<")


# ---------- detection

def _read(path: Path) -> str:
    try:
        return path.read_text(errors="replace")
    except OSError:
        return ""


def _tool_versions(d: Path) -> dict[str, str]:
    out = {}
    for line in _read(d / ".tool-versions").splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[0] in ("java", "nodejs"):
            m = re.search(r"(\d+)", parts[1].split("-", 1)[-1] if parts[0] == "java" else parts[1])
            if m:
                out["java" if parts[0] == "java" else "node"] = m.group(1)
    return out


def _java(d: Path) -> str:
    for name in (".java-version",):
        m = re.match(r"\s*(?:1\.)?(\d+)", _read(d / name))
        if m:
            return m.group(1)
    m = re.search(r"^java\s*=\s*(\d+)", _read(d / ".sdkmanrc"), re.MULTILINE)
    if m:
        return m.group(1)
    for name in _GRADLE:
        text = _read(d / name)
        for rx in _GRADLE_JAVA:
            m = rx.search(text)
            if m:
                return m.group(1)
    m = _POM_JAVA.search(_read(d / "pom.xml"))
    return m.group(1) if m else ""


def _node(d: Path) -> str:
    for name in (".nvmrc", ".node-version"):
        m = re.match(r"\s*v?(\d+)", _read(d / name))
        if m:
            return m.group(1)
    try:
        engines = json.loads(_read(d / "package.json") or "{}").get("engines", {}).get("node", "")
    except json.JSONDecodeError:
        engines = ""
    m = re.search(r"(\d+)", engines)
    if m:
        return m.group(1)
    return "lts" if (d / "package.json").exists() else ""


def detect(d: Path) -> dict[str, str]:
    """{tool: major version} the repo in d needs; "lts" when Node is used without a pinned version."""
    found = _tool_versions(d)
    java = found.get("java") or _java(d)
    uses_jvm = java or (d / "pom.xml").exists() or any((d / n).exists() for n in _GRADLE)
    out = {}
    if uses_jvm:
        out["java"] = java or "21"
    if (d / "pom.xml").exists() and not (d / "mvnw").exists():
        out["maven"] = "3"
    node = found.get("node") or _node(d)
    if node:
        out["node"] = node
    return out


# ---------- downloads

def _get(url: str) -> bytes:
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "agent-factory"}), timeout=60) as r:
        return r.read()


def _arch() -> tuple[str, str]:
    """(Adoptium arch, Node arch)."""
    m = platform.machine().lower()
    return ("aarch64", "arm64") if m in ("aarch64", "arm64") else ("x64", "x64")


def _java_source(major: str) -> tuple[str, str, str]:
    arch = _arch()[0]
    assets = json.loads(_get(f"https://api.adoptium.net/v3/assets/latest/{major}/hotspot"
                             f"?architecture={arch}&image_type=jdk&os=linux&vendor=eclipse"))
    if not assets:
        raise RuntimeError(f"no Temurin JDK {major} for linux/{arch}")
    pkg = assets[0]["binary"]["package"]
    return pkg["link"], "sha256", pkg["checksum"]


def _node_source(major: str) -> tuple[str, str, str]:
    arch = _arch()[1]
    if major == "lts":
        index = json.loads(_get("https://nodejs.org/dist/index.json"))
        base = f"https://nodejs.org/dist/{next(r['version'] for r in index if r.get('lts'))}/"
    else:
        base = f"https://nodejs.org/dist/latest-v{major}.x/"
    for line in _get(base + "SHASUMS256.txt").decode().splitlines():
        digest, _, name = line.partition("  ")
        if name.endswith(f"-linux-{arch}.tar.xz"):
            return base + name, "sha256", digest
    raise RuntimeError(f"no Node {major} for linux/{arch}")


def _maven_source(major: str) -> tuple[str, str, str]:
    base = "https://repo.maven.apache.org/maven2/org/apache/maven/apache-maven/"
    versions = re.findall(r"<version>([^<]+)</version>", _get(base + "maven-metadata.xml").decode())
    stable = [v for v in versions if re.fullmatch(rf"{major}\.\d+\.\d+", v)]
    if not stable:
        raise RuntimeError(f"no Maven {major}.x release")
    v = max(stable, key=lambda s: tuple(int(x) for x in s.split(".")))
    url = f"{base}{v}/apache-maven-{v}-bin.tar.gz"
    return url, "sha512", _get(url + ".sha512").decode().split()[0]


SOURCES: dict[str, Callable[[str], tuple[str, str, str]]] = {
    "java": _java_source, "node": _node_source, "maven": _maven_source}


def _safe_extract(tar: tarfile.TarFile, into: Path) -> None:
    if hasattr(tarfile, "tar_filter"):   # Python 3.11.4+
        tar.extractall(into, filter="tar")
        return
    for m in tar.getmembers():           # Debian 12 ships 3.11.2: check paths ourselves
        if m.name.startswith("/") or ".." in Path(m.name).parts or m.isdev():
            raise RuntimeError(f"unsafe path in archive: {m.name}")
    tar.extractall(into)


def _unpack(data: bytes, target: Path) -> None:
    """Unpack an archive with one top folder into target (atomic: a half-done unpack never looks installed)."""
    tmp = Path(tempfile.mkdtemp(dir=target.parent, prefix=f".{target.name}-"))
    try:
        archive = tmp / "archive"
        archive.write_bytes(data)
        with tarfile.open(archive) as tar:
            _safe_extract(tar, tmp / "x")
        tops = list((tmp / "x").iterdir())
        if len(tops) != 1:
            raise RuntimeError(f"expected one top folder in the archive, found {len(tops)}")
        tops[0].rename(target)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def install(tool: str, version: str, home: Path = HOME, get: Callable[[str], bytes] = _get) -> Path:
    """Install tool `version` (a major, or "lts") under home unless there. Returns its folder."""
    target = home / f"{tool}-{version}"
    if target.is_dir():
        return target
    home.mkdir(parents=True, exist_ok=True)
    url, algo, expected = SOURCES[tool](version)
    data = get(url)
    actual = hashlib.new(algo, data).hexdigest()
    if actual != expected.lower():
        raise RuntimeError(f"{tool} {version}: checksum mismatch for {url}")
    _unpack(data, target)
    return target


# ---------- prelude

def prelude_path(repo: str, home: Path = HOME) -> Path:
    return home / f"{repo}.sh"


def prelude_line(repo: str) -> str:
    """What a repo's `prelude` must contain to get its toolchains."""
    return f"source ~/.toolchains/{repo}.sh"


def write_prelude(repo: str, installed: dict[str, Path], home: Path = HOME) -> Path:
    lines = ["# Written by `factory toolchain`; rerun it to change."]
    paths = []
    if "java" in installed:
        lines.append(f'export JAVA_HOME="{installed["java"]}"')
        paths.append("$JAVA_HOME/bin")
    for tool in ("maven", "node"):
        if tool in installed:
            paths.append(f"{installed[tool]}/bin")
    if paths:
        lines.append(f'export PATH="{":".join(paths)}:$PATH"')
    path = prelude_path(repo, home)
    home.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n")
    return path


def setup_repo(name: str, src: Path, home: Path = HOME, get: Callable[[str], bytes] = _get) -> dict[str, str]:
    """Detect in src, install what is missing, write the prelude. {tool: version}."""
    needed = detect(src)
    write_prelude(name, {tool: install(tool, v, home, get) for tool, v in needed.items()}, home)
    return needed


def shallow_clone(url: str, branch: str, into: Path) -> Path:
    subprocess.run(["git", "clone", "--quiet", "--depth", "1", "--branch", branch, url, str(into)],
                   check=True, capture_output=True, timeout=300)
    return into


def main(argv: list[str]) -> int:
    from .config import load
    if not argv or argv[0].startswith("-"):
        print(__doc__, file=sys.stderr)
        return 2
    cfg = load()
    repo = cfg.repo(argv[0])
    with tempfile.TemporaryDirectory() as tmp:
        src = Path(argv[argv.index("--dir") + 1]) if "--dir" in argv else \
            shallow_clone(repo.clone_url, repo.default_branch, Path(tmp) / repo.name)
        needed = setup_repo(repo.name, src)
    found = ", ".join(f"{t} {v}" for t, v in needed.items()) or "nothing to install"
    print(f"toolchain {repo.name}: {found}; prelude {prelude_path(repo.name)}")
    if needed and prelude_line(repo.name) not in repo.prelude:
        print(f"toolchain {repo.name}: add to [[repos]] {repo.name} in factory.toml: prelude = \"{prelude_line(repo.name)}\"")
    return 0
