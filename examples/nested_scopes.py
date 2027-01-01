"""Nested scopes with inherited context and resilient LIFO resource teardown.

Run:
    python examples/nested_scopes.py
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from injex import Container


@dataclass(frozen=True)
class RequestId:
    value: str


@dataclass(frozen=True)
class TenantId:
    value: str


class UnitOfWork:
    def __init__(self, request_id: RequestId, tenant_id: TenantId):
        self.request_id = request_id
        self.tenant_id = tenant_id


def open_uow(request_id: RequestId, tenant_id: TenantId) -> Iterator[UnitOfWork]:
    uow = UnitOfWork(request_id, tenant_id)
    print(f"  [open]  uow req={request_id.value} tenant={tenant_id.value}")
    try:
        yield uow
    finally:
        print(f"  [close] uow req={request_id.value} tenant={tenant_id.value}")


def main() -> None:
    container = Container(strict=True)
    container.add_context(RequestId)
    container.add_context(TenantId)
    container.add_scoped(UnitOfWork, factory=open_uow)
    container.assert_valid()

    with container.scope(context={RequestId: RequestId("req-1")}) as request_scope:
        print("Entered request scope (req-1)")
        for tenant in ("acme", "globex"):
            with request_scope.scope(
                context={TenantId: TenantId(tenant)}
            ) as child_scope:
                uow = child_scope.resolve(UnitOfWork)
                assert uow is child_scope.resolve(UnitOfWork)
                print(
                    f"  [work]  processing tenant={uow.tenant_id.value} "
                    f"in {uow.request_id.value}"
                )
        print("Exiting request scope (req-1)")


if __name__ == "__main__":
    main()
