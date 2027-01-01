"""Taskiq integration for Injex.

Opens one Injex ``AsyncScope`` per task execution via a Taskiq middleware and
resolves ``Injected[T]`` parameters on tasks decorated with ``@inject``::

    from injex import Container, Injected
    from injex.ext.taskiq import inject, setup_injex

    setup_injex(broker, container)

    @broker.task
    @inject
    async def send_email(user_id: int, mailer: Injected[Mailer]) -> None:
        ...

Install with ``pip install injex[taskiq]``.
"""

from __future__ import annotations

from collections.abc import Callable
from contextvars import ContextVar, Token
from typing import Any, TypeVar

from injex import AsyncScope, Container
from injex.ext._injected import inject_handler

F = TypeVar("F", bound=Callable[..., Any])

_CURRENT_SCOPE: ContextVar[AsyncScope | None] = ContextVar(
    "injex_taskiq_scope", default=None
)


def current_scope() -> AsyncScope:
    """Return the active Injex ``AsyncScope`` for the current Taskiq task."""
    scope = _CURRENT_SCOPE.get()
    if scope is None:
        raise RuntimeError(
            "No active Injex Taskiq scope. Call setup_injex(broker, container) first."
        )
    return scope


def _get_scope(_args: tuple[Any, ...], _kwargs: dict[str, Any]) -> AsyncScope:
    return current_scope()


def inject(func: F) -> F:
    """Inject ``Injected[T]`` parameters from the current Taskiq task scope."""
    return inject_handler(func, _get_scope)  # type: ignore[return-value]


class InjexTaskiqMiddleware:
    """Taskiq middleware managing per-task ``AsyncScope`` and shutdown."""

    def __init__(self, container: Container) -> None:
        self.container = container
        self._active: dict[int, tuple[AsyncScope, Token[AsyncScope | None]]] = {}

    async def pre_execute(self, message: Any) -> Any:
        ctx = {type(message): message} if message is not None else {}
        scope = self.container.ascope(context=ctx)
        await scope.__aenter__()
        token = _CURRENT_SCOPE.set(scope)
        self._active[id(message)] = (scope, token)
        return message

    async def post_execute(self, message: Any, _result: Any) -> None:
        entry = self._active.pop(id(message), None)
        if entry is None:
            return
        scope, token = entry
        try:
            await scope.__aexit__(None, None, None)
        finally:
            _CURRENT_SCOPE.reset(token)

    async def on_error(
        self, message: Any, _result: Any, exception: BaseException
    ) -> None:
        entry = self._active.pop(id(message), None)
        if entry is None:
            return
        scope, token = entry
        try:
            await scope.__aexit__(type(exception), exception, exception.__traceback__)
        finally:
            _CURRENT_SCOPE.reset(token)

    async def shutdown(self) -> None:
        try:
            await self.container.aclose()
        finally:
            self.container.close()


def setup_injex(
    broker: Any, container: Container, *, validate: bool = True
) -> InjexTaskiqMiddleware:
    """Attach ``container`` to a Taskiq broker via ``InjexTaskiqMiddleware``."""
    if validate:
        container.assert_valid()

    middleware = InjexTaskiqMiddleware(container)
    add_mws = getattr(broker, "add_middlewares", None)
    if callable(add_mws):
        add_mws(middleware)
    else:
        raise TypeError("Expected a Taskiq broker with an 'add_middlewares' method.")
    return middleware
