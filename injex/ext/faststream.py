"""FastStream integration for Injex.

Opens one Injex ``AsyncScope`` per consumed message via a broker middleware and
resolves ``Injected[T]`` parameters on subscribers decorated with ``@inject``::

    from faststream.kafka import KafkaBroker
    from injex import Container, Injected
    from injex.ext.faststream import inject, setup_injex

    broker = KafkaBroker()
    setup_injex(broker, container)

    @broker.subscriber("orders")
    @inject
    async def handle_order(body: dict, svc: Injected[OrderService]) -> None:
        ...

Install with ``pip install injex[faststream]``.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from typing import Any, TypeVar

from injex import AsyncScope, Container
from injex.ext._injected import inject_handler

F = TypeVar("F", bound=Callable[..., Any])

_CURRENT_SCOPE: ContextVar[AsyncScope | None] = ContextVar(
    "injex_faststream_scope", default=None
)


def current_scope() -> AsyncScope:
    """Return the active Injex ``AsyncScope`` for the current message."""
    scope = _CURRENT_SCOPE.get()
    if scope is None:
        raise RuntimeError(
            "No active Injex FastStream scope. "
            "Call setup_injex(broker, container) first."
        )
    return scope


def _get_scope(_args: tuple[Any, ...], _kwargs: dict[str, Any]) -> AsyncScope:
    return current_scope()


def inject(func: F) -> F:
    """Inject ``Injected[T]`` parameters from the current FastStream scope."""
    return inject_handler(func, _get_scope)  # type: ignore[return-value]


def setup_injex(
    app_or_broker: Any, container: Container, *, validate: bool = True
) -> Container:
    """Attach ``container`` to a FastStream ``FastStream`` app or broker.

    Adds a middleware that opens one ``AsyncScope`` per consumed message (with
    the raw message in scope context) and closes container singletons on
    shutdown when an app hook is available.
    """
    if validate:
        container.assert_valid()

    class _InjexMiddleware:
        def __init__(self, msg: Any = None, **_kwargs: Any) -> None:
            self.msg = msg

        async def consume_scope(
            self,
            call_next: Callable[[Any], Awaitable[Any]],
            msg: Any,
        ) -> Any:
            ctx = {type(msg): msg} if msg is not None else {}
            async with container.ascope(context=ctx) as scope:
                token = _CURRENT_SCOPE.set(scope)
                try:
                    return await call_next(msg)
                finally:
                    _CURRENT_SCOPE.reset(token)

    broker = getattr(app_or_broker, "broker", app_or_broker)
    add_mw = getattr(broker, "add_middleware", None)
    if callable(add_mw):
        add_mw(_InjexMiddleware)
    else:
        raise TypeError(
            "Expected a FastStream app or broker with an 'add_middleware' method."
        )

    after_shutdown = getattr(app_or_broker, "after_shutdown", None)
    if callable(after_shutdown):

        async def _on_shutdown() -> None:
            try:
                await container.aclose()
            finally:
                container.close()

        after_shutdown(_on_shutdown)

    return container
