"""Injected[T] marker across CLI, tasks, and FastAPI."""

from __future__ import annotations

import asyncio
import inspect
from typing import Annotated

import click
import pytest
from click.testing import CliRunner

from injex import Container, Injected, Named
from injex.ext.cli import wire
from injex.ext.tasks import ainject, inject


class Greeter:
    def __init__(self, prefix: str = "hello") -> None:
        self.prefix = prefix

    def greet(self, name: str) -> str:
        return f"{self.prefix} {name}"


def test_injected_marker_in_cli_wire_hides_param_and_resolves() -> None:
    container = Container()
    container.add_singleton(Greeter)

    @wire(container)
    def cmd(name: str, greeter: Injected[Greeter], suffix: str = "!") -> str:
        return greeter.greet(name) + suffix

    assert list(inspect.signature(cmd).parameters) == ["name", "suffix"]
    assert cmd("ada") == "hello ada!"
    assert cmd("bob", suffix="?") == "hello bob?"


def test_injected_marker_in_cli_supports_named_and_click() -> None:
    container = Container()
    container.add_instance(Greeter, Greeter("yo"), name="casual")

    @click.command()
    @click.argument("name")
    @wire(container)
    def greet(
        name: str,
        greeter: Injected[Annotated[Greeter, Named("casual")]],
    ) -> None:
        click.echo(greeter.greet(name))

    result = CliRunner().invoke(greet, ["ada"])
    assert result.exit_code == 0, result.output
    assert result.output.strip() == "yo ada"


def test_injected_marker_in_sync_and_async_tasks() -> None:
    events: list[str] = []

    def session_factory():
        events.append("open")
        try:
            yield "sess"
        finally:
            events.append("close")

    async def async_session_factory():
        events.append("aopen")
        try:
            yield "async_sess"
        finally:
            events.append("aclose")

    container = Container()
    container.add_scoped_factory(str, session_factory, name="sync")
    container.add_scoped_factory(str, async_session_factory, name="async")

    @inject(container)
    def sync_job(
        job_id: int,
        session: Injected[Annotated[str, Named("sync")]],
    ) -> str:
        return f"{job_id}:{session}"

    @ainject(container)
    async def async_job(
        job_id: int,
        session: Injected[Annotated[str, Named("async")]],
    ) -> str:
        return f"{job_id}:{session}"

    assert list(inspect.signature(sync_job).parameters) == ["job_id"]
    assert sync_job(1) == "1:sess"
    assert events == ["open", "close"]

    assert list(inspect.signature(async_job).parameters) == ["job_id"]
    assert asyncio.run(async_job(2)) == "2:async_sess"
    assert events == ["open", "close", "aopen", "aclose"]


def test_injected_marker_in_fastapi_before_and_after_setup() -> None:
    fastapi = pytest.importorskip("fastapi")
    from fastapi import APIRouter, FastAPI
    from fastapi.testclient import TestClient

    from injex.ext.fastapi import setup_injex

    _ = fastapi
    container = Container()
    container.add_singleton(Greeter)
    container.add_instance(Greeter, Greeter("hey"), name="casual")

    app = FastAPI()

    @app.get("/before")
    async def before_route(
        name: str,
        greeter: Injected[Greeter],
    ) -> dict[str, str]:
        return {"msg": greeter.greet(name)}

    router = APIRouter(prefix="/r")

    @router.get("/named")
    async def named_route(
        name: str,
        greeter: Injected[Annotated[Greeter, Named("casual")]],
    ) -> dict[str, str]:
        return {"msg": greeter.greet(name)}

    app.include_router(router)
    setup_injex(app, container)

    @app.get("/after")
    def after_route(
        name: str,
        greeter: Injected[Greeter],
    ) -> dict[str, str]:
        return {"msg": greeter.greet(name)}

    schema = app.openapi()
    for path in ("/before", "/after", "/r/named"):
        params = schema["paths"][path]["get"].get("parameters", [])
        assert [p["name"] for p in params] == ["name"]

    with TestClient(app) as client:
        assert client.get("/before?name=ada").json() == {"msg": "hello ada"}
        assert client.get("/after?name=bob").json() == {"msg": "hello bob"}
        assert client.get("/r/named?name=eve").json() == {"msg": "hey eve"}
