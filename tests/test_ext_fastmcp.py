"""Tests for ``injex.ext.fastmcp`` and FastMCP entrypoint discovery."""

from __future__ import annotations

import asyncio
import inspect
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass
from typing import Any, get_type_hints

import pytest

from injex import Container, ContainerValidationException, Injected
from injex.ext.cli import Inject
from injex.ext.fastmcp import inject_tool, setup_fastmcp


class Database:
    def __init__(self) -> None:
        self.closed = False

    def query(self, q: str) -> str:
        return f"sync:{q}"

    async def aquery(self, q: str) -> str:
        return f"async:{q}"


class MissingService:
    pass


@dataclass
class _FakeTool:
    name: str
    fn: Any
    schema_params: list[str]


class _FakeToolManager:
    def __init__(self) -> None:
        self._tools: dict[str, _FakeTool] = {}


class FakeFastMCP:
    """Minimal stand-in mirroring FastMCP's ``_tool_manager._tools`` & ``@mcp.tool``."""

    def __init__(self, name: str = "demo") -> None:
        self.name = name
        self._tool_manager = _FakeToolManager()

    def tool(self, fn: Any = None, *, name: str | None = None) -> Any:
        def _register(func: Any) -> Any:
            sig = inspect.signature(func)
            hints = get_type_hints(func)
            tool_name = name or func.__name__
            self._tool_manager._tools[tool_name] = _FakeTool(
                name=tool_name,
                fn=func,
                schema_params=[
                    p
                    for p in sig.parameters
                    if p in hints
                    or sig.parameters[p].annotation is not inspect.Parameter.empty
                ],
            )
            return func

        if callable(fn):
            return _register(fn)
        return _register


def test_inject_tool_strips_injected_from_signature_and_annotations():
    c = Container()
    closed: list[bool] = []

    def make_db() -> Iterator[Database]:
        db = Database()
        try:
            yield db
        finally:
            db.closed = True
            closed.append(True)

    c.add_scoped(Database, factory=make_db)

    @inject_tool(c)
    def search(query: str, limit: int = 5, db: Injected[Database] = None) -> str:  # type: ignore[assignment]
        return f"{db.query(query)}:{limit}"

    sig = inspect.signature(search)
    assert list(sig.parameters) == ["query", "limit"]
    assert "db" not in search.__annotations__
    assert search.__annotations__["query"] is str
    assert search.__annotations__["return"] is str

    result = search("di", limit=3)
    assert result == "sync:di:3"
    assert closed == [True]


def test_inject_tool_async_opens_ascope_and_tears_down_resource():
    c = Container()
    events: list[str] = []

    async def make_db() -> AsyncIterator[Database]:
        events.append("open")
        db = Database()
        try:
            yield db
        finally:
            events.append("close")

    c.add_scoped(Database, factory=make_db)

    @inject_tool(c)
    async def search(query: str, db: Injected[Database]) -> str:
        return await db.aquery(query)

    assert list(inspect.signature(search).parameters) == ["query"]
    assert "db" not in get_type_hints(search)

    result = asyncio.run(search("mcp"))
    assert result == "async:mcp"
    assert events == ["open", "close"]


def test_setup_fastmcp_hooks_future_and_existing_tools_and_validates():
    c = Container()
    c.add_singleton(Database)

    mcp = FakeFastMCP("docs")

    @mcp.tool()
    def pre_registered(topic: str, db: Injected[Database]) -> str:
        return db.query(topic)

    setup_fastmcp(mcp, c, validate=True)

    @mcp.tool()
    async def post_registered(query: str, db: Injected[Database]) -> str:
        return await db.aquery(query)

    @mcp.tool
    def bare_decorator(q: str, db: Database = Inject()) -> str:
        return db.query(q)

    # Schema built at registration time must hide Injected[Database] / Inject()
    assert mcp._tool_manager._tools["post_registered"].schema_params == ["query"]
    assert mcp._tool_manager._tools["bare_decorator"].schema_params == ["q"]

    # Both pre- and post-registered tools resolve from container
    assert mcp._tool_manager._tools["pre_registered"].fn("a") == "sync:a"
    assert (
        asyncio.run(mcp._tool_manager._tools["post_registered"].fn("b")) == "async:b"
    )
    assert mcp._tool_manager._tools["bare_decorator"].fn("c") == "sync:c"

    # Full validation passes after all tools are registered
    assert c.validate(entrypoints=mcp) == []


def test_setup_fastmcp_validate_catches_missing_dependency():
    c = Container()
    mcp = FakeFastMCP("broken")

    @mcp.tool()
    async def broken_tool(query: str, missing: Injected[MissingService]) -> str:
        return query

    with pytest.raises(ContainerValidationException) as exc_info:
        setup_fastmcp(mcp, c, validate=True)

    assert "MissingService" in str(exc_info.value)
    assert "tool:broken_tool" in str(exc_info.value)
