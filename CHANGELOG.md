# Changelog

All notable changes to Injex are documented here.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project uses semantic versioning.

## [Unreleased]

## [1.13.0] - 2027-01-01

### Added

- **Optional named scope levels:** `Container(scopes=("session", "action"))`,
  `add_scoped(..., scope="action")`, `add_scoped_factory(..., scope="action")`,
  `scope(name=...)` / `ascope(name=...)`, and `ScopeMismatchException`. Includes
  static captive-scope validation in `validate()`, inverted-nesting checks,
  `override()` scope preservation, `scoped:<name>` labels in `graph()` /
  `explain()`, and zero overhead on default unnamed scopes (#103, #104).
- **FastAPI parity & fast-path:** `setup_injex()` now rewrites `Injected[T]` on
  `APIWebSocketRoute` handlers and inside nested `Depends(...)` sub-dependencies,
  validates routes at lifespan startup (`validate=True`), and resolves async
  `Injected[T]` routes directly through a pure ASGI `_InjexScopeMiddleware`
  (`47.3 µs/op` per ASGI request with scoped async generator teardown) (#102).
- **Decorators / middleware wrapping:** `Container.decorate(Interface, fn)` and
  `Module.decorate(...)` wrap existing registrations (with inner-instance +
  container dependency injection) while preserving the original lifestyle and
  named scope (#102, #103).
- **Actionable validation hints:** `ValidationError.hint` with concrete fix
  suggestions for missing registrations, captive scopes, cycles, and missing
  annotations (#102).
- **Interactive HTML graph viewer:** `container.graph("html")` and
  `injex graph --format html` generate a self-contained HTML viewer (search,
  lifestyle filters, cycle/layer-violation highlighting, zero external CDN),
  with a live demo at `site/graph-demo.html` (#102, #103).
- **Mypy plugin (`injex.ext.mypy`):** statically checks `Container`/`Module`
  `add_*`/`register*` implementation compatibility against interfaces and
  `Protocol`s, rewrites `@inject` / `@inject_tool` callables so `Injected[T]`
  parameters become optional keyword-only arguments, and allows `Protocol`/`ABC`
  in `resolve()` / `aresolve()` (#102).
- **Dedicated worker, bot & MCP adapters:** `injex.ext.aiogram`,
  `injex.ext.faststream`, `injex.ext.taskiq`, `injex.ext.celery`, and
  `injex.ext.fastmcp` (`inject_tool`, `setup_fastmcp(..., validate=...)`, plus
  MCP tool entrypoint discovery in `collect_entrypoints()`) (#102).
- **Conditional module inclusion:** `Module(..., when=...)`,
  `Container.include(..., when=...)`, and `Module.include(..., when=...)`
  supporting `bool | Callable[[], bool]` evaluated at `include()` time (#102).
- **Production examples & migration guides:** runnable `examples/fastapi_uow_app.py`,
  `examples/fastmcp_server.py`, and `examples/named_scopes_ws.py`, plus
  `docs/migrating-from-dishka.md` and `docs/migrating-from-dependency-injector.md`
  (#103).
- **Extended benchmark suite:** `benchmarks/resolve_web_and_lifecycle.py`
  measuring async scoped generator teardown, FastAPI ASGI request latency,
  50-service diamond DAG startup + validation, and `tracemalloc` peak memory (#102).

### Changed

- Decomposed `injex/container.py` into focused internal modules (`injex/_scope.py`,
  `injex/_compile.py`, `injex/_validate.py`) without breaking public imports or
  mypy fullnames (#102).
- Replaced per-request `contextmanager`/`asynccontextmanager` wrappers with
  direct generator entry/exit on scope stacks and added scoped/transient factory
  & generator inlining in `build_flat_creator` / `build_async_flat_creator`
  (sync scope + teardown: `11.82 µs -> 3.06 µs`; async scope + teardown:
  `9.28 µs -> 4.56 µs`) (#102).
- Added DAG validation memoization (`validated_clean`), flat-creator node cap
  (`_MAX_FLAT_NODES = 64`), and `build_fast_creator` memoization (50-service
  diamond DAG startup + validate: `693 ms -> 1.07 ms`; peak memory:
  `828.8 KiB -> 90.9 KiB`) (#102).

### Fixed

- Fixed `CyclicDependencyException` argument typing in async singleton cycle
  detection so `pyright` reports 0 errors across core API and examples (#103).

## [1.12.1] - 2027-01-01

### Changed

- Overhauled `README.md`, PyPI package metadata, landing page, social/benchmark
  cards, `ROADMAP.md`, and `examples/README.md` with new runnable `1.12`
  examples (`generics_and_lazy.py`, `ci_route_check.py`, `nested_scopes.py`).
- Added validation test coverage for `@inject` property methods (#94).

## [1.12.0] - 2026-12-30

### Added

- Entrypoint and route validation: `Container.validate_entrypoints(*targets)`,
  `Container.validate(..., entrypoints=...)`, `injex check --routes module:app`,
  and `.pre-commit-hooks.yaml` for checking `Injected[T]`, `Provide(T)`, and
  `Inject()` route/CLI/task signatures in CI without constructing services.
- Unified `@inject` + `Injected[T]` parameter injection across all remaining web
  adapters (`injex.ext.starlette`, `litestar`, `flask`, `quart`, `sanic`,
  `aiohttp`, and `django`), plus `Scope.aresolve_all()` and
  `AsyncScope.aresolve_all()`.
- Advanced typing support: parameterized `Generic[T]` (closed generics and open
  generic templates with `TypeVar` substitution on sync, async, and compiled
  fast paths), distinct `typing.NewType` dependency keys, and synthesized lazy
  factories for `Callable[[], T]` and `Callable[[], Awaitable[T]]`.
- Nested scopes (`Scope.scope(context={...})`, `Scope.create_scope()`,
  `Scope.ascope()`, `AsyncScope.ascope()`, `AsyncScope.scope()`) with inherited
  parent context, isolated scoped instances, and child-first teardown.

### Fixed

- Cyclic async singleton factories now raise `CyclicDependencyException`
  immediately instead of deadlocking on `asyncio.shield` in
  `_aget_or_create_singleton()`.
- Resource teardown across `Scope`, `AsyncScope`, and `Container` now finalizes
  every remaining resource in LIFO order even when one or more finalizers raise
  (fixing a `Scope.__aexit__` sync resource leak when an async finalizer raised,
  and raising `ExceptionGroup` on Python 3.11+ when multiple teardown errors
  occur).

## [1.11.0] - 2026-12-29

### Added

- `Injected[T]` type alias for decorator-free injection in FastAPI (`setup_injex`
  rewrites existing and future routes, including mounted routers, and validates
  the container on lifespan startup by default), Typer/Click (`@wire`), and task
  runners (`@inject` / `@ainject`).
- `Module(name=...)` + `Container.include(*registrars)` for modular composition,
  `Container(strict=True)` + `DuplicateRegistrationException`, `provides=[...]`
  multi-interface sharing of a single instance, and automatic collection injection
  for `list[T]` / `Sequence[T]`.
- CI graph contract and architecture linting: `container.graph("json")`,
  `injex.graph.from_json()`, `diff_graphs()`, `container.explain()`,
  `container.forbid_dependency()`, `container.validate(roots=...)`, and CLI
  subcommands `injex graph`, `injex explain`, `injex diff`, and
  `injex check --forbid/--snapshot/--root`.
- External-I/O test isolation: `Container.mark_external()` / `Module.mark_external()`,
  `injex.testing.isolated()`, `UnmockedDependencyException`, and auto-registered
  pytest plugin `injex.ext.pytest` (`injex_scope`, `injex_isolated`,
  `@pytest.mark.injex_override`).
- Opt-in resolution tracing and startup profiling via `with container.trace() as report:`
  (`injex.trace.TraceEvent`, `TraceReport` with `slowest()`, `summary()`, and
  `to_dict()`) with zero fast-path overhead when inactive.

### Changed

- `Scope` now supports both `with` and `async with` + `aresolve()`, with
  `container.scope()` as a short alias for `create_scope()` (`ascope()` preserved).
- `container.override(Interface, instance)` accepts instances positionally.
- `add_singleton`, `add_scoped`, and `add_transient` accept `factory=`,
  `instance=` (on `add_singleton`), and callable factories directly.
- `ContainerValidationException` renders `Path:` and `Hint:` lines for clearer
  startup and CI diagnostics.

## [1.10.0] - 2026-12-28

### Added

- Captive-dependency detection in `validate()` and `assert_valid()`, flagging
  singletons that depend on scoped services. `ValidationError` now includes
  structured `code` and `path` fields.
- `python -m injex check --format text|json` for machine-readable CI output,
  with clean error reporting when the container builder raises.
- Shared FastAPI + background worker + pytest example (`examples/shared_graph/`)
  and a standalone scoped worker example (`examples/worker.py`).

### Changed

- `OverrideContext` (`override()` and `overrides()`) snapshots `_singletons`,
  evicts only the overridden key and transitively dependent singletons, and
  restores the snapshot on exit so unrelated warmed singletons stay intact.
- `injex.ext.starlette.InjexMiddleware` is now pure ASGI middleware rather than
  `BaseHTTPMiddleware`, avoiding response buffering and streaming issues.
- `injex.ext.fastapi.setup_injex()` composes cleanly with an existing
  `app.router.lifespan_context`.
- Benchmarks now assert graph equivalence across containers and include a
  scoped resource lifecycle benchmark (`benchmarks/resolve_scoped.py`).

### Fixed

- Resolving a non-singleton generator or async-generator resource directly on
  the root `Container` now raises instead of leaking unclosed resources.
- Concurrent `aresolve()` on a singleton shields the shared creation task so
  one cancelled waiter does not abort the build for other callers.
- Fixed async flat-creator scope propagation, postponed annotation fallback,
  exception propagation in `Scope.__exit__` and `AsyncScope.__aexit__`, and
  sync generator resources inside `Container.call()` / async scopes.
- Removed an unused `# type: ignore` in `injex/ext/quart.py`.

## [1.9.0] - 2026-07-28

### Added

- Sanic (`injex.ext.sanic`, `setup_injex(app, container)`, scope on
  `request.ctx.injex`) and Quart (`injex.ext.quart`, `setup_injex(app, container)`,
  scope on `quart.g.injex`) integrations, each with the request in the scope
  context. Optional extras `injex[sanic]` / `injex[quart]`.
- The `injex.ext.tasks.ainject` decorator is verified to work with FastStream
  subscribers and taskiq tasks (a scope per message/task, injected services),
  alongside the aiogram/arq/RQ/dramatiq usage it already covered.

## [1.8.1] - 2026-07-28

### Fixed

- `inject` / `ainject` (`injex.ext.tasks`) and `wire` (`injex.ext.cli`) now raise
  a clear error when an `Inject()` parameter has no type annotation, instead of
  failing later with an opaque "'_empty' is not registered" message.

## [1.8.0] - 2026-07-27

### Added

- Context data. `add_context(T)` declares a type supplied per scope via
  `create_scope(context={T: value})` / `ascope(context=...)`, so the request, the
  current user, a tenant id, and similar per-request values can be injected into
  factories without globals or `contextvars`. `validate()` treats a context type
  as satisfied; resolving one without a value raises `ContextValueMissingException`.
- The FastAPI integration puts the request in each request scope's context, so a
  service registered with `add_context(Request)` receives the live `fastapi.Request`.
- Django integration (`injex.ext.django`, optional extra `injex[django]`).
  `InjexMiddleware` opens a scope per request on `request.injex` and places the
  `HttpRequest` in its context.
- Starlette (`injex.ext.starlette`) and Litestar (`injex.ext.litestar`)
  integrations: an `InjexMiddleware` that opens a scope per request on
  `request.state.injex` with the request in its context. Optional extras
  `injex[starlette]` / `injex[litestar]`.
- Flask (`injex.ext.flask`, `setup_injex(app, container)`, scope on `flask.g.injex`)
  and aiohttp (`injex.ext.aiohttp`, `injex_middleware(container)`, scope on
  `request["injex"]`) integrations, each with the request in the scope context.
  Optional extras `injex[flask]` / `injex[aiohttp]`.
- `injex.ext.tasks.inject` / `ainject`: scope-per-call injection for task and
  handler functions (Celery, arq, RQ, dramatiq, aiogram, …). Framework-agnostic
  and dependency-free.

## [1.7.1] - 2026-07-27

### Changed

- Faster request scopes, no API change. A scope that opens no resources no longer
  allocates an `ExitStack`, and `scope.resolve()` runs a compiled creator for
  scoped graphs instead of the interpreted walk. Open + resolve + close on a
  request scope is down roughly 40% (~0.87 to ~0.5 µs/op on the project
  benchmark); top-level `resolve()` is unchanged.

## [1.7.0] - 2026-07-27

### Added

- `python -m injex check module:container` — validate a container's graph in CI
  without constructing anything; exits non-zero on any error. Also installed as
  the `injex` console script. Accepts a `Container` or a zero-arg factory.
- `container.graph(fmt="text")` renders the dependency graph as text, Mermaid, or
  DOT (zero dependencies, no rendering), marking unregistered dependencies.
- `injex.testing.overrides(container, {Interface: instance, ...})` applies several
  test overrides at once and restores them on exit.

### Changed

- Validation errors now show the full resolution path (`Handler -> UseCase ->
  Repo -> dep`) and suggest the nearest registered name on a likely typo. The
  same missing binding reached by several routes is reported once.

### Fixed

- Under `from __future__ import annotations`, a single unresolvable annotation no
  longer makes `validate()` and `resolve()` disagree: resolve() now matches
  string annotations by registered name the same way validate() does, so a
  validated graph resolves.

## [1.6.0] - 2026-06-19

### Added

- CLI injection (`injex.ext.cli`). Mark a command's service parameters with
  `Inject()` and wrap it with `wire(container)`; the services are injected while
  the CLI framework (Typer, Click, argparse, …) only sees the remaining
  parameters. Pure-stdlib and framework-agnostic.
- Auto-registration: mark classes with `@injectable` (optionally
  `lifestyle=`, `name=`, `provides=`) and register them in one call with
  `container.scan(module)` or `container.scan([Class, ...])`. Scanning a module
  registers only classes defined there, and nothing is registered as an import
  side effect — registration stays explicit.
- FastAPI integration (`injex.ext.fastapi`, optional extra `injex[fastapi]`).
  `setup_injex(app, container)` opens one Injex scope per request and finalizes
  its resources when the request ends (and closes singleton resources on
  shutdown); `Provide(Service)` resolves a service into a route through FastAPI's
  own `Depends`. Thin glue over `ascope()` — the core stays framework-agnostic
  and dependency-free.
- Sync resources with teardown. A generator factory (`def f(...): ...; yield x;
  cleanup()`) is finalized when its scope exits (scoped/transient) or on
  `container.close()` (singleton); the container is now a context manager too.
  This mirrors the existing async-generator resources for synchronous code.
- `container.call(func, **overrides)` (and async `acall`) invoke a function with
  its annotated parameters injected from the container, while `overrides` supplies
  per-call values (a request, parsed args, a message). `acall` awaits async
  dependencies and coroutine functions and finalizes async resources opened for
  the call. This is the building block for wiring handlers, CLI commands, and
  task consumers without turning them into classes.
- Inject a named registration into a constructor with
  `Annotated[T, Named("primary")]`. Previously a named registration could only be
  reached through `resolve(T, name="primary")`; now it can be a constructor
  dependency, and `validate()` checks it like any other.
- `Scope` is a context manager: `with container.create_scope() as scope: ...`
  drops the scope's per-scope instances on exit.

### Changed

- Clearer resolution errors. A missing dependency now reads
  `Service for interface 'DB' is not registered. It is required by Repo.db.`
  instead of printing the raw class repr with no context. `validate()` no longer
  repeats the same error once per root that shares a dependency.

## [1.5.1] - 2026-06-19

### Fixed

- Thread-safe singleton construction. Concurrent first resolves of the same
  singleton could each build it, handing different threads different instances.
  Construction is now guarded by a reentrant lock with a lock-free fast path, so
  a singleton is built once; the warm resolve path is unchanged.
- Async singletons are also built once. Concurrent `aresolve()` calls for the same
  uncached singleton shared no build, so each constructed its own; they now await
  a single in-flight build.

## [1.5.0] - 2026-06-19

### Changed

- Faster repeated resolves. The compiled creator now realizes scope-free
  singletons once at build time and inlines them as constants, so resolving a
  graph runs its constructors with no per-resolve getter calls. Sync `resolve()`
  drops from `0.40` to `0.33 µs/op` (1.25× manual wiring) on the project
  benchmark; singleton-heavy graphs improve ~60%. Singleton identity, laziness,
  and override semantics are unchanged.

### Added

- Typed `resolve()` / `resolve_all()` / `aresolve()` via `@overload`: passing a
  type now infers that type (`resolve(Foo) -> Foo`, `resolve_all(Foo) -> list[Foo]`)
  instead of `Any`, so resolved services stay type-checked at the call site. A
  string interface still falls back to `Any`.
- `aresolve()` on the container raises a clear error when asked to resolve a
  scoped/transient async resource directly (which it would finalize immediately),
  pointing at `async with container.ascope()`.
- Docstrings on the public registration and scope methods.
- Async resolution, zero-dependency and sync-first. `await container.aresolve(T)`
  and `async with container.ascope() as scope: await scope.aresolve(T)` await
  `async def` factories and manage async-generator resources (`yield` then
  `await cleanup()`), finalized when the scope exits, or on
  `await container.aclose()` for singletons, via a stdlib `AsyncExitStack`.
  `aresolve()` compiles a flat async creator that inlines the synchronous parts of
  the graph and awaits only the genuinely async nodes: a fully-sync graph resolves
  at sync speed (~0.44 µs/op), a graph with an `async def` factory at ~1.2 µs/op.
  Sync `resolve()` raises `AsyncResolutionRequiredException` if the graph needs
  async work, and is itself untouched. See `benchmarks/resolve_async.py`.
- `PropertyInjectionException` with a clear message when property injection
  (`@inject` methods) targets a `__slots__` type or a frozen dataclass, instead of
  a raw `AttributeError` / `FrozenInstanceError`. Constructor injection into those
  types is unaffected.

## [1.4.0] - 2026-06-12

### Changed

- Faster hot-path resolution, from `0.818 µs/op` to `0.401 µs/op` on the project
  benchmark (same machine and graph, roughly halved), via three changes:
  - the fast resolve path no longer pays a per-resolve cycle guard. A compiled
    fast creator is only built when the whole subgraph is statically proven
    acyclic and fully registered, so the runtime `cls in resolving` check could
    never fire there;
  - `resolve()` now dispatches through a direct `interface -> creator` cache for
    the common unnamed, no-scope case, skipping the per-call key-tuple allocation
    and registration attribute reads;
  - transient service graphs are compiled to a single flat creator that inlines
    the constructor spine and computes each shared singleton/instance once
    (common-subexpression elimination), removing the per-resolve closure call for
    every intermediate transient. Singleton, scoped, and instance leaves reuse the
    existing creators, so caching, laziness, and invalidation are unchanged; any
    graph the compiler cannot handle falls back to the previous creators.
  Cycle detection is unchanged for the interpreted path and for `validate()` /
  `assert_valid()`. The compiled flat path is verified against an independent
  reference resolver over thousands of randomized graphs.

## [1.3.0] - 2026-06-06

### Added

- Reproducible dependency-resolution benchmark script for comparing Injex with
  manual wiring, Wireup, dependency-injector, lagom, and punq.
- Performance documentation explaining the benchmark shape, environment, and
  interpretation.
- Regression tests for fast-path resolution, cached plans, fallback behavior,
  overrides, optional dependencies, and unhashable factories.
- Documentation site pages with canonical URLs, sitemap, robots.txt,
  Open Graph metadata, and structured data.
- Article page explaining why a small Python DI container can be useful for
  services, CLIs, workers, tests, and clean architecture.
- Favicon, PNG social preview card, 404 page, and FAQ structured data for the
  Python dependency injection guide.

### Changed

- Resolution now caches dependency plans and uses a fast path for common
  constructor-injection graphs.
- Internal implementation was split into focused modules for errors, planning,
  registry, and container runtime logic.
- Test coverage was raised to 96%.
- Public website now links to local documentation pages instead of only GitHub
  Markdown files.
- Landing page and documentation pages now use a more polished visual system,
  improved navigation, responsive cards, focus states, and reduced-motion-safe
  CSS animations.
- Added a Python dependency injection guide for readers comparing manual wiring,
  framework DI, and small containers.
- Sitemap now contains only indexable HTML pages, with service files kept outside
  the sitemap.
- Mobile navigation and social metadata were tightened across the static site.

### Fixed

- Fast-path resolution now preserves cycle detection, override invalidation,
  optional injected properties, and unhashable callable factory support.

## [1.2.1] - 2026-05-25

### Added

- Release workflow for tagged builds with wheel smoke tests and release assets.
- Release checklist for maintainers.
- CODEOWNERS and issue template chooser configuration.
- GitHub Pages-ready docs site.
- Positioning guide, usage scenarios, and project overview copy.
- Comparison guide for choosing between manual wiring, framework dependencies,
  Injex, and larger DI containers.

### Changed

- CI now uses `astral-sh/setup-uv`, builds distributions, smoke-tests wheels,
  and avoids failing fork pull requests on Codecov token availability.
- README and docs site now surface the public website more prominently.
- Package description now emphasizes typed dependency injection for Python apps.

## [1.2.0] - 2026-05-25

### Added

- Dependency graph validation through `Container.validate()` and
  `Container.assert_valid()`.
- Public API export list for stable imports from `injex`.
- PEP 561 typing marker for downstream type checkers.
- SPDX license metadata for modern Python packaging.
- API reference, validation guide, roadmap, security policy, and GitHub issue/PR
  templates.

### Fixed

- Invalid lifestyle error message now includes scoped services.
- Tutorial table of contents typos and anchors.

## [1.1.0] - 2026-05-25

### Added

- Temporary dependency overrides for focused tests and local composition changes.
- Real-world examples for clean architecture, CLI applications, and testing.
- Contributor guide with local setup, quality checks, and contribution scope.

### Changed

- README now focuses on practical application wiring, trade-offs, and examples.

## [1.0.0] - 2024-10-23

### Added

- Stable container API for services, factories, instances, named registrations,
  scoped services, optional dependencies, and property injection.
- Python 3.10, 3.11, 3.12, and 3.13 support.

## [0.1.2] - 2024-10-21

### Changed

- Documentation and packaging refinements.

## [0.1.1] - 2024-10-20

### Fixed

- Minor registration and resolution edge cases.

## [0.1.0] - 2024-10-19

### Added

- Initial public release.
