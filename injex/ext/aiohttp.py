"""aiohttp integration for Injex.

Thin glue: a middleware that opens one Injex scope per request, exposes it on
``request["injex"]``, and places the request in the scope's context.

    from aiohttp import web
    from injex.ext.aiohttp import injex_middleware

    app = web.Application(middlewares=[injex_middleware(container)])

    async def handler(request):
        service = await request["injex"].aresolve(Service)
        ...

A service registered with ``container.add_context(web.Request)`` receives the
live ``aiohttp.web.Request``. Install with ``pip install injex[aiohttp]``.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from aiohttp import web
from aiohttp.typedefs import Handler, Middleware

from injex import Container
from injex.ext._injected import inject_handler


def inject(func: Callable[..., Any]) -> Callable[..., Any]:
    """Resolve ``Injected[T]`` parameters from ``request["injex"]``."""

    def _get_scope(args: tuple[Any, ...], kwargs: dict[str, Any]) -> Any:
        request = (
            kwargs.get("request")
            if "request" in kwargs
            else (args[0] if args else None)
        )
        return request.get("injex") if request is not None else None

    return inject_handler(func, _get_scope)


def injex_middleware(container: Container) -> Middleware:
    """Build an aiohttp middleware that opens an Injex scope per request on
    ``request["injex"]`` and finalizes its scoped resources when the request ends."""

    @web.middleware
    async def middleware(request: web.Request, handler: Handler) -> web.StreamResponse:
        async with container.ascope(context={web.Request: request}) as scope:
            request["injex"] = scope
            return await handler(request)

    return middleware
