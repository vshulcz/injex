"""Mypy plugin for static validation of Injex container registrations and calls.

Enable in ``pyproject.toml``::

    [tool.mypy]
    plugins = ["injex.ext.mypy"]

Features:
- Validates that implementations, instances, overrides, and decorators registered
  on ``Container`` or ``Module`` satisfy their declared interface (including
  ``typing.Protocol`` structural subtyping).
- Rewrites the static signature of ``@inject`` / ``@inject_tool`` decorated
  callables so ``Injected[T]`` parameters become optional keyword-only args
  while preserving real parameters and exact return types.
- Accepts ``Protocol`` and ``ABC`` interfaces in ``resolve()`` / ``aresolve()``
  without triggering ``[type-abstract]``, while preserving the exact return type.
"""

from __future__ import annotations

from collections.abc import Callable

from mypy.nodes import ArgKind, RefExpr, TypeInfo
from mypy.plugin import FunctionContext, MethodContext, MethodSigContext, Plugin
from mypy.subtypes import is_subtype
from mypy.types import (
    AnyType,
    CallableType,
    Instance,
    NoneType,
    Overloaded,
    Type,
    TypeAliasType,
    TypeOfAny,
    TypeType,
    UnionType,
    get_proper_type,
)

_CLASS_REG_METHODS = frozenset(
    {
        "injex.container.Container.add_singleton",
        "injex.container.Container.add_scoped",
        "injex.container.Container.add_transient",
        "injex.container.Container.register",
        "injex.container.Container.decorate",
        "injex.registry.Module.add_singleton",
        "injex.registry.Module.add_scoped",
        "injex.registry.Module.add_transient",
        "injex.registry.Module.decorate",
    }
)

_INSTANCE_REG_METHODS = frozenset(
    {
        "injex.container.Container.add_instance",
        "injex.container.Container.override",
        "injex.registry.Module.add_instance",
    }
)

_INJECT_DECORATORS = frozenset(
    {
        "injex.planning.inject",
        "injex.ext.aiogram.inject",
        "injex.ext.aiohttp.inject",
        "injex.ext.celery.inject",
        "injex.ext.django.inject",
        "injex.ext.faststream.inject",
        "injex.ext.flask.inject",
        "injex.ext.litestar.inject",
        "injex.ext.quart.inject",
        "injex.ext.sanic.inject",
        "injex.ext.starlette.inject",
        "injex.ext.taskiq.inject",
    }
)

_INJECT_DECORATOR_CALL = "injex.ext._injected._InjectDecorator.__call__"

_RESOLVE_METHODS = frozenset(
    {
        "injex.container.Container.resolve",
        "injex.container.Container.aresolve",
        "injex._scope.Scope.resolve",
        "injex._scope.Scope.aresolve",
        "injex._scope.AsyncScope.aresolve",
    }
)

_INJECTED_ALIAS = "injex.planning.Injected"


def _extract_class_instance_type(tp: Type) -> Type | None:
    """Given a type representing a class object (e.g. ``Repo`` or ``type[Repo]``),
    return the corresponding instance type (``Repo``), or ``None`` if not a class."""
    proper = get_proper_type(tp)
    if isinstance(proper, TypeType):
        return get_proper_type(proper.item)
    if isinstance(proper, CallableType) and proper.is_type_obj():
        return get_proper_type(proper.ret_type)
    if isinstance(proper, Overloaded) and proper.is_type_obj():
        return get_proper_type(proper.items[0].ret_type)
    return None


def _check_class_registration(ctx: MethodContext) -> Type:
    if len(ctx.arg_types) < 2 or not ctx.arg_types[0] or not ctx.arg_types[1]:
        return ctx.default_return_type

    iface_type = _extract_class_instance_type(ctx.arg_types[0][0])
    if iface_type is None or isinstance(iface_type, AnyType):
        return ctx.default_return_type

    impl_raw = get_proper_type(ctx.arg_types[1][0])
    if isinstance(impl_raw, (NoneType, AnyType)):
        return ctx.default_return_type

    impl_type = _extract_class_instance_type(impl_raw)
    if impl_type is None or isinstance(impl_type, AnyType):
        return ctx.default_return_type

    if not is_subtype(impl_type, iface_type):
        ctx.api.fail(
            f'Incompatible Injex registration: "{impl_type}" '
            f'does not satisfy "{iface_type}"',
            ctx.context,
        )
    return ctx.default_return_type


def _check_instance_registration(ctx: MethodContext) -> Type:
    if len(ctx.arg_types) < 2 or not ctx.arg_types[0] or not ctx.arg_types[1]:
        return ctx.default_return_type

    iface_type = _extract_class_instance_type(ctx.arg_types[0][0])
    if iface_type is None or isinstance(iface_type, AnyType):
        return ctx.default_return_type

    val_raw = get_proper_type(ctx.arg_types[1][0])
    if isinstance(val_raw, AnyType):
        return ctx.default_return_type

    # `override(Interface, ImplClass)` accepts either an instance or a class.
    val_type = _extract_class_instance_type(val_raw) or val_raw
    if isinstance(val_type, AnyType):
        return ctx.default_return_type

    if not is_subtype(val_type, iface_type):
        ctx.api.fail(
            f'Incompatible Injex registration: "{val_type}" '
            f'does not satisfy "{iface_type}"',
            ctx.context,
        )
    return ctx.default_return_type


