"""Parameterized Generic[T], NewType, and lazy Callable[[], T] factories.

Run:
    python examples/generics_and_lazy.py
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Generic, NewType, TypeVar

from injex import Container

T = TypeVar("T")

PrimaryDsn = NewType("PrimaryDsn", str)
ReplicaDsn = NewType("ReplicaDsn", str)


@dataclass
class User:
    name: str


@dataclass
class Order:
    sku: str


class Repository(Generic[T]):
    """Open generic template: one registration serves Repo[User], Repo[Order], etc."""

    def __init__(self, dsn: PrimaryDsn):
        self.dsn = dsn

    def save(self, item: T) -> str:
        return f"saved {item!r} to {self.dsn}"


class HeavyReportExporter:
    created = 0

    def __init__(self, replica_dsn: ReplicaDsn):
        HeavyReportExporter.created += 1
        self.replica_dsn = replica_dsn

    def export(self, label: str) -> str:
        return f"exported {label!r} from {self.replica_dsn}"


class CheckoutService:
    def __init__(
        self,
        users: Repository[User],
        orders: Repository[Order],
        make_exporter: Callable[[], HeavyReportExporter],
    ):
        self.users = users
        self.orders = orders
        self.make_exporter = make_exporter

    def checkout(
        self, user_name: str, sku: str, *, export_report: bool = False
    ) -> list[str]:
        out = [
            self.users.save(User(user_name)),
            self.orders.save(Order(sku)),
        ]
        if export_report:
            out.append(self.make_exporter().export(sku))
        return out


def build_container() -> Container:
    container = Container(strict=True)
    container.add_instance(PrimaryDsn, PrimaryDsn("postgres://primary/app"))
    container.add_instance(ReplicaDsn, ReplicaDsn("postgres://replica/analytics"))
    container.add_scoped(Repository)
    container.add_transient(HeavyReportExporter)
    container.add_transient(CheckoutService)
    container.assert_valid()
    return container


def main() -> None:
    container = build_container()

    with container.scope() as scope:
        svc = scope.resolve(CheckoutService)
        # Lazy factory did not instantiate HeavyReportExporter yet:
        assert HeavyReportExporter.created == 0
        print("Without report:", svc.checkout("Ada", "book-42"))
        assert HeavyReportExporter.created == 0

        print("With report:", svc.checkout("Ada", "book-42", export_report=True))
        assert HeavyReportExporter.created == 1


if __name__ == "__main__":
    main()
