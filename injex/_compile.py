"""Compiled sync and async fast-creator builders for hot-path resolution."""

from __future__ import annotations

import inspect
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from .planning import (
    _make_constant_creator,
    _make_fast_raw_creator,
    _none_creator,
)
from .registry import LifeStyle, Registration, RegistrationType

if TYPE_CHECKING:
    from ._scope import Scope
    from .container import Container

_MISSING = object()
_MAX_FLAT_NODES = 64


class _NotFlat(Exception):
    """Raised internally when a graph cannot be compiled to a flat creator."""


def _instance_key(
    key: tuple[type | str, str | None], registration: Registration
) -> Any:
    return (
        registration.cache_key
        if registration.cache_key is not None
        else (key, registration)
    )


def get_fast_creator(
    container: Container,
    registration: Registration,
    key: tuple[type | str, str | None],
) -> Callable[[Scope], Any] | None:
    if container._trace_report is not None:
        return None
    if registration.fast_creator_version == container._version:
        return registration.fast_creator

    fast_creator = build_flat_creator(container, registration, key)
    if fast_creator is None:
        fast_creator = build_fast_creator(container, registration, key, set())
    if fast_creator is None:
        registration.fast_creator = None
        registration.fast_creator_needs_scope = False
    else:
        registration.fast_creator, registration.fast_creator_needs_scope = fast_creator
    registration.fast_creator_version = container._version
    return registration.fast_creator


