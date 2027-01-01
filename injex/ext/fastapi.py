"""FastAPI integration for Injex.

Thin glue, not a new container: it opens one Injex scope per request and lets
route handlers receive container services through FastAPI's own ``Depends``.

    from fastapi import FastAPI
    from injex import Container
    from injex.ext.fastapi import Provide, setup_injex

    container = build_container()
    app = FastAPI()
    setup_injex(app, container)

    @app.post("/users")
    async def create(use_case: RegisterUser = Provide(RegisterUser)):
        return use_case.execute(...)

Install with ``pip install injex[fastapi]``.
"""

import functools
import inspect
import operator
from collections.abc import AsyncIterator, Callable, Iterable
from contextlib import asynccontextmanager
from typing import Annotated, Any, TypeVar, cast, get_args, get_origin

from fastapi import Depends, FastAPI, Request, WebSocket
from fastapi.dependencies.utils import get_dependant, get_parameterless_sub_dependant
from fastapi.params import Depends as DependsParam
from fastapi.routing import (
    APIRoute,
    APIWebSocketRoute,
    get_websocket_app,
    request_response,
    websocket_session,
)
from starlette.requests import HTTPConnection

from injex import AsyncScope, Container
from injex.planning import _extract_injected, _get_type_hints

T = TypeVar("T")


def _connection_context(connection: HTTPConnection) -> dict[type[Any], Any]:
    ctx: dict[type[Any], Any] = {HTTPConnection: connection}
    if isinstance(connection, Request):
        ctx[Request] = connection
    elif isinstance(connection, WebSocket):
        ctx[WebSocket] = connection
    return ctx


def _attach_connection_context(scope: AsyncScope, connection: HTTPConnection) -> None:
    ctx = scope._context
    ctx[HTTPConnection] = connection
    if isinstance(connection, Request):
        ctx[Request] = connection
    elif isinstance(connection, WebSocket):
        ctx[WebSocket] = connection


class _InjexScopeMiddleware:
    """Pure ASGI middleware that opens one ``AsyncScope`` per HTTP/WebSocket."""

    def __init__(self, app: Any, container: Container) -> None:
        self.app = app
        self.container = container

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        scope_type = scope.get("type")
        if scope_type not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return
        async with self.container.ascope() as req_scope:
            state = scope.get("state")
            if state is None:
                state = {}
                scope["state"] = state
            state["injex_scope"] = req_scope
            await self.app(scope, receive, send)


def _rewrite_depends_marker(
    marker: Any, seen: set[int]
) -> tuple[Any, bool]:
    """If ``marker`` is a FastAPI ``Depends(fn)`` whose callable uses
    ``Injected[T]``, return a new ``Depends(rewritten_fn)``."""
    if not isinstance(marker, DependsParam) or not callable(marker.dependency):
        return marker, False
    if getattr(marker.dependency, "__injex_provide__", None) is not None:
        return marker, False
    rewritten_dep = _rewrite_injected_endpoint(marker.dependency, seen=seen)
    if rewritten_dep is marker.dependency:
        return marker, False
    return Depends(rewritten_dep, use_cache=marker.use_cache), True


