"""FastAPI integration: per-request scope, Provide(), shutdown finalization."""

import pytest

fastapi = pytest.importorskip("fastapi")
from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from injex import Container, Injected  # noqa: E402
from injex.ext.fastapi import Provide, setup_injex  # noqa: E402


class Settings:
    def __init__(self) -> None:
        self.name = "prod"


class Service:
    def __init__(self, settings: Settings):
        self.settings = settings


def _app() -> tuple[FastAPI, list[str]]:
    events: list[str] = []

    async def db_session():
        events.append("open")
        try:
            yield {"dsn": "x"}
        finally:
            events.append("close")

    container = Container()
    container.add_singleton(Settings)
    container.add_transient(Service)
    container.add_scoped_factory(dict, db_session)

    app = FastAPI()
    setup_injex(app, container)

    @app.get("/name")
    def name(service: Service = Provide(Service)) -> dict[str, str]:
        return {"name": service.settings.name}

    @app.get("/session")
    async def session(db: dict[str, str] = Provide(dict)) -> dict[str, str]:
        return {"dsn": db["dsn"]}

    return app, events


def test_provide_resolves_service():
    app, _ = _app()
    with TestClient(app) as client:
        assert client.get("/name").json() == {"name": "prod"}


def test_request_scope_opens_and_closes_resource_per_request():
    app, events = _app()
    with TestClient(app) as client:
        assert client.get("/session").json() == {"dsn": "x"}
        assert events == ["open", "close"]  # finalized when the request ended
        client.get("/session")
        assert events == ["open", "close", "open", "close"]  # fresh per request


def test_singleton_identity_across_requests():
    app, _ = _app()
    with TestClient(app) as client:
        # Settings is a singleton: same name proves it resolves consistently.
        assert client.get("/name").json()["name"] == "prod"
        assert client.get("/name").json()["name"] == "prod"


def test_request_is_injected_from_context():
    from fastapi import Request

    class CurrentUser:
        def __init__(self, request: Request) -> None:
            self.user = request.headers.get("x-user", "anon")

    container = Container()
    container.add_context(Request)  # the live request is provided per scope
    container.add_transient(CurrentUser)

    app = FastAPI()
    setup_injex(app, container)

    @app.get("/me")
    def me(user: CurrentUser = Provide(CurrentUser)) -> dict[str, str]:
        return {"user": user.user}

    with TestClient(app) as client:
        assert client.get("/me", headers={"x-user": "ada"}).json() == {"user": "ada"}
        assert client.get("/me").json() == {"user": "anon"}  # per-request


def test_setup_injex_closes_singleton_resources_with_custom_lifespan():
    from contextlib import asynccontextmanager

    events: list[str] = []

    class Pool:
        pass

    async def open_pool():
        events.append("pool-open")
        try:
            yield Pool()
        finally:
            events.append("pool-close")

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        events.append("app-start")
        try:
            yield
        finally:
            events.append("app-stop")

    container = Container()
    container.add_singleton_factory(Pool, open_pool)

    app = FastAPI(lifespan=lifespan)
    setup_injex(app, container)

    @app.get("/pool")
    async def get_pool(pool: Pool = Provide(Pool)) -> dict[str, bool]:
        return {"ok": isinstance(pool, Pool)}

    with TestClient(app) as client:
        assert client.get("/pool").json() == {"ok": True}

    assert events == ["app-start", "pool-open", "app-stop", "pool-close"]


def test_sync_generator_resource_works_with_fastapi_provide():
    events: list[str] = []

    class SyncSession:
        pass

    def open_sync_session():
        events.append("open")
        try:
            yield SyncSession()
        finally:
            events.append("close")

    container = Container()
    container.add_scoped_factory(SyncSession, open_sync_session)

    app = FastAPI()
    setup_injex(app, container)

    @app.get("/sync-session")
    def get_session(session: SyncSession = Provide(SyncSession)) -> dict[str, bool]:
        return {"ok": isinstance(session, SyncSession)}

    with TestClient(app) as client:
        assert client.get("/sync-session").json() == {"ok": True}

    assert events == ["open", "close"]