def build_flat_creator(
    container: Container,
    registration: Registration,
    key: tuple[type | str, str | None],
) -> tuple[Callable[[Any], Any], bool] | None:
    """Compile a flat creator for a transient service graph.

    Transient services are inlined into a single constructed expression;
    shared singletons/instances are computed once (common-subexpression
    elimination) and reused. This removes the per-resolve closure call for
    every intermediate transient and the duplicate work for singletons used
    more than once.

    Singleton, scoped, and instance leaves reuse the existing nested-closure
    creators (so caching, laziness, and invalidation are unchanged); only the
    transient construction spine is flattened. Returns ``None`` for any graph
    shape it cannot handle, so the caller falls back to the nested-closure
    builder and then to the interpreted path. No service names, class names,
    or user values are ever interpolated into generated source — only opaque
    generated symbols bound in a private namespace.

    The async counterpart, ``build_async_flat_creator``, mirrors this logic
    (bind/emit, transient inlining, singleton CSE). Keep changes to the two in
    sync. The one deliberate difference: a transient with property injection is
    rejected here (``raise _NotFlat``) but delegated to the interpreted path
    there, because the async path can finish such a node without bailing the
    whole graph.
    """
    if (
        registration.kind != RegistrationType.SERVICE
        or registration.lifestyle != LifeStyle.TRANSIENT
    ):
        return None

    namespace: dict[str, Any] = {}
    prelude: list[str] = []
    shared: dict[Any, str] = {}
    counter = [0]
    emitted = [0]
    needs_scope = [False]

    def bind(obj: Any, prefix: str) -> str:
        counter[0] += 1
        sym = f"{prefix}{counter[0]}"
        namespace[sym] = obj
        return sym

    def emit_deps(deps: tuple[Any, ...], child_path: frozenset[Any]) -> list[str]:
        child_exprs: list[str] = []
        for dependency_plan in deps:
            if dependency_plan.inject_container:
                raise _NotFlat
            if dependency_plan.dependency_type == inspect.Parameter.empty:
                raise _NotFlat
            dependency_key = dependency_plan.dependency_key
            if dependency_key is None:
                raise _NotFlat
            dependency_regs = container._lookup_registrations(dependency_key)
            if not dependency_regs:
                if dependency_plan.has_default:
                    child_exprs.append(bind(dependency_plan.default, "d"))
                    continue
                if dependency_plan.is_optional:
                    child_exprs.append("None")
                    continue
                raise _NotFlat
            child_exprs.append(emit(dependency_regs[0], dependency_key, child_path))
        return child_exprs

    def emit(
        reg: Registration,
        node_key: tuple[type | str, str | None],
        path: frozenset[Any],
    ) -> str:
        emitted[0] += 1
        if emitted[0] > _MAX_FLAT_NODES or reg.scope is not None:
            raise _NotFlat

        if reg.kind == RegistrationType.INSTANCE:
            if node_key in shared:
                return shared[node_key]
            sym = bind(reg.instance, "c")
            shared[node_key] = sym
            return sym

        if reg.kind == RegistrationType.FACTORY:
            factory = reg.factory
            if (
                factory is None
                or node_key in path
                or reg.is_async
                or reg.is_resource
                or reg.typevar_map
                or reg.lifestyle not in (LifeStyle.SCOPED, LifeStyle.TRANSIENT)
            ):
                raise _NotFlat
            if reg.lifestyle == LifeStyle.SCOPED and node_key in shared:
                return shared[node_key]
            fplan = container._get_factory_plan(reg)
            child_exprs = emit_deps(fplan.dependencies, path | {node_key})
            fsym = bind(factory, "f")
            call_expr = f"{fsym}({', '.join(child_exprs)})"
            if reg.is_sync_resource:
                needs_scope[0] = True
                call_expr = f"scope._ensure_stack().enter_generator({call_expr})"
            if reg.lifestyle == LifeStyle.TRANSIENT:
                return call_expr
            needs_scope[0] = True
            ms = bind(_MISSING, "m")
            ik = bind(_instance_key(node_key, reg), "ik")
            counter[0] += 1
            var = f"v{counter[0]}"
            prelude.append(f"{var} = scope._scoped_instances.get({ik}, {ms})")
            prelude.append(f"if {var} is {ms}:")
            prelude.append(f"    {var} = {call_expr}")
            prelude.append(f"    scope._scoped_instances[{ik}] = {var}")
            shared[node_key] = var
            return var

        if reg.kind != RegistrationType.SERVICE:
            raise _NotFlat

        cls = reg.implementation
        if cls is None or node_key in path:
            raise _NotFlat

        plan = container._get_service_plan(reg)
        if plan.property_dependencies:
            raise _NotFlat

        lifestyle = reg.lifestyle
        if lifestyle in (LifeStyle.SINGLETON, LifeStyle.SCOPED):
            if node_key in shared:
                return shared[node_key]
            built = build_fast_creator(container, reg, node_key, set())
            if built is None:
                raise _NotFlat
            leaf_creator, leaf_needs_scope = built
            # A singleton whose subgraph needs no scope is immutable until the
            # next invalidation (which rebuilds this creator). Realize it once
            # here and inline the instance as a constant, so the generated code
            # constructs the transient spine with zero getter calls.
            if lifestyle == LifeStyle.SINGLETON and not leaf_needs_scope:
                sym = bind(leaf_creator(None), "s")  # type: ignore[arg-type]
                shared[node_key] = sym
                return sym
            if lifestyle == LifeStyle.SCOPED or leaf_needs_scope:
                needs_scope[0] = True
            getter = bind(leaf_creator, "g")
            counter[0] += 1
            var = f"v{counter[0]}"
            prelude.append(f"{var} = {getter}(scope)")
            shared[node_key] = var
            return var

        # Transient: inline the constructor, recursing into dependencies.
        child_exprs = emit_deps(plan.dependencies, path | {node_key})
        cls_sym = bind(cls, "t")
        return f"{cls_sym}({', '.join(child_exprs)})"

    try:
        root_expr = emit(registration, key, frozenset())
    except _NotFlat:
        return None

    source_lines = ["def _flat(scope):"]
    source_lines.extend(f"    {line}" for line in prelude)
    source_lines.append(f"    return {root_expr}")
    local: dict[str, Any] = {}
    exec("\n".join(source_lines), namespace, local)
    return local["_flat"], needs_scope[0]


