# Roadmap

Injex focuses on fast, explicit, zero-dependency typed dependency injection with
CI-enforced graph contracts.

## Next

- Ecosystem recipes and starter templates (FastAPI + SQLAlchemy, Litestar, worker pipelines).
- IDE / mypy plugin exploration for static validation of `Container` registrations.
- Expanded async and scoped benchmark suites against major Python DI containers.

## Done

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
