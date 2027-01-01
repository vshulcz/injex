# Migrating from dishka to Injex

Both `dishka` and `injex` are typed Python DI containers with scopes, async generators, and framework integrations. The main differences are:

- `injex` has **zero runtime dependencies** (`dependencies = []`).
- `injex` compiles dependency graphs into flat Python callables (faster sync, async, scoped, FastAPI ASGI, and startup/memory).
- `injex` treats `Module` as a plain registration blueprint (no `Provider` subclasses or `Scope` enums required unless you opt into named scopes).
- `injex` includes built-in static route/graph CI validation (`injex check ... --routes`), `decorate()`, interactive `graph("html")`, `trace()`, and a mypy plugin (`injex.ext.mypy`).

## Concept mapping

| dishka | Injex |
| --- | --- |
| `class AppProvider(Provider): scope = Scope.APP` | `mod = Module("app"); mod.add_singleton(...)` |
| `@provide(scope=Scope.REQUEST)` | `container.add_scoped(...)` or `mod.add_scoped(...)` |
| `Scope.SESSION` / `Scope.ACTION` | `Container(scopes=("session", "action"))` + `add_scoped(..., scope="action")` |
| `provide(SqlRepo, provides=Repo)` | `add_scoped(Repo, SqlRepo)` or `add_scoped(SqlRepo, provides=[Repo, Reader])` |
| `@decorate` | `container.decorate(Repo, CachedRepo)` |
| `from_context(Request, scope=Scope.REQUEST)` | `container.add_context(Request)` |
| `FromDishka[UserService]` | `Injected[UserService]` |
| `make_async_container(AppProvider())` | `Container().include(app_mod)` |
| `setup_dishka(container, app)` | `setup_injex(app, container, validate=True)` |
| `async with container() as request_container:` | `async with container.ascope() as scope:` |
| `await request_container.get(UserService)` | `await scope.aresolve(UserService)` |
| `await container.close()` | `await container.aclose()` |

## Before (dishka)

```python
from collections.abc import AsyncIterator
from dishka import Provider, Scope, make_async_container, provide
from dishka.integrations.fastapi import FromDishka, inject, setup_dishka
from fastapi import FastAPI

class AppProvider(Provider):
    @provide(scope=Scope.REQUEST)
    async def get_session(self) -> AsyncIterator[DbSession]:
        async with open_session() as s:
            yield s

    repo = provide(SqlOrderRepo, scope=Scope.REQUEST, provides=OrderRepo)

container = make_async_container(AppProvider())
app = FastAPI()
setup_dishka(container, app)

@app.get("/orders")
@inject
async def list_orders(repo: FromDishka[OrderRepo]) -> list[dict]:
    return await repo.list_all()
```

## After (Injex)

```python
from collections.abc import AsyncIterator
from fastapi import FastAPI
from injex import Container, Injected, Module
from injex.ext.fastapi import setup_injex

async def open_db_session() -> AsyncIterator[DbSession]:
    async with open_session() as s:
        yield s

app_mod = Module("app")
app_mod.add_scoped(DbSession, open_db_session)
app_mod.add_scoped(OrderRepo, SqlOrderRepo)

container = Container().include(app_mod)
app = FastAPI()
setup_injex(app, container, validate=True)

@app.get("/orders")
async def list_orders(repo: Injected[OrderRepo]) -> list[dict]:
    return await repo.list_all()
```

Notice there is no `@inject` decorator needed on FastAPI endpoints — `setup_injex(app, container)` rewrites `Injected[T]` routes (including nested `Depends` and WebSockets) automatically, validates the graph at startup, and hides `Injected[T]` parameters from OpenAPI schemas.

## Multi-level scopes

If you used `Scope.SESSION` + `Scope.ACTION` in `dishka`:

```python
container = Container(scopes=("session", "action"))
container.add_scoped(WsSession, open_ws_session, scope="session")
container.add_scoped(MessageHandler, MessageHandler, scope="action")
container.assert_valid()  # catches session -> action captive dependencies

async with container.ascope(name="session") as ws_scope:
    async with ws_scope.ascope(name="action") as action_scope:
        handler = await action_scope.aresolve(MessageHandler)
```

## Static checking

Enable the mypy plugin in `pyproject.toml` to verify `Protocol` / subclass compliance, `@inject` call signatures, and `resolve(Protocol)`:

```toml
[tool.mypy]
plugins = ["injex.ext.mypy"]
```

And add a CI gate that validates both the container graph and every FastAPI/FastMCP entrypoint:

```bash
injex check myapp.di:container --routes myapp.api:app
```
