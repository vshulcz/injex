"""FastAPI entrypoint using the exact same shared graph as the worker.

Requires `pip install "injex[fastapi]"`.
"""

from __future__ import annotations

from fastapi import FastAPI, Header
from pydantic import BaseModel

from injex import Container
from injex.ext.fastapi import setup_injex

from .bootstrap import build_container
from .services import OperationContext, SendReceipt


class ReceiptRequest(BaseModel):
    email: str
    amount: int


def create_app(container: Container | None = None) -> FastAPI:
    active_container = container or build_container()
    active_container.assert_valid()

    app = FastAPI()
    setup_injex(app, active_container)

    @app.post("/receipts")
    def create_receipt(
        body: ReceiptRequest,
        x_request_id: str = Header(default="req-1"),
    ) -> dict[str, object]:
        ctx = OperationContext(operation_id=x_request_id, source="http")
        with active_container.create_scope(context={OperationContext: ctx}) as scope:
            use_case = scope.resolve(SendReceipt)
            return use_case.execute(body.email, body.amount)

    return app
