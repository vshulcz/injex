"""aiogram 3 integration for Injex.

Opens one Injex ``AsyncScope`` per Telegram update via an outer middleware and
resolves ``Injected[T]`` parameters on handlers decorated with ``@inject``::

    from aiogram import Dispatcher
    from injex import Container, Injected
    from injex.ext.aiogram import inject, setup_injex

    dp = Dispatcher()
    setup_injex(dp, container)

    @dp.message()
    @inject
    async def handle(message: Message, svc: Injected[MyService]) -> None:
        ...

Install with ``pip install injex[aiogram]``.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from typing import Any, TypeVar

from injex import AsyncScope, Container
from injex.ext._injected import inject_handler

F = TypeVar("F", bound=Callable[..., Any])

_CURRENT_SCOPE: ContextVar[AsyncScope | None] = ContextVar(
    "injex_aiogram_scope", default=None
)


def current_scope() -> AsyncScope:
    """Return the active Injex ``AsyncScope`` for the current update."""
    scope = _CURRENT_SCOPE.get()
    if scope is None:
        raise RuntimeError(
            "No active Injex aiogram scope. "
            "Call setup_injex(dispatcher, container) first."
        )
    return scope


def _get_scope(_args: tuple[Any, ...], _kwargs: dict[str, Any]) -> AsyncScope:
    return current_scope()


def inject(func: F) -> F:
    """Inject ``Injected[T]`` parameters from the current aiogram update scope."""
    return inject_handler(func, _get_scope)  # type: ignore[return-value]


def setup_injex(
    dispatcher: Any, container: Container, *, validate: bool = True
) -> Container:
    """Attach ``container`` to an aiogram ``Dispatcher`` (or ``Router``).

    Registers an outer middleware on ``dispatcher.update`` that opens one
    ``AsyncScope`` per update (placing the live update object in scope context)
    and registers a shutdown hook to close singleton resources.
    """
    if validate:
        container.assert_valid()

    async def _injex_middleware(
        handler: Callable[[Any, dict[str, Any]], Awaitable[Any]],
        event: Any,
        data: dict[str, Any],
    ) -> Any:
        async with container.ascope(context={type(event): event}) as scope:
            token = _CURRENT_SCOPE.set(scope)
            data["injex_scope"] = scope
            try:
                return await handler(event, data)
            finally:
                _CURRENT_SCOPE.reset(token)

    dispatcher.update.outer_middleware(_injex_middleware)

    shutdown = getattr(dispatcher, "shutdown", None)
    if callable(shutdown):

        async def _on_shutdown(*_args: Any, **_kwargs: Any) -> None:
            try:
                await container.aclose()
            finally:
                container.close()

        reg = shutdown()
        if callable(reg):
            reg(_on_shutdown)

    return container
