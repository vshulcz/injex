"""FastMCP integration for Injex.

Injects services into MCP tool handlers without exposing them in the tool's
JSON Schema (``__signature__`` and ``__annotations__`` are stripped of
``Injected[T]`` parameters), and opens one Injex scope per tool invocation so
scoped resources are torn down when the tool call finishes.

No runtime dependency on ``fastmcp`` or ``mcp``::

    from fastmcp import FastMCP
    from injex import Container, Injected
    from injex.ext.fastmcp import inject_tool, setup_fastmcp

    mcp = FastMCP("docs")
    setup_fastmcp(mcp, container)

    @mcp.tool()
    async def search(query: str, db: Injected[Database]) -> str:
        return await db.search(query)
"""

from __future__ import annotations

import functools
import inspect
from collections.abc import Callable, Mapping
from typing import Any, TypeVar

from injex import Container
from injex.ext._injected import _InjectDecorator, _resolve_async, _resolve_sync
from injex.ext.cli import _INJECT
from injex.planning import (
    _extract_injected,
    _get_type_hints,
    _normalize_dependency_type,
    _unwrap_annotated,
)

F = TypeVar("F", bound=Callable[..., Any])


def _extract_tool_params(
    func: Callable[..., Any],
) -> tuple[
    inspect.Signature,
    list[tuple[str, Any, str | None, bool, bool, Any]],
    list[inspect.Parameter],
    dict[str, Any],
]:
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
        if param.default is _INJECT:
            if param.annotation is inspect.Parameter.empty and (
                param.name not in type_hints
            ):
                raise TypeError(
                    f"Parameter '{param.name}' of {func.__name__}() is marked Inject() "
                    "but has no type annotation; add one so injex knows what to "
                    "resolve."
                )
            unwrapped, unwrapped_name = _unwrap_annotated(hint)
            real_type, is_optional, norm_name = _normalize_dependency_type(unwrapped)
            injected.append(
                (
                    param.name,
                    real_type,
                    unwrapped_name or norm_name,
                    is_optional,
                    False,
                    inspect.Parameter.empty,
                )
            )
            continue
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

    return signature, injected, visible, new_annotations


def _bind_visible(
    visible: list[inspect.Parameter], args: tuple[Any, ...], kwargs: dict[str, Any]
) -> dict[str, Any]:
    provided = dict(kwargs)
    for param, value in zip(visible, args, strict=False):
        provided[param.name] = value
    return provided


def inject_tool(container: Container) -> _InjectDecorator:
    """Wrap a sync or async MCP tool function so ``Injected[T]`` parameters are
    resolved from a fresh per-call Injex scope and hidden from MCP schema
    generation."""

    def decorator(func: F) -> F:
        if getattr(func, "__injex_fastmcp_wrapped__", False):
            return func

        signature, injected, visible, new_annotations = _extract_tool_params(func)
        if not injected:
            return func

        new_sig = signature.replace(parameters=visible)

        if inspect.iscoroutinefunction(func):

            @functools.wraps(func)
            async def async_wrapper(*args: Any, **kwargs: Any) -> Any:
                provided = _bind_visible(visible, args, kwargs)
                async with container.ascope() as scope:
                    for (
                        param_name,
                        dep_type,
                        dep_name,
                        is_optional,
                        has_default,
                        default,
                    ) in injected:
                        if param_name not in provided:
                            provided[param_name] = await _resolve_async(
                                scope,
                                dep_type,
                                dep_name,
                                is_optional,
                                has_default,
                                default,
                            )
                    return await func(**provided)

            async_wrapper.__signature__ = new_sig  # type: ignore[attr-defined]
            async_wrapper.__annotations__ = new_annotations
            async_wrapper.__injex_fastmcp_wrapped__ = True  # type: ignore[attr-defined]
            return async_wrapper  # type: ignore[return-value]

        @functools.wraps(func)
        def sync_wrapper(*args: Any, **kwargs: Any) -> Any:
            provided = _bind_visible(visible, args, kwargs)
            with container.scope() as scope:
                for (
                    param_name,
                    dep_type,
                    dep_name,
                    is_optional,
                    has_default,
                    default,
                ) in injected:
                    if param_name not in provided:
                        provided[param_name] = _resolve_sync(
                            scope,
                            dep_type,
                            dep_name,
                            is_optional,
                            has_default,
                            default,
                        )
                return func(**provided)

        sync_wrapper.__signature__ = new_sig  # type: ignore[attr-defined]
        sync_wrapper.__annotations__ = new_annotations
        sync_wrapper.__injex_fastmcp_wrapped__ = True  # type: ignore[attr-defined]
        return sync_wrapper  # type: ignore[return-value]

    return decorator


def _iter_registered_tools(mcp: Any) -> list[Any]:
    tool_manager = getattr(mcp, "_tool_manager", None)
    tools = getattr(tool_manager, "_tools", None)
    if not isinstance(tools, Mapping):
        tools = getattr(mcp, "_tools", None)
    if isinstance(tools, Mapping):
        return list(tools.values())
    return []


def setup_fastmcp(
    mcp: Any,
    container: Container,
    *,
    validate: bool = False,
) -> Any:
    """Wire a FastMCP server to ``container``.

    Wraps ``mcp.tool`` so every subsequently registered tool automatically
    receives ``inject_tool(container)`` before FastMCP builds its JSON Schema,
    and also wraps any already-registered tools' ``.fn`` attributes in place.
    When ``validate=True``, calls ``container.assert_valid(entrypoints=mcp)``
    immediately so missing dependencies fail at startup.
    """
    wrap = inject_tool(container)

    for tool_obj in _iter_registered_tools(mcp):
        fn = getattr(tool_obj, "fn", None)
        if callable(fn):
            tool_obj.fn = wrap(fn)

    original_tool = getattr(mcp, "tool", None)
    if callable(original_tool) and not getattr(
        original_tool, "__injex_fastmcp_hooked__", False
    ):

        @functools.wraps(original_tool)
        def tool_hook(*args: Any, **kwargs: Any) -> Any:
            if args and callable(args[0]):
                return original_tool(wrap(args[0]), *args[1:], **kwargs)
            inner_decorator = original_tool(*args, **kwargs)
            if callable(inner_decorator):

                def wrapped_decorator(fn: Callable[..., Any]) -> Any:
                    return inner_decorator(wrap(fn))

                return wrapped_decorator
            return inner_decorator

        tool_hook.__injex_fastmcp_hooked__ = True  # type: ignore[attr-defined]
        mcp.tool = tool_hook

    if validate:
        container.assert_valid(entrypoints=mcp)

    return mcp
