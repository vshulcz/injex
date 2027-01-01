"""Framework-agnostic entrypoint discovery and injected-parameter extraction.

Inspects FastAPI/Starlette, Litestar, Flask/Quart, Click/Typer apps, or plain
callables via duck typing (stdlib only, zero runtime dependencies) so
``Container.validate_entrypoints()`` and ``injex check --routes`` can verify
that every ``Injected[T]``, ``Provide(T)``, or ``Inject()`` parameter resolves
against the container without instantiating any services.
"""

from __future__ import annotations

import inspect
import operator
from collections.abc import Callable, Iterable, Mapping
from typing import Annotated, Any, cast, get_args, get_origin

from .planning import Named, _extract_injected, _get_parameters, _get_type_hints


def _callable_label(func: Callable[..., Any]) -> str:
    unwrapped = inspect.unwrap(func)
    qualname = getattr(unwrapped, "__qualname__", None)
    if isinstance(qualname, str) and qualname:
        return qualname
    name = getattr(unwrapped, "__name__", None)
    if isinstance(name, str) and name:
        return name
    return repr(unwrapped)


def _format_route_label(
    path: str | None,
    methods: Iterable[str] | None,
    func: Callable[..., Any],
) -> str:
    fn_label = _callable_label(func)
    if path:
        method_prefix = ""
        if methods:
            sorted_methods = sorted(
                str(m).upper() for m in methods if str(m).upper() != "HEAD"
            )
            if sorted_methods:
                method_prefix = "/".join(sorted_methods) + " "
        return f"{method_prefix}{path} ({fn_label})"
    return fn_label


def _is_inject_marker(value: Any) -> bool:
    value_type = type(value)
    return (
        value_type.__name__ == "_InjectMarker"
        and value_type.__module__ == "injex.ext.cli"
    )


def _extract_provide_marker(value: Any) -> tuple[Any, str | None] | None:
    dependency = getattr(value, "dependency", None)
    if dependency is None:
        return None
    marker = getattr(dependency, "__injex_provide__", None)
    if isinstance(marker, tuple) and len(marker) == 2:
        return (marker[0], marker[1])
    return None


def _wrap_named(inner: Any, name: str | None) -> Any:
    if name is None:
        return inner
    return operator.getitem(Annotated, (inner, Named(name)))


def _collect_from_routes(
    routes: Iterable[Any],
    out: list[tuple[str, Callable[..., Any]]],
    seen: set[int],
) -> None:
    for route in routes:
        route_id = id(route)
        if route_id in seen:
            continue
        seen.add(route_id)

        path = getattr(route, "path", None)
        if not isinstance(path, str):
            path = None
        methods = getattr(route, "methods", None)
        if isinstance(methods, (str, bytes)):
            methods = None

        endpoint = getattr(route, "endpoint", None)
        if callable(endpoint):
            out.append((_format_route_label(path, methods, endpoint), endpoint))

        # Litestar HTTPRoute / ASGIRoute / WebSocketRoute
        route_handlers = getattr(route, "route_handlers", None)
        if isinstance(route_handlers, Iterable) and not isinstance(
            route_handlers, (str, bytes, Mapping)
        ):
            for handler in route_handlers:
                fn = getattr(handler, "fn", None)
                if callable(fn):
                    handler_methods = getattr(handler, "http_methods", methods)
                    out.append((_format_route_label(path, handler_methods, fn), fn))

        route_handler_map = getattr(route, "route_handler_map", None)
        if isinstance(route_handler_map, Mapping):
            for method_key, entry in route_handler_map.items():
                handler = entry[0] if isinstance(entry, tuple) and entry else entry
                fn = getattr(handler, "fn", None)
                if callable(fn):
                    out.append((_format_route_label(path, [str(method_key)], fn), fn))

        nested_routes = getattr(route, "routes", None)
        if isinstance(nested_routes, Iterable) and not isinstance(
            nested_routes, (str, bytes, Mapping)
        ):
            _collect_from_routes(nested_routes, out, seen)

        original_router = getattr(route, "original_router", None)
        if original_router is not None:
            router_routes = getattr(original_router, "routes", None)
            if isinstance(router_routes, Iterable) and not isinstance(
                router_routes, (str, bytes, Mapping)
            ):
                _collect_from_routes(router_routes, out, seen)


