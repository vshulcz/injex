"""Regression tests for lifecycle safety (captive dependencies, nested resources,
scope exception propagation, sync resources on async paths, and adapter lifecycles)."""

from __future__ import annotations

import asyncio

import pytest

from injex import (
    Container,
    ContainerValidationException,
    ContextValueMissingException,
    inject,
)


class Request:
    pass


class Session:
    def __init__(self) -> None:
        self.closed = False


def test_validate_catches_singleton_depending_on_context():
    class CurrentUser:
        def __init__(self, request: Request) -> None:
            self.request = request

    c = Container()
    c.add_context(Request)
    c.add_singleton(CurrentUser)

    errors = c.validate()
    assert len(errors) == 1
    assert "CurrentUser" in str(errors[0])
    assert "Request" in str(errors[0])
    assert "context" in str(errors[0]).lower()
    with pytest.raises(ContainerValidationException):
        c.assert_valid()


def test_validate_catches_singleton_depending_on_scoped_through_transient():
    class UnitOfWork:
        pass

    class Helper:
        def __init__(self, uow: UnitOfWork) -> None:
            self.uow = uow

    class Service:
        def __init__(self, helper: Helper) -> None:
            self.helper = helper

    c = Container()
    c.add_scoped(UnitOfWork)
    c.add_transient(Helper)
    c.add_singleton(Service)

    errors = c.validate()
    assert len(errors) == 1
    msg = str(errors[0])
    assert "Service" in msg
    assert "UnitOfWork" in msg
    assert "Service -> Helper -> UnitOfWork" in msg


def test_validate_catches_singleton_depending_on_transient_resource():
    def make_session():
        s = Session()
        try:
            yield s
        finally:
            s.closed = True

    class Holder:
        def __init__(self, session: Session) -> None:
            self.session = session

    c = Container()
    c.add_transient_factory(Session, make_session)
    c.add_singleton(Holder)

    errors = c.validate()
    assert len(errors) == 1
    assert "Holder" in str(errors[0])
    assert "Session" in str(errors[0])


class UnitOfWork:
    pass


def test_validate_catches_singleton_depending_on_scoped_via_injected_property():
    class Service:
        @inject
        def uow(self) -> UnitOfWork:
            raise NotImplementedError

    c = Container()
    c.add_scoped(UnitOfWork)
    c.add_singleton(Service)

    errors = c.validate()
    assert len(errors) == 1
    msg = str(errors[0])
    assert "Singleton Service depends on scoped dependency UnitOfWork" in msg


def test_validate_allows_singleton_depending_on_pure_transient_and_singleton_resource():
    class PureHelper:
        pass

    def make_pool():
        s = Session()
        try:
            yield s
        finally:
            s.closed = True

    class Service:
        def __init__(self, helper: PureHelper, pool: Session) -> None:
            self.helper = helper
            self.pool = pool

    c = Container()
    c.add_transient(PureHelper)
    c.add_singleton_factory(Session, make_pool)
    c.add_singleton(Service)

    assert c.validate() == []


def test_resolve_rejects_nested_scoped_sync_resource_without_opening_it():
    opened = 0

    def make_session():
        nonlocal opened
        opened += 1
        s = Session()
        try:
            yield s
        finally:
            s.closed = True

    class Repo:
        def __init__(self, session: Session) -> None:
            self.session = session

    c = Container()
    c.add_scoped_factory(Session, make_session)
    c.add_transient(Repo)

    with pytest.raises(ValueError, match="create_scope"):
        c.resolve(Repo)
    assert opened == 0

    with pytest.raises(ValueError, match="create_scope"):
        c.resolve_all(Repo)
    assert opened == 0

    with c.create_scope() as scope:
        repo = scope.resolve(Repo)
        assert not repo.session.closed
    assert repo.session.closed
    assert opened == 1


