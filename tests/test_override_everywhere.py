"""override() must work the same in sync, nested, scoped and async resolution,
and injex.testing.overrides applies several at once."""

import asyncio
import contextlib

from injex import Container
from injex.testing import overrides


class Mailer:
    def send(self) -> str:
        return "real"


class Fake:
    def send(self) -> str:
        return "fake"


class UseCase:
    def __init__(self, mailer: Mailer) -> None:
        self.mailer = mailer


def _container() -> Container:
    c = Container()
    c.add_singleton(Mailer)
    c.add_transient(UseCase)
    return c


def test_override_restores_afterwards():
    c = _container()
    assert c.resolve(UseCase).mailer.send() == "real"
    with c.override(Mailer, instance=Fake()):
        assert c.resolve(UseCase).mailer.send() == "fake"
    assert c.resolve(UseCase).mailer.send() == "real"


def test_nested_overrides_stack_and_unwind():
    c = _container()

    class Fake2:
        def send(self) -> str:
            return "fake2"

    with c.override(Mailer, instance=Fake()):
        with c.override(Mailer, instance=Fake2()):
            assert c.resolve(UseCase).mailer.send() == "fake2"
        assert c.resolve(UseCase).mailer.send() == "fake"
    assert c.resolve(UseCase).mailer.send() == "real"


def test_override_applies_inside_a_scope():
    c = _container()
    with c.override(Mailer, instance=Fake()), c.create_scope() as scope:
        assert scope.resolve(UseCase).mailer.send() == "fake"


def test_override_applies_to_async_resolution():
    async def go() -> tuple[str, str]:
        c = _container()
        with c.override(Mailer, instance=Fake()):
            during = (await c.aresolve(UseCase)).mailer.send()
        after = (await c.aresolve(UseCase)).mailer.send()
        return during, after

    during, after = asyncio.run(go())
    assert during == "fake"
    assert after == "real"


def test_overrides_helper_applies_several_and_restores():
    class Clock:
        def now(self) -> str:
            return "real-time"

    class FrozenClock:
        def now(self) -> str:
            return "frozen"

    class App:
        def __init__(self, mailer: Mailer, clock: Clock) -> None:
            self.mailer = mailer
            self.clock = clock

    c = Container()
    c.add_singleton(Mailer)
    c.add_singleton(Clock)
    c.add_transient(App)

    with overrides(c, {Mailer: Fake(), Clock: FrozenClock()}):
        app = c.resolve(App)
        assert app.mailer.send() == "fake"
        assert app.clock.now() == "frozen"

    restored = c.resolve(App)
    assert restored.mailer.send() == "real"
    assert restored.clock.now() == "real-time"


def test_override_does_not_leak_fake_into_cold_singleton_consumer():
    class Root:
        def __init__(self, mailer: Mailer) -> None:
            self.mailer = mailer

    c = Container()
    c.add_singleton(Mailer)
    c.add_singleton(Root)

    fake = Fake()
    with c.override(Mailer, instance=fake):
        assert c.resolve(Root).mailer is fake

    assert c.resolve(Mailer) is not fake
    assert c.resolve(Root).mailer is not fake
    assert c.resolve(Root).mailer.send() == "real"


def test_override_evicts_warm_singleton_consumer_and_restores_it():
    class Root:
        def __init__(self, mailer: Mailer) -> None:
            self.mailer = mailer

    c = Container()
    c.add_singleton(Mailer)
    c.add_singleton(Root)

    real_root = c.resolve(Root)
    fake = Fake()
    with c.override(Mailer, instance=fake):
        overridden_root = c.resolve(Root)
        assert overridden_root is not real_root
        assert overridden_root.mailer is fake

    assert c.resolve(Root) is real_root
    assert c.resolve(Root).mailer is real_root.mailer


def test_override_keeps_unrelated_warm_singleton_intact():
    builds = 0

    class DbPool:
        def __init__(self) -> None:
            nonlocal builds
            builds += 1

    class Root:
        def __init__(self, mailer: Mailer) -> None:
            self.mailer = mailer

    c = Container()
    c.add_singleton(DbPool)
    c.add_singleton(Mailer)
    c.add_singleton(Root)

    pool = c.resolve(DbPool)
    with c.override(Mailer, instance=Fake()):
        assert c.resolve(DbPool) is pool
        assert c.resolve(Root).mailer.send() == "fake"

    assert c.resolve(DbPool) is pool
    assert builds == 1


