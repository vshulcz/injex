"""Ergonomics tests: multi-interface provides, modules, strict mode, collections."""

from __future__ import annotations

import asyncio

from injex import Container, DuplicateRegistrationException, Module, injectable


class UserReader:
    def get(self, user_id: int) -> str:
        raise NotImplementedError


class UserWriter:
    def save(self, user_id: int, name: str) -> None:
        raise NotImplementedError


class InMemoryRepo(UserReader, UserWriter):
    created = 0

    def __init__(self) -> None:
        InMemoryRepo.created += 1
        self.rows: dict[int, str] = {}

    def get(self, user_id: int) -> str:
        return self.rows[user_id]

    def save(self, user_id: int, name: str) -> None:
        self.rows[user_id] = name


def test_add_singleton_provides_shares_single_instance_across_interfaces() -> None:
    InMemoryRepo.created = 0
    container = Container()
    container.add_singleton(InMemoryRepo, provides=[UserReader, UserWriter])

    repo = container.resolve(InMemoryRepo)
    reader = container.resolve(UserReader)
    writer = container.resolve(UserWriter)

    assert id(repo) == id(reader) == id(writer)
    assert InMemoryRepo.created == 1
    writer.save(1, "ada")
    assert reader.get(1) == "ada"


def test_add_scoped_provides_shares_instance_within_scope_only() -> None:
    InMemoryRepo.created = 0
    container = Container()
    container.add_scoped(InMemoryRepo, provides=[UserReader, UserWriter])

    with container.create_scope() as scope1:
        r1 = scope1.resolve(UserReader)
        w1 = scope1.resolve(UserWriter)
        assert id(r1) == id(w1)

    with container.create_scope() as scope2:
        r2 = scope2.resolve(UserReader)
        assert r2 is not r1

    assert InMemoryRepo.created == 2


def test_factory_resource_with_provides_opens_and_closes_once() -> None:
    events: list[str] = []

    def make_repo():
        events.append("open")
        repo = InMemoryRepo()
        try:
            yield repo
        finally:
            events.append("close")

    with Container() as container:
        container.add_singleton_factory(
            InMemoryRepo, make_repo, provides=[UserReader, UserWriter]
        )
        r = container.resolve(UserReader)
        w = container.resolve(UserWriter)
        assert id(r) == id(w)
        assert events == ["open"]

    assert events == ["open", "close"]


def test_async_aresolve_with_provides_shares_instance() -> None:
    InMemoryRepo.created = 0
    container = Container()

    async def make_repo() -> InMemoryRepo:
        return InMemoryRepo()

    container.add_singleton_factory(
        InMemoryRepo, make_repo, provides=[UserReader, UserWriter]
    )

    async def run() -> None:
        r = await container.aresolve(UserReader)
        w = await container.aresolve(UserWriter)
        assert id(r) == id(w)
        assert InMemoryRepo.created == 1

    asyncio.run(run())


def test_injectable_decorator_supports_multiple_provides() -> None:
    import types

    mod = types.ModuleType("_injex_multi_provides_mod")

    @injectable(lifestyle="singleton", provides=[UserReader, UserWriter])
    class ScannedRepo:
        def get(self, user_id: int) -> str:
            return str(user_id)

        def save(self, user_id: int, name: str) -> None:
            pass

    ScannedRepo.__module__ = mod.__name__
    mod.ScannedRepo = ScannedRepo  # type: ignore[attr-defined]

    container = Container()
    container.scan(mod)

    assert id(container.resolve(UserReader)) == id(container.resolve(UserWriter))


def test_module_and_callable_include_compose_cleanly_across_containers() -> None:
    db_module = Module()
    db_module.add_singleton(InMemoryRepo, provides=[UserReader, UserWriter])

    class UserService:
        def __init__(self, reader: UserReader, writer: UserWriter) -> None:
            self.reader = reader
            self.writer = writer

    def register_users(container: Container) -> None:
        container.add_transient(UserService)

    app_module = Module().include(db_module, register_users)

    c1 = Container().include(app_module)
    c2 = Container().include(app_module)

    svc1 = c1.resolve(UserService)
    svc2 = c2.resolve(UserService)
    assert id(svc1.reader) == id(svc1.writer)
    assert svc1.reader is not svc2.reader


def test_strict_container_rejects_duplicate_registration_across_modules() -> None:
    import pytest

    m1 = Module()
    m1.add_singleton(InMemoryRepo)
    m2 = Module()
    m2.add_singleton(InMemoryRepo)

    container = Container(strict=True)
    container.include(m1)
    with pytest.raises(DuplicateRegistrationException, match="InMemoryRepo"):
        container.include(m2)


def test_strict_container_allows_override_and_explicit_multi_binding() -> None:
    class Plugin:
        pass

    class PluginA(Plugin):
        pass

    class PluginB(Plugin):
        pass

    container = Container(strict=True)
    container.add_transient(Plugin, PluginA, allow_multiple=True)
    container.add_transient(Plugin, PluginB, allow_multiple=True)
    assert [type(p) for p in container.resolve_all(Plugin)] == [PluginA, PluginB]

    fake = PluginA()
    with container.override(Plugin, instance=fake):
        assert container.resolve(Plugin) is fake


def test_collection_injection_list_and_sequence_sync_async_and_validation() -> None:
    from collections.abc import Sequence

    class EventHandler:
        def tag(self) -> str:
            raise NotImplementedError

    class AuditHandler(EventHandler):
        def tag(self) -> str:
            return "audit"

    class MetricsHandler(EventHandler):
        def tag(self) -> str:
            return "metrics"

    class Dispatcher:
        def __init__(self, handlers: list[EventHandler]) -> None:
            self.handlers = handlers

    class ReadOnlyDispatcher:
        def __init__(self, handlers: Sequence[EventHandler]) -> None:
            self.handlers = handlers

    container = Container()
    container.add_transient(EventHandler, AuditHandler)
    container.add_transient(EventHandler, MetricsHandler)
    container.add_transient(Dispatcher)
    container.add_transient(ReadOnlyDispatcher)

    assert container.validate() == []

    disp = container.resolve(Dispatcher)
    assert [h.tag() for h in disp.handlers] == ["audit", "metrics"]

    ro = container.resolve(ReadOnlyDispatcher)
    assert [h.tag() for h in ro.handlers] == ["audit", "metrics"]

    async def run_async() -> list[str]:
        adisp = await container.aresolve(Dispatcher)
        return [h.tag() for h in adisp.handlers]

    assert asyncio.run(run_async()) == ["audit", "metrics"]


def test_collection_injection_detects_captive_dependency_in_validate() -> None:
    class ScopedHandler:
        pass

    class SingletonDispatcher:
        def __init__(self, handlers: list[ScopedHandler]) -> None:
            self.handlers = handlers

    container = Container()
    container.add_scoped(ScopedHandler)
    container.add_singleton(SingletonDispatcher)

    errors = container.validate()
    assert any(e.code == "captive_dependency" for e in errors)


def test_collection_injection_respects_explicit_list_registration() -> None:
    class Tag:
        pass

    explicit = [Tag()]

    class Consumer:
        def __init__(self, tags: list[Tag]) -> None:
            self.tags = tags

    container = Container()
    container.add_instance(list[Tag], explicit)
    container.add_transient(Consumer)

    assert container.resolve(Consumer).tags is explicit
