"""Extended DI benchmark suite: async request scopes, FastAPI ASGI overhead,
50-service container startup/validation, and peak memory footprint.

Competitors (dishka, wireup, dependency-injector) are optional: install any
subset to include them in the comparison, or run with only injex + fastapi.

Run from the repository root:

    uv run --with fastapi --with dishka --with wireup --with dependency-injector \
      python benchmarks/resolve_web_and_lifecycle.py
"""

from __future__ import annotations

import asyncio
import gc
import importlib.metadata as metadata
import platform
import statistics
import sys
import time
import tracemalloc
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
from typing import Annotated, Any

import tomllib

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from injex import Container as InjexContainer
from injex import Injected as InjexInjected
from injex.ext.fastapi import setup_injex

try:
    from fastapi import APIRouter, Depends, FastAPI
except ImportError:  # pragma: no cover
    APIRouter = None  # type: ignore[assignment,misc]
    Depends = None  # type: ignore[assignment]
    FastAPI = None  # type: ignore[assignment,misc]

try:
    import dishka
    from dishka import Provider as DishkaProvider
    from dishka import Scope as DishkaScope
    from dishka import from_context as dishka_from_context
    from dishka import make_async_container as dishka_make_async_container
    from dishka import provide as dishka_provide
    from dishka.integrations.fastapi import (
        DishkaRoute,
        FromDishka,
        setup_dishka,
    )
except ImportError:  # pragma: no cover
    dishka = None  # type: ignore[assignment]

try:
    import wireup
    import wireup.integration.fastapi as wireup_fastapi
    from wireup import Injected as WireupInjected
    from wireup import injectable as wireup_injectable
except ImportError:  # pragma: no cover
    wireup = None  # type: ignore[assignment]

try:
    from dependency_injector import containers as di_containers
    from dependency_injector import providers as di_providers
except ImportError:  # pragma: no cover
    di_containers = None  # type: ignore[assignment]
    di_providers = None  # type: ignore[assignment]


# --------------------------------------------------------------------------- #
# Domain graph for async per-request scope & FastAPI ASGI benchmarks
# --------------------------------------------------------------------------- #
class Settings:
    def __init__(self) -> None:
        self.dsn = "sqlite:///:memory:"


class ApiClient:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings


class AsyncSession:
    def __init__(self, client: ApiClient) -> None:
        self.client = client
        self.closed = False

    async def aclose(self) -> None:
        self.closed = True


class UserRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session


class AuditLogger:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session


class RegisterUser:
    def __init__(self, repo: UserRepository, audit: AuditLogger) -> None:
        self.repo = repo
        self.audit = audit


settings = Settings()
app_client = ApiClient(settings)


async def open_async_session(client: ApiClient) -> AsyncIterator[AsyncSession]:
    session = AsyncSession(client)
    try:
        yield session
    finally:
        await session.aclose()


# Wireup requires module-scope decorated types with postponed annotations.
if wireup is not None:

    @wireup_injectable
    class WSettings(Settings):
        pass

    @wireup_injectable
    class WApiClient:
        def __init__(self, settings: WSettings) -> None:
            self.settings = settings

    @wireup_injectable(lifetime="scoped")
    async def w_open_session(client: WApiClient) -> AsyncIterator[AsyncSession]:
        session = AsyncSession(client)  # type: ignore[arg-type]
        try:
            yield session
        finally:
            await session.aclose()

    @wireup_injectable(lifetime="transient")
    class WUserRepository:
        def __init__(self, session: AsyncSession) -> None:
            self.session = session

    @wireup_injectable(lifetime="transient")
    class WAuditLogger:
        def __init__(self, session: AsyncSession) -> None:
            self.session = session

    @wireup_injectable(lifetime="transient")
    class WRegisterUser:
        def __init__(self, repo: WUserRepository, audit: WAuditLogger) -> None:
            self.repo = repo
            self.audit = audit


# --------------------------------------------------------------------------- #
# Scenario 1: Async per-request scope + async generator resource teardown
# --------------------------------------------------------------------------- #
def s1_manual() -> Callable[[], Awaitable[RegisterUser]]:
    async def run() -> RegisterUser:
        session = AsyncSession(app_client)
        try:
            return RegisterUser(UserRepository(session), AuditLogger(session))
        finally:
            await session.aclose()

    return run


