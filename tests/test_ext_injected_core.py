"""Unit tests for the shared `injex.ext._injected` helper (zero framework deps)."""

from __future__ import annotations

import asyncio
import inspect
from typing import Annotated, Any

import pytest

from injex import Container, Injected, Named
from injex.errors import ServiceNotRegisteredException
from injex.ext._injected import inject_handler


class Config:
    def __init__(self, env: str = "prod") -> None:
        self.env = env


class Service:
    def __init__(self, config: Config) -> None:
        self.config = config


class Missing:
    pass


class Plugin:
    pass


class FirstPlugin(Plugin):
    pass


def test_sync_inject_handler_resolves_and_hides_injected_params():
    container = Container()
    container.add_singleton(Config)
    container.add_transient(Service)

    active_scope: dict[str, Any] = {}

    def _get_scope(_args: tuple[Any, ...], _kwargs: dict[str, Any]) -> Any:
        return active_scope.get("scope")

    def view(user_id: int, svc: Injected[Service]) -> str:
        return f"{user_id}:{svc.config.env}"

    wrapped = inject_handler(view, _get_scope)
    assert list(inspect.signature(wrapped).parameters) == ["user_id"]
    assert "svc" not in wrapped.__annotations__
    assert container.validate_entrypoints(wrapped) == []

    with container.create_scope() as scope:
        active_scope["scope"] = scope
        assert wrapped(42) == "42:prod"


def test_async_inject_handler_named_optional_and_extra_param():
    container = Container()
    container.add_singleton(Config, lambda: Config("eu"), name="eu")
    container.add_transient(Plugin, FirstPlugin)

    class FakeRequest:
        def __init__(self, scope: Any) -> None:
            self.scope = scope

    def _get_scope(args: tuple[Any, ...], kwargs: dict[str, Any]) -> Any:
        req = (
            kwargs.get("request")
            if "request" in kwargs
            else (args[0] if args else None)
        )
        return getattr(req, "scope", None)

    async def handler(
        item_id: int,
        cfg: Injected[Annotated[Config, Named("eu")]],
        opt: Injected[Missing | None],
        plugins: Injected[list[Plugin]],
    ) -> tuple[int, str, Any, int]:
        return item_id, cfg.env, opt, len(plugins)

    extra = inspect.Parameter(
        "request", inspect.Parameter.KEYWORD_ONLY, annotation=FakeRequest
    )
    wrapped = inject_handler(
        handler, _get_scope, extra_param=extra, extra_annotation=FakeRequest
    )
    assert list(inspect.signature(wrapped).parameters) == ["item_id", "request"]
    assert wrapped.__annotations__["request"] is FakeRequest
    assert container.validate_entrypoints(wrapped) == []

    async def _run() -> None:
        async with container.ascope() as scope:
            req = FakeRequest(scope)
            result = await wrapped(7, request=req)
            assert result == (7, "eu", None, 1)

    asyncio.run(_run())


def test_inject_handler_raises_clear_error_when_scope_missing():
    def sync_view(cfg: Injected[Config]) -> str:
        return cfg.env

    async def async_view(cfg: Injected[Config]) -> str:
        return cfg.env

    wrapped_sync = inject_handler(sync_view, lambda _a, _k: None)
    with pytest.raises(RuntimeError, match="No active Injex scope"):
        wrapped_sync()

    wrapped_async = inject_handler(async_view, lambda _a, _k: None)
    with pytest.raises(RuntimeError, match="No active Injex scope"):
        asyncio.run(wrapped_async())


def test_inject_handler_sync_optional_default_and_unregistered():
    container = Container()
    container.add_transient(Plugin, FirstPlugin)

    def ok_view(
        opt: Injected[Missing | None],
        plugins: Injected[list[Plugin]],
        with_default: Injected[Missing] = Missing(),
    ) -> tuple[Any, int, Missing]:
        return opt, len(plugins), with_default

    def missing_view(bad: Injected[Missing]) -> Missing:
        return bad

    with container.create_scope() as scope:
        wrapped_ok = inject_handler(ok_view, lambda _a, _k: scope)
        opt, count, default_val = wrapped_ok()
        assert opt is None
        assert count == 1
        assert isinstance(default_val, Missing)

        wrapped_bad = inject_handler(missing_view, lambda _a, _k: scope)
        with pytest.raises(ServiceNotRegisteredException):
            wrapped_bad()


def test_inject_handler_returns_unmodified_function_when_no_injected_params():
    def plain(x: int) -> int:
        return x + 1

    assert inject_handler(plain, lambda _a, _k: None) is plain
