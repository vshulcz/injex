# API reference

This page lists the public API intended for application code.

## Container

```python
from injex import Container, Module
```

`Container(strict=False, scopes=None)` holds registrations and resolves
dependencies. With `strict=True`, duplicate registrations for the same
`(interface, name)` raise `DuplicateRegistrationException`. Passing
`scopes=("session", "action")` declares ordered named scope levels (outer to
inner) validated by `validate()` and enforced at runtime.

### Registration

- `add_singleton(interface, implementation=None, *, factory=None, instance=..., name=None, provides=None)`
- `add_transient(interface, implementation=None, *, factory=None, name=None, provides=None)`
- `add_scoped(interface, implementation=None, *, factory=None, name=None, provides=None, scope=None)`
- `add_singleton_factory(interface, factory, name=None, provides=None)`
- `add_transient_factory(interface, factory, name=None, provides=None)`
- `add_scoped_factory(interface, factory, name=None, provides=None, scope=None)`
- `add_instance(interface, instance, name=None, provides=None)`
- `decorate(interface, decorator, *, name=None)` wraps an existing registration
  in a decorator class or callable while preserving its lifestyle and scope.
- `add_context(interface, name=None)` declares a per-scope value supplied via
  `scope(context={interface: value})`.
- `register(interface, implementation=None, lifestyle="transient", name=None, provides=None)`
  and `register_factory(interface, factory, lifestyle="transient", name=None, provides=None)`
  are the general forms the `add_*` helpers wrap.
- `include(*registrars)` mounts one or more `Module(name=...)` instances or
  `registrar(container)` callables into the container.
- `mark_external(*interfaces)` tags external-I/O boundaries enforced by
  `injex.testing.isolated()` and the pytest plugin.
- `scan(*modules_or_iterables)` registers every `@injectable`-marked class found in
  the given modules (only classes defined there) or in an explicit iterable.

If `implementation` is omitted, Injex uses `interface` as the concrete class.
`add_singleton`, `add_scoped`, and `add_transient` also accept callable
factories directly (positionally or via `factory=`), and `add_singleton` accepts
`instance=`. Passing `provides=[InterfaceA, InterfaceB]` binds multiple
interfaces to the same underlying registration. Parameterized `Generic[T]`
types (both closed bindings like `Repository[User]` and open bindings like
`Repository` with `TypeVar` substitution) and `typing.NewType` aliases are
supported as distinct keys. A generator factory
(`def f(...): ...; yield x; cleanup()`, or `async def`) is treated as a resource
with teardown.

### Resolving

- `resolve(interface, name=None)` returns one service instance.
- `resolve_all(interface, name=None)` returns all matching registrations
  (constructors can also annotate `list[T]` or `Sequence[T]` for automatic
  collection injection).
- Lazy factories: annotating a parameter as `Callable[[], T]` (or
  `Callable[[], Awaitable[T]]` on async paths) injects a zero-arg callable that
  resolves `T` on demand instead of eagerly during construction.
- `call(func, **overrides)` calls `func`, injecting its annotated parameters;
  values in `overrides` are passed as-is (a request, parsed args, a message).
  `acall(...)` is the async counterpart.
- `scope(context=None)` (alias `create_scope(context=None)`) creates a unified
  `Scope` usable with both `with` and `async with`.

To inject a named registration into a constructor, annotate the parameter:
`Annotated[T, Named("primary")]` (import `Named` from `injex`).

### Overrides and test isolation

```python
with container.override(PaymentGateway, fake_gateway):
    checkout = container.resolve(Checkout)
```

`override()` accepts an instance, class, or callable positionally — or one of
`implementation=`, `factory=`, `instance=` — and restores the original
registration when the context exits.

For strict test isolation, `injex.testing.isolated(container, overrides={...})`
raises `UnmockedDependencyException` if any `mark_external()` service is
resolved without an override.

### Validation, graph inspection, and tracing

- `validate(roots=None, entrypoints=None)` returns a list of `ValidationError`
  objects (checks missing registrations, missing annotations, cycles, captive
  dependencies, `forbid_dependency()` rules, and any `entrypoints` without
  constructing services).
- `validate_entrypoints(*targets)` inspects callables, FastAPI/Starlette/
  Litestar/Flask/Quart/Sanic/aiohttp apps, or modules containing `@inject` /
  `Injected[T]` / `Provide(T)` parameters and returns `ValidationError` items
  for unregistered dependencies or missing annotations.
- `assert_valid(roots=None, entrypoints=None)` raises
  `ContainerValidationException` (with `Path:` and `Hint:` lines) if validation
  fails.
- `forbid_dependency(source, target, *, reason=None)` registers an architecture
  boundary rule checked by `validate()` (also available on `Module`).
- `graph(fmt="text" | "mermaid" | "dot" | "json" | "html")` renders or
  serializes the dependency graph (`"html"` produces a standalone interactive
  viewer). `injex.graph.from_json()` and `diff_graphs(old, new)` compare
  snapshots in CI.
- `explain(interface, name=None)` returns a human-readable resolution plan.
- `trace()` returns a context manager (`with container.trace() as report:`) that
  records `TraceEvent` timings into a `TraceReport` (`slowest()`, `summary()`,
  `to_dict()`) with zero fast-path overhead when inactive.