def _is_injected_type(tp: Type) -> bool:
    """Return True if ``tp`` is ``Injected[T]`` or ``Optional[Injected[T]]``."""
    if isinstance(tp, TypeAliasType):
        if tp.alias is not None and tp.alias.fullname == _INJECTED_ALIAS:
            return True
        return _is_injected_type(get_proper_type(tp))
    if isinstance(tp, UnionType):
        return any(_is_injected_type(item) for item in tp.items)
    return False


def _rewrite_injected_callable(tp: Type) -> Type:
    """Rewrite a decorated callable so ``Injected[T]`` parameters become optional
    keyword-only arguments while real parameters and return types stay intact."""
    proper = get_proper_type(tp)
    if not isinstance(proper, CallableType):
        return tp

    kept_types: list[Type] = []
    kept_kinds: list[ArgKind] = []
    kept_names: list[str | None] = []
    injected_types: list[Type] = []
    injected_names: list[str | None] = []
    has_var_kw = False

    for arg_type, arg_kind, arg_name in zip(
        proper.arg_types, proper.arg_kinds, proper.arg_names, strict=False
    ):
        if arg_kind == ArgKind.ARG_STAR2:
            has_var_kw = True
        if _is_injected_type(arg_type) and arg_kind not in (
            ArgKind.ARG_STAR,
            ArgKind.ARG_STAR2,
        ):
            injected_types.append(arg_type)
            injected_names.append(arg_name)
        else:
            kept_types.append(arg_type)
            kept_kinds.append(arg_kind)
            kept_names.append(arg_name)

    if not injected_types:
        return tp

    # Insert optional keyword-only injected params before **kwargs if present.
    insert_at = len(kept_types) - 1 if has_var_kw else len(kept_types)
    new_types = kept_types[:insert_at] + injected_types + kept_types[insert_at:]
    new_kinds = (
        kept_kinds[:insert_at]
        + [ArgKind.ARG_NAMED_OPT] * len(injected_types)
        + kept_kinds[insert_at:]
    )
    new_names = kept_names[:insert_at] + injected_names + kept_names[insert_at:]

    return proper.copy_modified(
        arg_types=new_types,
        arg_kinds=new_kinds,
        arg_names=new_names,
    )


def _rewrite_inject_decorator_func(ctx: FunctionContext) -> Type:
    if not ctx.arg_types or not ctx.arg_types[0]:
        return ctx.default_return_type
    return _rewrite_injected_callable(ctx.arg_types[0][0])


def _rewrite_inject_decorator_method(ctx: MethodContext) -> Type:
    if not ctx.arg_types or not ctx.arg_types[0]:
        return ctx.default_return_type
    return _rewrite_injected_callable(ctx.arg_types[0][0])


def _rewrite_abstract_resolve_sig(ctx: MethodSigContext) -> CallableType:
    """Allow passing ``Protocol`` or ``ABC`` classes to ``resolve`` / ``aresolve``
    without triggering ``[type-abstract]``, while preserving the exact return type."""
    sig = ctx.default_signature
    if (
        not ctx.args
        or not ctx.args[0]
        or not sig.arg_types
        or not isinstance(get_proper_type(sig.arg_types[0]), TypeType)
    ):
        return sig

    arg_expr = ctx.args[0][0]
    if not isinstance(arg_expr, RefExpr) or not isinstance(arg_expr.node, TypeInfo):
        return sig

    info = arg_expr.node
    if not (info.is_protocol or info.is_abstract):
        return sig

    inst = Instance(info, [AnyType(TypeOfAny.explicit)] * len(info.type_vars))
    new_arg_types = [AnyType(TypeOfAny.special_form), *sig.arg_types[1:]]

    ret = get_proper_type(sig.ret_type)
    if (
        isinstance(ret, Instance)
        and ret.type.fullname == "typing.Coroutine"
        and len(ret.args) == 3
    ):
        new_ret: Type = ret.copy_modified(args=[ret.args[0], ret.args[1], inst])
    else:
        new_ret = inst

    return sig.copy_modified(
        arg_types=new_arg_types,
        ret_type=new_ret,
        variables=[],
    )


class InjexMypyPlugin(Plugin):
    """Static checker for Injex registrations, ``@inject`` signatures, and
    ``Protocol``/``ABC`` resolution."""

    def get_function_hook(
        self, fullname: str
    ) -> Callable[[FunctionContext], Type] | None:
        if fullname in _INJECT_DECORATORS:
            return _rewrite_inject_decorator_func
        return None

    def get_method_hook(self, fullname: str) -> Callable[[MethodContext], Type] | None:
        if fullname in _CLASS_REG_METHODS:
            return _check_class_registration
        if fullname in _INSTANCE_REG_METHODS:
            return _check_instance_registration
        if fullname == _INJECT_DECORATOR_CALL:
            return _rewrite_inject_decorator_method
        return None

    def get_method_signature_hook(
        self, fullname: str
    ) -> Callable[[MethodSigContext], CallableType] | None:
        if fullname in _RESOLVE_METHODS:
            return _rewrite_abstract_resolve_sig
        return None


def plugin(version: str) -> type[Plugin]:
    return InjexMypyPlugin
