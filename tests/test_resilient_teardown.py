"""Tests for resilient resource teardown across scopes and containers."""

from __future__ import annotations

import asyncio
import builtins
from collections.abc import AsyncIterator, Iterator
from typing import Any

import pytest

from injex import Container

_EXCEPTION_GROUP: Any = getattr(builtins, "ExceptionGroup", None)


class ResA:
    pass


class ResB:
    pass


def test_sync_scope_closes_all_resources_when_one_raises() -> None:
    events: list[str] = []
    container = Container()

    def make_a() -> Iterator[ResA]:
        events.append("open:a")
        try:
            yield ResA()
        finally:
            events.append("close:a")

    def make_b() -> Iterator[ResB]:
        events.append("open:b")
        try:
            yield ResB()
        finally:
            events.append("close:b")
            raise RuntimeError("b failed")

    container.add_scoped_factory(ResA, make_a)
    container.add_scoped_factory(ResB, make_b)

    with pytest.raises(RuntimeError, match="b failed"), container.scope() as s:
        s.resolve(ResA)
        s.resolve(ResB)

    assert events == ["open:a", "open:b", "close:b", "close:a"]


def test_sync_scope_surfaces_multiple_teardown_errors() -> None:
    events: list[str] = []
    container = Container()

    def make_a() -> Iterator[ResA]:
        events.append("open:a")
        try:
            yield ResA()
        finally:
            events.append("close:a")
            raise ValueError("a failed")

    def make_b() -> Iterator[ResB]:
        events.append("open:b")
        try:
            yield ResB()
        finally:
            events.append("close:b")
            raise RuntimeError("b failed")

    container.add_scoped_factory(ResA, make_a)
    container.add_scoped_factory(ResB, make_b)

    if _EXCEPTION_GROUP is not None:
        with pytest.raises(_EXCEPTION_GROUP) as exc_info, container.scope() as s:
            s.resolve(ResA)
            s.resolve(ResB)
        messages = [str(e) for e in exc_info.value.exceptions]
        assert messages == ["b failed", "a failed"]
    else:
        with pytest.raises((RuntimeError, ValueError)), container.scope() as s:
            s.resolve(ResA)
            s.resolve(ResB)

    assert events == ["open:a", "open:b", "close:b", "close:a"]


def test_async_scope_surfaces_multiple_teardown_errors() -> None:
    events: list[str] = []
    container = Container()

    async def make_a() -> AsyncIterator[ResA]:
        events.append("aopen:a")
        try:
            yield ResA()
        finally:
            events.append("aclose:a")
            raise ValueError("async a failed")

    async def make_b() -> AsyncIterator[ResB]:
        events.append("aopen:b")
        try:
            yield ResB()
        finally:
            events.append("aclose:b")
            raise RuntimeError("async b failed")

    container.add_scoped_factory(ResA, make_a)
    container.add_scoped_factory(ResB, make_b)

    async def run() -> None:
        if _EXCEPTION_GROUP is not None:
            with pytest.raises(_EXCEPTION_GROUP) as exc_info:
                async with container.ascope() as s:
                    await s.aresolve(ResA)
                    await s.aresolve(ResB)
            messages = [str(e) for e in exc_info.value.exceptions]
            assert messages == ["async b failed", "async a failed"]
        else:
            with pytest.raises((RuntimeError, ValueError)):
                async with container.ascope() as s:
                    await s.aresolve(ResA)
                    await s.aresolve(ResB)

    asyncio.run(run())
    assert events == ["aopen:a", "aopen:b", "aclose:b", "aclose:a"]


def test_mixed_scope_closes_sync_resource_when_async_teardown_raises() -> None:
    events: list[str] = []
    container = Container()

    def make_sync() -> Iterator[ResA]:
        events.append("open:sync")
        try:
            yield ResA()
        finally:
            events.append("close:sync")

    async def make_async() -> AsyncIterator[ResB]:
        events.append("open:async")
        try:
            yield ResB()
        finally:
            events.append("close:async")
            raise RuntimeError("async teardown boom")

    container.add_scoped_factory(ResA, make_sync)
    container.add_scoped_factory(ResB, make_async)

    async def run() -> None:
        with pytest.raises(RuntimeError, match="async teardown boom"):
            async with container.scope() as s:
                s.resolve(ResA)
                await s.aresolve(ResB)

    asyncio.run(run())
    assert events == ["open:sync", "open:async", "close:async", "close:sync"]


def test_container_close_and_aclose_finalize_remaining_singletons() -> None:
    events: list[str] = []
    container = Container()

    def make_sync_a() -> Iterator[ResA]:
        events.append("open:sync_a")
        try:
            yield ResA()
        finally:
            events.append("close:sync_a")

    def make_sync_b() -> Iterator[ResB]:
        events.append("open:sync_b")
        try:
            yield ResB()
        finally:
            events.append("close:sync_b")
            raise RuntimeError("singleton sync b failed")

    container.add_singleton_factory(ResA, make_sync_a)
    container.add_singleton_factory(ResB, make_sync_b)

    container.resolve(ResA)
    container.resolve(ResB)

    with pytest.raises(RuntimeError, match="singleton sync b failed"):
        container.close()

    assert events == ["open:sync_a", "open:sync_b", "close:sync_b", "close:sync_a"]
