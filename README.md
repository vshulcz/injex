<div align="center">

# Injex

**Fast, zero-dependency typed dependency injection for Python.**

`0.333 µs/op` resolves · CI graph & route validation · `Injected[T]` across 8 web frameworks, CLIs, and workers · `Generic[T]`, `NewType`, nested scopes, and pytest I/O isolation.

[![Build](https://github.com/vshulcz/injex/actions/workflows/ci.yml/badge.svg)](https://github.com/vshulcz/injex/actions/workflows/ci.yml)
[![PyPI](https://img.shields.io/pypi/v/injex.svg)](https://pypi.org/project/injex/)
[![Downloads](https://static.pepy.tech/badge/injex/month)](https://pepy.tech/project/injex)
[![Coverage](https://codecov.io/gh/vshulcz/injex/branch/main/graph/badge.svg)](https://codecov.io/gh/vshulcz/injex)
[![Python](https://img.shields.io/badge/python-3.10%E2%80%933.14-blue)](https://pypi.org/project/injex/)
[![License](https://img.shields.io/github/license/vshulcz/injex.svg)](https://github.com/vshulcz/injex/blob/main/LICENSE)
[![OpenSSF Scorecard](https://api.scorecard.dev/projects/github.com/vshulcz/injex/badge)](https://scorecard.dev/viewer/?uri=github.com/vshulcz/injex)

[Docs](https://vshulcz.github.io/injex/) · [15-Second Example](#15-second-example) · [Benchmarks](#benchmarks) · [Comparison](#how-injex-compares) · [API](#api-at-a-glance) · [Examples](https://github.com/vshulcz/injex/tree/main/examples)

</div>

```bash
pip install injex
```

Domain classes stay plain Python — normal constructors, normal type hints, zero `injex` imports. Wire your service graph once at the composition root, verify every service and route in CI before anything starts, and reuse that graph across FastAPI, workers, CLIs, and tests.

## 15-second example

```python
# domain.py — zero injex imports
class OrderRepo:
    def save(self, sku: str) -> int: ...

class CreateOrder:
    def __init__(self, repo: OrderRepo):
        self.repo = repo

    def execute(self, sku: str) -> int:
        return self.repo.save(sku)
```

```python
# app.py — composition root + decorator-free FastAPI route
from fastapi import FastAPI
from injex import Container, Injected
from injex.ext.fastapi import setup_injex

container = Container()
container.add_scoped(OrderRepo)
container.add_transient(CreateOrder)

app = FastAPI()
setup_injex(app, container)  # per-request scope + startup validation

@app.post("/orders")
async def create_order(sku: str, use_case: Injected[CreateOrder]):
    return {"id": use_case.execute(sku)}
```

Validate both the container graph and every framework route in CI without opening a DB pool or HTTP client:

```bash
injex check app:container --routes app:app --forbid myapp.domain:myapp.infra
# OK: app:container — dependency graph is valid (exits 0; exits 1 on any break)
```

![Injex validates the dependency graph before startup](https://raw.githubusercontent.com/vshulcz/injex/main/site/assets/validate-demo.gif)

---

## CI graph & route contract

Most DI containers stop at resolving objects. Injex turns your dependency graph into a CI contract:

- **Static graph & entrypoint checks** — `validate()`, `validate_entrypoints()`, and `injex check --routes module:app` catch missing registrations, missing type hints, cycles, captive scoped dependencies, dead registrations (`--root`), and broken route/CLI/worker parameters without constructing a single service.
- **Architecture rules** — `container.forbid_dependency("myapp.domain", "myapp.infra")` (or `--forbid`) blocks cross-layer leaks in CI.
- **Snapshots, diffs, HTML viewer & mypy plugin** — export graphs as `json`, `mermaid`, `dot`, `html` (self-contained interactive viewer), or `text`, diff PRs with `injex diff`, inspect any service tree with `injex explain`, type-check registrations with `injex.ext.mypy`, and run checks on every commit via `.pre-commit-hooks.yaml` (`id: injex-check`).

```bash
injex check myapp.bootstrap:container \
  --routes myapp.api:app \
  --forbid myapp.domain:myapp.infra \
  --snapshot graph.snapshot.json \
  --root myapp.api:CheckoutController

injex explain myapp.bootstrap:container myapp.orders:CheckoutService
injex diff main.graph.json pr.graph.json
```

Missing bindings report the exact resolution path and suggest the nearest registered name:

```text
Repo: Dependency 'session' is not registered: Session.
  Path: Handler -> UseCase -> Repo -> session
  Hint: Did you mean Sesion?
```

## Modern Python typing out of the box

Closed and open parameterized `Generic[T]` (with `TypeVar` substitution on sync, async, and compiled fast paths), distinct `NewType` keys, lazy factories, multi-binding collections, and named bindings all work natively:

```python
from collections.abc import Awaitable, Callable
from typing import Annotated, Generic, NewType, TypeVar
from injex import Container, Module, Named

T = TypeVar("T")
DatabaseUrl = NewType("DatabaseUrl", str)

class Repo(Generic[T]):
    def __init__(self, dsn: DatabaseUrl):
        self.dsn = dsn

class OrderService:
    def __init__(
        self,
        orders: Repo[Order],                         # open Generic[T] substitution
        channels: list[NotificationChannel],         # automatic multi-binding collection
        mailer: Callable[[], HeavyMailer],           # lazy factory (resolved on demand)
        cache: Annotated[Cache, Named("primary")],   # named dependency
    ): ...

infra = Module("infra")
infra.add_instance(DatabaseUrl, DatabaseUrl("postgres://..."))
infra.add_scoped(Repo)                               # matches Repo[Order], Repo[User], ...
infra.add_singleton(EmailChannel, provides=[NotificationChannel], allow_multiple=True)
infra.add_singleton(SlackChannel, provides=[NotificationChannel], allow_multiple=True)

container = Container(strict=True).include(infra, app_module)
```

## Async resources, nested scopes & tracing

Generator factories (`def` / `async def`) are managed resources finalized in strict LIFO order. Even if one finalizer raises, every remaining resource still closes (multiple teardown errors raise `ExceptionGroup` on Python 3.11+). Async singletons are cycle-safe, and child scopes inherit parent context while isolating scoped instances and teardown:

```python
async def open_pool(settings: Settings):     # singleton resource -> container.aclose()
    pool = await create_pool(settings.database_url)
    try:
        yield pool
    finally:
        await pool.aclose()

async def db_session(pool: Pool):            # scoped resource -> scope exit
    session = await pool.acquire()
    try:
        yield session
    finally:
        await session.aclose()

container.add_singleton(Pool, factory=open_pool)
container.add_scoped(Session, factory=db_session)

with container.trace() as report:            # opt-in profiling, 0% overhead when off
    async with container.scope(context={Request: req}) as req_scope:
        async with req_scope.scope(context={TenantId: tid}) as sub_scope:
            svc = await sub_scope.aresolve(CheckoutService)

print(report.summary())
```

Sync `resolve()` raises `AsyncResolutionRequiredException` if a subgraph requires async work, so you never silently receive an un-awaited coroutine.

## Safe tests by default

Tag external I/O boundaries once with `mark_external()` and run tests through `isolated()` or the auto-registered pytest plugin (`injex_scope`, `injex_isolated`, `@pytest.mark.injex_override`). Any unmocked external service fails loudly with `UnmockedDependencyException` instead of hitting the network:

```python
container.mark_external(PaymentGateway)

# Standalone override (accepts an instance, class, or factory):
with container.override(PaymentGateway, FakeGateway()):
    container.resolve(CheckoutService).checkout("book", 42)

# With pytest (define an `injex_container` fixture in conftest.py):
@pytest.mark.injex_override({PaymentGateway: FakeGateway()})
def test_checkout(injex_isolated):
    svc = injex_isolated.resolve(CheckoutService)
    assert svc.checkout("book", 42)
```

## One graph across every entrypoint

Use `Injected[T]` consistently across web frameworks, CLIs, and background workers, or call any plain function with `container.call(fn, **overrides)` / `acall()`:

| Layer | Integration | Pattern |
| --- | --- | --- |
| **FastAPI** | `injex.ext.fastapi` | `setup_injex(app, container)` + decorator-free `Injected[T]` (HTTP, WebSockets, nested `Depends`) |
| **Starlette, Litestar, Flask, Quart, Sanic, aiohttp, Django** | `injex.ext.<framework>` | Per-request scope middleware + `@inject` for `Injected[T]` |
| **FastMCP / MCP servers** | `injex.ext.fastmcp` | `setup_fastmcp(mcp, container, validate=True)` / `@inject_tool(container)` (strips `Injected[T]` from tool JSON Schema) |
| **Typer / Click** | `injex.ext.cli` | `@wire(container)` + `Injected[T]` / `Inject()` |
| **aiogram, FastStream, Taskiq, Celery** | `injex.ext.<framework>` | Dedicated middleware/hook + `Injected[T]` (`injex.ext.tasks` for RQ/arq/dramatiq) |
| **Any Python function** | Core `Container` | `container.call(fn, **overrides)` / `await container.acall(fn)` |
| **Auto-discovery (optional)** | Core `Container` | `@injectable` + `container.scan(myapp.services)` |

---

## Benchmarks

Injex compiles and caches a flat creator per service graph. On the project benchmark (singleton config + client, transient repository, email sender, audit log, and use-case; Python 3.13.5 / macOS arm64):

![Injex Resolve Benchmark](https://raw.githubusercontent.com/vshulcz/injex/main/site/assets/benchmark-chart.svg)

| Library | Median resolve time | vs Injex |
| --- | ---: | ---: |
| manual wiring | `0.266 µs/op` | 0.8x |
| **Injex** | **`0.333 µs/op`** | **1.0x** |
| dishka | `0.786 µs/op` | 2.4x slower |
| Wireup (same scope) | `0.872 µs/op` | 2.6x slower |
| Wireup (scope per op) | `1.544 µs/op` | 4.6x slower |
| dependency-injector | `1.709 µs/op` | 5.1x slower |
| lagom | `9.487 µs/op` | 28.5x slower |
| punq | `56.982 µs/op` | 171x slower |

Extended suite (`benchmarks/resolve_web_and_lifecycle.py`, Python 3.12.13 / macOS arm64; `fastapi 0.170.9`, `dishka 1.10.1`, `wireup 2.14.0`, `dependency-injector 4.49.1`):

| Library | Async scope + teardown | FastAPI ASGI req | 50-svc DAG startup + validate | Peak memory (50-svc) |
| --- | ---: | ---: | ---: | ---: |
| **Injex** | **`4.56 µs/op`** | **`47.32 µs/op`** | **`1.07 ms`** | **`90.9 KiB`** |
| dishka | `6.85 µs/op` | `60.29 µs/op` | `19.83 ms` | `388.9 KiB` |
| Wireup | `5.12 µs/op` | `252.19 µs/op` | `24.20 ms` | `569.6 KiB` |
| dependency-injector | — | — | `4.00 ms` | `98.9 KiB` |
| FastAPI `Depends` | — | `96.72 µs/op` | — | — |

Synthetic and graph-specific — measure your own app. Reproduce locally:

```bash
uv run --with punq --with lagom --with dependency-injector --with wireup --with dishka \
  python benchmarks/resolve_graph.py
```

See [performance notes](https://github.com/vshulcz/injex/blob/main/docs/performance.md) for the full table and methodology.

## How Injex compares

| Capability | Injex | dishka | Wireup | dependency-injector |
| --- | :---: | :---: | :---: | :---: |
| Zero runtime dependencies | ✅ | ✅ | ❌ | ✅ (Cython) |
| Median resolve speed (benchmark) | **`0.333 µs`** | `0.786 µs` | `0.872 µs` | `1.709 µs` |
| Pure domain classes (no DI imports) | ✅ | ✅ | ⚠️ (`@injectable`) | ✅ |
| Static CI graph & route CLI (`--routes`, pre-commit) | ✅ | ❌ | ❌ | ❌ |
| Architecture rules (`forbid_dependency`) & graph diffs | ✅ | ❌ | ❌ | ❌ |
| Closed & open `Generic[T]`, `NewType`, lazy factories | ✅ | ✅ | partial | ❌ |
| `Injected[T]` across web, CLI & task runners | ✅ (8 web + CLI + 7 workers) | ✅ (`FromDishka`) | ✅ | ⚠️ (`Provide`) |
| Nested scopes & resilient LIFO teardown | ✅ (`ExceptionGroup`) | ✅ (custom ladders) | ⚠️ (2-tier) | ⚠️ (manual) |
| Built-in pytest plugin & unmocked I/O guard | ✅ (`mark_external`) | ❌ | ❌ | ❌ |
| Opt-in resolution tracing (`trace()`) | ✅ (0% idle overhead) | ❌ | ❌ | ❌ |
| Config / env provider DSL | ❌ | ❌ | ❌ | ✅ |

**When to pick another tool:** use `dependency-injector` if you want a YAML/env configuration provider DSL (Injex pairs with `pydantic-settings`), or `dishka` if you need custom multi-tier scope enums (`APP -> REQUEST -> ACTION -> STEP`). See the full [comparison guide](https://github.com/vshulcz/injex/blob/main/docs/comparison.md) and [compared to larger DI frameworks](https://github.com/vshulcz/injex/blob/main/docs/di-frameworks.md).

## API at a glance

| Method | Purpose |
| --- | --- |
| `add_singleton/transient/scoped(T, Impl, factory=..., instance=..., provides=[...])` | Register a class, factory, generator resource, instance, closed/open `Generic[T]`, or `NewType` (`allow_multiple=True` for collections). |
| `Module("name", when=...)` + `container.include(*mods, when=...)` | Compose modular and conditional wiring without shared runtime state. |
| `decorate(T, fn)` | Wrap an existing registration with middleware/decorators while preserving its lifestyle. |
| `add_context(T)` | Declare per-scope context values supplied via `scope(context={T: value})`. |
| `resolve(T)` / `resolve_all(T)` / `aresolve(T)` / `aresolve_all(T)` | Sync and async resolution (auto-injects `list[T]`, `Sequence[T]`, and lazy `Callable[[], T]` / `Callable[[], Awaitable[T]]`). |
| `call(fn, **overrides)` / `acall(fn, **overrides)` | Invoke any function with its annotated dependencies injected. |
| `scope(name=...)` / `ascope(name=...)` / `scope.scope(name=...)` | Unified sync/async scopes with optional named levels (`Container(scopes=...)`), nested child scopes, and resilient LIFO teardown. |
| `override(T, target)` / `isolated(container)` / `mark_external(T)` | Swap dependencies in tests and fail fast on unmocked external I/O. |
| `validate()` / `validate_entrypoints()` / `assert_valid()` / `forbid_dependency()` | Verify wiring, routes, captive scopes, and layer boundaries before startup (`injex check`, `explain`, `diff`). |
| `graph(fmt=...)` / `explain(T)` / `trace()` | Export `text`/`json`/`mermaid`/`dot`/`html` ([live demo](https://vshulcz.github.io/injex/graph-demo.html)), inspect trees, or profile timings. |
| `scan(module)` / `close()` / `aclose()` | Register `@injectable` classes and finalize singleton resources on shutdown. |

## Documentation & examples

- [Docs site](https://vshulcz.github.io/injex/) ·
  [Interactive graph demo](https://vshulcz.github.io/injex/graph-demo.html) ·
  [Tutorial](https://github.com/vshulcz/injex/blob/main/docs/tutorial.md) ·
  [API reference](https://github.com/vshulcz/injex/blob/main/docs/api.md) ·
  [Validation & CI](https://github.com/vshulcz/injex/blob/main/docs/validation.md) ·
  [Async](https://github.com/vshulcz/injex/blob/main/docs/async.md)
- [vs FastAPI Depends](https://github.com/vshulcz/injex/blob/main/docs/fastapi-depends.md) ·
  [Recipes](https://github.com/vshulcz/injex/blob/main/docs/recipes.md) ·
  [Migrating from dishka](https://github.com/vshulcz/injex/blob/main/docs/migrating-from-dishka.md) ·
  [Migrating from dependency-injector](https://github.com/vshulcz/injex/blob/main/docs/migrating-from-dependency-injector.md) ·
  [Migrating from factories](https://github.com/vshulcz/injex/blob/main/docs/migrating-from-factories.md) ·
  [Performance](https://github.com/vshulcz/injex/blob/main/docs/performance.md)
- Examples:
  [FastAPI UoW + decorate + WS](https://github.com/vshulcz/injex/blob/main/examples/fastapi_uow_app.py),
  [FastMCP server](https://github.com/vshulcz/injex/blob/main/examples/fastmcp_server.py),
  [named scopes](https://github.com/vshulcz/injex/blob/main/examples/named_scopes_ws.py),
  [shared FastAPI + worker + pytest](https://github.com/vshulcz/injex/tree/main/examples/shared_graph),
  [async FastAPI](https://github.com/vshulcz/injex/blob/main/examples/fastapi_async.py),
  [FastAPI integration](https://github.com/vshulcz/injex/blob/main/examples/fastapi_ext.py),
  [CLI injection](https://github.com/vshulcz/injex/blob/main/examples/cli_injection.py),
  [background worker](https://github.com/vshulcz/injex/blob/main/examples/worker.py),
  [clean architecture](https://github.com/vshulcz/injex/blob/main/examples/clean_architecture.py),
  [config injection](https://github.com/vshulcz/injex/blob/main/examples/config_injection.py),
  [testing](https://github.com/vshulcz/injex/blob/main/examples/testing.py),
  [scopes](https://github.com/vshulcz/injex/blob/main/examples/scoped.py)

## Contributing

Contributions are welcome when they keep the API clean, tested, and dependency-free. See [CONTRIBUTING.md](https://github.com/vshulcz/injex/blob/main/CONTRIBUTING.md).

Thanks to [Muhammad Saqib Atif](https://github.com/msaqibatifj), [mahek](https://github.com/mahek56), [oppnc](https://github.com/oppnc), [YuuGR1337](https://github.com/YuuGR1337), [ankitaparasher04](https://github.com/ankitaparasher04), and [SuNeK9](https://github.com/SuNeK9) for improving Injex.
