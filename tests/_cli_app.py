"""Fixtures for the CLI tests: a valid container, a broken one, a factory, and
a non-container attribute."""

from dataclasses import dataclass
from typing import Any

from injex import Container, Injected


class Config: ...


class Client:
    def __init__(self, config: Config) -> None:
        self.config = config


class Missing: ...


class Broken:
    def __init__(self, missing: Missing) -> None:  # Missing is never registered
        self.missing = missing


container = Container()
container.add_singleton(Config)
container.add_singleton(Client)

broken = Container()
broken.add_transient(Broken)


def make_container() -> Container:
    return container


class RequestSession: ...


class SingletonRepo:
    def __init__(self, session: RequestSession) -> None:
        self.session = session


captive = Container()
captive.add_scoped(RequestSession)
captive.add_singleton(SingletonRepo)


def assert_valid_builder() -> Container:
    c = Container()
    c.add_transient(Broken)
    c.assert_valid()
    return c


def exploding_builder() -> Container:
    raise RuntimeError("missing DATABASE_URL")


not_a_container = 42


@dataclass
class _FakeRoute:
    path: str
    endpoint: Any
    methods: set[str]


@dataclass
class _FakeApp:
    routes: list[_FakeRoute]


def ok_endpoint(client: Injected[Client]) -> None:
    del client


def broken_endpoint(missing: Injected[Missing]) -> None:
    del missing


valid_app = _FakeApp(routes=[_FakeRoute("/ok", ok_endpoint, {"GET"})])
broken_app = _FakeApp(routes=[_FakeRoute("/broken", broken_endpoint, {"POST"})])


def make_valid_app() -> _FakeApp:
    return valid_app
