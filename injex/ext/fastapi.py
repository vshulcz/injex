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
from collections.abc import AsyncIterator, Callable, Iterable
from contextlib import asynccontextmanager
from typing import Annotated, Any, TypeVar, cast

from fastapi import Depends, FastAPI, Request
from fastapi.dependencies.utils import get_dependant, get_parameterless_sub_dependant
from fastapi.routing import APIRoute, request_response

from injex import AsyncScope, Container
from injex.planning import _extract_injected, _get_type_hints

T = TypeVar("T")


def _rewrite_injected_endpoint(endpoint: Callable[..., Any]) -> Callable[..., Any]:
    """Rewrite ``Injected[T]`` parameters to FastAPI ``Depends(Provide(...))``."""
    try:
        type_hints = _get_type_hints(endpoint)
    except Exception:
        type_hints = {}
    signature = inspect.signature(endpoint)

    changed = False
    new_params: list[inspect.Parameter] = []
    new_annotations = dict(getattr(endpoint, "__annotations__", {}))
    for param in signature.parameters.values():
        hint = type_hints.get(param.name, param.annotation)
        is_injected, inner_type, name = _extract_injected(hint)
        if is_injected:
            changed = True
            dep_annotation = Annotated.__class_getitem__(  # type: ignore[attr-defined]
                (inner_type, Provide(inner_type, name))
            )
            new_params.append(
                param.replace(
                    annotation=dep_annotation, default=inspect.Parameter.empty
                )
            )
            new_annotations[param.name] = dep_annotation
        else:
            if param.name in type_hints:
                new_annotations[param.name] = type_hints[param.name]
            new_params.append(param)

    if not changed:
        return endpoint

    if inspect.iscoroutinefunction(endpoint):

        @functools.wraps(endpoint)
        async def _async_wrapper(*args: Any, **kwargs: Any) -> Any:
            return await endpoint(*args, **kwargs)

        wrapper: Callable[..., Any] = _async_wrapper
    else:

        @functools.wraps(endpoint)
        def _sync_wrapper(*args: Any, **kwargs: Any) -> Any:
            return endpoint(*args, **kwargs)

        wrapper = _sync_wrapper

    wrapper.__signature__ = signature.replace(parameters=new_params)  # type: ignore[attr-defined]
    wrapper.__annotations__ = new_annotations
    return wrapper


_GET_DEPENDANT_HAS_SCOPE = "scope" in inspect.signature(get_dependant).parameters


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


def _patch_routes(routes: Iterable[Any]) -> None:
    for route in routes:
        if isinstance(route, APIRoute):
            _patch_existing_route(route)
            continue
        nested = getattr(route, "routes", None)
        if nested is not None:
            _patch_routes(nested)
        original_router = getattr(route, "original_router", None)
        if original_router is not None:
            router_routes = getattr(original_router, "routes", None)
            if router_routes is not None:
                _patch_routes(router_routes)


def setup_injex(
    app: FastAPI, container: Container, *, validate: bool = True
) -> Container:
    """Attach ``container`` to ``app``, wire ``Injected[T]`` routes, and
    finalize resources on shutdown.

    Stores the container on ``app.state`` so per-request scopes can find it,
    rewrites ``Injected[T]`` parameters on existing and future routes, validates
    the container on lifespan startup (when ``validate=True``), and wraps the
    router lifespan so singleton async and sync resources are closed on shutdown
    even when the app defines its own ``lifespan``.
    """
    app.state.injex_container = container

    _patch_routes(app.routes)

    original_add_api_route = app.router.add_api_route

    def _add_api_route(
        path: str, endpoint: Callable[..., Any], *args: Any, **kwargs: Any
    ) -> Any:
        return original_add_api_route(
            path, _rewrite_injected_endpoint(endpoint), *args, **kwargs
        )

    app.router.add_api_route = _add_api_route  # type: ignore[method-assign]

    original_include_router = app.router.include_router

    def _include_router(router: Any, *args: Any, **kwargs: Any) -> Any:
        result = original_include_router(router, *args, **kwargs)
        _patch_routes(app.routes)
        return result

    app.router.include_router = _include_router  # type: ignore[method-assign]

    original_lifespan = app.router.lifespan_context

    @asynccontextmanager
    async def _lifespan(app_instance: FastAPI) -> AsyncIterator[Any]:
        if validate:
            container.assert_valid()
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


async def _request_scope(request: Request) -> AsyncIterator[AsyncScope]:
    """One Injex scope per request. FastAPI caches this dependency within a
    request, so every ``Provide`` in the same request shares the scope; its
    resources are finalized when the request ends.

    The request is placed in the scope's context, so a service registered with
    ``container.add_context(Request)`` receives the live ``fastapi.Request``."""
    container: Container = request.app.state.injex_container
    async with container.ascope(context={Request: request}) as scope:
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