def _rewrite_injected_endpoint(
    endpoint: Callable[..., Any],
    *,
    seen: set[int] | None = None,
) -> Callable[..., Any]:
    """Rewrite ``Injected[T]`` parameters (including inside nested ``Depends``).

    Async endpoints resolve ``Injected[T]`` directly from the per-request
    ``AsyncScope`` opened by ``_InjexScopeMiddleware`` (bypassing FastAPI's
    per-parameter ``Depends`` overhead). Sync endpoints rewrite ``Injected[T]``
    to ``Provide(...)`` so FastAPI can still await async resources before
    dispatching the sync handler to its threadpool.
    """
    if seen is None:
        seen = set()
    endpoint_id = id(endpoint)
    if endpoint_id in seen:
        return endpoint
    seen.add(endpoint_id)

    try:
        type_hints = _get_type_hints(endpoint)
    except Exception:
        type_hints = {}
    signature = inspect.signature(endpoint)
    is_async_endpoint = inspect.iscoroutinefunction(endpoint)

    changed = False
    direct_injected: list[tuple[str, Any, str | None]] = []
    existing_conn_param: str | None = None
    new_params: list[inspect.Parameter] = []
    new_annotations = dict(getattr(endpoint, "__annotations__", {}))
    for param in signature.parameters.values():
        hint = type_hints.get(param.name, param.annotation)
        is_injected, inner_type, name = _extract_injected(hint)
        if is_injected:
            changed = True
            if is_async_endpoint:
                direct_injected.append((param.name, inner_type, name))
                new_annotations.pop(param.name, None)
            else:
                dep_annotation = operator.getitem(
                    Annotated, (inner_type, Provide(inner_type, name))
                )
                new_params.append(
                    param.replace(
                        annotation=dep_annotation, default=inspect.Parameter.empty
                    )
                )
                new_annotations[param.name] = dep_annotation
            continue

        if existing_conn_param is None and hint in (
            Request,
            WebSocket,
            HTTPConnection,
        ):
            existing_conn_param = param.name

        new_default, default_changed = _rewrite_depends_marker(param.default, seen)
        new_hint = hint
        hint_changed = False
        if get_origin(hint) is Annotated:
            args = get_args(hint)
            new_meta: list[Any] = []
            for meta in args[1:]:
                rewritten_meta, meta_changed = _rewrite_depends_marker(meta, seen)
                if meta_changed:
                    hint_changed = True
                new_meta.append(rewritten_meta)
            if hint_changed:
                new_hint = operator.getitem(Annotated, (args[0], *new_meta))

        if default_changed or hint_changed:
            changed = True
            new_params.append(
                param.replace(annotation=new_hint, default=new_default)
            )
            new_annotations[param.name] = new_hint
        else:
            if param.name in type_hints:
                new_annotations[param.name] = type_hints[param.name]
            new_params.append(param)

    if not changed:
        return endpoint

    if is_async_endpoint and direct_injected:
        conn_param_name = existing_conn_param
        pop_conn = False
        if conn_param_name is None:
            conn_param_name = "__injex_conn__"
            pop_conn = True
            new_params.append(
                inspect.Parameter(
                    conn_param_name,
                    inspect.Parameter.KEYWORD_ONLY,
                    annotation=HTTPConnection,
                )
            )
            new_annotations[conn_param_name] = HTTPConnection

        injected_items = tuple(direct_injected)

        @functools.wraps(endpoint)
        async def _direct_async_wrapper(*args: Any, **kwargs: Any) -> Any:
            conn: HTTPConnection = (
                kwargs.pop(conn_param_name) if pop_conn else kwargs[conn_param_name]
            )
            scope: AsyncScope | None = getattr(conn.state, "injex_scope", None)
            if scope is not None:
                _attach_connection_context(scope, conn)
                for p_name, dep_type, dep_name in injected_items:
                    kwargs[p_name] = await scope.aresolve(dep_type, dep_name)
                return await endpoint(*args, **kwargs)
            container: Container = conn.app.state.injex_container
            async with container.ascope(context=_connection_context(conn)) as fallback:
                for p_name, dep_type, dep_name in injected_items:
                    kwargs[p_name] = await fallback.aresolve(dep_type, dep_name)
                return await endpoint(*args, **kwargs)

        wrapper: Callable[..., Any] = _direct_async_wrapper
    elif is_async_endpoint:

        @functools.wraps(endpoint)
        async def _async_wrapper(*args: Any, **kwargs: Any) -> Any:
            return await endpoint(*args, **kwargs)

        wrapper = _async_wrapper
    else:

        @functools.wraps(endpoint)
        def _sync_wrapper(*args: Any, **kwargs: Any) -> Any:
            return endpoint(*args, **kwargs)

        wrapper = _sync_wrapper

    wrapper.__signature__ = signature.replace(parameters=new_params)  # type: ignore[attr-defined]
    wrapper.__annotations__ = new_annotations
    return wrapper


_GET_DEPENDANT_HAS_SCOPE = "scope" in inspect.signature(get_dependant).parameters
_GET_WS_APP_HAS_EMBED = (
    "embed_body_fields" in inspect.signature(get_websocket_app).parameters
)


def _patch_existing_route(route: APIRoute) -> None:
    rewritten = _rewrite_injected_endpoint(route.endpoint)
    if rewritten is route.endpoint:
        return
    route.endpoint = rewritten
    if _GET_DEPENDANT_HAS_SCOPE:
        dependant = get_dependant(
            path=route.path_format, call=rewritten, scope="function"
        )
    else:
        dependant = get_dependant(path=route.path_format, call=rewritten)
    for depends in route.dependencies[::-1]:
        dependant.dependencies.insert(
            0,
            get_parameterless_sub_dependant(depends=depends, path=route.path_format),
        )
    route.dependant = dependant
    route.app = request_response(route.get_route_handler())


def _patch_existing_websocket_route(
    route: APIWebSocketRoute, app: FastAPI | None = None
) -> None:
    rewritten = _rewrite_injected_endpoint(route.endpoint)
    if rewritten is route.endpoint:
        return
    route.endpoint = rewritten
    if _GET_DEPENDANT_HAS_SCOPE:
        dependant = get_dependant(
            path=route.path_format, call=rewritten, scope="function"
        )
    else:
        dependant = get_dependant(path=route.path_format, call=rewritten)
    for depends in route.dependencies[::-1]:
        dependant.dependencies.insert(
            0,
            get_parameterless_sub_dependant(depends=depends, path=route.path_format),
        )
    route.dependant = dependant
    overrides_provider = getattr(route, "dependency_overrides_provider", app)
    if _GET_WS_APP_HAS_EMBED:
        embed = bool(getattr(route, "_embed_body_fields", False))
        ws_app = get_websocket_app(
            dependant=dependant,
            dependency_overrides_provider=overrides_provider,
            embed_body_fields=embed,
        )
    else:
        ws_app = get_websocket_app(
            dependant=dependant,
            dependency_overrides_provider=overrides_provider,
        )
    route.app = websocket_session(ws_app)


