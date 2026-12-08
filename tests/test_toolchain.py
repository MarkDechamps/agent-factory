"""Toolchain detection, verified installs and the prelude; setup's GitHub server detection."""
from __future__ import annotations

import argparse
import hashlib
import io
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import setup  # noqa: E402
from factory import toolchain  # noqa: E402


def repo(files: dict[str, str]) -> Path:
    d = Path(tempfile.mkdtemp(prefix="tc-repo-"))
    for name, text in files.items():
        (d / name).write_text(text)
    return d


def tarball(top: str) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        data = b"#!/bin/sh\necho ok\n"
        info = tarfile.TarInfo(f"{top}/bin/tool")
        info.size, info.mode = len(data), 0o755
        tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


class DetectTest(unittest.TestCase):
    def test_gradle_toolchain(self):
        d = repo({"build.gradle.kts": "java { toolchain { languageVersion.set(JavaLanguageVersion.of(17)) } }"})
        self.assertEqual(toolchain.detect(d), {"java": "17"})

    def test_gradle_compat_and_kotlin(self):
        self.assertEqual(toolchain.detect(repo({"build.gradle": "sourceCompatibility = JavaVersion.VERSION_11"})),
                         {"java": "11"})
        self.assertEqual(toolchain.detect(repo({"build.gradle.kts": "kotlin { jvmToolchain(21) }"})), {"java": "21"})

    def test_maven_without_wrapper_gets_maven(self):
        d = repo({"pom.xml": "<properties><java.version>21</java.version></properties>"})
        self.assertEqual(toolchain.detect(d), {"java": "21", "maven": "3"})
        (d / "mvnw").write_text("")
        self.assertEqual(toolchain.detect(d), {"java": "21"})

    def test_pinned_files_win(self):
        d = repo({"build.gradle": "sourceCompatibility = '11'", ".java-version": "17.0.2\n", ".nvmrc": "v20.11.0\n"})
        self.assertEqual(toolchain.detect(d), {"java": "17", "node": "20"})
        d = repo({".tool-versions": "java temurin-21.0.1+12\nnodejs 22.3.0\n"})
        self.assertEqual(toolchain.detect(d), {"java": "21", "node": "22"})

    def test_node(self):
        self.assertEqual(toolchain.detect(repo({"package.json": '{"engines": {"node": ">=18"}}'})), {"node": "18"})
        self.assertEqual(toolchain.detect(repo({"package.json": "{}"})), {"node": "lts"})

    def test_jvm_without_version_defaults_and_nothing(self):
        self.assertEqual(toolchain.detect(repo({"build.gradle": "plugins { id 'java' }"})), {"java": "21"})
        self.assertEqual(toolchain.detect(repo({"README.md": "hi"})), {})


class InstallTest(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="tc-home-"))
        self.data = tarball("jdk-17.0.9+9")

    def source(self, digest: str):
        return mock.patch.dict(toolchain.SOURCES, {"java": lambda v: ("https://x/jdk.tar.gz", "sha256", digest)})

    def test_installs_once_and_writes_prelude(self):
        calls = []
        get = lambda url: (calls.append(url), self.data)[1]   # noqa: E731
        with self.source(hashlib.sha256(self.data).hexdigest()):
            d = repo({"build.gradle": "sourceCompatibility = '17'"})
            self.assertEqual(toolchain.setup_repo("api", d, self.home, get), {"java": "17"})
            toolchain.setup_repo("api", d, self.home, get)
        self.assertEqual(len(calls), 1)
        self.assertTrue((self.home / "java-17" / "bin" / "tool").exists())
        prelude = toolchain.prelude_path("api", self.home).read_text()
        self.assertIn(f'export JAVA_HOME="{self.home / "java-17"}"', prelude)
        self.assertIn('export PATH="$JAVA_HOME/bin:$PATH"', prelude)

    def test_checksum_mismatch_installs_nothing(self):
        with self.source("0" * 64), self.assertRaises(RuntimeError):
            toolchain.install("java", "17", self.home, lambda url: self.data)
        self.assertFalse((self.home / "java-17").exists())


class SetupServerTest(unittest.TestCase):
    def args(self, server: str = "", repos: tuple[str, ...] = ()) -> argparse.Namespace:
        return argparse.Namespace(github_server=server, repo=list(repos))

    def test_server_from_option_env_or_clone_url(self):
        with mock.patch.dict("os.environ", {}, clear=True):
            self.assertEqual(setup.default_github_server(self.args("https://Acme.ghe.com/")), "acme.ghe.com")
            self.assertEqual(setup.default_github_server(self.args(repos=("name=a,url=git@acme.ghe.com:o/a.git",))),
                             "acme.ghe.com")
            self.assertEqual(setup.default_github_server(self.args(repos=("name=a,url=https://tok@git.acme.example/o/a",))),
                             "git.acme.example")
            self.assertEqual(setup.default_github_server(self.args()), "github.com")
        with mock.patch.dict("os.environ", {"GH_HOST": "acme.ghe.com"}):
            self.assertEqual(setup.default_github_server(self.args(repos=("name=a,url=git@github.com:o/a.git",))),
                             "acme.ghe.com")

    def test_repo_values_lose_one_pair_of_surrounding_quotes(self):
        r = setup.parse_repo("name=a,url=git@h:o/a.git,suite='./mvnw -B verify',test=\"make test\",format='it''s'")
        self.assertEqual(r["suite"], "./mvnw -B verify")
        self.assertEqual(r["test"], "make test")
        self.assertEqual(r["format_check"], "it''s")
        self.assertEqual(setup.parse_repo("name=a,url=u,suite=\"'x'\"")["suite"], "'x'")
        self.assertEqual(setup.parse_repo("name=a,url=u,suite='x\"")["suite"], "'x\"")


if __name__ == "__main__":
    unittest.main()
