"""Tests for DX ergonomics: unified scopes, smart override, add_*, Module(name)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Iterator

import pytest

from injex import Container, ContainerValidationException, Module


class DbPool:
    pass


class DbSession:
    def __init__(self, pool: DbPool) -> None:
        self.pool = pool
        self.closed = False


class PaymentGateway:
    def charge(self) -> str:
        return "live"


class FakeGateway(PaymentGateway):
    def charge(self) -> str:
        return "mock"


class CheckoutService:
    def __init__(self, session: DbSession, payments: PaymentGateway) -> None:
        self.session = session
        self.payments = payments


def test_unified_scope_supports_both_sync_and_async_context_managers() -> None:
    events: list[str] = []

    def make_sync_session(pool: DbPool) -> Iterator[DbSession]:
        sess = DbSession(pool)
        try:
            yield sess
        finally:
            sess.closed = True
            events.append("sync_closed")

    async def make_async_session(pool: DbPool) -> AsyncIterator[DbSession]:
        sess = DbSession(pool)
        try:
            yield sess
        finally:
            sess.closed = True
            events.append("async_closed")

    c_sync = Container()
    c_sync.add_singleton(DbPool)
    c_sync.add_scoped(DbSession, factory=make_sync_session)

    with c_sync.scope() as s1:
        sess1 = s1.resolve(DbSession)
        assert s1.resolve(DbSession) is sess1
        assert not sess1.closed
    assert sess1.closed
    assert events == ["sync_closed"]

    c_async = Container()
    c_async.add_singleton(DbPool)
    c_async.add_scoped(DbSession, factory=make_async_session)

    async def _run() -> None:
        async with c_async.create_scope() as s2:
            sess2 = await s2.aresolve(DbSession)
            assert await s2.aresolve(DbSession) is sess2
            assert not sess2.closed
        assert sess2.closed

        async with c_async.scope() as s3:
            sess3 = await s3.aresolve(DbSession)
            assert not sess3.closed
        assert sess3.closed

    asyncio.run(_run())
    assert events == ["sync_closed", "async_closed", "async_closed"]


def test_override_accepts_instance_positionally() -> None:
    c = Container()
    c.add_singleton(PaymentGateway)
    assert c.resolve(PaymentGateway).charge() == "live"

    fake = FakeGateway()
    with c.override(PaymentGateway, fake):
        assert c.resolve(PaymentGateway) is fake
        assert c.resolve(PaymentGateway).charge() == "mock"

    assert c.resolve(PaymentGateway).charge() == "live"


def test_unified_add_methods_accept_factory_instance_and_callable() -> None:
    def make_session(pool: DbPool) -> DbSession:
        return DbSession(pool)

    c = Container()
    pool = DbPool()
    c.add_singleton(DbPool, instance=pool)
    c.add_scoped(DbSession, make_session)
    c.add_transient(PaymentGateway, factory=lambda: FakeGateway())

    assert c.resolve(DbPool) is pool
    with c.scope() as scope:
        sess = scope.resolve(DbSession)
        assert sess.pool is pool
        assert scope.resolve(DbSession) is sess
    assert c.resolve(PaymentGateway).charge() == "mock"

    with pytest.raises(ValueError, match="only one"):
        c.add_singleton(DbPool, DbPool, instance=pool)


def test_module_accepts_optional_name_and_forbid_dependency() -> None:
    class Infra:
        pass

    Infra.__module__ = "demo.infra"

    class Domain:
        def __init__(self, infra: Infra) -> None:
            self.infra = infra

    Domain.__module__ = "demo.domain"

    mod = Module("core")
    mod.add_singleton(Infra, instance=Infra())
    mod.add_scoped(Domain)
    mod.forbid_dependency("demo.domain", "demo.infra")

    assert mod.name == "core"
    assert "core" in repr(mod)

    c = Container().include(mod)
    errors = c.validate()
    assert len(errors) == 1
    assert errors[0].code == "forbidden_dependency"


def test_validation_exception_formats_path_and_hint() -> None:
    c = Container()
    c.add_scoped(DbSession, factory=lambda: DbSession(DbPool()))

    class BadSingleton:
        def __init__(self, sess: DbSession) -> None:
            self.sess = sess

    c.add_singleton(BadSingleton)

    with pytest.raises(ContainerValidationException) as exc_info:
        c.assert_valid()

    text = str(exc_info.value)
    assert "BadSingleton -> DbSession" in text
    assert "Hint:" in text
