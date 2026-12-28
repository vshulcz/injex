"""Milestone 4: opt-in container.trace() lifecycle diagnostics & startup profiling."""

from __future__ import annotations

import asyncio
import time

from injex import Container


class SlowDb:
    def __init__(self) -> None:
        time.sleep(0.01)


class UserRepo:
    def __init__(self, db: SlowDb) -> None:
        self.db = db


class OrderService:
    def __init__(self, repo: UserRepo) -> None:
        self.repo = repo


def test_trace_records_sync_resolution_timings_and_cache_hits() -> None:
    container = Container()
    container.add_singleton(SlowDb)
    container.add_scoped(UserRepo)
    container.add_transient(OrderService)

    with container.trace() as report, container.create_scope() as scope:
        scope.resolve(OrderService)
        scope.resolve(OrderService)

    assert len(report.events) >= 4
    # SlowDb constructed once (singleton), UserRepo constructed once then cached
    slow_events = [e for e in report.events if e.service == "SlowDb"]
    assert len(slow_events) == 1
    assert slow_events[0].cached is False
    assert slow_events[0].duration_ms >= 5.0

    repo_events = [e for e in report.events if e.service == "UserRepo"]
    assert len(repo_events) == 2
    assert repo_events[0].cached is False
    assert repo_events[1].cached is True

    assert report.constructions >= 3
    assert report.cache_hits >= 1
    slowest = report.slowest(1)
    assert slowest[0].service in ("OrderService", "UserRepo", "SlowDb")

    summary = report.summary()
    assert "OrderService" in summary
    assert "SlowDb" in summary
    assert "cached" in summary

    data = report.to_dict()
    assert data["constructions"] == report.constructions
    assert data["cache_hits"] == report.cache_hits
    assert len(data["events"]) == len(report.events)


def test_trace_records_async_resolution_and_restores_fast_path_on_exit() -> None:
    container = Container()

    async def make_db() -> SlowDb:
        await asyncio.sleep(0.01)
        return SlowDb()

    container.add_singleton_factory(SlowDb, make_db)
    container.add_transient(UserRepo)

    async def run() -> None:
        with container.trace() as report:
            await container.aresolve(UserRepo)
            await container.aresolve(UserRepo)

        db_events = [e for e in report.events if e.service == "SlowDb"]
        assert len(db_events) == 2
        assert db_events[0].cached is False
        assert db_events[0].async_resolved is True
        assert db_events[1].cached is True

    asyncio.run(run())

    # After trace exits, compiled fast path resumes cleanly
    c2 = Container()
    c2.add_singleton(SlowDb)
    with c2.trace() as r2:
        c2.resolve(SlowDb)
        assert c2._noscope_creators == {}
    assert len(r2.events) == 1
    assert c2._trace_report is None
    c2.resolve(SlowDb)
    assert SlowDb in c2._noscope_creators
