"""Parameterized Generic[T] support: closed/open generics and TypeVar substitution."""

from __future__ import annotations

import asyncio
from typing import Generic, TypeVar

from injex import Container

T = TypeVar("T")
U = TypeVar("U")


class User:
    pass


class Order:
    pass


class Session:
    pass


class Repository(Generic[T]):
    pass


class UserRepo(Repository[User]):
    def __init__(self, session: Session) -> None:
        self.session = session


class OrderRepo(Repository[Order]):
    def __init__(self, session: Session) -> None:
        self.session = session


class UserService:
    def __init__(self, users: Repository[User], orders: Repository[Order]) -> None:
        self.users = users
        self.orders = orders


class Serializer(Generic[T]):
    pass


class UserSerializer(Serializer[User]):
    pass


class OrderSerializer(Serializer[Order]):
    pass


class SqlRepository(Repository[T]):
    def __init__(self, session: Session, serializer: Serializer[T]) -> None:
        self.session = session
        self.serializer = serializer


class Box(Generic[T]):
    def __init__(self, session: Session) -> None:
        self.session = session


def test_closed_generic_registrations_are_isolated_and_readable():
    container = Container()
    container.add_scoped(Session)
    container.add_scoped(Repository[User], UserRepo)
    container.add_scoped(Repository[Order], OrderRepo)
    container.add_transient(UserService)

    assert container.validate() == []

    with container.create_scope() as scope:
        svc = scope.resolve(UserService)
        assert isinstance(svc.users, UserRepo)
        assert isinstance(svc.orders, OrderRepo)
        assert svc.users.session is svc.orders.session
        assert scope.resolve(Repository[User]) is svc.users
        assert scope.resolve(Repository[Order]) is svc.orders

    graph_text = container.graph("text")
    assert "Repository[User]" in graph_text
    assert "Repository[Order]" in graph_text
    assert "Repository[User]" in container.explain("Repository[User]")


def test_self_bound_closed_generic_resolves_and_validates():
    container = Container()
    container.add_singleton(Session)
    container.add_transient(Box[User])

    assert container.validate() == []
    box = container.resolve(Box[User])
    assert isinstance(box, Box)
    assert isinstance(box.session, Session)


def test_open_generic_resolves_with_typevar_substitution_sync_and_async():
    container = Container()
    container.add_scoped(Session)
    container.add_singleton(Serializer[User], UserSerializer)
    container.add_singleton(Serializer[Order], OrderSerializer)
    container.add_scoped(Repository, SqlRepository)
    container.add_transient(UserService)

    assert container.validate() == []

    with container.create_scope() as scope:
        svc = scope.resolve(UserService)
        assert isinstance(svc.users, SqlRepository)
        assert isinstance(svc.orders, SqlRepository)
        assert isinstance(svc.users.serializer, UserSerializer)
        assert isinstance(svc.orders.serializer, OrderSerializer)
        assert svc.users is not svc.orders
        assert scope.resolve(Repository[User]) is svc.users
        assert scope.resolve(Repository[Order]) is svc.orders

    async def _run() -> None:
        async with container.ascope() as scope:
            svc = await scope.aresolve(UserService)
            assert isinstance(svc.users, SqlRepository)
            assert isinstance(svc.users.serializer, UserSerializer)
            assert isinstance(svc.orders.serializer, OrderSerializer)
            assert await scope.aresolve(Repository[User]) is svc.users

    asyncio.run(_run())


def test_validate_reports_missing_substituted_dependency_for_open_generic():
    container = Container()
    container.add_scoped(Session)
    container.add_singleton(Serializer[User], UserSerializer)
    # Serializer[Order] is intentionally NOT registered
    container.add_scoped(Repository, SqlRepository)
    container.add_transient(UserService)

    errors = container.validate()
    assert len(errors) == 1
    assert errors[0].code == "missing_dependency"
    assert "Serializer[Order]" in errors[0].message


class CustomSqlRepo(Repository[U]):
    def __init__(self, session: Session, serializer: Serializer[U]) -> None:
        self.session = session
        self.serializer = serializer


class SpecialUserRepo(Repository[User]):
    def __init__(self, session: Session) -> None:
        self.session = session


def test_open_generic_singleton_isolation_and_closed_precedence() -> None:
    container = Container()
    container.add_singleton(Session)
    container.add_singleton(Serializer[User], UserSerializer)
    container.add_singleton(Serializer[Order], OrderSerializer)
    container.add_singleton(Repository, CustomSqlRepo)
    container.add_singleton(Repository[User], SpecialUserRepo)

    assert container.validate() == []

    # Closed registration takes precedence over open generic
    user_repo_1: Repository[User] = container.resolve(Repository[User])
    user_repo_2: Repository[User] = container.resolve(Repository[User])
    assert isinstance(user_repo_1, SpecialUserRepo)
    assert user_repo_1 is user_repo_2

    # Open generic resolves Order with its own TypeVar U and caches singleton separately
    order_repo_1: Repository[Order] = container.resolve(Repository[Order])
    order_repo_2: Repository[Order] = container.resolve(Repository[Order])
    assert isinstance(order_repo_1, CustomSqlRepo)
    assert isinstance(order_repo_1.serializer, OrderSerializer)
    assert order_repo_1 is order_repo_2
    assert id(order_repo_1) != id(user_repo_1)
