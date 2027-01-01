"""Tests for async singleton single-flight, nested builds, and cycle safety."""

from __future__ import annotations

import asyncio

import pytest

from injex import Container
from injex.errors import CyclicDependencyException


class InnerPool:
    def __init__(self, label: str) -> None:
        self.label = label


class OuterClient:
    def __init__(self, pool: InnerPool) -> None:
        self.pool = pool


class CycleA:
    def __init__(self, b: CycleB) -> None:
        self.b = b


class CycleB:
    def __init__(self, a: CycleA) -> None:
        self.a = a


def test_concurrent_nested_async_singletons_build_once_without_deadlock() -> None:
    inner_calls = 0
    outer_calls = 0
    container = Container()

    async def build_inner() -> InnerPool:
        nonlocal inner_calls
        inner_calls += 1
        await asyncio.sleep(0.02)
        return InnerPool("pg-pool")

    async def build_outer(pool: InnerPool) -> OuterClient:
        nonlocal outer_calls
        outer_calls += 1
        await asyncio.sleep(0.02)
        return OuterClient(pool)

    container.add_singleton_factory(InnerPool, build_inner)
    container.add_singleton_factory(OuterClient, build_outer)

    async def run() -> None:
        results = await asyncio.gather(
            *(container.aresolve(OuterClient) for _ in range(20))
        )
        assert inner_calls == 1
        assert outer_calls == 1
        first = results[0]
        assert all(item is first for item in results)
        assert first.pool.label == "pg-pool"

    asyncio.run(run())


def test_cyclic_async_singleton_factories_raise_instead_of_deadlocking() -> None:
    container = Container()

    async def build_a(b: CycleB) -> CycleA:
        await asyncio.sleep(0)
        return CycleA(b)

    async def build_b(a: CycleA) -> CycleB:
        await asyncio.sleep(0)
        return CycleB(a)

    container.add_singleton_factory(CycleA, build_a)
    container.add_singleton_factory(CycleB, build_b)

    async def run() -> None:
        with pytest.raises(CyclicDependencyException):
            await asyncio.wait_for(container.aresolve(CycleA), timeout=1.0)

    asyncio.run(run())


def test_failed_async_singleton_build_recovers_on_retry() -> None:
    attempts = 0
    container = Container()

    async def flaky_pool() -> InnerPool:
        nonlocal attempts
        attempts += 1
        await asyncio.sleep(0)
        if attempts == 1:
            raise RuntimeError("transient connection error")
        return InnerPool("recovered")

    container.add_singleton_factory(InnerPool, flaky_pool)

    async def run() -> None:
        with pytest.raises(RuntimeError, match="transient connection error"):
            await container.aresolve(InnerPool)
        pool = await container.aresolve(InnerPool)
        assert pool.label == "recovered"
        assert attempts == 2

    asyncio.run(run())


def test_cancelling_one_waiter_does_not_abort_shared_async_singleton() -> None:
    calls = 0
    started = asyncio.Event()
    release = asyncio.Event()
    container = Container()

    async def slow_pool() -> InnerPool:
        nonlocal calls
        calls += 1
        started.set()
        await release.wait()
        return InnerPool("shared")

    container.add_singleton_factory(InnerPool, slow_pool)

    async def run() -> None:
        waiter_1 = asyncio.create_task(container.aresolve(InnerPool))
        await started.wait()
        waiter_2 = asyncio.create_task(container.aresolve(InnerPool))
        await asyncio.sleep(0)

        waiter_1.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiter_1

        release.set()
        result = await waiter_2
        assert result.label == "shared"
        assert calls == 1

    asyncio.run(run())