def s1_injex() -> Callable[[], Awaitable[RegisterUser]]:
    c = InjexContainer()
    c.add_instance(Settings, settings)
    c.add_singleton(ApiClient)
    c.add_scoped_factory(AsyncSession, open_async_session)
    c.add_transient(UserRepository)
    c.add_transient(AuditLogger)
    c.add_transient(RegisterUser)
    c.assert_valid()

    async def run() -> RegisterUser:
        async with c.ascope() as scope:
            return await scope.aresolve(RegisterUser)

    return run


def s1_dishka() -> Callable[[], Awaitable[RegisterUser]]:
    class P(DishkaProvider):
        s = dishka_from_context(provides=Settings, scope=DishkaScope.APP)
        api = dishka_provide(ApiClient, scope=DishkaScope.APP)
        repo = dishka_provide(UserRepository, scope=DishkaScope.REQUEST, cache=False)
        audit = dishka_provide(AuditLogger, scope=DishkaScope.REQUEST, cache=False)
        ru = dishka_provide(RegisterUser, scope=DishkaScope.REQUEST, cache=False)

        @dishka_provide(scope=DishkaScope.REQUEST)
        async def session(self, client: ApiClient) -> AsyncIterator[AsyncSession]:
            session = AsyncSession(client)
            try:
                yield session
            finally:
                await session.aclose()

    container = dishka_make_async_container(P(), context={Settings: settings})

    async def run() -> RegisterUser:
        async with container() as req:
            return await req.get(RegisterUser)

    return run


def s1_wireup() -> Callable[[], Awaitable[Any]]:
    container = wireup.create_async_container(
        injectables=[
            WSettings,
            WApiClient,
            w_open_session,
            WUserRepository,
            WAuditLogger,
            WRegisterUser,
        ]
    )

    async def run() -> Any:
        async with container.enter_scope() as scoped:
            return await scoped.get(WRegisterUser)

    return run


async def verify_async_scoped(name: str, fn: Callable[[], Awaitable[Any]]) -> None:
    first = await fn()
    second = await fn()
    assert first is not second, f"{name}: root service must be transient"
    assert first.repo.session is first.audit.session, (
        f"{name}: AsyncSession must be shared within one request"
    )
    assert first.repo.session is not second.repo.session, (
        f"{name}: AsyncSession must differ across requests"
    )
    assert first.repo.session.closed is True, (
        f"{name}: AsyncSession must be closed on scope exit"
    )


# --------------------------------------------------------------------------- #
# Scenario 2: FastAPI in-process ASGI request overhead
# --------------------------------------------------------------------------- #
async def asgi_get(app: Any, path: str = "/register") -> int:
    status_code = 0
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "headers": [],
        "client": ("127.0.0.1", 12345),
        "server": ("testserver", 80),
    }

    async def receive() -> dict[str, Any]:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message: dict[str, Any]) -> None:
        nonlocal status_code
        if message["type"] == "http.response.start":
            status_code = int(message["status"])

    await app(scope, receive, send)
    return status_code


async def _fastapi_dep_session() -> AsyncIterator[AsyncSession]:
    session = AsyncSession(app_client)
    try:
        yield session
    finally:
        await session.aclose()


async def _fastapi_dep_repo(
    session: Annotated[AsyncSession, Depends(_fastapi_dep_session)],
) -> UserRepository:
    return UserRepository(session)


async def _fastapi_dep_audit(
    session: Annotated[AsyncSession, Depends(_fastapi_dep_session)],
) -> AuditLogger:
    return AuditLogger(session)


async def _fastapi_dep_uc(
    repo: Annotated[UserRepository, Depends(_fastapi_dep_repo)],
    audit: Annotated[AuditLogger, Depends(_fastapi_dep_audit)],
) -> RegisterUser:
    return RegisterUser(repo, audit)