def collect_entrypoints(target: Any) -> list[tuple[str, Callable[..., Any]]]:
    """Extract ``(label, callable)`` pairs from an app, router, or callable."""
    out: list[tuple[str, Callable[..., Any]]] = []
    seen: set[int] = set()

    def _visit(obj: Any) -> None:
        if obj is None:
            return
        obj_id = id(obj)
        if obj_id in seen:
            return
        seen.add(obj_id)

        matched = False

        # FastAPI / Starlette / Litestar apps & routers
        routes = getattr(obj, "routes", None)
        if isinstance(routes, Iterable) and not isinstance(
            routes, (str, bytes, Mapping)
        ):
            matched = True
            _collect_from_routes(routes, out, seen)

        # Flask / Quart apps
        view_functions = getattr(obj, "view_functions", None)
        if isinstance(view_functions, Mapping):
            matched = True
            for view_name, view_fn in view_functions.items():
                if callable(view_fn):
                    out.append((f"{view_name} ({_callable_label(view_fn)})", view_fn))

        # Click Group / MultiCommand
        commands = getattr(obj, "commands", None)
        if isinstance(commands, Mapping):
            matched = True
            for cmd_name, cmd in commands.items():
                cb = getattr(cmd, "callback", None)
                if callable(cb):
                    out.append((f"{cmd_name} ({_callable_label(cb)})", cb))
                if isinstance(getattr(cmd, "commands", None), Mapping):
                    _visit(cmd)

        # Typer apps
        registered_commands = getattr(obj, "registered_commands", None)
        if isinstance(registered_commands, Iterable) and not isinstance(
            registered_commands, (str, bytes, Mapping)
        ):
            matched = True
            for cmd_info in registered_commands:
                cb = getattr(cmd_info, "callback", None)
                if callable(cb):
                    cmd_name = getattr(cmd_info, "name", None) or _callable_label(cb)
                    out.append((f"{cmd_name} ({_callable_label(cb)})", cb))

        registered_groups = getattr(obj, "registered_groups", None)
        if isinstance(registered_groups, Iterable) and not isinstance(
            registered_groups, (str, bytes, Mapping)
        ):
            matched = True
            for group_info in registered_groups:
                sub_app = getattr(group_info, "typer_instance", None)
                if sub_app is not None:
                    _visit(sub_app)

        # FastMCP / MCP servers
        tool_manager = getattr(obj, "_tool_manager", None)
        mcp_tools = getattr(tool_manager, "_tools", None)
        if not isinstance(mcp_tools, Mapping):
            mcp_tools = getattr(obj, "_tools", None)
        if isinstance(mcp_tools, Mapping):
            matched = True
            for tool_name, tool_obj in mcp_tools.items():
                fn = getattr(tool_obj, "fn", None)
                if not callable(fn) and callable(tool_obj):
                    fn = tool_obj
                if callable(fn):
                    out.append((f"tool:{tool_name} ({_callable_label(fn)})", fn))

        # Single Click Command
        if not matched:
            cb = getattr(obj, "callback", None)
            if callable(cb):
                cmd_name = getattr(obj, "name", None)
                label = (
                    f"{cmd_name} ({_callable_label(cb)})"
                    if isinstance(cmd_name, str) and cmd_name
                    else _callable_label(cb)
                )
                out.append((label, cb))
                return

        if matched:
            return

        if callable(obj):
            out.append((_callable_label(obj), obj))
            return

        if isinstance(obj, Iterable) and not isinstance(obj, (str, bytes, Mapping)):
            for item in obj:
                _visit(item)

    _visit(target)
    return out


def _extract_depends_callable(value: Any) -> Callable[..., Any] | None:
    """Return the callable inside a FastAPI ``Depends(...)`` marker, if any."""
    dep = getattr(value, "dependency", None)
    if not callable(dep):
        return None
    if getattr(dep, "__injex_provide__", None) is not None:
        return None
    value_cls = type(value)
    if value_cls.__name__ == "Depends" and "fastapi" in value_cls.__module__:
        return cast(Callable[..., Any], dep)
    return None


def extract_entrypoint_dependencies(
    func: Callable[..., Any],
) -> list[tuple[str, Any, bool]]:
    """Return ``(param_name, dependency_type, has_default)`` for injected params.

    Recognises ``Injected[T]``, ``= Inject()``, and FastAPI ``Provide(T, name)``
    (both as default value and inside ``Annotated[T, Provide(T, name)]``), and
    recursively inspects nested FastAPI ``Depends(callable)`` sub-dependencies.
    Unwraps decorated functions so ``@wire``, ``@inject``, ``@ainject``, and
    FastAPI ``setup_injex`` wrappers still expose their original annotations.
    """
    deps: list[tuple[str, Any, bool]] = []
    seen: set[int] = set()

    def _collect(fn: Callable[..., Any]) -> None:
        target = inspect.unwrap(fn)
        target_id = id(target)
        if target_id in seen:
            return
        seen.add(target_id)

        try:
            parameters = _get_parameters(target)
        except (TypeError, ValueError):
            return
        try:
            type_hints = _get_type_hints(target)
        except Exception:
            type_hints = {}

        for name, param in parameters:
            hint = type_hints.get(name, param.annotation)

            is_injected, inner_type, dep_name = _extract_injected(hint)
            if is_injected:
                has_default = (
                    param.default != inspect.Parameter.empty
                    and not _is_inject_marker(param.default)
                )
                deps.append((name, _wrap_named(inner_type, dep_name), has_default))
                continue

            if _is_inject_marker(param.default):
                deps.append((name, hint, False))
                continue

            provide_from_default = _extract_provide_marker(param.default)
            if provide_from_default is not None:
                iface, dep_name = provide_from_default
                deps.append((name, _wrap_named(iface, dep_name), False))
                continue

            sub_dep = _extract_depends_callable(param.default)
            if sub_dep is not None:
                _collect(sub_dep)
                continue

            if get_origin(hint) is Annotated:
                for meta in get_args(hint)[1:]:
                    provide_from_meta = _extract_provide_marker(meta)
                    if provide_from_meta is not None:
                        iface, dep_name = provide_from_meta
                        deps.append((name, _wrap_named(iface, dep_name), False))
                        break
                    meta_sub_dep = _extract_depends_callable(meta)
                    if meta_sub_dep is not None:
                        _collect(meta_sub_dep)

    _collect(func)
    return deps
