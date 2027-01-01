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


def test_mypy_plugin_rewrites_inject_and_inject_tool_signatures(
    tmp_path: Path,
) -> None:
    valid_code = """
from injex import Container, Injected
from injex.ext.fastmcp import inject_tool
from injex.ext.taskiq import inject

class SearchService:
    def find(self, q: str) -> str:
        return q

c = Container()

@inject
async def reindex(doc_id: str, svc: Injected[SearchService]) -> str:
    return svc.find(doc_id)

@inject_tool(c)
async def search_tool(
    query: str,
    limit: int = 5,
    svc: Injected[SearchService] = ...,  # type: ignore[assignment]
) -> str:
    return f"{svc.find(query)}:{limit}"

async def caller() -> tuple[str, str, str]:
    a: str = await reindex("doc-1")
    b: str = await reindex("doc-2", svc=SearchService())
    c_res: str = await search_tool("di")
    return (a, b, c_res)
"""
    stdout, stderr, exit_code = _run_mypy(tmp_path, valid_code)
    assert exit_code == 0, f"stdout={stdout}\nstderr={stderr}"

    invalid_code = """
from injex import Injected
from injex.ext.taskiq import inject

class SearchService:
    def find(self, q: str) -> str:
        return q

@inject
async def reindex(doc_id: str, svc: Injected[SearchService]) -> str:
    return svc.find(doc_id)

async def bad_caller() -> None:
    await reindex()
    await reindex("doc-1", svc=123)
    wrong_ret: int = await reindex("doc-1")
    _ = wrong_ret
"""
    stdout, stderr, exit_code = _run_mypy(tmp_path, invalid_code)
    assert exit_code != 0, f"Expected mypy errors, got stdout={stdout}\nstderr={stderr}"
    assert "doc_id" in stdout
    assert "SearchService" in stdout
    assert "int" in stdout


def test_mypy_plugin_allows_protocol_and_abc_in_resolve(tmp_path: Path) -> None:
    valid_code = """
from abc import ABC, abstractmethod
from typing import Protocol
from injex import Container

class Repo(Protocol):
    def get(self, key: str) -> str: ...

class BaseSvc(ABC):
    @abstractmethod
    def run(self) -> int: ...

async def check(c: Container) -> tuple[str, int, str, int]:
    r = c.resolve(Repo)
    b = c.resolve(BaseSvc)
    with c.create_scope() as scope:
        sr = scope.resolve(Repo)
        sb = await scope.aresolve(BaseSvc)
    async with c.ascope() as ascope:
        ar = await ascope.aresolve(Repo)
        _ = ar.get("a")
    ar2 = await c.aresolve(Repo)
    _ = ar2.get("b")
    return (r.get("k"), b.run(), sr.get("k"), sb.run())
"""
    stdout, stderr, exit_code = _run_mypy(tmp_path, valid_code)
    assert exit_code == 0, f"stdout={stdout}\nstderr={stderr}"

    invalid_code = """
from typing import Protocol
from injex import Container

class Repo(Protocol):
    def get(self, key: str) -> str: ...

def bad(c: Container) -> None:
    r = c.resolve(Repo)
    r.does_not_exist()
"""
    stdout, stderr, exit_code = _run_mypy(tmp_path, invalid_code)
    assert exit_code != 0, f"Expected mypy error, got stdout={stdout}\nstderr={stderr}"
    assert "does_not_exist" in stdout
