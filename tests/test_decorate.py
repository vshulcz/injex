import asyncio
from typing import Protocol

import pytest

from injex import Container, Module
from injex.errors import ServiceNotRegisteredException


class Repo(Protocol):
    def get(self, key: str) -> str: ...


class SqlRepo:
    def __init__(self) -> None:
        self.calls = 0

    def get(self, key: str) -> str:
        self.calls += 1
        return f"sql:{key}"


class Cache:
    def __init__(self) -> None:
        self.data: dict[str, str] = {}


class CachedRepo:
    def __init__(self, inner: Repo, cache: Cache) -> None:
        self.inner = inner
        self.cache = cache

    def get(self, key: str) -> str:
        if key not in self.cache.data:
            self.cache.data[key] = f"cached({self.inner.get(key)})"
        return self.cache.data[key]


class LoggingRepo:
    def __init__(self, inner: Repo) -> None:
        self.inner = inner
        self.log: list[str] = []

    def get(self, key: str) -> str:
        self.log.append(key)
        return f"log({self.inner.get(key)})"


def test_decorate_class_wraps_inner_and_preserves_lifestyle():
    container = Container()
    container.add_singleton(Cache, Cache)
    container.add_singleton(Repo, SqlRepo)
    container.decorate(Repo, CachedRepo)

    assert container.validate() == []

    r1 = container.resolve(Repo)
    r2 = container.resolve(Repo)
    assert r1 is r2
    assert isinstance(r1, CachedRepo)
    assert r1.get("u1") == "cached(sql:u1)"
    assert r1.get("u1") == "cached(sql:u1)"
    assert isinstance(r1.inner, SqlRepo)
    assert r1.inner.calls == 1


def test_decorate_stacked_order_and_scoped_lifestyle():
    container = Container()
    container.add_singleton(Cache, Cache)
    container.add_scoped(Repo, SqlRepo)
    container.decorate(Repo, LoggingRepo)
    container.decorate(Repo, CachedRepo)

    assert container.validate() == []

    with container.create_scope() as s1:
        a = s1.resolve(Repo)
        b = s1.resolve(Repo)
        assert a is b
        assert a.get("k1") == "cached(log(sql:k1))"

    with container.create_scope() as s2:
        c = s2.resolve(Repo)
        assert c is not a


def test_decorate_factory_sync_and_async():
    container = Container()
    container.add_singleton(Cache, Cache)
    container.add_transient(Repo, SqlRepo)

    def wrap_sync(inner: Repo, cache: Cache) -> Repo:
        return CachedRepo(inner, cache)

    container.decorate(Repo, wrap_sync)
    assert container.resolve(Repo).get("x") == "cached(sql:x)"

    async def _run():
        c = Container()
        c.add_singleton(Cache, Cache)
        c.add_scoped(Repo, SqlRepo)

        async def wrap_async(inner: Repo, cache: Cache) -> Repo:
            return CachedRepo(inner, cache)

        c.decorate(Repo, wrap_async)
        assert c.validate() == []
        async with c.ascope() as scope:
            repo = await scope.aresolve(Repo)
            return repo.get("async")

    assert asyncio.run(_run()) == "cached(sql:async)"


def test_decorate_named_service_and_override_in_tests():
    container = Container()
    container.add_singleton(Cache, Cache)
    container.add_singleton(Repo, SqlRepo, name="primary")
    container.decorate(Repo, CachedRepo, name="primary")

    assert container.resolve(Repo, name="primary").get("a") == "cached(sql:a)"

    class FakeRepo:
        def get(self, key: str) -> str:
            return f"fake:{key}"

    with container.override(Repo, FakeRepo(), name="primary"):
        assert container.resolve(Repo, name="primary").get("a") == "fake:a"

    assert container.resolve(Repo, name="primary").get("b") == "cached(sql:b)"


def test_decorate_unregistered_raises_and_missing_dep_fails_validate():
    class Missing:
        pass

    class BadDecorator:
        def __init__(self, inner: Repo, missing: Missing) -> None:
            self.inner = inner
            self.missing = missing

    c = Container()
    with pytest.raises(ServiceNotRegisteredException):
        c.decorate(Repo, LoggingRepo)

    c.add_singleton(Repo, SqlRepo)
    c.decorate(Repo, BadDecorator)
    errors = c.validate()
    assert len(errors) == 1
    assert "Missing" in str(errors[0])


def test_module_decorate_replays_on_include():
    mod = Module("repos")
    mod.add_singleton(Cache, Cache)
    mod.add_singleton(Repo, SqlRepo)
    mod.decorate(Repo, CachedRepo)

    container = Container()
    container.include(mod)
    assert container.validate() == []
    assert container.resolve(Repo).get("m") == "cached(sql:m)"


class _StringAnnotatedDecorator:
    def __init__(self, inner: "Repo", cache: "Cache") -> None:
        self.inner = inner
        self.cache = cache

    def get(self, key: str) -> str:
        return f"str({self.inner.get(key)})"


def test_decorate_with_string_annotations_validates_and_formats_graph_cleanly():
    container = Container()
    container.add_singleton(Cache, Cache)
    container.add_singleton(Repo, SqlRepo)
    container.decorate(Repo, _StringAnnotatedDecorator)

    assert container.validate() == []
    assert container.resolve(Repo).get("k") == "str(sql:k)"

    text_graph = container.graph("text")
    assert "__injex_decorated__" not in text_graph
    assert "Repo (inner #1)" in text_graph

    explanation = container.explain(Repo)
    assert "__injex_decorated__" not in explanation
    assert "Repo (inner #1)" in explanation
