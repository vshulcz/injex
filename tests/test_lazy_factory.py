"""Tests for lazy factory injection: Callable[[], T] and Callable[[], Awaitable[T]]."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Annotated

from injex import Container, Named


class HeavyClient:
    created = 0

    def __init__(self) -> None:
        HeavyClient.created += 1
        self.id = HeavyClient.created


class LazySyncConsumer:
    def __init__(self, get_client: Callable[[], HeavyClient]) -> None:
        self.get_client = get_client


class NamedClient:
    def __init__(self, region: str) -> None:
        self.region = region


class LazyNamedConsumer:
    def __init__(
        self, get_eu: Callable[[], Annotated[NamedClient, Named("eu")]]
    ) -> None:
        self.get_eu = get_eu


class AsyncClient:
    created = 0

    def __init__(self) -> None:
        AsyncClient.created += 1
        self.id = AsyncClient.created


class LazyAsyncConsumer:
    def __init__(self, get_client: Callable[[], Awaitable[AsyncClient]]) -> None:
        self.get_client = get_client


def test_lazy_sync_factory_defers_creation_and_respects_lifestyle() -> None:
    HeavyClient.created = 0
    container = Container()
    container.add_transient(HeavyClient)
    container.add_transient(LazySyncConsumer)

    assert container.validate() == []

    consumer = container.resolve(LazySyncConsumer)
    assert HeavyClient.created == 0

    c1 = consumer.get_client()
    c2 = consumer.get_client()
    assert isinstance(c1, HeavyClient)
    assert isinstance(c2, HeavyClient)
    assert c1 is not c2
    assert HeavyClient.created == 2


def test_lazy_sync_factory_respects_scoped_lifestyle() -> None:
    HeavyClient.created = 0
    container = Container()
    container.add_scoped(HeavyClient)
    container.add_scoped(LazySyncConsumer)

    assert container.validate() == []

    with container.scope() as s:
        consumer = s.resolve(LazySyncConsumer)
        assert HeavyClient.created == 0
        c1 = consumer.get_client()
        c2 = consumer.get_client()
        assert c1 is c2
        assert HeavyClient.created == 1


def test_lazy_sync_factory_with_named_annotation() -> None:
    container = Container()
    container.add_instance(NamedClient, NamedClient("eu-west-1"), name="eu")
    container.add_transient(LazyNamedConsumer)

    assert container.validate() == []

    consumer = container.resolve(LazyNamedConsumer)
    client = consumer.get_eu()
    assert client.region == "eu-west-1"


def test_lazy_async_factory_defers_and_awaits_in_scope() -> None:
    AsyncClient.created = 0
    container = Container()

    async def build_async_client() -> AsyncClient:
        await asyncio.sleep(0)
        return AsyncClient()

    container.add_scoped_factory(AsyncClient, build_async_client)
    container.add_scoped(LazyAsyncConsumer)

    assert container.validate() == []

    async def run() -> None:
        async with container.ascope() as s:
            consumer = await s.aresolve(LazyAsyncConsumer)
            assert AsyncClient.created == 0
            c1 = await consumer.get_client()
            c2 = await consumer.get_client()
            assert isinstance(c1, AsyncClient)
            assert c1 is c2
            assert AsyncClient.created == 1

    asyncio.run(run())


def test_explicit_callable_registration_takes_precedence() -> None:
    HeavyClient.created = 0
    sentinel = HeavyClient()
    container = Container()
    container.add_transient(HeavyClient)
    container.add_instance(Callable[[], HeavyClient], lambda: sentinel)
    container.add_transient(LazySyncConsumer)

    consumer = container.resolve(LazySyncConsumer)
    assert consumer.get_client() is sentinel


def test_validate_reports_missing_target_of_lazy_factory() -> None:
    container = Container()
    container.add_transient(LazySyncConsumer)

    errors = container.validate()
    assert len(errors) == 1
    assert errors[0].code == "missing_dependency"
    assert "HeavyClient" in errors[0].message
