# Injex

[![Build](https://github.com/vshulcz/injex/actions/workflows/ci.yml/badge.svg)](https://github.com/vshulcz/injex/actions/workflows/ci.yml)
[![PyPI](https://img.shields.io/pypi/v/injex.svg)](https://pypi.org/project/injex/)
[![Downloads](https://static.pepy.tech/badge/injex/month)](https://pepy.tech/project/injex)
[![Coverage](https://codecov.io/gh/vshulcz/injex/branch/main/graph/badge.svg)](https://codecov.io/gh/vshulcz/injex)
[![Python](https://img.shields.io/badge/python-3.10%E2%80%933.14-blue)](https://pypi.org/project/injex/)
[![License](https://img.shields.io/github/license/vshulcz/injex.svg)](https://github.com/vshulcz/injex/blob/main/LICENSE)
[![OpenSSF Scorecard](https://api.scorecard.dev/projects/github.com/vshulcz/injex/badge)](https://scorecard.dev/viewer/?uri=github.com/vshulcz/injex)

**One typed service graph for FastAPI, workers, CLIs, and tests. Catches missing
dependencies, cycles, and captive scoped dependencies in CI before anything starts,
with zero runtime dependencies.**

Wire your services once at the composition root, validate the graph without
constructing any clients or pools, then reuse that graph across HTTP routes,
background jobs, CLI commands, and pytest. Domain classes stay plain Python: normal
constructors, normal type hints, no Injex imports or decorators.

![Injex validates the dependency graph before startup](https://raw.githubusercontent.com/vshulcz/injex/main/site/assets/validate-demo.gif)

```bash
pip install injex
```

## Catch a broken graph in 60 seconds

```python
# bootstrap.py
from injex import Container


class Mailer:
    def send(self, email: str, text: str) -> None:
        print(f"Sent to {email}: {text}")


class SendReceipt:
    def __init__(self, mailer: Mailer):
        self.mailer = mailer

    def execute(self, email: str) -> None:
        self.mailer.send(email, "Payment received")


def build_container() -> Container:
    c = Container()
    c.add_transient(SendReceipt)
    # c.add_singleton(Mailer)  # uncomment after the first check
    return c
```

Run the CI gate without opening any socket, pool, or service:

```bash
python -m injex check bootstrap:build_container
# FAIL: bootstrap:build_container — 1 error(s):
#   - SendReceipt: Dependency 'mailer' is not registered: Mailer. Resolution path: SendReceipt -> mailer.
# (exits 1)
```

Uncomment `c.add_singleton(Mailer)` and run it again:

```bash
python -m injex check bootstrap:build_container
# OK: bootstrap:build_container — dependency graph is valid
# (exits 0)

# Machine-readable JSON for CI pipelines:
python -m injex check bootstrap:build_container --format json
```

Then reuse `build_container()` from your API, worker, CLI, or tests. See the
complete runnable
[shared FastAPI + worker + pytest example](https://github.com/vshulcz/injex/tree/main/examples/shared_graph).

## What makes it different

Most small DI containers stop at "resolve a graph." Injex turns the wiring into a
verifiable contract:

- **Static graph checks in CI** — catches missing registrations, missing
  annotations, cycles, captive scoped dependencies, dead code (`roots=...`), and
  forbidden cross-layer imports (`forbid_dependency("app.domain", "app.infra")`)
  without constructing a single client or pool.
- **Pure domain classes + decorator-free FastAPI** — no `@injectable` on domain
  types, no `@inject` on FastAPI routes: just `svc: Injected[OrderService]`.
- **Safe tests by default** — mark external I/O with `mark_external(PaymentGateway)`
  and use `isolated()` or the built-in pytest plugin (`injex_isolated` +
  `@pytest.mark.injex_override({...})`) so an unmocked client fails loudly instead
  of hitting the network.
- **Graph diffs, `explain()`, and opt-in `trace()`** — snapshot the graph as JSON
  (`injex graph --format json`), diff PRs (`injex diff`), explain any service tree
  (`container.explain(OrderService)`), and profile startup/request timings with
  `with container.trace() as report:` (0% overhead when off).

```python
errors = container.validate()       # list of problems, nothing constructed
container.assert_valid()            # or raise with Path + Hint
```

Run the same checks in CI (including route handlers and pre-commit), no test harness needed:

```bash
injex check myapp.bootstrap:container \
  --routes myapp.api:app \
  --forbid myapp.domain:myapp.infra \
  --snapshot graph.snapshot.json \
  --root myapp.api:CheckoutController
injex explain myapp.bootstrap:container myapp.orders:CheckoutService
injex diff main.graph.json pr.graph.json
```

And print the wiring to read or diff it (`text`, `json`, `mermaid`, or `dot`, zero deps):

```python
print(container.graph("mermaid"))
```

## Modules, lifetimes, collections, and overrides

```python
from injex import Container, Module

infra = Module("infra")
infra.add_singleton(Settings, instance=Settings())
infra.add_scoped(DbSession, factory=make_session)
infra.add_singleton(EmailChannel, provides=[NotificationChannel], allow_multiple=True)
infra.add_singleton(SlackChannel, provides=[NotificationChannel], allow_multiple=True)
infra.mark_external(PaymentGateway)

container = Container(strict=True).include(infra, app_module)

# Any service taking `channels: list[NotificationChannel]` gets [EmailChannel, SlackChannel].
# Swap a dependency inside a test (accepts an instance or class), restored on exit:
with container.override(PaymentGateway, fake_gateway):
    container.resolve(CheckoutService).checkout("book", 42)
```

With pytest (auto-registered via `pytest11`), define an `injex_container` fixture
in `conftest.py` and use `injex_scope`, `injex_isolated`, and
`@pytest.mark.injex_override`:

```python
@pytest.mark.injex_override({PaymentGateway: FakeGateway()})
def test_checkout(injex_isolated):
    svc = injex_isolated.resolve(CheckoutService)
    assert svc.checkout("book", 42)
```

See the [tutorial](https://github.com/vshulcz/injex/blob/main/docs/tutorial.md) for factories, named registrations,
`resolve_all()`, optional dependencies, and property injection.

## Wire functions, not just classes

`call()` invokes any function with its annotated parameters injected, while you
pass the rest — a request, parsed args, a message. It's the building block for
handlers and commands without turning them into classes:

```python
def register_user(email: str, use_case: RegisterUser) -> int:
    return use_case.execute(email)

container.call(register_user, email="ada@example.com")  # use_case is injected
```

**FastAPI** — `injex.ext.fastapi` opens a scope per request, validates the graph on
lifespan startup, and injects `Injected[T]` parameters without route decorators
(`pip install injex[fastapi]`):

```python
from injex import Injected
from injex.ext.fastapi import setup_injex

setup_injex(app, container)

@app.post("/users")
async def create(use_case: Injected[RegisterUser]):
    return use_case.execute(...)
```

**Typer / Click** — `injex.ext.cli` injects services; the CLI framework only sees
the real arguments:

```python
from injex.ext.cli import Inject, wire

@app.command()
@wire(container)
def register(email: str, use_case: RegisterUser = Inject()):
    use_case.execute(email)
```

**More frameworks** — `injex.ext` ships a one-line, per-request scope and `@inject`
for `Injected[T]` parameters across Django, Starlette, Litestar, Flask, aiohttp,
Sanic, and Quart, plus `inject` / `ainject` decorators for task and handler
runners (Celery, arq, taskiq, RQ, dramatiq, aiogram, FastStream). The request is
put in the scope's context, so a service can take it directly:

```python
container.add_context(Request)  # provided per scope, not constructed


class AuditLog:
    def __init__(self, request: Request):  # the current request, injected
        self.request = request
```

**Larger apps** — mark classes with `@injectable` and register them in one call:

```python
from injex import injectable

@injectable(lifestyle="singleton")
class ApiClient: ...

container.scan(myapp.services)  # registers every @injectable defined there
```

## When to use it

- A service layer reused by an API, CLI, worker, and tests, where copy-pasted
  wiring drifts out of sync.
- You want a missing or cyclic dependency to fail at startup, not at 3 AM.
- Tests should replace one real service with a fake without touching production
  wiring.

**When not to:** a handful of constructor calls in one entrypoint is clearer with
plain manual wiring — reach for Injex when that wiring starts repeating.

## Async

Injex resolves async dependencies too. Register an `async def` factory or an
async-generator resource and resolve it through `aresolve()` / `ascope()`:

```python
async def open_pool(settings: Settings):  # singleton resource, closed on aclose()
    pool = await create_pool(settings.database_url)
    try:
        yield pool
    finally:
        await pool.aclose()

async def db_session(pool: Pool):  # scoped resource per request or job
    session = await pool.acquire()
    try:
        yield session
    except Exception:
        await session.rollback()
        raise
    else:
        await session.commit()
    finally:
        await session.aclose()

container.add_singleton(Pool, factory=open_pool)
container.add_scoped(Session, factory=db_session)

async with container.scope() as scope:
    session = await scope.aresolve(Session)
```

Profile startup or request resolution timings on demand (zero overhead when off):

```python
with container.trace() as report:
    async with container.scope() as scope:
        await scope.aresolve(CheckoutService)

print(report.summary())
```

Resources are finalized in strict LIFO order (still zero runtime deps): even if
one finalizer raises, all remaining resources still close (multiple teardown
errors raise `ExceptionGroup` on Python 3.11+). Child scopes inherit parent
context and tear down before the parent via `scope.scope(context={...})` /
`async_scope.ascope(context={...})`. The sync `resolve()` raises
`AsyncResolutionRequiredException` if the graph needs async work, so you never
silently get an un-awaited object. See
[async resolution](https://github.com/vshulcz/injex/blob/main/docs/async.md) and the
[FastAPI example](https://github.com/vshulcz/injex/blob/main/examples/fastapi_async.py).

## Scope and non-goals

Injex stays small on purpose. Its one deliberate non-goal:

- **No config-provider DSL.** Configuration is just another dependency: register a
  settings object with `add_instance`, or individual values as named registrations
  (`add_instance(str, dsn, name="database_url")`, injected with
  `Annotated[str, Named("database_url")]`). Loading and coercing config from
  env/files is left to tools built for it (`pydantic-settings`).

Framework wiring it *does* do: [`injex.ext.fastapi`](https://github.com/vshulcz/injex/blob/main/docs/fastapi-depends.md)
injects services into FastAPI routes, and `container.call(fn, ...)` injects into
any function — Typer/Click commands, workers, message handlers.

## Performance

Injex compiles and caches a flat creator per service graph. On a small synthetic
graph (singleton config + client, transient repository/service/use-case) it resolves
faster than several popular containers on the same machine:

| Library | Median resolve time |
| --- | ---: |
| manual wiring | `0.266 µs/op` |
| **Injex** | **`0.333 µs/op`** |
| dishka | `0.786 µs/op` |
| Wireup, same scope | `0.872 µs/op` |
| dependency-injector | `1.709 µs/op` |
| lagom | `9.487 µs/op` |
| punq | `56.982 µs/op` |

This is synthetic and graph-specific — **not** a universal ranking. Reproduce it:

```bash
uv run --with punq --with lagom --with dependency-injector --with wireup --with dishka \
  python benchmarks/resolve_graph.py
```

See [performance notes](https://github.com/vshulcz/injex/blob/main/docs/performance.md) for the full table and method.

## How it fits

One validated graph at the composition root; every entrypoint resolves from it.

```mermaid
flowchart LR
  subgraph root["Composition root — one validated graph"]
    direction LR
    S[Settings] --> C[ApiClient]
    C --> R[UserRepository]
    C --> E[EmailSender]
    R --> U[RegisterUser]
    E --> U
  end
  root --> API[FastAPI]
  root --> CLI[Typer CLI]
  root --> WK[Worker]
  root --> TS[Tests]
```

## How it compares

| Feature | Injex | dependency-injector | punq | lagom |
| --- | ---: | ---: | ---: | ---: |
| Zero runtime dependencies | ✅ | ❌ | ✅ | ✅ |
| Type-hint constructor injection | ✅ | ✅ | ✅ | ✅ |
| Singleton / transient / scoped | ✅ | ✅ | partial | ✅ |
| Named registrations | ✅ | ✅ | ❌ | ✅ |
| Property injection | ✅ | ❌ | ❌ | ❌ |
| Temporary test overrides | ✅ | ✅ | ❌ | ✅ |
| **Graph validation without constructing services** | ✅ | ❌ | ❌ | ❌ |

This table contrasts Injex with the minimal containers. For an honest head-to-head
with the modern full-featured ones — **dishka** and **Wireup** — see
[compared to larger DI frameworks](https://github.com/vshulcz/injex/blob/main/docs/di-frameworks.md) and the
[comparison guide](https://github.com/vshulcz/injex/blob/main/docs/comparison.md).

## API at a glance

| Method | Use when |
| --- | --- |
| `add_singleton/transient/scoped(T, Impl, factory=..., instance=..., provides=[...])` | Register a class, factory, generator resource, pre-built instance, closed/open `Generic[T]`, or `NewType` (with optional multi-interface `provides` and `allow_multiple=True`). |
| `Module("name")` + `container.include(*mods)` | Split large graphs into reusable modules without shared runtime state. |
| `add_context(T)` | `T` is supplied per scope via `scope(context={T: value})` (e.g. the request). |
| `scan(module)` | Register every `@injectable` class in a module. |
| `resolve(T)` / `resolve_all(T)` | Resolve one, or all implementations (also auto-injected for `list[T]`, `Sequence[T]`, and lazy `Callable[[], T]` / `Callable[[], Awaitable[T]]`). |
| `call(fn, **overrides)` | Invoke a function with its dependencies injected. |
| `scope()` / `create_scope()` / `ascope()` | Start a request/job lifetime (supports nested `scope.scope(context={...})` / `ascope.ascope(...)` and resilient LIFO teardown). |
| `override(T, target)` / `isolated(container)` | Swap dependencies in tests and fail fast on unmocked `mark_external()` services. |
| `validate()` / `validate_entrypoints()` / `assert_valid()` / `forbid_dependency()` | Check wiring, route/CLI/task entrypoints, and layer boundaries before startup (`injex check --routes`, `injex diff`, `injex explain`). |
| `graph(fmt="text")` / `explain(T)` | Render the wiring as `text`, `json`, `mermaid`, or `dot`, or inspect one service tree. |
| `trace()` | Opt-in resolution timing tree (`TraceReport`) with zero overhead when inactive. |
| `aresolve(T)` / `acall(fn)` / `aclose()` / `close()` | Async equivalents and shutdown finalization for singleton resources. |

## Documentation

- [Docs site](https://vshulcz.github.io/injex/) ·
  [Tutorial](https://github.com/vshulcz/injex/blob/main/docs/tutorial.md) ·
  [API reference](https://github.com/vshulcz/injex/blob/main/docs/api.md)
- [Validation guide](https://github.com/vshulcz/injex/blob/main/docs/validation.md) ·
  [Comparison](https://github.com/vshulcz/injex/blob/main/docs/comparison.md) ·
  [vs FastAPI Depends](https://github.com/vshulcz/injex/blob/main/docs/fastapi-depends.md)
- [Recipes](https://github.com/vshulcz/injex/blob/main/docs/recipes.md) ·
  [Migrating from a factories module](https://github.com/vshulcz/injex/blob/main/docs/migrating-from-factories.md) ·
  [Performance](https://github.com/vshulcz/injex/blob/main/docs/performance.md)
- Examples:
  [one scope per background job](https://github.com/vshulcz/injex/blob/main/examples/worker.py),
  [shared FastAPI + worker + tests](https://github.com/vshulcz/injex/tree/main/examples/shared_graph),
  [clean architecture](https://github.com/vshulcz/injex/blob/main/examples/clean_architecture.py),
  [FastAPI integration](https://github.com/vshulcz/injex/blob/main/examples/fastapi_ext.py),
  [CLI injection](https://github.com/vshulcz/injex/blob/main/examples/cli_injection.py),
  [config injection](https://github.com/vshulcz/injex/blob/main/examples/config_injection.py),
  [async FastAPI](https://github.com/vshulcz/injex/blob/main/examples/fastapi_async.py),
  [testing](https://github.com/vshulcz/injex/blob/main/examples/testing.py),
  [scopes](https://github.com/vshulcz/injex/blob/main/examples/scoped.py)

## Contributing

Contributions are welcome when they keep the API small, tested, and dependency-free.
Useful changes usually improve documentation, typing, examples, or narrow edge cases.
See [CONTRIBUTING.md](https://github.com/vshulcz/injex/blob/main/CONTRIBUTING.md).

Thanks to [Muhammad Saqib Atif](https://github.com/msaqibatifj),
[mahek](https://github.com/mahek56),
[oppnc](https://github.com/oppnc),
[YuuGR1337](https://github.com/YuuGR1337), and
[ankitaparasher04](https://github.com/ankitaparasher04) for improving Injex.
