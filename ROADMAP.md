# Roadmap

Injex focuses on fast, explicit, zero-dependency typed dependency injection with
CI-enforced graph contracts.

## Next

- Ecosystem recipes and starter templates (FastAPI + SQLAlchemy, Litestar, FastMCP, worker pipelines).
- Expand `injex.ext.mypy` checks (cross-module container graph checks).

## Done

- **1.13 (in progress):**
  - FastAPI WebSocket + nested `Depends` + pure-ASGI `_InjexScopeMiddleware` fast-path (`47.3 µs/op`), `Container.decorate()` / `Module.decorate()`, actionable `ValidationError.hint`, interactive `graph("html")` viewer, `injex.ext.mypy` plugin.
  - Dedicated adapters for `aiogram`, `faststream`, `taskiq`, `celery`, and `fastmcp` (`setup_fastmcp`, `inject_tool`, MCP tool validation).
  - Conditional module inclusion (`Module(..., when=...)`, `Container.include(..., when=...)`) and PEP 695 `type Alias = ...` coverage.
  - Direct generator resource fast-path, factory/resource flat-inlining, and DAG compilation/validation memoization (#1 across sync, async, scoped teardown, FastAPI ASGI, 50-service DAG startup, and peak memory benchmarks).

- **1.12:**
  - Entrypoint and route validation: `validate_entrypoints()`, `validate(entrypoints=...)`,
    `injex check --routes module:app`, and `.pre-commit-hooks.yaml` (`injex-check`).
  - Unified `@inject` + `Injected[T]` across all 8 web frameworks (FastAPI, Starlette,
    Litestar, Flask, Quart, Sanic, aiohttp, Django), plus `Scope.aresolve_all()` /
    `AsyncScope.aresolve_all()`.
  - Parameterized `Generic[T]` (closed and open with `TypeVar` substitution), distinct
    `typing.NewType` keys, and lazy `Callable[[], T]` / `Callable[[], Awaitable[T]]` factories.
  - Nested child scopes (`scope.scope(context={...})`), cycle-safe async singletons, and
    resilient LIFO resource teardown (`ExceptionGroup` on Python 3.11+).
- **1.10–1.11:**
  - `Injected[T]` decorator-free injection for FastAPI, Typer/Click (`@wire`), and task
    runners (`injex.ext.tasks`).
  - `Module(name=...)` + `Container.include()`, `Container(strict=True)`, `provides=[...]`,
    and automatic `list[T]` / `Sequence[T]` collection injection.
  - CI graph contract and architecture linting: `graph("json")`, `diff_graphs()`,
    `explain()`, `forbid_dependency()`, `validate(roots=...)`, and CLI subcommands
    (`injex check`, `graph`, `explain`, `diff`).
  - External-I/O test isolation: `mark_external()`, `injex.testing.isolated()`,
    positional `override(Interface, instance)`, and auto-registered pytest plugin
    (`injex.ext.pytest`).
  - Opt-in resolution tracing and startup profiling (`container.trace()`).
- **1.0–1.9:**
  - Typed `resolve` / `resolve_all` / `aresolve` overloads, strict mypy, PEP 561.
  - Named injection via `Annotated[T, Named(...)]`.
  - Sync and async generator resources with LIFO teardown; `close()` / `aclose()`.
  - Unified `Scope` (`with` and `async with`), `call()` / `acall()`, `@injectable` + `scan()`.
  - Compiled flat-creator fast path (`0.333 µs/op`) and reproducible benchmark suite.

## Non-goals

- No runtime dependencies in the core package (framework adapters live in optional
  `injex.ext.*` extras).
- No decorators required on domain classes.
- No YAML/env configuration provider DSL (pair with `pydantic-settings`).