## Scope

`Scope` is unified across sync and async code and has the same resolving methods
as the root container:

- `resolve(interface, name=None)`
- `resolve_all(interface, name=None)`
- `await aresolve(interface, name=None)`
- `await aresolve_all(interface, name=None)`
- `scope(context=None, *, name=None)` / `create_scope(context=None, *, name=None)` /
  `ascope(context=None, *, name=None)` opens a nested child scope that inherits
  parent context values, caches its own scoped instances, and tears down its own
  resources independently on exit. Passing `name="action"` binds the scope to a
  named level registered via `add_scoped(..., scope="action")`.

Use a scope for request, message, job, or command lifetimes. A scope is meant to
be owned by one request/task — create one per request rather than sharing a
single scope across threads. The container itself is thread-safe to resolve from;
singletons are built once even under concurrent first resolves.

A generator factory is a resource: scoped/transient resources are finalized in
LIFO order when their scope exits (`with container.scope() as scope:` or
`async with container.scope() as scope:`); singleton resources when
`container.close()` / `await container.aclose()` is called (the container is
also a context manager). Teardown is resilient: if one resource fails to close,
all remaining resources still close, and multiple teardown errors are raised as
an `ExceptionGroup` on Python 3.11+.

## Async

Async factories (`async def`) and async-generator resources are registered with
`add_singleton` / `add_scoped` / `add_transient` (or `add_*_factory`) and
resolved through the async API.

- `await container.aresolve(interface, name=None)` resolves one service, awaiting
  any async factory in the graph.
- `async with container.scope() as scope:` (or `container.ascope()`) opens a
  scope whose scoped and transient async resources resolved via
  `await scope.aresolve(...)` are finalized (LIFO) when the block exits.
- `await container.aclose()` finalizes singleton async resources at shutdown.

The synchronous `resolve()` raises `AsyncResolutionRequiredException` if the graph
needs async work. See [async resolution](./async.md) for the full guide.

## Decorators and markers

Importable from `injex`:

- `Injected[T]` — type alias for decorator-free parameter injection in FastAPI,
  Typer/Click (`@wire`), and task runners (`@inject` / `@ainject`).
- `@inject` — mark a method for property injection; its return type is resolved
  and set as an attribute.
- `@injectable(lifestyle="transient", name=None, provides=None)` — mark a class for
  `container.scan()` to register.
- `Named("name")` — used inside `Annotated[T, Named("name")]` to inject a named
  registration.

## Integrations

- `injex.ext.fastapi`: `setup_injex(app, container, validate=True)` and
  `Injected[T]` / `Provide(T)` — see
  [FastAPI](./fastapi-depends.md#optional-integration). Install `injex[fastapi]`.
- `injex.ext.cli`: `Injected[T]` / `Inject()` and `wire(container)` for
  Typer/Click commands.
- `injex.ext.tasks`: `inject(container)` and `ainject(container)` for Celery,
  arq, taskiq, RQ, dramatiq, aiogram, and FastStream handlers.
- `injex.ext.fastmcp`: `setup_fastmcp(mcp, container, validate=True)` and
  `inject_tool(container)` for FastMCP tool servers (strips `Injected[T]` from
  the tool JSON Schema).
- `injex.ext.mypy`: optional mypy plugin (`plugins = ["injex.ext.mypy"]`) that
  treats `Injected[T]` parameters on `@inject` / `@inject_tool` callables as
  optional keyword-only arguments and allows `Protocol`/`ABC` in `resolve()`.
- `injex.ext.pytest`: auto-registered pytest plugin providing `injex_scope`,
  `injex_isolated`, and `@pytest.mark.injex_override(...)`.
- Web adapters with per-request scopes and `@inject` for `Injected[T]`
  parameters: `injex.ext.django`, `injex.ext.starlette`, `injex.ext.litestar`,
  `injex.ext.flask`, `injex.ext.aiohttp`, `injex.ext.quart`, and
  `injex.ext.sanic`.
- CLI tool and pre-commit hook: `python -m injex` / `injex` with `check`
  (including `--routes module:app`), `graph`, `explain`, and `diff` subcommands
  (see [validation](./validation.md)). `.pre-commit-hooks.yaml` exposes an
  `injex-check` hook.

## Exceptions

- `ServiceNotRegisteredException`
- `CyclicDependencyException`
- `MissingTypeAnnotationException`
- `InvalidLifestyleException`
- `ContainerValidationException`
- `AsyncResolutionRequiredException`
- `PropertyInjectionException`
- `ContextValueMissingException`
- `DuplicateRegistrationException`
- `ScopeMismatchException`
- `UnmockedDependencyException`

### ServiceNotRegisteredException

`resolve(UserService)` raises `ServiceNotRegisteredException` when the requested
service or one of its required constructor dependencies has no registration.
Register whichever type is missing before resolving it:

```python
from injex import Container

class UserService:
    pass

container = Container()
# Before: this raises ServiceNotRegisteredException.
# container.resolve(UserService)

# After: register UserService first.
container.add_transient(UserService)
service = container.resolve(UserService)
```

All exception classes inherit from `DIException`.