def test_override_evicts_transitive_singleton_and_restores_after_exception():
    class Service:
        def __init__(self, mailer: Mailer) -> None:
            self.mailer = mailer

    class Root:
        def __init__(self, service: Service) -> None:
            self.service = service

    c = Container()
    c.add_singleton(Mailer)
    c.add_singleton(Service)
    c.add_singleton(Root)

    real_root = c.resolve(Root)
    try:
        with c.override(Mailer, instance=Fake()):
            assert c.resolve(Root).service.mailer.send() == "fake"
            raise RuntimeError("boom")
    except RuntimeError:
        pass

    assert c.resolve(Root) is real_root
    assert c.resolve(Root).service.mailer.send() == "real"


def test_nested_overrides_isolate_singleton_consumers():
    class Fake2:
        def send(self) -> str:
            return "fake2"

    class Root:
        def __init__(self, mailer: Mailer) -> None:
            self.mailer = mailer

    c = Container()
    c.add_singleton(Mailer)
    c.add_singleton(Root)

    with c.override(Mailer, instance=Fake()):
        assert c.resolve(Root).mailer.send() == "fake"
        with c.override(Mailer, instance=Fake2()):
            assert c.resolve(Root).mailer.send() == "fake2"
        assert c.resolve(Root).mailer.send() == "fake"

    assert c.resolve(Root).mailer.send() == "real"


def test_async_singleton_cancelling_waiter_does_not_cancel_owner():
    async def go() -> None:
        started = asyncio.Event()
        release = asyncio.Event()
        builds = 0

        class Slow:
            pass

        async def make_slow() -> Slow:
            nonlocal builds
            builds += 1
            started.set()
            await release.wait()
            return Slow()

        c = Container()
        c.add_singleton_factory(Slow, make_slow)

        owner = asyncio.create_task(c.aresolve(Slow))
        await started.wait()
        waiter = asyncio.create_task(c.aresolve(Slow))
        await asyncio.sleep(0)

        waiter.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await waiter

        release.set()
        result = await owner
        assert isinstance(result, Slow)
        assert builds == 1
        assert await c.aresolve(Slow) is result

    asyncio.run(go())


def test_async_singleton_cancelling_owner_does_not_break_waiter():
    async def go() -> None:
        started = asyncio.Event()
        release = asyncio.Event()
        builds = 0

        class Slow:
            pass

        async def make_slow() -> Slow:
            nonlocal builds
            builds += 1
            started.set()
            await release.wait()
            return Slow()

        c = Container()
        c.add_singleton_factory(Slow, make_slow)

        owner = asyncio.create_task(c.aresolve(Slow))
        await started.wait()
        waiter = asyncio.create_task(c.aresolve(Slow))
        await asyncio.sleep(0)

        owner.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await owner

        release.set()
        result = await waiter
        assert isinstance(result, Slow)
        assert builds == 1
        assert await c.aresolve(Slow) is result

    asyncio.run(go())


def test_async_singleton_failure_allows_clean_retry():
    async def go() -> None:
        attempts = 0

        class Flaky:
            pass

        async def make_flaky() -> Flaky:
            nonlocal attempts
            attempts += 1
            await asyncio.sleep(0)
            if attempts == 1:
                raise RuntimeError("transient init failure")
            return Flaky()

        c = Container()
        c.add_singleton_factory(Flaky, make_flaky)

        t1 = asyncio.create_task(c.aresolve(Flaky))
        t2 = asyncio.create_task(c.aresolve(Flaky))
        results = await asyncio.gather(t1, t2, return_exceptions=True)
        assert all(isinstance(r, RuntimeError) for r in results)

        obj = await c.aresolve(Flaky)
        assert isinstance(obj, Flaky)
        assert await c.aresolve(Flaky) is obj
        assert attempts == 2

    asyncio.run(go())