def test_aresolve_rejects_nested_scoped_async_resource_without_opening_it():
    opened = 0

    async def make_session():
        nonlocal opened
        opened += 1
        s = Session()
        try:
            yield s
        finally:
            s.closed = True

    class Repo:
        def __init__(self, session: Session) -> None:
            self.session = session

    c = Container()
    c.add_scoped_factory(Session, make_session)
    c.add_transient(Repo)

    async def go() -> None:
        with pytest.raises(ValueError, match="ascope"):
            await c.aresolve(Repo)
        assert opened == 0

        async with c.ascope() as scope:
            repo = await scope.aresolve(Repo)
            assert not repo.session.closed
        assert repo.session.closed
        assert opened == 1

    asyncio.run(go())


def test_aresolve_context_without_scope_raises_context_missing_not_attribute_error():
    c = Container()
    c.add_context(Request)

    async def go() -> None:
        with pytest.raises(ContextValueMissingException):
            await c.aresolve(Request)

    asyncio.run(go())


class Db:
    pass


def test_aresolve_transient_factory_depending_on_scoped_service_works():
    class Repo:
        def __init__(self, db: Db) -> None:
            self.db = db

    def make_repo(db: Db) -> Repo:
        return Repo(db)

    c = Container()
    c.add_scoped(Db)
    c.add_transient_factory(Repo, make_repo)
    assert c.validate() == []

    async def go():
        return await c.aresolve(Repo)

    repo = asyncio.run(go())
    assert isinstance(repo.db, Db)


def test_sync_scope_propagates_exception_to_generator_resource():
    events: list[str] = []

    def tx():
        try:
            yield Session()
        except Exception:
            events.append("rollback")
            raise
        else:
            events.append("commit")

    c = Container()
    c.add_scoped_factory(Session, tx)

    with pytest.raises(ValueError, match="boom"), c.create_scope() as scope:
        scope.resolve(Session)
        raise ValueError("boom")

    assert events == ["rollback"]


def test_async_scope_propagates_exception_to_async_generator_resource():
    events: list[str] = []

    async def tx():
        try:
            yield Session()
        except Exception:
            events.append("rollback")
            raise
        else:
            events.append("commit")

    c = Container()
    c.add_scoped_factory(Session, tx)

    async def go() -> None:
        with pytest.raises(ValueError, match="boom"):
            async with c.ascope() as scope:
                await scope.aresolve(Session)
                raise ValueError("boom")

    asyncio.run(go())
    assert events == ["rollback"]


def test_container_call_finalizes_sync_resources():
    events: list[str] = []

    def make_session():
        s = Session()
        events.append("open")
        yield s
        s.closed = True
        events.append("close")

    def handler(session: Session) -> Session:
        assert not session.closed
        return session

    c = Container()
    c.add_scoped_factory(Session, make_session)

    session = c.call(handler)
    assert session.closed
    assert events == ["open", "close"]


def test_async_scope_resolves_sync_generator_resource_and_finalizes_it():
    events: list[str] = []

    def make_session():
        s = Session()
        events.append("open")
        try:
            yield s
        finally:
            s.closed = True
            events.append("close")

    c = Container()
    c.add_scoped_factory(Session, make_session)

    async def go() -> Session:
        async with c.ascope() as scope:
            s = await scope.aresolve(Session)
            assert isinstance(s, Session)
            assert not s.closed
            return s

    session = asyncio.run(go())
    assert session.closed
    assert events == ["open", "close"]


def test_async_path_resolves_singleton_sync_resource_and_close_finalizes_it():
    events: list[str] = []

    def make_pool():
        s = Session()
        events.append("open")
        try:
            yield s
        finally:
            s.closed = True
            events.append("close")

    c = Container()
    c.add_singleton_factory(Session, make_pool)

    async def go() -> Session:
        s = await c.aresolve(Session)
        assert isinstance(s, Session)
        assert not s.closed
        return s

    session = asyncio.run(go())
    assert not session.closed
    c.close()
    assert session.closed
    assert events == ["open", "close"]
