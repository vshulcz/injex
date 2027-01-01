# Benchmarks

The benchmark suite is intentionally small. It measures repeated resolution of a
typical service-layer graph:

- singleton `Settings` instance;
- singleton `ApiClient(settings)`;
- transient `UserRepository(client)`;
- transient `EmailSender(client)`;
- transient `AuditLog(settings)`;
- transient `RegisterUser(repository, email_sender, audit_log)`.

This shape is common in FastAPI/Typer/worker applications: app-wide
configuration and clients, with per-operation use cases.

## Run

From the repository root:

```bash
uv run --with punq --with lagom --with dependency-injector --with wireup --with dishka \
  python benchmarks/resolve_graph.py
```

## Latest local result

Environment:

- Python `3.13.5` on macOS arm64;
- `injex 1.5.0`;
- `wireup 2.11.3`;
- `dishka 1.10.1`;
- `dependency-injector 4.49.1`;
- `lagom 2.7.7`;
- `punq 0.7.0`.

| Library | Median resolve time |
| --- | ---: |
| manual wiring | `0.266 µs/op` |
| Injex | `0.333 µs/op` |
| dishka | `0.786 µs/op` |
| Wireup, same scope | `0.872 µs/op` |
| Wireup, scope per operation | `1.544 µs/op` |
| dependency-injector | `1.709 µs/op` |
| lagom | `9.487 µs/op` |
| punq | `56.982 µs/op` |

Before timing any library, each script asserts graph equivalence on two
consecutive resolves (transient root and repository, `ApiClient` shared within
and across resolves, and scoped teardown in `resolve_scoped.py`). If a library
registration violates those invariants, the benchmark fails instead of printing
a mismatched row.

## Per-request scope benchmark

`resolve_scoped.py` measures a realistic request shape: open a scope, resolve a
use case whose two consumers share one generator-backed `Session` resource, and
close the session on scope exit. Injex vs hand-written wiring only, since scope
semantics differ too much between libraries for a fair cross-library comparison.

```bash
uv run python benchmarks/resolve_scoped.py
```

## Async benchmark

`resolve_async.py` measures the same graph through each library's async API, for
two shapes: a synchronous graph resolved in an async context (the common FastAPI
case of awaiting a resolve on plain classes), and a graph whose `Settings` is
produced by a cached `async def` singleton factory. Only libraries with a real
async path are included (`injex`, `dishka`, `wireup`).

```bash
uv run --with wireup --with dishka \
  python benchmarks/resolve_async.py
```

Latest local result (Python `3.13.5`, macOS arm64; `injex 1.5.0`, `wireup 2.11.3`,
`dishka 1.10.1`):

| Library | Sync graph via async API | Graph with an async factory |
| --- | ---: | ---: |
| Injex | `0.388 µs/op` | `0.655 µs/op` |
| dishka | `1.474 µs/op` | `1.515 µs/op` |
| Wireup, scope per operation | `1.803 µs/op` | `2.090 µs/op` |

Same caveats as below: synthetic, one graph shape, not a universal ranking.

## Web, async scoped teardown & startup benchmark

`resolve_web_and_lifecycle.py` exercises four realistic shapes beyond a small sync graph:

1. **Async per-request scope + async generator teardown**: open an async scope, resolve a use case whose two consumers share one `AsyncIterator[AsyncSession]` resource, close the scope and verify teardown.
2. **FastAPI ASGI request overhead**: direct in-process ASGI calls (`GET /register`) with a per-request scoped `AsyncSession` and teardown, comparing `injex`, `dishka`, `wireup`, and native async FastAPI `Depends`.
3. **50-service DAG startup + validation + first resolve**: register 10 singletons + 40 transients in a diamond DAG, validate the graph, and resolve the root.
4. **Peak traced memory (`tracemalloc`)** during the 50-service DAG build and first resolve.

```bash
uv run --with fastapi --with dishka --with wireup --with dependency-injector \
  python benchmarks/resolve_web_and_lifecycle.py
```

Latest local result (Python `3.12.13`, macOS arm64; `injex 1.13.0` dev, `fastapi 0.170.9`, `dishka 1.10.1`, `wireup 2.14.0`, `dependency-injector 4.49.1`):

| Library | Async scope + teardown | FastAPI ASGI req | 50-svc startup + validate | Peak memory (50-svc) |
| --- | ---: | ---: | ---: | ---: |
| Injex | `4.56 µs/op` | `47.32 µs/op` | `1.07 ms` | `90.9 KiB` |
| dishka | `6.85 µs/op` | `60.29 µs/op` | `19.83 ms` | `388.9 KiB` |
| Wireup | `5.12 µs/op` | `252.19 µs/op` | `24.20 ms` | `569.6 KiB` |
| dependency-injector | — | — | `4.00 ms` | `98.9 KiB` |
| FastAPI `Depends` | — | `96.72 µs/op` | — | — |

## Interpretation

This is not a universal DI ranking. It is a reproducible sanity check for one
graph shape. Different lifetimes, framework integrations, async resources,
provider styles, and request scopes can change results.

In particular, dishka is measured here on a synchronous graph with `cache=False`
transients. Its strengths — async resource lifecycles and explicit request/session
scopes — are not exercised by this shape, so treat its number as "this graph,"
not "dishka in general."

The goal is narrower: show that Injex keeps repeated resolve overhead low for
small explicit service graphs.
