# Injex Examples

Runnable examples covering core wiring, modern typing, CI validation, async resources, web frameworks, CLIs, workers, and test isolation.

Run any standalone script from the repository root with `python examples/<file>.py` (or `uv run python examples/<file>.py`).

## Production & Named-Scope Examples

| Example | What it demonstrates |
| --- | --- |
| [fastapi_uow_app.py](fastapi_uow_app.py) | End-to-end FastAPI app: SQLite UnitOfWork generator resource, `decorate()` caching, `Request` context, nested `Depends`, WebSocket, `isolated()` tests, and `injex check --routes`. |
| [fastmcp_server.py](fastmcp_server.py) | FastMCP tool server using `setup_fastmcp(mcp, container)` with `Injected[T]` hidden from MCP JSON Schema and per-call scoped teardown. |
| [named_scopes_ws.py](named_scopes_ws.py) | Multi-level named scopes (`Container(scopes=("session", "action"))`), per-level async resource teardown, and static captive-scope validation. |

## 1.12 Highlights

| Example | What it demonstrates |
| --- | --- |
| [generics_and_lazy.py](generics_and_lazy.py) | Open and closed `Generic[T]` with `TypeVar` substitution, distinct `NewType` keys, and lazy `Callable[[], T]` factories. |
| [ci_route_check.py](ci_route_check.py) | Validating handlers/entrypoints (`validate_entrypoints`), architecture rules (`forbid_dependency`), `explain()`, and `injex check --routes`. |
| [nested_scopes.py](nested_scopes.py) | Nested child scopes (`scope.scope(context={...})`), inherited parent context, isolated scoped instances, and LIFO resource teardown. |

## Architecture & Multi-Entrypoint

| Example | What it demonstrates |
| --- | --- |
| [shared_graph/](shared_graph/) | Complete multi-entrypoint app sharing one validated container across FastAPI, a background worker, and pytest. |
| [clean_architecture.py](clean_architecture.py) | Composition root separating domain use cases from infrastructure adapters. |
| [config_injection.py](config_injection.py) | Injecting typed settings objects and `Annotated[T, Named(...)]` values without a config DSL. |

## Web, CLI & Background Workers

| Example | What it demonstrates |
| --- | --- |
| [fastapi_ext.py](fastapi_ext.py) | Decorator-free FastAPI injection using `setup_injex(app, container)` and `Injected[T]`. |
| [fastapi_async.py](fastapi_async.py) | Async FastAPI with `async def` factories, async generator DB sessions, and lifespan shutdown. |
| [fastapi_app.py](fastapi_app.py) | Explicit FastAPI `Depends` boundary calling into an application container. |
| [fastapi_lifespan.py](fastapi_lifespan.py) | FastAPI lifespan wiring with startup validation and resource cleanup. |
| [cli_injection.py](cli_injection.py) | Typer/Click CLI commands wired with `@wire(container)` and `Injected[T]` / `Inject()`. |
| [cli_app.py](cli_app.py) | Plain CLI script resolving services from a shared composition root. |
| [worker.py](worker.py) | One scope per background job with per-job context and automatic teardown. |

## Core Patterns & Testing

| Example | What it demonstrates |
| --- | --- |
| [scoped.py](scoped.py) | Request/job scoped lifetimes vs singleton and transient lifetimes. |
| [resources.py](resources.py) | Generator factories with exception-aware LIFO teardown. |
| [factory.py](factory.py) | Custom factory functions with injected dependencies. |
| [scan.py](scan.py) | Optional `@injectable` auto-discovery via `container.scan(module)`. |
| [testing.py](testing.py) | `override()`, `mark_external()`, and `isolated()` for safe tests. |
| [cyclic.py](cyclic.py) | Detecting cyclic dependencies during validation before startup. |
| [integration.py](integration.py) | End-to-end wiring of multiple services and overrides. |