def s2_fastapi_depends() -> tuple[Any, list[AsyncSession]]:
    seen: list[AsyncSession] = []
    app = FastAPI()

    @app.get("/register")
    async def register(
        uc: Annotated[RegisterUser, Depends(_fastapi_dep_uc)],
    ) -> dict[str, bool]:
        if len(seen) < 2:
            assert uc.repo.session is uc.audit.session
            seen.append(uc.repo.session)
        return {"ok": True}

    return app, seen


def s2_fastapi_injex() -> tuple[Any, list[AsyncSession]]:
    seen: list[AsyncSession] = []
    c = InjexContainer()
    c.add_instance(Settings, settings)
    c.add_singleton(ApiClient)
    c.add_scoped_factory(AsyncSession, open_async_session)
    c.add_transient(UserRepository)
    c.add_transient(AuditLogger)
    c.add_transient(RegisterUser)

    app = FastAPI()

    @app.get("/register")
    async def register(uc: InjexInjected[RegisterUser]) -> dict[str, bool]:
        if len(seen) < 2:
            assert uc.repo.session is uc.audit.session
            seen.append(uc.repo.session)
        return {"ok": True}

    setup_injex(app, c, validate=True)
    return app, seen


def s2_fastapi_dishka() -> tuple[Any, list[AsyncSession]]:
    seen: list[AsyncSession] = []

    class P(DishkaProvider):
        s = dishka_from_context(provides=Settings, scope=DishkaScope.APP)
        api = dishka_provide(ApiClient, scope=DishkaScope.APP)
        repo = dishka_provide(UserRepository, scope=DishkaScope.REQUEST, cache=False)
        audit = dishka_provide(AuditLogger, scope=DishkaScope.REQUEST, cache=False)
        ru = dishka_provide(RegisterUser, scope=DishkaScope.REQUEST, cache=False)

        @dishka_provide(scope=DishkaScope.REQUEST)
        async def session(self, client: ApiClient) -> AsyncIterator[AsyncSession]:
            session = AsyncSession(client)
            try:
                yield session
            finally:
                await session.aclose()

    container = dishka_make_async_container(P(), context={Settings: settings})
    app = FastAPI()
    router = APIRouter(route_class=DishkaRoute)

    @router.get("/register")
    async def register(uc: FromDishka[RegisterUser]) -> dict[str, bool]:
        if len(seen) < 2:
            assert uc.repo.session is uc.audit.session
            seen.append(uc.repo.session)
        return {"ok": True}

    app.include_router(router)
    setup_dishka(container, app)
    return app, seen


def s2_fastapi_wireup() -> tuple[Any, list[AsyncSession]]:
    seen: list[AsyncSession] = []
    container = wireup.create_async_container(
        injectables=[
            WSettings,
            WApiClient,
            w_open_session,
            WUserRepository,
            WAuditLogger,
            WRegisterUser,
        ]
    )
    app = FastAPI()

    @app.get("/register")
    async def register(uc: WireupInjected[WRegisterUser]) -> dict[str, bool]:
        if len(seen) < 2:
            assert uc.repo.session is uc.audit.session
            seen.append(uc.repo.session)
        return {"ok": True}

    wireup_fastapi.setup(container, app)
    return app, seen


async def verify_fastapi_app(
    name: str, app: Any, seen: list[AsyncSession]
) -> None:
    s1 = await asgi_get(app)
    s2 = await asgi_get(app)
    assert s1 == 200 and s2 == 200, f"{name}: expected HTTP 200, got {s1}, {s2}"
    assert len(seen) == 2, f"{name}: expected 2 recorded sessions"
    assert seen[0] is not seen[1], f"{name}: session must differ across requests"
    assert seen[0].closed is True and seen[1].closed is True, (
        f"{name}: session must be closed after request finishes"
    )