def test_validate_entrypoints_catches_missing_fastapi_route_deps():
    from fastapi import APIRouter

    from injex import Injected

    class Unregistered:
        pass

    container = Container()
    container.add_singleton(Settings)
    container.add_transient(Service)

    app = FastAPI()
    router = APIRouter(prefix="/v1")

    @app.get("/ok")
    async def ok(svc: Injected[Service]) -> dict[str, str]:
        return {"name": svc.settings.name}

    @router.get("/missing-injected")
    async def missing_injected(bad: Injected[Unregistered]) -> dict[str, str]:
        return {"bad": str(bad)}

    @router.post("/missing-provide")
    async def missing_provide(
        bad: Unregistered = Provide(Unregistered),
    ) -> dict[str, str]:
        return {"bad": str(bad)}

    app.include_router(router)
    setup_injex(app, container, validate=False)

    errors = container.validate_entrypoints(app)
    assert len(errors) == 2
    labels = " ".join(str(err.service) for err in errors)
    assert "/v1/missing-injected" in labels
    assert "/v1/missing-provide" in labels


def test_websocket_injected_and_scoped_teardown() -> None:
    from fastapi import WebSocket

    closed: list[str] = []

    class WsSession:
        def __init__(self, ws: WebSocket, settings: Settings) -> None:
            self.path = ws.url.path
            self.env = settings.name

    def make_ws_session(ws: WebSocket, settings: Settings):
        session = WsSession(ws, settings)
        try:
            yield session
        finally:
            closed.append(session.path)

    container = Container()
    container.add_singleton(Settings, Settings)
    container.add_context(WebSocket)
    container.add_scoped_factory(WsSession, make_ws_session)

    app = FastAPI()

    @app.websocket("/ws/echo")
    async def ws_echo(ws: WebSocket, session: Injected[WsSession]) -> None:
        await ws.accept()
        msg = await ws.receive_text()
        await ws.send_json({"echo": msg, "path": session.path, "env": session.env})
        await ws.receive_text()

    setup_injex(app, container)

    with TestClient(app) as client, client.websocket_connect("/ws/echo") as ws:
        ws.send_text("hello")
        data = ws.receive_json()
        assert data == {"echo": "hello", "path": "/ws/echo", "env": "prod"}
        assert closed == []
        ws.send_text("bye")

    assert closed == ["/ws/echo"]


def test_nested_depends_with_injected_and_route_validation() -> None:
    from typing import Annotated

    from fastapi import Depends, Header

    class AuthService:
        def __init__(self, settings: Settings) -> None:
            self.prefix = settings.name

        def verify(self, token: str) -> str:
            return f"{self.prefix}:{token}"

    class MissingDep:
        pass

    async def get_principal(
        auth: Injected[AuthService], x_token: str = Header(default="anon")
    ) -> str:
        return auth.verify(x_token)

    async def get_broken(missing: Injected[MissingDep]) -> str:
        return str(missing)

    container = Container()
    container.add_singleton(Settings, Settings)
    container.add_scoped(AuthService, AuthService)

    app = FastAPI()

    @app.get("/me")
    async def me(principal: Annotated[str, Depends(get_principal)]) -> dict[str, str]:
        return {"principal": principal}

    @app.get("/me-default")
    async def me_default(principal: str = Depends(get_principal)) -> dict[str, str]:
        return {"principal": principal}

    setup_injex(app, container)

    with TestClient(app) as client:
        r1 = client.get("/me", headers={"x-token": "abc"})
        assert r1.status_code == 200
        assert r1.json() == {"principal": "prod:abc"}

        r2 = client.get("/me-default", headers={"x-token": "xyz"})
        assert r2.status_code == 200
        assert r2.json() == {"principal": "prod:xyz"}

    bad_app = FastAPI()

    @bad_app.get("/broken")
    async def broken(x: str = Depends(get_broken)) -> dict[str, str]:
        return {"x": x}

    setup_injex(bad_app, container, validate=False)
    errors = container.validate_entrypoints(bad_app)
    assert len(errors) == 1
    assert "MissingDep" in str(errors[0])


def test_setup_injex_validate_true_checks_routes_on_startup() -> None:
    from injex.errors import ContainerValidationException

    class Missing:
        pass

    container = Container()
    app = FastAPI()

    @app.get("/bad")
    async def bad(m: Injected[Missing]) -> dict[str, str]:
        return {"m": str(m)}

    setup_injex(app, container, validate=True)

    with (
        pytest.raises(ContainerValidationException, match="Missing"),
        TestClient(app),
    ):
        pass
