"""Starlette integration for Injex.

Thin glue: a middleware that opens one Injex scope per request, exposes it on
``request.state.injex``, and places the request in the scope's context.

    from starlette.applications import Starlette
    from injex.ext.starlette import InjexMiddleware

    app = Starlette(routes=[...])
    app.add_middleware(InjexMiddleware, container=container)

    async def handler(request):
        service = await request.state.injex.aresolve(Service)
        ...

A service registered with ``container.add_context(Request)`` receives the live
``starlette.requests.Request``. Install with ``pip install injex[starlette]``.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from starlette.requests import Request
from starlette.types import ASGIApp, Receive, Scope, Send

from injex import Container
from injex.ext._injected import inject_handler


def inject(func: Callable[..., Any]) -> Callable[..., Any]:
    """Resolve ``Injected[T]`` parameters from ``request.state.injex``."""

    def _get_scope(args: tuple[Any, ...], kwargs: dict[str, Any]) -> Any:
        request = (
            kwargs.get("request")
            if "request" in kwargs
            else (args[0] if args else None)
        )
        state = getattr(request, "state", None)
        return getattr(state, "injex", None)

    return inject_handler(func, _get_scope)


class InjexMiddleware:
    """Opens an Injex scope per request on ``request.state.injex`` and finalizes
    its scoped resources when the response finishes."""

    def __init__(self, app: ASGIApp, container: Container) -> None:
        self.app = app
        self.container = container

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        request = Request(scope, receive, send)
        async with self.container.ascope(context={Request: request}) as injex_scope:
            scope.setdefault("state", {})["injex"] = injex_scope
            await self.app(scope, receive, send)
