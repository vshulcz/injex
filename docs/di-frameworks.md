# Compared to larger DI frameworks

Injex is intentionally small. This page is about the named alternatives and where
Injex genuinely loses to them — for the general manual-vs-framework-vs-Injex
decision, see the [comparison guide](./comparison.md).

## Where Injex loses

Pick another tool when you need one of these:

- **One entrypoint with a small graph:** a plain `build_services()` function is
  shorter and easier to read than any container.
- **A configuration/provider DSL:** loading config from env/files, coercing
  types, and wiring values through provider objects is `dependency-injector`'s
  domain. In Injex configuration is a normal dependency (an `add_instance`
  settings object or `Named` values).
- **Deep multi-tier scope hierarchies (`APP -> REQUEST -> ACTION -> STEP`):**
  `dishka` models custom scope ladders and framework-specific integrations
  (aiogram, FastStream, etc.) natively.
- **Decorator-first autowiring:** `wireup` is a better fit if you prefer
  `@service` / `@inject_from_container` directly on application classes.

Things Injex *does* handle well: zero imports of `injex` in domain classes,
unified `Injected[T]` injection across FastAPI, Starlette, Litestar, Flask,
Quart, Sanic, aiohttp, Django, CLIs, and task runners, parameterized
`Generic[T]` (closed and open), `NewType`, and lazy `Callable[[], T]`
factories, automatic `list[T]` / `Sequence[T]` multi-binding collections,
nested scopes (`scope.scope(context={...})`), CI graph and route contracts
(`injex check --routes ... --forbid ... --snapshot ...`, `injex diff`,
`injex explain`, pre-commit hook), `isolated()` / `mark_external()` + built-in
pytest plugin to block unmocked external I/O in tests, opt-in
`container.trace()` profiling with zero disabled overhead, and sync/async
generator resources with resilient LIFO teardown (`ExceptionGroup` on 3.11+).

## Dependency Injector

`dependency-injector` is mature and feature-rich. It is a strong fit when
provider objects, configuration providers, and explicit container classes are part
of the application architecture.

Injex is a better fit when the desired API is smaller: register normal classes,
validate the graph, resolve services, and keep constructors plain.

## Wireup and Dishka

Wireup and Dishka focus on modern autowiring and framework integration. They can
be a good choice when the container should participate directly in FastAPI or
task framework scopes.

Injex keeps the boundary more conservative: build the app graph at the
composition root, then let FastAPI/Typer/workers adapt that graph at their edge.

## Benchmark context

In a small synthetic service graph, Injex resolves faster than several popular DI
containers on the project benchmark machine. Treat that as a sanity check, not a
universal ranking.

See the reproducible benchmark: [`benchmarks/resolve_graph.py`](../benchmarks/resolve_graph.py).
