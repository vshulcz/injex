"""Tests for aiogram, FastStream, Taskiq, and Celery adapters."""

from __future__ import annotations

import asyncio
import inspect
from typing import Any

from injex import Container, Injected


class Config:
    def __init__(self) -> None:
        self.env = "prod"


class Repo:
    def __init__(self, cfg: Config) -> None:
        self.cfg = cfg


class FakeUpdate:
    def __init__(self, text: str) -> None:
        self.text = text


def test_aiogram_middleware_and_inject_scoped_teardown() -> None:
    from injex.ext.aiogram import inject, setup_injex

    events: list[str] = []

    async def session_factory(cfg: Config):
        events.append("open")
        try:
            yield f"session:{cfg.env}"
        finally:
            events.append("close")

    class FakeRouter:
        def __init__(self) -> None:
            self.middlewares: list[Any] = []

        def outer_middleware(self, mw: Any) -> Any:
            self.middlewares.append(mw)
            return mw

    class FakeDispatcher:
        def __init__(self) -> None:
            self.update = FakeRouter()
            self.shutdown_hooks: list[Any] = []

        def shutdown(self) -> Any:
            def _dec(fn: Any) -> Any:
                self.shutdown_hooks.append(fn)
                return fn

            return _dec

    container = Container()
    container.add_singleton(Config, Config)
    container.add_context(FakeUpdate)
    container.add_scoped_factory(str, session_factory)

    dp = FakeDispatcher()
    setup_injex(dp, container)

    @inject
    async def handle_msg(
        message: FakeUpdate,
        session: Injected[str],
        ctx_update: Injected[FakeUpdate],
    ) -> str:
        assert ctx_update is message
        return f"{message.text}:{session}"

    # Injected params must be hidden from framework introspection
    assert list(inspect.signature(handle_msg).parameters) == ["message"]

    async def _run() -> str:
        mw = dp.update.middlewares[0]
        upd = FakeUpdate("hi")
        result = await mw(lambda ev, _data: handle_msg(ev), upd, {})
        for hook in dp.shutdown_hooks:
            await hook()
        return result

    assert asyncio.run(_run()) == "hi:session:prod"
    assert events == ["open", "close"]


def test_faststream_middleware_and_inject_scoped_teardown() -> None:
    from injex.ext.faststream import inject, setup_injex

    events: list[str] = []

    async def db_factory(cfg: Config):
        events.append("open")
        try:
            yield f"db:{cfg.env}"
        finally:
            events.append("close")

    class FakeBroker:
        def __init__(self) -> None:
            self.middlewares: list[Any] = []

        def add_middleware(self, mw: Any) -> None:
            self.middlewares.append(mw)

    container = Container()
    container.add_singleton(Config, Config)
    container.add_scoped_factory(str, db_factory)

    broker = FakeBroker()
    setup_injex(broker, container)

    @inject
    async def on_event(payload: dict[str, str], db: Injected[str]) -> str:
        return f"{payload['id']}:{db}"

    assert list(inspect.signature(on_event).parameters) == ["payload"]

    async def _run() -> str:
        mw_cls = broker.middlewares[0]
        mw = mw_cls({"raw": True})
        return await mw.consume_scope(
            lambda msg: on_event(msg),
            {"id": "42"},
        )

    assert asyncio.run(_run()) == "42:db:prod"
    assert events == ["open", "close"]


def test_taskiq_middleware_and_inject_scoped_teardown() -> None:
    from injex.ext.taskiq import inject, setup_injex

    events: list[str] = []

    async def db_factory(cfg: Config):
        events.append("open")
        try:
            yield f"tq:{cfg.env}"
        finally:
            events.append("close")

    class FakeTaskiqBroker:
        def __init__(self) -> None:
            self.middlewares: list[Any] = []

        def add_middlewares(self, *mws: Any) -> None:
            self.middlewares.extend(mws)

    container = Container()
    container.add_singleton(Config, Config)
    container.add_scoped_factory(str, db_factory)

    broker = FakeTaskiqBroker()
    setup_injex(broker, container)

    @inject
    async def send_email(user_id: int, db: Injected[str]) -> str:
        return f"mail:{user_id}:{db}"

    assert list(inspect.signature(send_email).parameters) == ["user_id"]

    async def _run() -> str:
        mw = broker.middlewares[0]
        msg = object()
        await mw.pre_execute(msg)
        try:
            res = await send_email(7)
        finally:
            await mw.post_execute(msg, None)
        await mw.shutdown()
        return res

    assert asyncio.run(_run()) == "mail:7:tq:prod"
    assert events == ["open", "close"]


def test_celery_signals_and_inject_scoped_teardown() -> None:
    from injex.ext.celery import inject, setup_injex

    events: list[str] = []

    def db_factory(cfg: Config):
        events.append("open")
        try:
            yield f"celery:{cfg.env}"
        finally:
            events.append("close")

    container = Container()
    container.add_singleton(Config, Config)
    container.add_scoped_factory(str, db_factory)

    hooks = setup_injex(None, container)

    @inject
    def charge(order_id: int, db: Injected[str]) -> str:
        return f"charged:{order_id}:{db}"

    assert list(inspect.signature(charge).parameters) == ["order_id"]

    hooks.on_prerun()
    try:
        result = charge(99)
    finally:
        hooks.on_postrun()
    hooks.on_shutdown()

    assert result == "charged:99:celery:prod"
    assert events == ["open", "close"]
