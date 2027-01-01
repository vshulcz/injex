"""Mypy plugin for static validation of Injex container registrations.

Enable in ``pyproject.toml``::

    [tool.mypy]
    plugins = ["injex.ext.mypy"]

Checks at type-check time that implementations, instances, overrides, and
decorators registered on ``Container`` or ``Module`` satisfy their declared
interface (including ``typing.Protocol`` structural subtyping).
"""

from __future__ import annotations

from collections.abc import Callable

from mypy.plugin import MethodContext, Plugin
from mypy.subtypes import is_subtype
from mypy.types import (
    AnyType,
    CallableType,
    NoneType,
    Overloaded,
    Type,
    TypeType,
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


class InjexMypyPlugin(Plugin):
    """Static checker for Injex ``Container`` and ``Module`` registrations."""

    def get_method_hook(
        self, fullname: str
    ) -> Callable[[MethodContext], Type] | None:
        if fullname in _CLASS_REG_METHODS:
            return _check_class_registration
        if fullname in _INSTANCE_REG_METHODS:
            return _check_instance_registration
        return None


def plugin(version: str) -> type[Plugin]:
    return InjexMypyPlugin
