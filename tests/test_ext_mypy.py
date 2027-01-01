from pathlib import Path

import pytest

mypy_api = pytest.importorskip("mypy.api")


def _run_mypy(tmp_path: Path, code: str) -> tuple[str, str, int]:
    config = tmp_path / "mypy.ini"
    config.write_text(
        "[mypy]\nplugins = injex.ext.mypy\nfollow_imports = silent\n",
        encoding="utf-8",
    )
    target = tmp_path / "sample.py"
    target.write_text(code, encoding="utf-8")
    result: tuple[str, str, int] = mypy_api.run(
        ["--config-file", str(config), "--no-incremental", str(target)]
    )
    return result


def test_mypy_plugin_accepts_valid_protocol_and_subclass_registrations(
    tmp_path: Path,
) -> None:
    code = """
from typing import Protocol
from injex import Container, Module

class Repo(Protocol):
    def get(self, key: str) -> str: ...

class SqlRepo:
    def get(self, key: str) -> str:
        return key

class CachedRepo:
    def __init__(self, inner: Repo) -> None:
        self.inner = inner
    def get(self, key: str) -> str:
        return self.inner.get(key)

c = Container()
c.add_singleton(Repo, SqlRepo)
c.add_scoped(Repo, SqlRepo)
c.add_transient(Repo, SqlRepo)
c.add_instance(Repo, SqlRepo())
c.decorate(Repo, CachedRepo)

m = Module("app")
m.add_singleton(Repo, SqlRepo)
"""
    stdout, stderr, exit_code = _run_mypy(tmp_path, code)
    assert exit_code == 0, f"stdout={stdout}\nstderr={stderr}"


def test_mypy_plugin_rejects_incompatible_registrations(tmp_path: Path) -> None:
    code = """
from typing import Protocol
from injex import Container, Module

class Repo(Protocol):
    def get(self, key: str) -> str: ...

class BrokenRepo:
    def wrong_method(self) -> int:
        return 1

c = Container()
c.add_singleton(Repo, BrokenRepo)
c.add_instance(Repo, BrokenRepo())
c.decorate(Repo, BrokenRepo)

m = Module("app")
m.add_scoped(Repo, BrokenRepo)
"""
    stdout, stderr, exit_code = _run_mypy(tmp_path, code)
    assert exit_code != 0, f"Expected mypy errors, got stdout={stdout}\nstderr={stderr}"
    assert stdout.count("BrokenRepo") >= 4, stdout
    assert "Repo" in stdout