# --------------------------------------------------------------------------- #
# Scenario 3 & 4: 50-service DAG startup/validation & peak memory footprint
# --------------------------------------------------------------------------- #
def _generate_dag_classes(count: int = 50) -> list[type]:
    """Generate a deterministic 50-class layered DAG (1-2 deps per service)."""
    classes: list[type] = []
    for i in range(count):
        if i == 0:
            def init0(self: Any) -> None:
                self.idx = 0

            cls = type("Svc0", (), {"__init__": init0})
        elif i == 1:
            dep0 = classes[0]

            def init1(self: Any, a: Any) -> None:
                self.a = a

            init1.__annotations__ = {"a": dep0, "return": None}
            cls = type("Svc1", (), {"__init__": init1})
        else:
            dep_a = classes[i - 1]
            dep_b = classes[i // 2]

            def init_n(self: Any, a: Any, b: Any) -> None:
                self.a = a
                self.b = b

            init_n.__annotations__ = {"a": dep_a, "b": dep_b, "return": None}
            cls = type(f"Svc{i}", (), {"__init__": init_n})
        classes.append(cls)
    return classes


DAG_CLASSES = _generate_dag_classes(50)
WIREUP_DAG_CLASSES = (
    [
        wireup_injectable(lifetime="singleton" if i < 10 else "transient")(cls)
        for i, cls in enumerate(_generate_dag_classes(50))
    ]
    if wireup is not None
    else []
)


def build_dag_injex() -> Any:
    c = InjexContainer()
    for i, cls in enumerate(DAG_CLASSES):
        if i < 10:
            c.add_singleton(cls)
        else:
            c.add_transient(cls)
    c.assert_valid()
    return c.resolve(DAG_CLASSES[-1])


def build_dag_dishka() -> Any:
    p = DishkaProvider(scope=DishkaScope.APP)
    for i, cls in enumerate(DAG_CLASSES):
        p.provide(cls, scope=DishkaScope.APP, cache=(i < 10))
    container = dishka.make_container(p)
    return container.get(DAG_CLASSES[-1])


def build_dag_wireup() -> Any:
    container = wireup.create_sync_container(injectables=WIREUP_DAG_CLASSES)
    with container.enter_scope() as scoped:
        return scoped.get(WIREUP_DAG_CLASSES[-1])


def build_dag_di() -> Any:
    attrs: dict[str, Any] = {}
    for i, cls in enumerate(DAG_CLASSES):
        if i == 0:
            attrs["s0"] = di_providers.Singleton(cls)
        elif i == 1:
            attrs["s1"] = di_providers.Singleton(cls, a=attrs["s0"])
        else:
            prov = di_providers.Singleton if i < 10 else di_providers.Factory
            attrs[f"s{i}"] = prov(cls, a=attrs[f"s{i - 1}"], b=attrs[f"s{i // 2}"])
    container_cls = type("DagDI", (di_containers.DeclarativeContainer,), attrs)
    c = container_cls()
    return getattr(c, f"s{len(DAG_CLASSES) - 1}")()


# --------------------------------------------------------------------------- #
# Harness & reporting
# --------------------------------------------------------------------------- #
async def bench_async(
    name: str,
    fn: Callable[[], Awaitable[Any]],
    *,
    warmup: int = 2_000,
    iterations: int = 20_000,
    rounds: int = 7,
) -> tuple[str, float, float, float]:
    for _ in range(warmup):
        await fn()

    samples: list[float] = []
    gc_was_enabled = gc.isenabled()
    gc.disable()
    try:
        for _ in range(rounds):
            start = time.perf_counter_ns()
            for _ in range(iterations):
                res = await fn()
            end = time.perf_counter_ns()
            assert res is not None
            samples.append((end - start) / iterations)
    finally:
        if gc_was_enabled:
            gc.enable()
    return name, statistics.median(samples), min(samples), max(samples)


def bench_sync(
    name: str,
    fn: Callable[[], Any],
    *,
    warmup: int = 5,
    iterations: int = 50,
    rounds: int = 5,
) -> tuple[str, float, float, float]:
    for _ in range(warmup):
        fn()
    samples: list[float] = []
    for _ in range(rounds):
        start = time.perf_counter_ns()
        for _ in range(iterations):
            res = fn()
        end = time.perf_counter_ns()
        assert res is not None
        samples.append((end - start) / iterations)
    return name, statistics.median(samples), min(samples), max(samples)


def measure_peak_kib(name: str, fn: Callable[[], Any]) -> tuple[str, float]:
    gc.collect()
    tracemalloc.start()
    try:
        res = fn()
        assert res is not None
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    return name, peak / 1024.0


def package_version(name: str) -> str:
    if name == "injex":
        pyproject = Path(__file__).resolve().parents[1] / "pyproject.toml"
        data = tomllib.loads(pyproject.read_text())
        return f"{data['project']['version']} (local checkout)"
    try:
        return metadata.version(name)
    except metadata.PackageNotFoundError:
        return "not installed"


def report_timing(
    title: str,
    results: list[tuple[str, float, float, float]],
    *,
    unit: str = "µs",
    scale: float = 1_000.0,
) -> None:
    print(f"\n{title}")
    print(f"{'library':<24} {'median ' + unit + '/op':>16} {'min..max ' + unit:>18}")
    for name, median, min_v, max_v in sorted(results, key=lambda r: r[1]):
        print(
            f"{name:<24} {median / scale:>16.3f} "
            f"{min_v / scale:>7.3f}..{max_v / scale:<7.3f}"
        )


async def main() -> None:
    print(f"Python: {platform.python_version()} ({platform.machine()})")
    for pkg in ["injex", "fastapi", "dishka", "wireup", "dependency-injector"]:
        print(f"  {pkg}: {package_version(pkg)}")

    # 1. Async per-request scope + async generator resource teardown
    s1_cases: list[tuple[str, Callable[[], Awaitable[Any]]]] = [
        ("manual", s1_manual()),
        ("injex", s1_injex()),
    ]
    if dishka is not None:
        s1_cases.append(("dishka", s1_dishka()))
    if wireup is not None:
        s1_cases.append(("wireup", s1_wireup()))

    for name, fn in s1_cases:
        await verify_async_scoped(f"s1/{name}", fn)
    s1_results = [
        await bench_async(name, fn, warmup=3_000, iterations=30_000, rounds=7)
        for name, fn in s1_cases
    ]
    report_timing(
        "Scenario 1: Async per-request scope + async generator teardown",
        s1_results,
    )

    # 2. FastAPI in-process ASGI request overhead
    if FastAPI is not None:
        s2_apps: list[tuple[str, Any, list[AsyncSession]]] = [
            ("fastapi Depends", *s2_fastapi_depends()),
            ("injex", *s2_fastapi_injex()),
        ]
        if dishka is not None:
            s2_apps.append(("dishka", *s2_fastapi_dishka()))
        if wireup is not None:
            s2_apps.append(("wireup", *s2_fastapi_wireup()))

        s2_results: list[tuple[str, float, float, float]] = []
        for name, app, seen in s2_apps:
            await verify_fastapi_app(f"s2/{name}", app, seen)
            res = await bench_async(
                name,
                lambda _app=app: asgi_get(_app),
                warmup=500,
                iterations=5_000,
                rounds=7,
            )
            s2_results.append(res)
        report_timing(
            "Scenario 2: FastAPI ASGI request (scoped AsyncSession + teardown)",
            s2_results,
        )

    # 3. 50-service DAG container startup + validation + first resolve
    s3_cases: list[tuple[str, Callable[[], Any]]] = [("injex", build_dag_injex)]
    if dishka is not None:
        s3_cases.append(("dishka", build_dag_dishka))
    if wireup is not None:
        s3_cases.append(("wireup", build_dag_wireup))
    if di_containers is not None:
        s3_cases.append(("dependency-injector", build_dag_di))

    s3_results = [
        bench_sync(name, fn, warmup=3, iterations=30, rounds=5)
        for name, fn in s3_cases
    ]
    report_timing(
        "Scenario 3: 50-service DAG startup + validation + first resolve",
        s3_results,
        unit="ms",
        scale=1_000_000.0,
    )

    # 4. Peak traced memory during 50-service DAG build + first resolve
    print("\nScenario 4: Peak traced memory (50-service DAG build + first resolve)")
    print(f"{'library':<24} {'peak KiB':>14}")
    mem_results = [measure_peak_kib(name, fn) for name, fn in s3_cases]
    for name, kib in sorted(mem_results, key=lambda r: r[1]):
        print(f"{name:<24} {kib:>14.1f}")


if __name__ == "__main__":
    asyncio.run(main())
