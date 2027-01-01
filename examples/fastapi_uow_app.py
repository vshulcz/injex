"""Production-style FastAPI app with Injex:
- SQLite UnitOfWork as a scoped generator resource (auto-commit / rollback)
- Repository decorated with caching via ``container.decorate()``
- ``Request`` context via ``add_context(Request)``
- Nested ``Depends`` and WebSocket routes using ``Injected[T]``
- Built-in smoke test + ``isolated()`` test demonstration

Run directly::

    python examples/fastapi_uow_app.py

Static route & graph check in CI::

    injex check examples.fastapi_uow_app:container --routes examples.fastapi_uow_app:app
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Protocol

from fastapi import Depends, FastAPI, Request, WebSocket
from fastapi.testclient import TestClient

from injex import Container, Injected, Module
from injex.ext.fastapi import setup_injex
from injex.testing import isolated


@dataclass(frozen=True)
class Settings:
    db_path: str = ":memory:"


class OrderRepo(Protocol):
    def create(self, sku: str) -> int: ...
    def count(self) -> int: ...


class PaymentGateway(Protocol):
    def charge(self, sku: str) -> str: ...


class UnitOfWork:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn


def open_uow(settings: Settings) -> Iterator[UnitOfWork]:
    conn = sqlite3.connect(settings.db_path, check_same_thread=False)
    conn.execute("CREATE TABLE IF NOT EXISTS orders (id INTEGER PRIMARY KEY, sku TEXT)")
    uow = UnitOfWork(conn)
    try:
        yield uow
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


class SqlOrderRepo:
    def __init__(self, uow: UnitOfWork) -> None:
        self._uow = uow

    def create(self, sku: str) -> int:
        cur = self._uow.conn.execute("INSERT INTO orders (sku) VALUES (?)", (sku,))
        return int(cur.lastrowid or 0)

    def count(self) -> int:
        row = self._uow.conn.execute("SELECT COUNT(*) FROM orders").fetchone()
        return int(row[0]) if row else 0


class Cache:
    def __init__(self) -> None:
        self.hits = 0
        self.last_count: int | None = None


class CachingOrderRepo:
    def __init__(self, inner: OrderRepo, cache: Cache) -> None:
        self._inner = inner
        self._cache = cache

    def create(self, sku: str) -> int:
        self._cache.last_count = None
        return self._inner.create(sku)

    def count(self) -> int:
        if self._cache.last_count is not None:
            self._cache.hits += 1
            return self._cache.last_count
        total = self._inner.count()
        self._cache.last_count = total
        return total


class StripeGateway:
    def charge(self, sku: str) -> str:
        return f"charged:{sku}"


class OrderService:
    def __init__(self, repo: OrderRepo, payments: PaymentGateway) -> None:
        self._repo = repo
        self._payments = payments

    def place_order(self, sku: str) -> dict[str, object]:
        receipt = self._payments.charge(sku)
        order_id = self._repo.create(sku)
        return {
            "order_id": order_id,
            "receipt": receipt,
            "total_in_tx": self._repo.count(),
        }


def build_container(settings: Settings | None = None) -> Container:
    data = Module("data")
    data.add_singleton(Settings, instance=settings or Settings())
    data.add_singleton(Cache)
    data.add_scoped(UnitOfWork, open_uow)
    data.add_scoped(OrderRepo, SqlOrderRepo)
    data.decorate(OrderRepo, CachingOrderRepo)

    app_mod = Module("orders")
    app_mod.add_singleton(PaymentGateway, StripeGateway)
    app_mod.add_scoped(OrderService)

    container = Container()
    container.include(data, app_mod)
    container.add_context(Request)
    container.mark_external(PaymentGateway)
    return container


container = build_container()
app = FastAPI(title="Orders API")
setup_injex(app, container, validate=True)


def current_actor(request: Injected[Request]) -> str:
    return request.headers.get("x-actor", "anonymous")


@app.post("/orders")
async def create_order(
    sku: str,
    svc: Injected[OrderService],
    actor: str = Depends(current_actor),
) -> dict[str, object]:
    result = svc.place_order(sku)
    result["actor"] = actor
    return result


@app.websocket("/ws/orders")
async def ws_orders(ws: WebSocket, svc: Injected[OrderService]) -> None:
    await ws.accept()
    sku = await ws.receive_text()
    await ws.send_json(svc.place_order(sku))
    await ws.close()


if __name__ == "__main__":

    class FakeGateway:
        def charge(self, sku: str) -> str:
            return f"fake:{sku}"

    with (
        isolated(container, overrides={PaymentGateway: FakeGateway()}),
        TestClient(app) as client,
    ):
        resp = client.post("/orders?sku=book", headers={"x-actor": "alex"})
        assert resp.status_code == 200
        print("HTTP:", resp.json())
        with client.websocket_connect("/ws/orders") as ws:
            ws.send_text("mug")
            print("WS:", ws.receive_json())