def _patch_routes(routes: Iterable[Any], app: FastAPI | None = None) -> None:
    for route in routes:
        if isinstance(route, APIRoute):
            _patch_existing_route(route)
            continue
        if isinstance(route, APIWebSocketRoute):
            _patch_existing_websocket_route(route, app=app)
            continue
        nested = getattr(route, "routes", None)
        if nested is not None:
            _patch_routes(nested, app=app)
        original_router = getattr(route, "original_router", None)
        if original_router is not None:
            router_routes = getattr(original_router, "routes", None)
            if router_routes is not None:
                _patch_routes(router_routes, app=app)


def setup_injex(
    app: FastAPI, container: Container, *, validate: bool = True
) -> Container:
    """Attach ``container`` to ``app``, wire ``Injected[T]`` routes, and
    finalize resources on shutdown.

    Stores the container on ``app.state`` so per-request scopes can find it,
    rewrites ``Injected[T]`` parameters on existing and future HTTP and
    WebSocket routes (including nested ``Depends`` callables), validates
    the container and app routes on lifespan startup (when ``validate=True``),
    and wraps the router lifespan so singleton async and sync resources are
    closed on shutdown even when the app defines its own ``lifespan``.
    """
    app.state.injex_container = container
    if not getattr(app.state, "_injex_middleware_added", False):
        app.add_middleware(_InjexScopeMiddleware, container=container)
        app.state._injex_middleware_added = True

    _patch_routes(app.routes, app=app)

    original_add_api_route = app.router.add_api_route

    def _add_api_route(
        path: str, endpoint: Callable[..., Any], *args: Any, **kwargs: Any
    ) -> Any:
        return original_add_api_route(
            path, _rewrite_injected_endpoint(endpoint), *args, **kwargs
        )

    app.router.add_api_route = _add_api_route  # type: ignore[method-assign]

    original_add_ws_route = app.router.add_api_websocket_route

    def _add_ws_route(
        path: str, endpoint: Callable[..., Any], *args: Any, **kwargs: Any
    ) -> Any:
        return original_add_ws_route(
            path, _rewrite_injected_endpoint(endpoint), *args, **kwargs
        )

    app.router.add_api_websocket_route = _add_ws_route  # type: ignore[method-assign]

    original_include_router = app.router.include_router

    def _include_router(router: Any, *args: Any, **kwargs: Any) -> Any:
        result = original_include_router(router, *args, **kwargs)
        _patch_routes(app.routes, app=app)
        return result

    app.router.include_router = _include_router  # type: ignore[method-assign]

    original_lifespan = app.router.lifespan_context

    @asynccontextmanager
    async def _lifespan(app_instance: FastAPI) -> AsyncIterator[Any]:
        if validate:
            container.assert_valid(entrypoints=app_instance)
        try:
            async with original_lifespan(app_instance) as state:
                yield state
        finally:
            try:
                await container.aclose()
            finally:
                container.close()

    app.router.lifespan_context = _lifespan
    return container


async def _request_scope(connection: HTTPConnection) -> AsyncIterator[AsyncScope]:
    """One Injex scope per HTTP request or WebSocket connection. Reuses the
    scope opened by ``_InjexScopeMiddleware`` when present; otherwise opens and
    tears down one per request.

    The live ``Request`` or ``WebSocket`` (and ``HTTPConnection``) is placed in
    the scope's context so services registered with ``add_context(Request)`` or
    ``add_context(WebSocket)`` receive it automatically."""
    existing: AsyncScope | None = getattr(connection.state, "injex_scope", None)
    if existing is not None:
        _attach_connection_context(existing, connection)
        yield existing
        return
    container: Container = connection.app.state.injex_container
    async with container.ascope(context=_connection_context(connection)) as scope:
        yield scope


def Provide(interface: type[T], name: str | None = None) -> Any:
    """A FastAPI dependency that resolves ``interface`` from the request scope.

    Use it as a parameter default::

        async def handler(svc: Service = Provide(Service)): ...
    """

    async def _dependency(scope: AsyncScope = Depends(_request_scope)) -> T:
        return cast(T, await scope.aresolve(interface, name))

    _dependency.__injex_provide__ = (interface, name)  # type: ignore[attr-defined]
    return Depends(_dependency)
