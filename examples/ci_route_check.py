"""Validate container wiring and handler entrypoints without starting services.

Run:
    python examples/ci_route_check.py

Or from the CLI:
    python -m injex check examples.ci_route_check:build_container
    python -m injex explain examples.ci_route_check:build_container CheckoutService
"""

from __future__ import annotations

from injex import Container, Injected


class DatabasePool:
    def __init__(self) -> None:
        raise AssertionError("CI validation must never open a real DB pool")


class OrderRepo:
    def __init__(self, pool: DatabasePool):
        self.pool = pool


class CheckoutService:
    def __init__(self, repo: OrderRepo):
        self.repo = repo


class MissingAuditService:
    pass


def handle_checkout(order_id: int, svc: Injected[CheckoutService]) -> dict[str, object]:
    return {"order_id": order_id, "service": type(svc).__name__}


def handle_broken_route(audit: Injected[MissingAuditService]) -> None:
    _ = audit


def build_container() -> Container:
    container = Container(strict=True)
    container.add_singleton(DatabasePool)
    container.add_scoped(OrderRepo)
    container.add_transient(CheckoutService)
    return container


def main() -> None:
    container = build_container()

    # 1. Valid container + valid handler:
    errors = container.validate(entrypoints=[handle_checkout])
    assert errors == [], errors
    print("Valid handler check: OK (0 errors, DatabasePool never constructed)")

    # 2. Broken handler referencing an unregistered dependency:
    broken_errors = container.validate_entrypoints(handle_broken_route)
    assert len(broken_errors) == 1
    print("Broken handler caught before startup:")
    for err in broken_errors:
        print(" ", err)

    # 3. Inspect resolution plan without instantiating anything:
    print("\nResolution plan:")
    print(container.explain(CheckoutService))


if __name__ == "__main__":
    main()
