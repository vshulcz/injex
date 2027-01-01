# Migrating from dependency-injector to Injex

`dependency-injector` uses explicit `DeclarativeContainer` wiring (`providers.Singleton(Service, repo=repo)` and `container.wire(modules=[...])`). `injex` infers dependencies directly from Python type annotations, requires zero runtime dependencies (no Cython wheels needed for new Python versions), and validates the whole graph statically.

## Concept mapping

| dependency-injector | Injex |
| --- | --- |
| `class AppContainer(containers.DeclarativeContainer):` | `container = Container()` + `Module(...)` |
| `providers.Singleton(Svc, dep=dep)` | `container.add_singleton(Svc)` (deps auto-wired by type hints) |
| `providers.Factory(Svc, dep=dep)` | `container.add_transient(Svc)` |
| `providers.Resource(init_db)` | `container.add_singleton(Db, init_db)` or `container.add_scoped(Db, init_db)` (sync/async generator) |
| `providers.Object(cfg)` | `container.add_instance(Config, cfg)` |
| `providers.Configuration()` | Typed `@dataclass` / `pydantic-settings` registered with `add_instance(Settings, settings)` |
| `providers.List(a, b)` | `add_singleton(Plugin, A, allow_multiple=True)` + `plugins: list[Plugin]` |
| `container.wire(modules=[...])` | Not needed — use `setup_injex(app, container)` or framework `@inject` |
| `@inject` + `svc: Svc = Depends(Provide[Container.svc])` | `svc: Injected[Svc]` |
| `container.repo.override(fake)` | `with container.override(Repo, fake):` or `with isolated(container, overrides={Repo: fake}):` |

## Before (dependency-injector)

```python
from dependency_injector import containers, providers
from dependency_injector.wiring import Provide, inject
from fastapi import Depends, FastAPI

class AppContainer(containers.DeclarativeContainer):
    config = providers.Object(Settings())
    db = providers.Resource(open_db, settings=config)
    repo = providers.Factory(OrderRepo, db=db)
    service = providers.Factory(OrderService, repo=repo)

container = AppContainer()
container.wire(modules=[__name__])

app = FastAPI()

@app.post("/orders")
@inject
def create_order(
    sku: str,
    svc: OrderService = Depends(Provide[AppContainer.service]),
) -> dict:
    return svc.place_order(sku)
```

## After (Injex)

```python
from fastapi import FastAPI
from injex import Container, Injected
from injex.ext.fastapi import setup_injex

container = Container()
container.add_instance(Settings, Settings())
container.add_scoped(Db, open_db)
container.add_scoped(OrderRepo)
container.add_scoped(OrderService)

app = FastAPI()
setup_injex(app, container, validate=True)

@app.post("/orders")
def create_order(sku: str, svc: Injected[OrderService]) -> dict:
    return svc.place_order(sku)
```

## Testing with overrides and isolation

Replace `container.gateway.override(...)` / `reset_override()` with context-managed overrides or `isolated()`:

```python
from injex.testing import isolated

container.mark_external(PaymentGateway)

def test_place_order() -> None:
    with isolated(container, overrides={PaymentGateway: FakeGateway()}):
        with container.scope() as scope:
            svc = scope.resolve(OrderService)
            assert svc.place_order("book")["receipt"] == "fake:book"
```

If a test forgets to override an external dependency marked with `mark_external()`, `isolated()` fails immediately with `UnmockedDependencyException` instead of hitting a live API.
