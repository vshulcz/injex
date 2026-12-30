"""Starlette integration: per-request scope on request.state.injex, the request
in the scope context, and scoped resources finalized after the response."""

import pytest

pytest.importorskip("starlette")

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import PlainTextResponse
from starlette.routing import Route
from starlette.testclient import TestClient

from injex import Container
from injex.ext.starlette import InjexMiddleware


def _client(container: Container, routes: list[Route]) -> TestClient:
    app = Starlette(routes=routes)
    app.add_middleware(InjexMiddleware, container=container)
    return TestClient(app)


def test_middleware_resolves_and_injects_the_request():
    class CurrentUser:
        def __init__(self, request: Request) -> None:
            self.user = request.headers.get("x-user", "anon")

    container = Container()
    container.add_context(Request)
    container.add_transient(CurrentUser)

    async def me(request: Request) -> PlainTextResponse:
        user = await request.state.injex.aresolve(CurrentUser)
        return PlainTextResponse(user.user)

    with _client(container, [Route("/me", me)]) as client:
        assert client.get("/me", headers={"x-user": "ada"}).text == "ada"
        assert client.get("/me").text == "anon"  # per request


def test_scoped_resource_finalized_after_response():
    events: list[str] = []

    class Session: ...

    async def open_session():
        events.append("open")
        try:
            yield Session()
        finally:
            events.append("close")

    container = Container()
    container.add_scoped_factory(Session, open_session)

    async def view(request: Request) -> PlainTextResponse:
        await request.state.injex.aresolve(Session)
        events.append("view")
        return PlainTextResponse("ok")

    with _client(container, [Route("/", view)]) as client:
        client.get("/")
    assert events == ["open", "view", "close"]


def test_streaming_response_keeps_scope_open_until_last_chunk():
    from starlette.responses import StreamingResponse

    events: list[str] = []

    class Session:
        def __init__(self) -> None:
            self.closed = False

    async def open_session():
        s = Session()
        events.append("open")
        try:
            yield s
        finally:
            s.closed = True
            events.append("close")

    container = Container()
    container.add_scoped_factory(Session, open_session)

    async def stream_view(request: Request) -> StreamingResponse:
        session = await request.state.injex.aresolve(Session)

        async def body():
            events.append(f"chunk1:{session.closed}")
            yield b"a"
            events.append(f"chunk2:{session.closed}")
            yield b"b"

        return StreamingResponse(body())

    with _client(container, [Route("/stream", stream_view)]) as client:
        resp = client.get("/stream")
        assert resp.text == "ab"
    assert events == ["open", "chunk1:False", "chunk2:False", "close"]


def test_inject_decorator_resolves_injected_param():
    from injex import Injected
    from injex.ext.starlette import inject

    class CurrentUser:
        def __init__(self, request: Request) -> None:
            self.user = request.headers.get("x-user", "anon")

    container = Container()
    container.add_context(Request)
    container.add_transient(CurrentUser)

    @inject
    async def me(request: Request, user: Injected[CurrentUser]) -> PlainTextResponse:
        del request
        return PlainTextResponse(user.user)

    with _client(container, [Route("/me", me)]) as client:
        assert client.get("/me", headers={"x-user": "ada"}).text == "ada"
        assert client.get("/me").text == "anon"
