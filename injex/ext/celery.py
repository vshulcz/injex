"""Celery integration for Injex.

Opens one sync Injex ``Scope`` per Celery task execution via ``task_prerun`` /
``task_postrun`` signals and resolves ``Injected[T]`` parameters on tasks
decorated with ``@inject``::

    from celery import Celery
    from injex import Container, Injected
    from injex.ext.celery import inject, setup_injex

    app = Celery("worker")
    setup_injex(app, container)

    @app.task
    @inject
    def charge(order_id: int, billing: Injected[BillingService]) -> None:
        ...

Install with ``pip install injex[celery]``.
"""

from __future__ import annotations

from collections.abc import Callable
from contextvars import ContextVar, Token
from dataclasses import dataclass
from typing import Any, TypeVar

from injex import Container, Scope
from injex.ext._injected import inject_handler

F = TypeVar("F", bound=Callable[..., Any])

_CURRENT_SCOPE: ContextVar[Scope | None] = ContextVar(
    "injex_celery_scope", default=None
)
_CURRENT_TOKEN: ContextVar[Token[Scope | None] | None] = ContextVar(
    "injex_celery_token", default=None
)


def current_scope() -> Scope:
    """Return the active Injex ``Scope`` for the current Celery task."""
    scope = _CURRENT_SCOPE.get()
    if scope is None:
        raise RuntimeError(
            "No active Injex Celery scope. Call setup_injex(app, container) first."
        )
    return scope


def _get_scope(_args: tuple[Any, ...], _kwargs: dict[str, Any]) -> Scope:
    return current_scope()


def inject(func: F) -> F:
    """Inject ``Injected[T]`` parameters from the current Celery task scope."""
    return inject_handler(func, _get_scope)  # type: ignore[return-value]


@dataclass(frozen=True)
class CeleryHooks:
    """Lifecycle callbacks attached to Celery signals (also callable directly)."""

    on_prerun: Callable[..., None]
    on_postrun: Callable[..., None]
    on_shutdown: Callable[..., None]


def setup_injex(
    app: Any | None, container: Container, *, validate: bool = True
) -> CeleryHooks:
    """Attach ``container`` to Celery task signals.

    Connects ``task_prerun``, ``task_postrun``, and ``worker_process_shutdown``
    when ``celery.signals`` is installed. Returns ``CeleryHooks`` so callers
    and tests can also drive the lifecycle directly.
    """
    if validate:
        container.assert_valid()

    def _on_prerun(*_args: Any, **_kwargs: Any) -> None:
        scope = container.create_scope()
        scope.__enter__()
        token = _CURRENT_SCOPE.set(scope)
        _CURRENT_TOKEN.set(token)

    def _on_postrun(*_args: Any, **_kwargs: Any) -> None:
        scope = _CURRENT_SCOPE.get()
        token = _CURRENT_TOKEN.get()
        try:
            if scope is not None:
                scope.__exit__(None, None, None)
        finally:
            if token is not None:
                _CURRENT_SCOPE.reset(token)
                _CURRENT_TOKEN.set(None)

    def _on_shutdown(*_args: Any, **_kwargs: Any) -> None:
        container.close()

    if app is not None:
        try:
            from celery.signals import (  # type: ignore[import-not-found]
                task_postrun,
                task_prerun,
                worker_process_shutdown,
            )

            task_prerun.connect(_on_prerun, weak=False)
            task_postrun.connect(_on_postrun, weak=False)
            worker_process_shutdown.connect(_on_shutdown, weak=False)
        except ImportError:
            pass

    return CeleryHooks(
        on_prerun=_on_prerun,
        on_postrun=_on_postrun,
        on_shutdown=_on_shutdown,
    )
