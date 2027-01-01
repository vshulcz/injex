"""FastMCP tool server powered by Injex:
- ``Injected[T]`` parameters are resolved per tool invocation and stripped from
  the MCP tool's JSON Schema (the LLM only sees real tool arguments).
- Scoped resources are torn down automatically when each tool call completes.
- Zero runtime dependency on ``fastmcp`` for the adapter itself.

Run directly::

    python examples/fastmcp_server.py
"""

from __future__ import annotations

import asyncio
import inspect
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from typing import Any

from injex import Container, Injected
from injex.ext.fastmcp import setup_fastmcp


@dataclass(frozen=True)
class IndexConfig:
    namespace: str = "docs"


class SearchSession:
    def __init__(self, namespace: str) -> None:
        self.namespace = namespace
        self.closed = False

    async def query(self, text: str, limit: int) -> list[str]:
        return [f"{self.namespace}:{text}#{i}" for i in range(1, limit + 1)]


async def open_search_session(cfg: IndexConfig) -> AsyncIterator[SearchSession]:
    session = SearchSession(cfg.namespace)
    try:
        yield session
    finally:
        session.closed = True


class _DemoFastMCP:
    """Minimal stand-in matching FastMCP's ``@mcp.tool()`` decorator so this
    example runs even when ``fastmcp`` is not installed."""

    def __init__(self, name: str) -> None:
        self.name = name
        self.tools: dict[str, Any] = {}

    def tool(
        self, name: str | None = None
    ) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
        def decorator(fn: Callable[..., Any]) -> Callable[..., Any]:
            self.tools[name or fn.__name__] = fn
            return fn

        return decorator


container = Container()
container.add_singleton(IndexConfig, instance=IndexConfig(namespace="injex"))
container.add_scoped(SearchSession, open_search_session)

mcp = _DemoFastMCP("docs-server")
setup_fastmcp(mcp, container, validate=True)


@mcp.tool()
async def search_docs(
    query: str,
    session: Injected[SearchSession],
    limit: int = 2,
) -> list[str]:
    return await session.query(query, limit)


async def main() -> None:
    visible_params = list(inspect.signature(search_docs).parameters)
    print("Visible MCP schema params:", visible_params)
    assert visible_params == ["query", "limit"]

    results = await search_docs("named scopes", limit=2)
    print("Tool output:", results)
    assert results == ["injex:named scopes#1", "injex:named scopes#2"]


if __name__ == "__main__":
    asyncio.run(main())