def get_async_creator(
    container: Container, interface: type | str, name: str | None
) -> tuple[Callable[[Any], Any], bool] | None:
    if container._trace_report is not None:
        return None
    # Cache under the bare interface for the common name=None case so the
    # hot path does a direct dict lookup with no per-call tuple allocation.
    cache_key: Any = interface if name is None else (interface, name)
    cached = container._async_creators.get(cache_key, _MISSING)
    if cached is not _MISSING:
        return cached  # type: ignore[return-value]
    reg_key = (interface, name)
    registrations = container._lookup_registrations(reg_key)
    result: tuple[Callable[[Any], Any], bool] | None = None
    if registrations:
        result = build_async_flat_creator(container, registrations[0], reg_key)
    container._async_creators[cache_key] = result
    return result


def build_async_flat_creator(
    container: Container,
    registration: Registration,
    key: tuple[type | str, str | None],
) -> tuple[Callable[[Any], Any], bool] | None:
    """Compile an ``async def`` creator that inlines the synchronous parts of
    the graph and awaits only genuine async nodes.

    Synchronous subgraphs reuse the compiled sync fast creator (no coroutine
    per node); async factories and async resources are delegated to the
    interpreted async path through a bound getter and awaited once. Returns
    ``None`` for any shape it cannot flatten (cycles touching inlined nodes,
    property injection on an inlined transient, container injection), so the
    caller falls back to the fully interpreted async walk. As in the sync
    builder, no user names or values are interpolated into generated source.

    This mirrors ``build_flat_creator``; keep the two in sync. Unlike the sync
    builder it delegates a property-injected transient to the interpreted path
    instead of rejecting the whole graph.
    """
    namespace: dict[str, Any] = {}
    prelude: list[str] = []
    shared: dict[Any, str] = {}
    counter = [0]
    emitted = [0]
    needs_scope = [False]

    def bind(obj: Any, prefix: str) -> str:
        counter[0] += 1
        sym = f"{prefix}{counter[0]}"
        namespace[sym] = obj
        return sym

    def emit_deps(deps: tuple[Any, ...], child_path: frozenset[Any]) -> list[str]:
        child_exprs: list[str] = []
        for dependency_plan in deps:
            if dependency_plan.inject_container:
                raise _NotFlat
            if dependency_plan.dependency_type == inspect.Parameter.empty:
                raise _NotFlat
            dependency_key = dependency_plan.dependency_key
            if dependency_key is None:
                raise _NotFlat
            dependency_regs = container._lookup_registrations(dependency_key)
            if not dependency_regs:
                if dependency_plan.has_default:
                    child_exprs.append(bind(dependency_plan.default, "d"))
                    continue
                if dependency_plan.is_optional:
                    child_exprs.append("None")
                    continue
                raise _NotFlat
            child_exprs.append(emit(dependency_regs[0], dependency_key, child_path))
        return child_exprs

    def delegate(reg: Registration, node_key: tuple[type | str, str | None]) -> str:
        lifestyle = reg.lifestyle
        if reg.kind == RegistrationType.CONTEXT or lifestyle != LifeStyle.SINGLETON:
            needs_scope[0] = True

        def getter(scope: Any, _reg: Registration = reg, _key: Any = node_key) -> Any:
            return container._aget_instance_from_registration(_reg, scope, _key, set())

        sym = bind(getter, "ag")
        if lifestyle == LifeStyle.TRANSIENT:
            return f"(await {sym}(scope))"
        if node_key in shared:
            return shared[node_key]
        counter[0] += 1
        var = f"v{counter[0]}"
        # Cached singleton/scoped: check the cache synchronously and only
        # create+await the getter coroutine on a miss. After warmup this is a
        # plain dict lookup with no coroutine churn.
        ms = bind(_MISSING, "m")
        if lifestyle == LifeStyle.SINGLETON:
            ik = bind(_instance_key(node_key, reg), "ik")
            sg = bind(container._singletons.get, "sg")
            prelude.append(f"{var} = {sg}({ik}, {ms})")
            prelude.append(f"if {var} is {ms}:")
            prelude.append(f"    {var} = await {sym}(scope)")
        elif lifestyle == LifeStyle.SCOPED:
            ik = bind(_instance_key(node_key, reg), "ik")
            prelude.append(f"{var} = scope._scoped_instances.get({ik}, {ms})")
            prelude.append(f"if {var} is {ms}:")
            prelude.append(f"    {var} = await {sym}(scope)")
        else:
            prelude.append(f"{var} = await {sym}(scope)")
        shared[node_key] = var
        return var

    def emit(
        reg: Registration,
        node_key: tuple[type | str, str | None],
        path: frozenset[Any],
    ) -> str:
        emitted[0] += 1
        if emitted[0] > _MAX_FLAT_NODES or reg.scope is not None:
            raise _NotFlat

        if reg.kind == RegistrationType.INSTANCE:
            if node_key in shared:
                return shared[node_key]
            sym = bind(reg.instance, "c")
            shared[node_key] = sym
            return sym

        built = build_fast_creator(container, reg, node_key, set())
        if built is not None:
            creator, leaf_needs_scope = built
            # Realize a scope-free singleton once and inline it as a constant
            # (same reasoning as the sync flat builder).
            if reg.lifestyle == LifeStyle.SINGLETON and not leaf_needs_scope:
                if node_key in shared:
                    return shared[node_key]
                sym = bind(creator(None), "s")  # type: ignore[arg-type]
                shared[node_key] = sym
                return sym
            if leaf_needs_scope:
                needs_scope[0] = True
            gsym = bind(creator, "g")
            if reg.lifestyle == LifeStyle.TRANSIENT:
                return f"{gsym}(scope)"
            if node_key in shared:
                return shared[node_key]
            counter[0] += 1
            var = f"v{counter[0]}"
            prelude.append(f"{var} = {gsym}(scope)")
            shared[node_key] = var
            return var

        if (
            reg.kind == RegistrationType.FACTORY
            and reg.factory is not None
            and node_key not in path
            and not reg.typevar_map
            and reg.lifestyle in (LifeStyle.SCOPED, LifeStyle.TRANSIENT)
        ):
            if reg.lifestyle == LifeStyle.SCOPED and node_key in shared:
                return shared[node_key]
            fplan = container._get_factory_plan(reg)
            try:
                child_exprs = emit_deps(fplan.dependencies, path | {node_key})
            except _NotFlat:
                return delegate(reg, node_key)
            fsym = bind(reg.factory, "f")
            call_expr = f"{fsym}({', '.join(child_exprs)})"
            if reg.is_resource:
                needs_scope[0] = True
                call_expr = (
                    f"await scope._ensure_async_stack()"
                    f".enter_async_generator({call_expr})"
                )
            elif reg.is_sync_resource:
                needs_scope[0] = True
                call_expr = f"scope._ensure_async_stack().enter_generator({call_expr})"
            elif reg.is_async:
                call_expr = f"await {call_expr}"
            if reg.lifestyle == LifeStyle.TRANSIENT:
                return f"({call_expr})"
            needs_scope[0] = True
            ms = bind(_MISSING, "m")
            ik = bind(_instance_key(node_key, reg), "ik")
            counter[0] += 1
            var = f"v{counter[0]}"
            prelude.append(f"{var} = scope._scoped_instances.get({ik}, {ms})")
            prelude.append(f"if {var} is {ms}:")
            prelude.append(f"    {var} = {call_expr}")
            prelude.append(f"    scope._scoped_instances[{ik}] = {var}")
            shared[node_key] = var
            return var

        # Async node. Inline a plain transient constructor; delegate factories,
        # async resources, and cached (singleton/scoped) async services.
        if reg.kind == RegistrationType.SERVICE and (
            reg.lifestyle == LifeStyle.TRANSIENT
        ):
            cls = reg.implementation
            if cls is None or node_key in path:
                raise _NotFlat
            plan = container._get_service_plan(reg)
            if plan.property_dependencies:
                return delegate(reg, node_key)
            child_exprs = emit_deps(plan.dependencies, path | {node_key})
            cls_sym = bind(cls, "t")
            return f"{cls_sym}({', '.join(child_exprs)})"

        return delegate(reg, node_key)

    try:
        root_expr = emit(registration, key, frozenset())
    except _NotFlat:
        return None

    source_lines = ["async def _aflat(scope):"]
    source_lines.extend(f"    {line}" for line in prelude)
    source_lines.append(f"    return {root_expr}")
    local: dict[str, Any] = {}
    exec("\n".join(source_lines), namespace, local)
    return local["_aflat"], needs_scope[0]


