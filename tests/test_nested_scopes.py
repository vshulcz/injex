"""Tests for nested sync and async scopes with inherited context and teardown."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Iterator

from injex import Container


class RequestCtx:
    def __init__(self, request_id: str) -> None:
        self.request_id = request_id


class JobCtx:
    def __init__(self, job_id: str) -> None:
        self.job_id = job_id


class ScopedState:
    counter = 0

    def __init__(self, req: RequestCtx) -> None:
        ScopedState.counter += 1
        self.id = ScopedState.counter
        self.request_id = req.request_id


class JobHandler:
    def __init__(self, req: RequestCtx, job: JobCtx, state: ScopedState) -> None:
        self.req = req
        self.job = job
        self.state = state


def test_sync_nested_scope_inherits_and_overrides_context_and_isolates_instances() -> (
    None
):
    ScopedState.counter = 0
    container = Container()
    container.add_context(RequestCtx)
    container.add_context(JobCtx)
    container.add_scoped(ScopedState)
    container.add_transient(JobHandler)

    with container.scope(context={RequestCtx: RequestCtx("req-1")}) as parent:
        parent_state = parent.resolve(ScopedState)
        assert parent_state.request_id == "req-1"

        with parent.scope(context={JobCtx: JobCtx("job-a")}) as child_a:
            handler_a = child_a.resolve(JobHandler)
            assert handler_a.req.request_id == "req-1"
            assert handler_a.job.job_id == "job-a"
            assert handler_a.state is not parent_state
            assert child_a.resolve(ScopedState) is handler_a.state

        # Child override does not mutate parent context
        with parent.scope(
            context={RequestCtx: RequestCtx("req-override"), JobCtx: JobCtx("job-b")}
        ) as child_b:
            handler_b = child_b.resolve(JobHandler)
            assert handler_b.req.request_id == "req-override"
            assert handler_b.job.job_id == "job-b"

        assert parent.resolve(RequestCtx).request_id == "req-1"
        assert parent.resolve(ScopedState) is parent_state


def test_sync_nested_scope_teardown_order() -> None:
    events: list[str] = []
    container = Container()

    def make_resource(req: RequestCtx) -> Iterator[str]:
        events.append(f"open:{req.request_id}")
        try:
            yield req.request_id
        finally:
            events.append(f"close:{req.request_id}")

    container.add_context(RequestCtx)
    container.add_scoped_factory(str, make_resource)

    with container.scope(context={RequestCtx: RequestCtx("parent")}) as parent:
        assert parent.resolve(str) == "parent"
        with parent.scope(context={RequestCtx: RequestCtx("child")}) as child:
            assert child.resolve(str) == "child"
        assert events == ["open:parent", "open:child", "close:child"]

    assert events == ["open:parent", "open:child", "close:child", "close:parent"]


def test_async_nested_scope_inherits_context_and_tears_down_in_order() -> None:
    events: list[str] = []
    container = Container()

    async def make_async_res(req: RequestCtx) -> AsyncIterator[str]:
        events.append(f"aopen:{req.request_id}")
        try:
            yield req.request_id
        finally:
            events.append(f"aclose:{req.request_id}")

    container.add_context(RequestCtx)
    container.add_context(JobCtx)
    container.add_scoped_factory(str, make_async_res)
    container.add_scoped(ScopedState)
    container.add_transient(JobHandler)

    async def run() -> None:
        async with container.ascope(
            context={RequestCtx: RequestCtx("areq-1")}
        ) as parent:
            assert await parent.aresolve(str) == "areq-1"
            parent_state = await parent.aresolve(ScopedState)

            async with parent.ascope(context={JobCtx: JobCtx("ajob-1")}) as child:
                handler = await child.aresolve(JobHandler)
                assert handler.req.request_id == "areq-1"
                assert handler.job.job_id == "ajob-1"
                assert handler.state is not parent_state
                assert await child.aresolve(str) == "areq-1"

            assert events == ["aopen:areq-1", "aopen:areq-1", "aclose:areq-1"]
            assert (await parent.aresolve(RequestCtx)).request_id == "areq-1"

        assert events == [
            "aopen:areq-1",
            "aopen:areq-1",
            "aclose:areq-1",
            "aclose:areq-1",
        ]

    asyncio.run(run())
