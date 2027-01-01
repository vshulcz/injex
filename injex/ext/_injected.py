"""Shared stdlib helper for ``@inject`` decorators across web framework adapters."""

from __future__ import annotations

import functools
import inspect
from collections.abc import Callable
from typing import Any, Protocol, TypeVar

from injex.container import _extract_collection_element
from injex.errors import ServiceNotRegisteredException
from injex.planning import (
    _extract_injected,
    _get_type_hints,
    _normalize_dependency_type,
)

F = TypeVar("F", bound=Callable[..., Any])
ScopeGetter = Callable[[tuple[Any, ...], dict[str, Any]], Any]


class _InjectDecorator(Protocol):
    """Callable protocol for decorator factories such as ``inject_tool(container)``."""

    def __call__(self, func: F) -> F: ...


def _resolve_sync(
    scope: Any,
    dep_type: Any,
    dep_name: str | None,
    is_optional: bool,
    has_default: bool,
    default: Any,
) -> Any:
    try:
        return scope.resolve(dep_type, dep_name)
    except ServiceNotRegisteredException:
        elem = _extract_collection_element(dep_type)
        if elem is not None:
            items = scope.resolve_all(elem, dep_name)
            if items or is_optional:
                return items
        if is_optional:
            return default if has_default else None
        if has_default:
            return default
        raise


async def _resolve_async(
    scope: Any,
    dep_type: Any,
    dep_name: str | None,
    is_optional: bool,
    has_default: bool,
    default: Any,
) -> Any:
    try:
        return await scope.aresolve(dep_type, dep_name)
    except ServiceNotRegisteredException:
        elem = _extract_collection_element(dep_type)
        if elem is not None:
            items = await scope.aresolve_all(elem, dep_name)
            if items or is_optional:
                return items
        if is_optional:
            return default if has_default else None
        if has_default:
            return default
        raise


def inject_handler(
    func: Callable[..., Any],
    get_scope: ScopeGetter,
    *,
    extra_param: inspect.Parameter | None = None,
    extra_annotation: Any = inspect.Parameter.empty,
) -> Callable[..., Any]:
    """Wrap a route/view handler to resolve ``Injected[T]`` parameters from the
    request's active Injex scope and hide them from framework introspection."""
    signature = inspect.signature(func)
    try:
        type_hints = _get_type_hints(func)
    except Exception:
        type_hints = {}

    injected: list[tuple[str, Any, str | None, bool, bool, Any]] = []
    visible: list[inspect.Parameter] = []
    raw_annotations = dict(getattr(func, "__annotations__", {}))
    new_annotations: dict[str, Any] = {}
    if "return" in raw_annotations:
        new_annotations["return"] = type_hints.get("return", raw_annotations["return"])

    for param in signature.parameters.values():
        hint = type_hints.get(param.name, param.annotation)
        is_injected, inner_type, name = _extract_injected(hint)
        if is_injected:
            real_type, is_optional, norm_name = _normalize_dependency_type(inner_type)
            has_default = param.default is not inspect.Parameter.empty
            injected.append(
                (
                    param.name,
                    real_type,
                    name or norm_name,
                    is_optional,
                    has_default,
                    param.default,
                )
            )
            continue
        visible.append(param)
        if param.name in type_hints:
            new_annotations[param.name] = type_hints[param.name]
        elif param.name in raw_annotations:
            new_annotations[param.name] = raw_annotations[param.name]

    if not injected:
        return func

    strip_extra_name: str | None = None
    if extra_param is not None and all(p.name != extra_param.name for p in visible):
        visible.append(extra_param)
        if extra_annotation is not inspect.Parameter.empty:
            new_annotations[extra_param.name] = extra_annotation
        strip_extra_name = extra_param.name

    is_async = inspect.iscoroutinefunction(func)

    if is_async:

        @functools.wraps(func)
        async def _async_wrapper(*args: Any, **kwargs: Any) -> Any:
            scope = get_scope(args, kwargs)
            if scope is None:
                raise RuntimeError(
                    "No active Injex scope on request; make sure InjexMiddleware "
                    "or setup_injex() is configured."
                )
            call_kwargs = dict(kwargs)
            if strip_extra_name is not None:
                call_kwargs.pop(strip_extra_name, None)
            for (
                param_name,
                dep_type,
                dep_name,
                is_optional,
                has_default,
                default,
            ) in injected:
                if param_name not in call_kwargs:
                    call_kwargs[param_name] = await _resolve_async(
                        scope, dep_type, dep_name, is_optional, has_default, default
                    )
            return await func(*args, **call_kwargs)

        wrapper: Callable[..., Any] = _async_wrapper
    else:

        @functools.wraps(func)
        def _sync_wrapper(*args: Any, **kwargs: Any) -> Any:
            scope = get_scope(args, kwargs)
            if scope is None:
                raise RuntimeError(
                    "No active Injex scope on request; make sure InjexMiddleware "
                    "or setup_injex() is configured."
                )
            call_kwargs = dict(kwargs)
            if strip_extra_name is not None:
                call_kwargs.pop(strip_extra_name, None)
            for (
                param_name,
                dep_type,
                dep_name,
                is_optional,
                has_default,
                default,
            ) in injected:
                if param_name not in call_kwargs:
                    call_kwargs[param_name] = _resolve_sync(
                        scope, dep_type, dep_name, is_optional, has_default, default
                    )
            return func(*args, **call_kwargs)

        wrapper = _sync_wrapper

    wrapper.__signature__ = signature.replace(parameters=visible)  # type: ignore[attr-defined]
    wrapper.__annotations__ = new_annotations
    return wrapper