def build_fast_creator(
    container: Container,
    registration: Registration,
    key: tuple[type | str, str | None],
    path: set[tuple[type | str, str | None]],
    memo: dict[Any, tuple[Callable[[Scope], Any], bool] | None] | None = None,
) -> tuple[Callable[[Scope], Any], bool] | None:
    if memo is None:
        memo = {}
    memo_key = (key, id(registration))
    if memo_key in memo:
        return memo[memo_key]

    if registration.kind == RegistrationType.INSTANCE:
        instance = registration.instance
        result_inst: tuple[Callable[[Scope], Any], bool] = (
            lambda scope: instance,
            False,
        )
        memo[memo_key] = result_inst
        return result_inst

    if registration.kind != RegistrationType.SERVICE or registration.scope is not None:
        memo[memo_key] = None
        return None

    cls = registration.implementation
    if cls is None or key in path:
        return None

    plan = container._get_service_plan(registration)
    if plan.property_dependencies:
        memo[memo_key] = None
        return None

    path.add(key)
    dependency_creators: list[Callable[[Scope], Any]] = []
    needs_scope = registration.lifestyle == LifeStyle.SCOPED
    try:
        for dependency_plan in plan.dependencies:
            if dependency_plan.inject_container:
                memo[memo_key] = None
                return None
            if dependency_plan.dependency_type == inspect.Parameter.empty:
                memo[memo_key] = None
                return None

            dependency_key = dependency_plan.dependency_key
            if dependency_key is None:
                memo[memo_key] = None
                return None

            registrations = container._lookup_registrations(dependency_key)
            if not registrations:
                if dependency_plan.has_default:
                    dependency_creators.append(
                        _make_constant_creator(dependency_plan.default)
                    )
                    continue
                if dependency_plan.is_optional:
                    dependency_creators.append(_none_creator)
                    continue
                memo[memo_key] = None
                return None

            dependency_creator = build_fast_creator(
                container, registrations[0], dependency_key, path, memo
            )
            if dependency_creator is None:
                return None
            creator, dependency_needs_scope = dependency_creator
            needs_scope = needs_scope or dependency_needs_scope
            dependency_creators.append(creator)
    finally:
        path.remove(key)

    # A fast creator is only built when the whole subgraph below `cls` is
    # statically known to be acyclic and fully registered (cycles make
    # `build_fast_creator` return None via the `key in path` guard above).
    # The runtime cycle guard can therefore never fire on this path, so we
    # use the unguarded raw creator and skip the per-resolve set churn.
    create_raw = _make_fast_raw_creator(cls, dependency_creators)

    if registration.lifestyle == LifeStyle.TRANSIENT:
        result_tr = (create_raw, needs_scope)
        memo[memo_key] = result_tr
        return result_tr

    instance_key = _instance_key(key, registration)
    if registration.lifestyle == LifeStyle.SINGLETON:
        sentinel = object()
        cached_instance = [sentinel]
        singletons = container._singletons
        lock = container._singleton_lock

        def create_singleton(scope: Scope) -> Any:
            instance = cached_instance[0]
            if instance is not sentinel:
                return instance
            with lock:
                instance = cached_instance[0]
                if instance is not sentinel:
                    return instance
                if instance_key in singletons:
                    instance = singletons[instance_key]
                    cached_instance[0] = instance
                    return instance
                instance = create_raw(scope)
                singletons[instance_key] = instance
                cached_instance[0] = instance
                return instance

        result_sg = (create_singleton, needs_scope)
        memo[memo_key] = result_sg
        return result_sg

    if registration.lifestyle == LifeStyle.SCOPED:

        def create_scoped(scope: Scope) -> Any:
            if instance_key in scope._scoped_instances:
                return scope._scoped_instances[instance_key]
            instance = create_raw(scope)
            scope._scoped_instances[instance_key] = instance
            return instance

        result_sc = (create_scoped, True)
        memo[memo_key] = result_sc
        return result_sc

    return None

    return None
