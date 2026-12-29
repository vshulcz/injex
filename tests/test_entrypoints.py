"""Validation of route, command, and task entrypoints without instantiating services."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Annotated, Any

from injex import Container, Injected, Named
from injex.ext.cli import Inject, wire
from injex.ext.tasks import ainject, inject


class Config:
    constructed = False

    def __init__(self) -> None:
        Config.constructed = True


class Repo:
    def __init__(self, config: Config) -> None:
        self.config = config


class MissingService:
    pass


class Plugin:
    pass


class FirstPlugin(Plugin):
    pass


class FakeDepends:
    def __init__(self, dependency: Any) -> None:
        self.dependency = dependency


def _fake_provide(service: type[Any], name: str | None = None) -> FakeDepends:
    def _dep() -> Any:
        return None

    _dep.__injex_provide__ = (service, name)  # type: ignore[attr-defined]
    return FakeDepends(_dep)


def test_validate_entrypoints_plain_callable_valid_and_does_not_instantiate():
    Config.constructed = False
    container = Container()
    container.add_singleton(Config)
    container.add_transient(Repo)

    def handler(user_id: int, repo: Injected[Repo]) -> str:
        return f"{user_id}:{repo}"

    assert container.validate_entrypoints(handler) == []
    assert Config.constructed is False


def test_validate_entrypoints_reports_missing_injected_dependency():
    container = Container()
    container.add_singleton(Config)

    def broken_handler(user_id: int, missing: Injected[MissingService]) -> None:
        del user_id, missing

    errors = container.validate_entrypoints(broken_handler)
    assert len(errors) == 1
    assert errors[0].code == "missing_dependency"
    assert "broken_handler" in str(errors[0].service)
    assert "MissingService" in errors[0].message


def test_validate_entrypoints_named_optional_and_collection():
    container = Container()
    container.add_singleton(Config, name="primary")
    container.add_transient(Plugin, FirstPlugin)

    def ok_handler(
        cfg: Injected[Annotated[Config, Named("primary")]],
        cfg2: Annotated[Injected[Config], Named("primary")],
        opt: Injected[MissingService | None],
        plugins: Injected[list[Plugin]],
    ) -> None:
        del cfg, cfg2, opt, plugins

    assert container.validate_entrypoints(ok_handler) == []

    def bad_named_handler(
        cfg: Injected[Annotated[Config, Named("replica")]],
    ) -> None:
        del cfg

    errors = container.validate_entrypoints(bad_named_handler)
    assert len(errors) == 1
    assert errors[0].code == "missing_dependency"
    assert "replica" in errors[0].message


def test_validate_entrypoints_wrapped_cli_and_task_handlers():
    container = Container()
    container.add_singleton(Config)

    @wire(container)
    def cli_cmd(name: str, missing: MissingService = Inject()) -> None:
        del name, missing

    @inject(container)
    def sync_task(job_id: int, missing: Injected[MissingService]) -> None:
        del job_id, missing

    @ainject(container)
    async def async_task(job_id: int, cfg: Injected[Config]) -> None:
        del job_id, cfg

    errors = container.validate_entrypoints(cli_cmd, sync_task, async_task)
    assert len(errors) == 2
    services = {str(e.service) for e in errors}
    assert any("cli_cmd" in s for s in services)
    assert any("sync_task" in s for s in services)


def test_validate_entrypoints_fastapi_starlette_duck_typed_routes_and_provide():
    container = Container()
    container.add_singleton(Config)

    def ok_route(cfg: Config = _fake_provide(Config)) -> None:
        del cfg

    def missing_provide_route(
        svc: Annotated[MissingService, _fake_provide(MissingService)],
    ) -> None:
        del svc

    def nested_missing_route(svc: Injected[MissingService]) -> None:
        del svc

    @dataclass
    class FakeRoute:
        path: str
        endpoint: Any
        methods: set[str] = field(default_factory=lambda: {"GET"})

    @dataclass
    class FakeMount:
        routes: list[Any]

    @dataclass
    class FakeApp:
        routes: list[Any]

    app = FakeApp(
        routes=[
            FakeRoute("/ok", ok_route, {"GET"}),
            FakeRoute("/bad-provide", missing_provide_route, {"POST"}),
            FakeMount(routes=[FakeRoute("/nested", nested_missing_route, {"DELETE"})]),
        ]
    )

    errors = container.validate_entrypoints(app)
    assert len(errors) == 2
    labels = [str(e.service) for e in errors]
    assert any("/bad-provide" in label for label in labels)
    assert any("/nested" in label for label in labels)


def test_validate_entrypoints_litestar_flask_and_click_duck_typed_apps():
    container = Container()
    container.add_singleton(Config)

    def litestar_fn(missing: Injected[MissingService]) -> None:
        del missing

    def flask_view(missing: Injected[MissingService]) -> None:
        del missing

    def click_cb(missing: Injected[MissingService]) -> None:
        del missing

    @dataclass
    class FakeLitestarHandler:
        fn: Any

    @dataclass
    class FakeLitestarRoute:
        path: str
        route_handlers: list[Any]

    @dataclass
    class FakeLitestarApp:
        routes: list[Any]

    @dataclass
    class FakeFlaskApp:
        view_functions: dict[str, Any]

    @dataclass
    class FakeClickCmd:
        callback: Any

    @dataclass
    class FakeClickGroup:
        commands: dict[str, Any]

    litestar_app = FakeLitestarApp(
        routes=[FakeLitestarRoute("/items", [FakeLitestarHandler(litestar_fn)])]
    )
    flask_app = FakeFlaskApp(view_functions={"index": flask_view})
    click_app = FakeClickGroup(commands={"sync": FakeClickCmd(click_cb)})

    errors = container.validate_entrypoints(litestar_app, flask_app, click_app)
    assert len(errors) == 3
    labels = " ".join(str(e.service) for e in errors)
    assert "/items" in labels
    assert "index" in labels
    assert "sync" in labels


def test_container_validate_accepts_entrypoints_kwarg():
    container = Container()
    container.add_singleton(Config)

    def route(missing: Injected[MissingService]) -> None:
        del missing

    errors = container.validate(entrypoints=[route])
    assert len(errors) == 1
    assert errors[0].code == "missing_dependency"


def test_validate_entrypoints_typer_click_single_litestar_map_and_original_router():
    container = Container()
    container.add_singleton(Config)

    def typer_cmd(missing: Injected[MissingService]) -> None:
        del missing

    def typer_sub_cmd(missing: Injected[MissingService]) -> None:
        del missing

    def single_click_cmd(missing: Injected[MissingService]) -> None:
        del missing

    def litestar_map_fn(missing: Injected[MissingService]) -> None:
        del missing

    def router_fn(missing: Injected[MissingService]) -> None:
        del missing

    def unannotated_inject(bad=Inject()) -> None:
        del bad

    @dataclass
    class FakeTyperCmd:
        name: str | None
        callback: Any

    @dataclass
    class FakeTyperGroup:
        typer_instance: Any

    @dataclass
    class FakeTyperApp:
        registered_commands: list[Any]
        registered_groups: list[Any] = field(default_factory=list)

    @dataclass
    class FakeClickSingle:
        name: str
        callback: Any

    @dataclass
    class FakeLitestarHandler:
        fn: Any

    @dataclass
    class FakeLitestarMapRoute:
        path: str
        route_handler_map: dict[str, Any]

    @dataclass
    class FakeRouter:
        routes: list[Any]

    @dataclass
    class FakeRouteWithOriginalRouter:
        path: str
        original_router: Any

    @dataclass
    class FakeEndpointRoute:
        path: str
        endpoint: Any

    @dataclass
    class FakeApp:
        routes: list[Any]

    sub_typer = FakeTyperApp(registered_commands=[FakeTyperCmd("sub", typer_sub_cmd)])
    typer_app = FakeTyperApp(
        registered_commands=[FakeTyperCmd("main", typer_cmd)],
        registered_groups=[FakeTyperGroup(sub_typer)],
    )
    single_click = FakeClickSingle("run", single_click_cmd)
    litestar_map_app = FakeApp(
        routes=[
            FakeLitestarMapRoute(
                "/mapped", {"GET": (FakeLitestarHandler(litestar_map_fn),)}
            ),
            FakeRouteWithOriginalRouter(
                "/orig", FakeRouter([FakeEndpointRoute("/inner", router_fn)])
            ),
        ]
    )

    errors = container.validate_entrypoints(
        [typer_app, single_click, litestar_map_app, unannotated_inject]
    )
    assert len(errors) == 6
    codes = {e.code for e in errors}
    assert "missing_dependency" in codes
    assert "missing_annotation" in codes
