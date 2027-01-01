import asyncio
import difflib
import inspect
import threading
import time
from collections.abc import Callable, Iterable, Iterator, Sequence
from contextlib import contextmanager
from typing import (
    Any,
    TypeVar,
    cast,
    get_args,
    get_origin,
    overload,
)

from ._compile import (
    _MISSING as _MISSING,
)
from ._compile import (
    _instance_key as _instance_key,
)
from ._compile import (
    _NotFlat as _NotFlat,
)
from ._compile import (
    build_async_flat_creator as _build_async_flat_creator_fn,
)
from ._compile import (
    build_fast_creator as _build_fast_creator_fn,
)
from ._compile import (
    build_flat_creator as _build_flat_creator_fn,
)
from ._compile import (
    get_async_creator as _get_async_creator_fn,
)
from ._compile import (
    get_fast_creator as _get_fast_creator_fn,
)
from ._scope import (
    AsyncScope as AsyncScope,
)
from ._scope import (
    Scope as Scope,
)
from ._scope import (
    _raise_teardown_errors as _raise_teardown_errors,
)
from ._scope import (
    _ResilientAsyncStack as _ResilientAsyncStack,
)
from ._scope import (
    _ResilientSyncStack as _ResilientSyncStack,
)
from ._validate import (
    _format_generic_alias as _format_generic_alias,
)
from ._validate import (
    _substitute_dependency_plan as _substitute_dependency_plan,
)
from ._validate import (
    build_graph_nodes as _build_graph_nodes_fn,
)
from ._validate import (
    get_validation_key as _get_validation_key_fn,
)
from ._validate import (
    validate_callable as _validate_callable_fn,
)
from ._validate import (
    validate_class as _validate_class_fn,
)
from ._validate import (
    validate_container as _validate_container_fn,
)
from ._validate import (
    validate_dependency as _validate_dependency_fn,
)
from ._validate import (
    validate_entrypoints as _validate_entrypoints_fn,
)
from ._validate import (
    validate_registration as _validate_registration_fn,
)
from .errors import (
    AsyncResolutionRequiredException,
    ContainerValidationException,
    ContextValueMissingException,
    CyclicDependencyException,
    DuplicateRegistrationException,
    InvalidLifestyleException,
    MissingTypeAnnotationException,
    PropertyInjectionException,
    ScopeMismatchException,
    ServiceNotRegisteredException,
    ValidationError,
    _describe_service,
)
from .graph import (
    ForbiddenRule,
    GraphNode,
)
from .graph import (
    explain_graph as _explain_graph,
)
from .graph import render as _render_graph
from .planning import (
    _cached_property_dependencies,
    _DependencyPlan,
    _extract_lazy_factory,
    _FactoryPlan,
    _get_callable_plan,
    _make_constant_creator,
    _normalize_dependency_type,
    _ServicePlan,
)
from .registry import (
    _SCAN_ATTR,
    LifeStyle,
    Module,
    OverrideContext,
    Registration,
    RegistrationType,
)
from .trace import TraceEvent, TraceReport


def _unwrap_generic_class(cls_or_alias: Any) -> tuple[Any, dict[Any, Any] | None]:
    """Unwrap a parameterized generic class (e.g. ``Box[User]``) into
    ``(Box, {T: User})``. Plain classes pass through with ``None``."""
    if isinstance(cls_or_alias, type):
        return cls_or_alias, None
    origin = get_origin(cls_or_alias)
    if isinstance(origin, type):
        params = getattr(origin, "__parameters__", ())
        args = get_args(cls_or_alias)
        if params and len(params) == len(args):
            return origin, dict(zip(params, args, strict=True))
        return origin, None
    return cls_or_alias, None


def _normalize_provides(provides: type | Iterable[type] | None) -> list[type]:
    if provides is None:
        return []
    if isinstance(provides, type):
        return [provides]
    return list(provides)


_COLLECTION_PREFIXES = (
    "list[",
    "List[",
    "typing.List[",
    "Sequence[",
    "typing.Sequence[",
    "collections.abc.Sequence[",
)


def _extract_collection_element(dependency_type: Any) -> Any | None:
    if isinstance(dependency_type, str):
        text = dependency_type.strip()
        if text.endswith("]"):
            for prefix in _COLLECTION_PREFIXES:
                if text.startswith(prefix):
                    inner = text[len(prefix) : -1].strip()
                    if inner and "," not in inner:
                        return inner
                    return None
        return None
    origin = get_origin(dependency_type)
    if origin in (list, Sequence):
        args = get_args(dependency_type)
        if len(args) == 1:
            return args[0]
    return None


_VALID_LIFESTYLES = frozenset(
    {LifeStyle.TRANSIENT, LifeStyle.SINGLETON, LifeStyle.SCOPED}
)


def _ensure_valid_lifestyle(lifestyle: str) -> None:
    if lifestyle not in _VALID_LIFESTYLES:
        raise InvalidLifestyleException(lifestyle)


T = TypeVar("T")


class Container:
    __slots__ = (
        "_async_creators",
        "_async_inflight",
        "_async_resource_keys",
        "_async_stack",
        "_decorate_counter",
        "_externals",
        "_forbidden_rules",
        "_has_named_scopes",
        "_noscope_creators",
        "_open_generic_cache",
        "_registrations",
        "_resolving_local",
        "_scope_creators",
        "_scope_order",
        "_scope_rank",
        "_singleton_lock",
        "_singletons",
        "_strict",
        "_sync_resource_keys",
        "_sync_stack",
        "_trace_depth",
        "_trace_report",
        "_version",
    )

    def __init__(
        self,
        *,
        strict: bool = False,
        scopes: Iterable[str] | None = None,
    ) -> None:
        self._strict = strict
        self._scope_order: tuple[str, ...] = tuple(scopes) if scopes else ()
        self._scope_rank: dict[str, int] = {
            name: idx for idx, name in enumerate(self._scope_order)
        }
        self._has_named_scopes: bool = False
        self._decorate_counter = 0
        self._externals: set[tuple[type | str, str | None]] = set()
        self._forbidden_rules: list[ForbiddenRule] = []
        self._trace_report: TraceReport | None = None
        self._trace_depth: int = 0
        self._registrations: dict[
            tuple[type | str, str | None], list[Registration]
        ] = {}
        self._singletons: dict[Any, Any] = {}
        # Guards first-time singleton construction so concurrent resolves build a
        # singleton once. Reentrant for nested singleton dependencies; only taken
        # on a cache miss, so the warm path stays lock-free.
        self._singleton_lock = threading.RLock()
        # Per-thread in-progress set for cycle detection on the interpreted sync
        # path. Thread-local so concurrent resolves (e.g. a threaded web server)
        # never see each other's in-progress types. The async path uses its own
        # per-call set; the compiled fast path needs no guard at all.
        self._resolving_local = threading.local()
        self._version = 0
        # Lazily created stack holding singleton async resources;
        # finalized by `await container.aclose()` at shutdown.
        self._async_stack: _ResilientAsyncStack | None = None
        # instance_keys of singleton async resources entered on _async_stack, so
        # aclose() can evict them and avoid handing back a finalized object.
        self._async_resource_keys: set[Any] = set()
        # Direct interface -> creator dispatch for the common name=None,
        # no-scope-needed case. Skips the per-resolve key-tuple allocation and
        # registration attribute reads. Value is None when the interface is not
        # eligible for the no-scope fast path. Cleared on every invalidation.
        self._noscope_creators: dict[Any, Callable[[Any], Any] | None] = {}
        # Compiled scope-aware creators for graphs that need a scope (scoped
        # services): scope.resolve() runs these instead of the interpreted walk.
        self._scope_creators: dict[Any, Callable[[Any], Any] | None] = {}
        # Compiled async creators per (interface, name): an `async def` that
        # inlines the synchronous parts of the graph and awaits only genuine
        # async nodes, plus a flag for whether it needs an async scope.
        # Value is None when the graph can't be flattened (falls back to the
        # interpreted async walk). Cleared on every invalidation.
        self._async_creators: dict[
            Any,
            tuple[Callable[[Any], Any], bool] | None,
        ] = {}
        # In-flight singleton builds on the async path, keyed by instance_key, so
        # concurrent coroutines awaiting the same uncached singleton share one
        # build instead of each constructing their own.
        self._async_inflight: dict[Any, asyncio.Future[Any]] = {}
        # Lazily created stack holding singleton sync resources; finalized by
        # container.close() at shutdown, with their instance_keys tracked so close()
        # can evict them (mirrors the async stack / aclose()).
        self._sync_stack: _ResilientSyncStack | None = None
        self._sync_resource_keys: set[Any] = set()
        self._open_generic_cache: dict[
            tuple[type | str, str | None], list[Registration]
        ] = {}

    def __enter__(self) -> "Container":
        return self

    def __exit__(self, exc_type: Any, exc: Any, traceback: Any) -> None:
        self.close()

    @property
    def _resolving(self) -> set[Any]:
        s = getattr(self._resolving_local, "value", None)
        if s is None:
            s = set()
            self._resolving_local.value = s
        return s

    def _invalidate_fast_creators(self) -> None:
        self._version += 1
        self._noscope_creators.clear()
        self._scope_creators.clear()
        self._async_creators.clear()
        self._open_generic_cache.clear()

    def _lookup_registrations(
        self, key: tuple[type | str, str | None]
    ) -> list[Registration] | None:
        """Return direct registrations for ``key``, falling back to open-generic
        templates (e.g. ``Repository`` -> ``SqlRepository``) when ``key[0]`` is a
        parameterized generic alias like ``Repository[User]``."""
        regs = self._registrations.get(key)
        if regs:
            return regs
        interface, name = key
        origin = get_origin(interface)
        if origin is None:
            return None
        cached = self._open_generic_cache.get(key)
        if cached is not None:
            return cached or None
        origin_regs = self._registrations.get((origin, name))
        if not origin_regs:
            self._open_generic_cache[key] = []
            return None
        args = get_args(interface)
        origin_params = getattr(origin, "__parameters__", ())
        derived_list: list[Registration] = []
        for base_reg in origin_regs:
            tv_map: dict[Any, Any] = {}
            if origin_params and len(origin_params) == len(args):
                tv_map.update(zip(origin_params, args, strict=True))
            if base_reg.implementation is not None:
                impl_params = getattr(base_reg.implementation, "__parameters__", ())
                if impl_params and len(impl_params) == len(args):
                    tv_map.update(zip(impl_params, args, strict=True))
            derived = Registration(
                kind=base_reg.kind,
                implementation=base_reg.implementation,
                factory=base_reg.factory,
                instance=base_reg.instance,
                lifestyle=base_reg.lifestyle,
                typevar_map=tv_map or None,
            )
            derived.is_resource = base_reg.is_resource
            derived.is_sync_resource = base_reg.is_sync_resource
            derived.is_async = base_reg.is_async
            derived_list.append(derived)
        self._open_generic_cache[key] = derived_list
        return derived_list

    def _store_registration(
        self,
        key: tuple[type | str, str | None],
        registration: Registration,
        provides: type | Iterable[type] | None = None,
        allow_multiple: bool = False,
    ) -> None:
        registration.cache_key = (key, registration)
        keys = [key]
        for extra in _normalize_provides(provides):
            extra_key: tuple[type | str, str | None] = (extra, key[1])
            if extra_key not in keys:
                keys.append(extra_key)
        if self._strict and not allow_multiple:
            for target_key in keys:
                if target_key in self._registrations:
                    raise DuplicateRegistrationException(target_key[0], target_key[1])
        for target_key in keys:
            self._registrations.setdefault(target_key, []).append(registration)
        self._invalidate_fast_creators()

    def include(
        self,
        *registrars: Module | Callable[["Container"], Any],
        when: bool | Callable[[], bool] = True,
    ) -> "Container":
        """Apply one or more :class:`Module` instances or registrar functions
        ``(container) -> None`` to this container. Skips all registrars when
        ``when`` evaluates to ``False``. Returns ``self``."""
        if not (bool(when()) if callable(when) else bool(when)):
            return self
        for registrar in registrars:
            if isinstance(registrar, Module):
                registrar.apply(self)
            elif callable(registrar):
                registrar(self)
            else:
                raise TypeError(
                    "include() expects a Module or callable(container), "
                    f"got {type(registrar).__name__}"
                )
        return self

    def _validate_scope_name(self, scope: str | None) -> None:
        if scope is not None and self._scope_order and scope not in self._scope_rank:
            raise ValueError(
                f"Unknown scope {scope!r}. Declared scopes: {self._scope_order}"
            )

    def _validate_scope_nesting(
        self, parent: Scope | AsyncScope, child_name: str | None
    ) -> None:
        self._validate_scope_name(child_name)
        if child_name is None or not self._scope_rank:
            return
        child_rank = self._scope_rank[child_name]
        cur: Scope | AsyncScope | None = parent
        while cur is not None:
            if (
                cur._name is not None
                and cur._name in self._scope_rank
                and child_rank < self._scope_rank[cur._name]
            ):
                raise ValueError(
                    f"Cannot open outer scope '{child_name}' inside narrower "
                    f"scope '{cur._name}'. Declared scopes: {self._scope_order}."
                )
            cur = cur._parent

    def register(
        self,
        interface: type,
        implementation: type | None = None,
        lifestyle: str = LifeStyle.TRANSIENT,
        name: str | None = None,
        *,
        provides: type | Iterable[type] | None = None,
        allow_multiple: bool = False,
        scope: str | None = None,
    ) -> None:
        """Register a class. ``implementation`` defaults to ``interface``.
        Dependencies are read from the constructor's type hints."""
        _ensure_valid_lifestyle(lifestyle)
        if scope is not None:
            if lifestyle != LifeStyle.SCOPED:
                raise ValueError(
                    "scope=... is only valid for scoped registrations "
                    f"(got lifestyle={lifestyle!r})."
                )
            self._validate_scope_name(scope)
            self._has_named_scopes = True
        if implementation is None:
            implementation = interface
        impl_cls, typevar_map = _unwrap_generic_class(implementation)
        key = (interface, name)
        registration = Registration(
            kind=RegistrationType.SERVICE,
            implementation=impl_cls,
            lifestyle=lifestyle,
            typevar_map=typevar_map,
            scope=scope,
        )
        self._store_registration(
            key, registration, provides=provides, allow_multiple=allow_multiple
        )

    def register_factory(
        self,
        interface: type,
        factory: Callable[..., Any],
        lifestyle: str = LifeStyle.TRANSIENT,
        name: str | None = None,
        *,
        provides: type | Iterable[type] | None = None,
        allow_multiple: bool = False,
        scope: str | None = None,
    ) -> None:
        """Register a callable that builds the service. The factory's own
        parameters are injected. Coroutine factories and async generators
        (``async def ... yield``) are supported via aresolve()/ascope()."""
        if not callable(factory):
            raise ValueError("Factory must be callable")
        _ensure_valid_lifestyle(lifestyle)
        if scope is not None:
            if lifestyle != LifeStyle.SCOPED:
                raise ValueError(
                    "scope=... is only valid for scoped registrations "
                    f"(got lifestyle={lifestyle!r})."
                )
            self._validate_scope_name(scope)
            self._has_named_scopes = True
        key = (interface, name)
        registration = Registration(
            kind=RegistrationType.FACTORY,
            factory=factory,
            lifestyle=lifestyle,
            scope=scope,
        )
        registration.is_resource = inspect.isasyncgenfunction(factory)
        registration.is_sync_resource = inspect.isgeneratorfunction(factory)
        registration.is_async = inspect.iscoroutinefunction(factory)
        self._store_registration(
            key, registration, provides=provides, allow_multiple=allow_multiple
        )

    def add_instance(
        self,
        interface: Any,
        instance: Any,
        name: str | None = None,
        *,
        provides: type | Iterable[type] | None = None,
        allow_multiple: bool = False,
    ) -> None:
        """Register an already-built object. Resolves return it as-is."""
        key = (interface, name)
        registration = Registration(
            kind=RegistrationType.INSTANCE,
            instance=instance,
            lifestyle=LifeStyle.SINGLETON,
        )
        self._store_registration(
            key, registration, provides=provides, allow_multiple=allow_multiple
        )

    def add_context(self, interface: type, *, allow_multiple: bool = False) -> None:
        """Declare that ``interface`` is supplied per-scope by the caller through
        ``create_scope(context={interface: value})`` / ``ascope(...)`` rather than
        constructed. Services may depend on it, validate() treats it as satisfied,
        and resolving it reads the value from the current scope's context."""
        registration = Registration(kind=RegistrationType.CONTEXT)
        self._store_registration(
            (interface, None), registration, allow_multiple=allow_multiple
        )

    def override(
        self,
        interface: type,
        implementation: Any | None = None,
        *,
        factory: Callable[..., Any] | None = None,
        instance: Any | None = None,
        lifestyle: str | None = None,
        name: str | None = None,
        scope: str | None = None,
    ) -> OverrideContext:
        """Temporarily replace a registration; returns a context manager that
        restores the previous one on exit. Handy for tests.

        Accepts a class or an instance as the second positional argument, or
        explicit ``factory=`` / ``instance=`` keyword arguments. When replacing
        a named-scope service with a class or factory, its ``scope`` and
        ``SCOPED`` lifestyle are preserved unless overridden explicitly.
        """
        provided = sum(
            value is not None for value in (implementation, factory, instance)
        )
        if provided > 1:
            raise ValueError(
                "Provide only one override target: "
                "implementation, factory, or instance."
            )
        if implementation is not None and not isinstance(implementation, type):
            instance = implementation
            implementation = None

        if scope is None and lifestyle is None and instance is None:
            existing = self._registrations.get((interface, name))
            if existing and existing[-1].scope is not None:
                scope = existing[-1].scope
                lifestyle = LifeStyle.SCOPED

        if scope is not None:
            self._validate_scope_name(scope)
            if lifestyle is None:
                lifestyle = LifeStyle.SCOPED
            elif lifestyle != LifeStyle.SCOPED:
                raise ValueError(
                    "Named scope=... is only supported for scoped registrations."
                )

        effective_lifestyle = LifeStyle.TRANSIENT if lifestyle is None else lifestyle
        _ensure_valid_lifestyle(effective_lifestyle)

        if instance is not None:
            registration = Registration(
                kind=RegistrationType.INSTANCE,
                instance=instance,
                lifestyle=LifeStyle.SINGLETON,
            )
        elif factory is not None:
            if not callable(factory):
                raise ValueError("Factory must be callable")
            registration = Registration(
                kind=RegistrationType.FACTORY,
                factory=factory,
                lifestyle=effective_lifestyle,
                scope=scope,
            )
            registration.is_resource = inspect.isasyncgenfunction(factory)
            registration.is_sync_resource = inspect.isgeneratorfunction(factory)
            registration.is_async = inspect.iscoroutinefunction(factory)
        else:
            if implementation is None:
                implementation = interface
            registration = Registration(
                kind=RegistrationType.SERVICE,
                implementation=implementation,
                lifestyle=effective_lifestyle,
                scope=scope,
            )

        return OverrideContext(self, (interface, name), registration)

    def _pop_singletons_for_key(
        self, key: tuple[type | str, str | None]
    ) -> dict[Any, Any]:
        removed = {}
        for instance_key in list(self._singletons):
            if instance_key[0] == key:
                removed[instance_key] = self._singletons.pop(instance_key)
        return removed

    def _evict_singletons_affected_by(
        self, target_key: tuple[type | str, str | None]
    ) -> None:
        target_regs = set(self._registrations.get(target_key, ()))
        for instance_key in list(self._singletons):
            cached_key, registration = instance_key
            if (
                cached_key == target_key
                or registration in target_regs
                or self._registration_depends_on(registration, target_key, set())
            ):
                self._singletons.pop(instance_key, None)

    def _registration_depends_on(
        self,
        registration: Registration,
        target_key: tuple[type | str, str | None],
        seen: set[int],
    ) -> bool:
        reg_id = id(registration)
        if reg_id in seen:
            return False
        seen.add(reg_id)

        dep_plans: list[Any] = []
        if registration.kind == RegistrationType.SERVICE:
            if registration.implementation is None:
                return False
            try:
                plan = self._get_service_plan(registration)
            except Exception:
                return False
            dep_plans.extend(plan.dependencies)
            dep_plans.extend(plan.property_dependencies)
        elif registration.kind == RegistrationType.FACTORY:
            if registration.factory is None:
                return False
            try:
                factory_plan = self._get_factory_plan(registration)
            except Exception:
                return False
            dep_plans.extend(factory_plan.dependencies)
        else:
            return False

        for dep in dep_plans:
            if dep.inject_container or dep.dependency_key is None:
                continue
            dep_key = dep.dependency_key
            if dep_key == target_key:
                return True
            regs = self._registrations.get(dep_key)
            if not regs and isinstance(dep_key[0], str):
                fallback_key = (
                    self._get_validation_key(dep_key[0], dep_key[1])[0],
                    dep_key[1],
                )
                if fallback_key == target_key:
                    return True
                regs = self._registrations.get(fallback_key)
            if not regs:
                collection_key = self._resolve_collection_key(
                    dep.dependency_type, dep_key[1]
                )
                if collection_key is not None:
                    if collection_key == target_key:
                        return True
                    regs = self._registrations.get(collection_key)
            if not regs:
                continue
            for child in regs:
                if self._registration_depends_on(child, target_key, seen):
                    return True
        return False

    @overload
    def resolve(self, interface: type[T], name: str | None = None) -> T: ...
    @overload
    def resolve(self, interface: str, name: str | None = None) -> Any: ...
    def resolve(self, interface: type | str, name: str | None = None) -> Any:
        """Resolve one service. Raises AsyncResolutionRequiredException if the
        graph needs async work — use aresolve()/ascope() then."""
        if name is None:
            try:
                creator = self._noscope_creators[interface]
            except KeyError:
                creator = self._prime_noscope_creator(interface)
            if creator is not None:
                return creator(None)
            self._guard_top_sync_resource(interface, None)
            scope = Scope(self)
            return self._resolve_one(interface, scope, None)
        return self._resolve_slow(interface, name)

    def _find_non_singleton_resource(
        self,
        interface: type | str,
        name: str | None,
        *,
        include_async: bool,
        all_registrations: bool = False,
    ) -> tuple[list[str], Registration] | None:
        """Return (path_labels, registration) for the first reachable transient
        or scoped resource, or None if the graph contains none."""
        visited: set[tuple[type | str, str | None]] = set()

        def walk(
            key: tuple[type | str, str | None],
            regs: list[Registration],
            trail: list[str],
        ) -> tuple[list[str], Registration] | None:
            if key in visited:
                return None
            visited.add(key)
            for reg in regs:
                if reg.lifestyle == LifeStyle.SINGLETON:
                    continue
                is_res = reg.is_sync_resource or (include_async and reg.is_resource)
                if is_res:
                    return (trail, reg)
                if (
                    reg.kind == RegistrationType.SERVICE
                    and reg.implementation is not None
                ):
                    plan = self._get_service_plan(reg)
                    deps = (*plan.dependencies, *plan.property_dependencies)
                elif reg.kind == RegistrationType.FACTORY and reg.factory is not None:
                    deps = self._get_factory_plan(reg).dependencies
                else:
                    continue
                for dep in deps:
                    if dep.inject_container or dep.dependency_key is None:
                        continue
                    dep_key = dep.dependency_key
                    dep_regs = self._registrations.get(dep_key)
                    if not dep_regs and isinstance(dep.dependency_type, str):
                        fallback = self._get_validation_key(dep.dependency_type)
                        dep_key = (fallback[0], dep_key[1])
                        dep_regs = self._registrations.get(dep_key)
                    if not dep_regs:
                        continue
                    found = walk(
                        dep_key,
                        [dep_regs[0]],
                        [*trail, _describe_service(dep_key[0])],
                    )
                    if found is not None:
                        return found
            return None

        root_key = (interface, name)
        root_regs = self._registrations.get(root_key)
        if not root_regs:
            return None
        target_regs = list(root_regs) if all_registrations else [root_regs[0]]
        return walk(root_key, target_regs, [_describe_service(interface)])

    def _guard_top_sync_resource(
        self,
        interface: type | str,
        name: str | None,
        *,
        all_registrations: bool = False,
    ) -> None:
        found = self._find_non_singleton_resource(
            interface, name, include_async=False, all_registrations=all_registrations
        )
        if found is not None:
            trail, registration = found
            target = " -> ".join(trail)
            raise ValueError(
                f"{target} requires a {registration.lifestyle} "
                "resource; resolve() would finalize it immediately. Resolve it "
                "inside 'with container.create_scope() as scope: "
                "scope.resolve(...)'."
            )

    def _prime_noscope_creator(
        self, interface: type | str
    ) -> Callable[[Any], Any] | None:
        if self._trace_report is not None:
            return None
        creator: Callable[[Any], Any] | None = None
        registrations = self._lookup_registrations((interface, None))
        if registrations:
            registration = registrations[0]
            self._get_fast_creator(registration, (interface, None))
            if (
                registration.fast_creator is not None
                and not registration.fast_creator_needs_scope
            ):
                creator = registration.fast_creator
                # A scope-free singleton root is immutable until invalidation
                # (which rebuilds this entry). Realize it once and dispatch a
                # plain constant, skipping the cached-getter's sentinel check.
                if registration.lifestyle == LifeStyle.SINGLETON:
                    creator = _make_constant_creator(creator(None))
        self._noscope_creators[interface] = creator
        return creator

    def _prime_scope_creator(
        self, interface: type | str
    ) -> Callable[[Any], Any] | None:
        """Compiled creator used by scope.resolve() for graphs that need a scope
        (scoped services). It is the same flat/fast creator the container builds,
        called with the live scope so scoped instances cache in it — replacing
        the interpreted walk for the common request pattern."""
        if self._trace_report is not None:
            return None
        creator: Callable[[Any], Any] | None = None
        registrations = self._lookup_registrations((interface, None))
        if registrations:
            registration = registrations[0]
            if registration.fast_creator_version != self._version:
                self._get_fast_creator(registration, (interface, None))
            creator = registration.fast_creator
        self._scope_creators[interface] = creator
        return creator

    def _resolve_slow(self, interface: type | str, name: str | None) -> Any:
        key = (interface, name)
        registrations = self._lookup_registrations(key)
        if registrations:
            registration = registrations[0]
            if registration.fast_creator_version != self._version:
                self._get_fast_creator(registration, key)
            fast_creator = registration.fast_creator
            if fast_creator is not None and not registration.fast_creator_needs_scope:
                return fast_creator(None)
        self._guard_top_sync_resource(interface, name)
        scope = self.create_scope()
        return self._resolve_one(interface, scope, name)

    @overload
    def resolve_all(self, interface: type[T], name: str | None = None) -> list[T]: ...
    @overload
    def resolve_all(self, interface: str, name: str | None = None) -> list[Any]: ...
    def resolve_all(self, interface: type | str, name: str | None = None) -> list[Any]:
        """Resolve all unnamed implementations registered for a type."""
        self._guard_top_sync_resource(interface, name, all_registrations=True)
        scope = self.create_scope()
        return scope.resolve_all(interface, name)

    def create_scope(
        self, context: dict[Any, Any] | None = None, *, name: str | None = None
    ) -> Scope:
        """Open a scope usable with both ``with`` and ``async with``.

        Scoped services are cached per-scope; sync and async resources opened
        inside it are finalized when the scope exits. ``context`` maps a type
        registered with add_context() to the value for this scope (e.g.
        ``{Request: request}``). Pass ``name=...`` to enter a named scope level.
        """
        self._validate_scope_name(name)
        return Scope(self, context, name=name)

    def scope(
        self, context: dict[Any, Any] | None = None, *, name: str | None = None
    ) -> Scope:
        """Short alias for :meth:`create_scope` (sync and async scopes)."""
        self._validate_scope_name(name)
        return Scope(self, context, name=name)

    def scan(self, *sources: Any) -> None:
        """Register every ``@injectable`` class found in the given modules.

        Pass modules (only classes *defined* there are registered, not imported
        ones) or any iterable of classes. Registration is explicit — it happens
        here, not as an import side effect.
        """
        for source in sources:
            if inspect.ismodule(source):
                candidates = [
                    obj
                    for obj in vars(source).values()
                    if isinstance(obj, type)
                    and getattr(obj, "__module__", None) == source.__name__
                ]
            else:
                candidates = list(source)
            for obj in candidates:
                info = obj.__dict__.get(_SCAN_ATTR)
                if info is None:
                    continue
                raw_provides = info["provides"]
                if raw_provides is None:
                    self.register(
                        obj,
                        obj,
                        lifestyle=info["lifestyle"],
                        name=info["name"],
                    )
                elif isinstance(raw_provides, type):
                    self.register(
                        raw_provides,
                        obj,
                        lifestyle=info["lifestyle"],
                        name=info["name"],
                    )
                else:
                    provided_types = list(raw_provides)
                    if not provided_types:
                        self.register(
                            obj,
                            obj,
                            lifestyle=info["lifestyle"],
                            name=info["name"],
                        )
                    else:
                        self.register(
                            provided_types[0],
                            obj,
                            lifestyle=info["lifestyle"],
                            name=info["name"],
                            provides=provided_types[1:],
                        )

    def call(self, func: Callable[..., T], /, **overrides: Any) -> T:
        """Call ``func``, injecting its annotated parameters from the container.

        Parameters passed in ``overrides`` are used as-is instead of being
        resolved, so a handler can receive both container services and
        per-call values (a request, parsed args, a message)::

            container.call(handle_request, request=req)
        """
        plan = _get_callable_plan(func)
        with self.create_scope() as scope:
            kwargs: dict[str, Any] = dict(overrides)
            for dependency_plan in plan.dependencies:
                if dependency_plan.name in overrides:
                    continue
                if dependency_plan.inject_container:
                    kwargs[dependency_plan.name] = self
                else:
                    kwargs[dependency_plan.name] = self._resolve_dependency_plan(
                        dependency_plan, scope, func
                    )
            return func(**kwargs)

    def forbid_dependency(
        self,
        source: type | str,
        target: type | str,
        *,
        reason: str | None = None,
    ) -> "Container":
        """Declare an architectural boundary checked by ``validate()``.

        ``source`` and ``target`` may be Python module prefixes
        (e.g. ``"myapp.domain"``, ``"myapp.infra"``), service names, or types.
        """
        src = source if isinstance(source, str) else _describe_service(source)
        dst = target if isinstance(target, str) else _describe_service(target)
        self._forbidden_rules.append(ForbiddenRule(src, dst, reason=reason))
        return self

    def mark_external(
        self, *interfaces: type | str, name: str | None = None
    ) -> "Container":
        """Mark services that touch external I/O (DB, HTTP, queues, mailers).

        Has zero runtime overhead in production; ``injex.testing.isolated()``
        automatically blocks resolution of marked services unless explicitly
        overridden in a test.
        """
        for interface in interfaces:
            self._externals.add((interface, name))
        return self

    def validate(
        self,
        *,
        roots: Iterable[type | str] | None = None,
        forbidden_rules: Iterable[ForbiddenRule] = (),
        entrypoints: Any = (),
    ) -> list[ValidationError]:
        """Validate registered dependency graphs without creating service instances."""
        return _validate_container_fn(
            self,
            roots=roots,
            forbidden_rules=forbidden_rules,
            entrypoints=entrypoints,
        )

    def validate_entrypoints(self, *targets: Any) -> list[ValidationError]:
        """Validate ``Injected[T]``, ``Provide(T)``, and ``Inject()`` parameters
        on route handlers, CLI commands, tasks, or apps without instantiating services.
        """
        return _validate_entrypoints_fn(self, *targets)

    def assert_valid(
        self,
        *,
        roots: Iterable[type | str] | None = None,
        entrypoints: Any = None,
    ) -> None:
        """Raise ContainerValidationException when any registration is invalid."""
        errors = self.validate(roots=roots, entrypoints=entrypoints)
        if errors:
            raise ContainerValidationException(errors)

    def _build_graph_nodes(self) -> list[GraphNode]:
        return _build_graph_nodes_fn(self)

    def graph(self, fmt: str = "text") -> str:
        """Render the registered dependency graph without constructing anything.

        ``fmt`` is "text" (indented adjacency list), "mermaid", "dot", or
        "json" (deterministic snapshot for CI diffing). Returns a string —
        zero dependencies."""
        return _render_graph(self._build_graph_nodes(), fmt)

    def explain(self, interface: type | str, name: str | None = None) -> str:
        """Render the resolution tree for ``interface`` without constructing it."""
        label = _describe_service(interface)
        if name is not None:
            label += f" named '{name}'"
        return _explain_graph(self._build_graph_nodes(), label)

    @contextmanager
    def trace(self) -> Iterator[TraceReport]:
        """Record timings and cache hits for resolutions inside this block.

        Compiled fast creators are temporarily bypassed while tracing is active
        and resume with zero overhead as soon as the context exits. Works for
        both sync (``resolve``) and async (``aresolve``) resolutions.
        """
        report = TraceReport()
        previous_report = self._trace_report
        previous_depth = self._trace_depth
        self._trace_report = report
        self._trace_depth = 0
        self._noscope_creators.clear()
        self._scope_creators.clear()
        self._async_creators.clear()
        try:
            yield report
        finally:
            self._trace_report = previous_report
            self._trace_depth = previous_depth
            self._noscope_creators.clear()
            self._scope_creators.clear()
            self._async_creators.clear()

    def _resolve_in_scope(
        self, interface: type | str, scope: Scope, name: str | None = None
    ) -> list[Any]:
        key = (interface, name)
        registrations = self._lookup_registrations(key) or []
        instances = []
        for registration in registrations:
            instance = self._get_instance_from_registration(registration, scope, key)
            instances.append(instance)
        return instances

    def _resolve_one(
        self, interface: type | str, scope: Scope, name: str | None = None
    ) -> Any:
        key = (interface, name)
        registrations = self._lookup_registrations(key)
        if not registrations:
            interface_name = _describe_service(interface)
            if name is not None:
                interface_name += f" with name '{name}'"
            raise ServiceNotRegisteredException(interface_name)
        return self._get_instance_from_registration(registrations[0], scope, key)

    def _validate_registration(
        self,
        key: tuple[type | str, str | None],
        registration: Registration,
        path: list[tuple[type | str, str | None]],
        singleton_owner: tuple[type | str, str | None] | None = None,
    ) -> list[ValidationError]:
        return _validate_registration_fn(
            self, key, registration, path, singleton_owner=singleton_owner
        )

    def _validate_class(
        self,
        cls: type,
        source_key: tuple[type | str, str | None],
        path: list[tuple[type | str, str | None]],
        singleton_owner: tuple[type | str, str | None] | None = None,
        typevar_map: dict[Any, Any] | None = None,
    ) -> list[ValidationError]:
        return _validate_class_fn(
            self,
            cls,
            source_key,
            path,
            singleton_owner=singleton_owner,
            typevar_map=typevar_map,
        )

    def _validate_callable(
        self,
        func: Callable[..., Any],
        source_key: tuple[type | str, str | None],
        path: list[tuple[type | str, str | None]],
        skip_self: bool = False,
        singleton_owner: tuple[type | str, str | None] | None = None,
        typevar_map: dict[Any, Any] | None = None,
    ) -> list[ValidationError]:
        return _validate_callable_fn(
            self,
            func,
            source_key,
            path,
            skip_self=skip_self,
            singleton_owner=singleton_owner,
            typevar_map=typevar_map,
        )

    def _validate_dependency(
        self,
        dependency_type: Any,
        source_key: tuple[type | str, str | None],
        path: list[tuple[type | str, str | None]],
        dependency_name: str,
        has_default: bool = False,
        singleton_owner: tuple[type | str, str | None] | None = None,
    ) -> list[ValidationError]:
        return _validate_dependency_fn(
            self,
            dependency_type,
            source_key,
            path,
            dependency_name,
            has_default=has_default,
            singleton_owner=singleton_owner,
        )

    def _get_validation_key(
        self, dependency_type: Any, name: str | None = None
    ) -> tuple[type | str, None]:
        return _get_validation_key_fn(self, dependency_type, name)

    def _resolve_collection_key(
        self, dependency_type: Any, dep_name: str | None
    ) -> tuple[type | str, str | None] | None:
        elem_type = _extract_collection_element(dependency_type)
        if elem_type is None:
            return None
        elem_key: tuple[type | str, str | None] = (elem_type, dep_name)
        if self._registrations.get(elem_key):
            return elem_key
        if isinstance(elem_type, str):
            canonical = self._get_validation_key(elem_type, dep_name)
            elem_key = (canonical[0], dep_name)
            if self._registrations.get(elem_key):
                return elem_key
        return None

    def _make_lazy_factory_callable(
        self,
        dependency_type: Any,
        outer_name: str | None,
        scope: Scope | AsyncScope,
    ) -> Callable[[], Any] | None:
        """Synthesize a zero-arg callable for ``Callable[[], T]`` or
        ``Callable[[], Awaitable[T]]`` when ``T`` is registered."""
        lazy = _extract_lazy_factory(dependency_type)
        if lazy is None:
            return None
        target_type, is_async = lazy
        target_norm, target_optional, target_name = _normalize_dependency_type(
            target_type
        )
        dep_name = target_name if target_name is not None else outer_name
        target_key: tuple[type | str, str | None] = (target_norm, dep_name)
        target_regs = self._lookup_registrations(target_key)
        if not target_regs and isinstance(target_norm, str):
            canonical = self._get_validation_key(target_norm, dep_name)
            if canonical[0] is not target_norm:
                target_norm = canonical[0]
                target_key = (target_norm, dep_name)
                target_regs = self._lookup_registrations(target_key)
        if not target_regs and not target_optional:
            return None

        if is_async:
            if isinstance(scope, AsyncScope):
                async_scope = scope

                async def _lazy_async_in_scope() -> Any:
                    if target_optional and not self._lookup_registrations(
                        (target_norm, dep_name)
                    ):
                        return None
                    return await self._aresolve_one(
                        target_norm, async_scope, dep_name, set()
                    )

                return _lazy_async_in_scope

            async def _lazy_async_top() -> Any:
                if target_optional and not self._lookup_registrations(
                    (target_norm, dep_name)
                ):
                    return None
                return await self.aresolve(target_norm, dep_name)

            return _lazy_async_top

        sync_scope = scope

        def _lazy_sync() -> Any:
            if target_optional and not self._lookup_registrations(
                (target_norm, dep_name)
            ):
                return None
            return self._resolve_one(target_norm, cast(Scope, sync_scope), dep_name)

        return _lazy_sync

    @staticmethod
    def _describe_path(path: list[tuple[type | str, str | None]], leaf: str) -> str:
        """Render the chain of owners that leads to a missing dependency, so the
        error points at where in the graph the break is (Handler -> Repo -> ...)."""
        if not path:
            return ""
        chain = " -> ".join(_describe_service(item[0]) for item in path)
        return f" Resolution path: {chain} -> {leaf}."

    def _nearest_registration_hint(self, dependency_type: Any) -> str:
        """Suggest the closest registered service name for a likely typo/misname."""
        wanted = _describe_service(dependency_type)
        registered = {
            _describe_service(service)
            for service, name in self._registrations
            if name is None
        }
        registered.discard(wanted)
        close = difflib.get_close_matches(wanted, list(registered), n=1, cutoff=0.6)
        return f" Did you mean {close[0]}?" if close else ""

    def _get_fast_creator(
        self,
        registration: Registration,
        key: tuple[type | str, str | None],
    ) -> Callable[[Scope], Any] | None:
        return _get_fast_creator_fn(self, registration, key)

    def _build_flat_creator(
        self,
        registration: Registration,
        key: tuple[type | str, str | None],
    ) -> tuple[Callable[[Any], Any], bool] | None:
        return _build_flat_creator_fn(self, registration, key)

    def _get_async_creator(
        self, interface: type | str, name: str | None
    ) -> tuple[Callable[[Any], Any], bool] | None:
        return _get_async_creator_fn(self, interface, name)

    def _build_async_flat_creator(
        self,
        registration: Registration,
        key: tuple[type | str, str | None],
    ) -> tuple[Callable[[Any], Any], bool] | None:
        return _build_async_flat_creator_fn(self, registration, key)

    def _build_fast_creator(
        self,
        registration: Registration,
        key: tuple[type | str, str | None],
        path: set[tuple[type | str, str | None]],
    ) -> tuple[Callable[[Scope], Any], bool] | None:
        return _build_fast_creator_fn(self, registration, key, path)

    def _get_or_create_singleton(
        self,
        instance_key: Any,
        registration: Registration,
        scope: Scope,
    ) -> Any:
        # Double-checked under the lock: a concurrent first resolve must build
        # the singleton once and every caller must get that one instance.
        with self._singleton_lock:
            existing = self._singletons.get(instance_key, _MISSING)
            if existing is not _MISSING:
                return existing
            instance = self._create_instance_from_registration(registration, scope)
            self._singletons[instance_key] = instance
            if registration.is_sync_resource:
                self._sync_resource_keys.add(instance_key)
            return instance

    @staticmethod
    def _trace_service_label(key: tuple[type | str, str | None]) -> str:
        label = _describe_service(key[0])
        if key[1] is not None:
            label += f" named '{key[1]}'"
        return label

    def _target_scope(
        self,
        scope: Scope,
        registration: Registration,
        key: tuple[type | str, str | None],
    ) -> Scope:
        target = scope._resolve_target_scope(registration.scope)
        if target is None:
            assert registration.scope is not None
            raise ScopeMismatchException(key[0], registration.scope, scope._name)
        return target

    def _target_ascope(
        self,
        scope: AsyncScope,
        registration: Registration,
        key: tuple[type | str, str | None],
    ) -> AsyncScope:
        target = scope._resolve_target_scope(registration.scope)
        if target is None:
            assert registration.scope is not None
            raise ScopeMismatchException(key[0], registration.scope, scope._name)
        return target  # type: ignore[return-value]

    def _traced_get_instance(
        self,
        registration: Registration,
        scope: Scope,
        key: tuple[type | str, str | None],
    ) -> Any:
        report = self._trace_report
        assert report is not None
        depth = self._trace_depth
        slot = len(report.events)
        report.events.append(
            TraceEvent(
                service=self._trace_service_label(key),
                lifestyle=registration.lifestyle,
                cached=False,
                duration_ms=0.0,
                depth=depth,
                async_resolved=False,
            )
        )
        start = time.perf_counter()
        cached = False
        kind = registration.kind
        lifestyle = (
            "instance"
            if kind == RegistrationType.INSTANCE
            else (
                "context"
                if kind == RegistrationType.CONTEXT
                else registration.lifestyle
            )
        )
        self._trace_depth = depth + 1
        try:
            if kind == RegistrationType.CONTEXT:
                if key[0] in scope._context:
                    cached = True
                    return scope._context[key[0]]
                raise ContextValueMissingException(_describe_service(key[0]))
            if kind == RegistrationType.INSTANCE:
                cached = True
                return registration.instance

            instance_key = _instance_key(key, registration)
            if registration.lifestyle == LifeStyle.SINGLETON:
                existing = self._singletons.get(instance_key, _MISSING)
                if existing is not _MISSING:
                    cached = True
                    return existing
                return self._get_or_create_singleton(instance_key, registration, scope)
            if registration.lifestyle == LifeStyle.SCOPED:
                target_scope = self._target_scope(scope, registration, key)
                if instance_key in target_scope._scoped_instances:
                    cached = True
                    return target_scope._scoped_instances[instance_key]
                instance = self._create_instance_from_registration(
                    registration, target_scope
                )
                target_scope._scoped_instances[instance_key] = instance
                return instance
            return self._create_instance_from_registration(registration, scope)
        finally:
            self._trace_depth = depth
            duration_ms = (time.perf_counter() - start) * 1000.0
            report.events[slot] = TraceEvent(
                service=self._trace_service_label(key),
                lifestyle=lifestyle,
                cached=cached,
                duration_ms=duration_ms,
                depth=depth,
                async_resolved=False,
            )

    def _get_instance_from_registration(
        self,
        registration: Registration,
        scope: Scope,
        key: tuple[type | str, str | None],
    ) -> Any:
        if self._trace_report is not None:
            return self._traced_get_instance(registration, scope, key)
        if registration.kind == RegistrationType.CONTEXT:
            if key[0] in scope._context:
                return scope._context[key[0]]
            raise ContextValueMissingException(_describe_service(key[0]))

        fast_creator = self._get_fast_creator(registration, key)
        if fast_creator is not None:
            return fast_creator(scope)

        instance_key = _instance_key(key, registration)
        if registration.kind == RegistrationType.INSTANCE:
            return registration.instance

        lifestyle = registration.lifestyle

        if lifestyle == LifeStyle.SINGLETON:
            existing = self._singletons.get(instance_key, _MISSING)
            if existing is not _MISSING:
                return existing
            return self._get_or_create_singleton(instance_key, registration, scope)
        elif lifestyle == LifeStyle.SCOPED:
            target_scope = self._target_scope(scope, registration, key)
            if instance_key in target_scope._scoped_instances:
                return target_scope._scoped_instances[instance_key]
            instance = self._create_instance_from_registration(
                registration, target_scope
            )
            target_scope._scoped_instances[instance_key] = instance
            return instance
        else:  # transient
            return self._create_instance_from_registration(registration, scope)

    def _create_instance_from_registration(
        self, registration: Registration, scope: Scope
    ) -> Any:
        if registration.kind == RegistrationType.SERVICE:
            if registration.implementation is not None:
                return self._create_service_from_registration(registration, scope)
            else:
                raise ValueError(
                    "Implementation cannot be None for service registration."
                )
        elif registration.kind == RegistrationType.FACTORY:
            if registration.factory is not None:
                return self._invoke_factory_registration(registration, scope)
            else:
                raise ValueError("Factory cannot be None for factory registration.")
        else:
            raise ValueError(f"Invalid registration kind: {registration.kind}")

    def _get_service_plan(self, registration: Registration) -> _ServicePlan:
        if registration.plan is not None:
            return registration.plan  # type: ignore[return-value]

        cls = registration.implementation
        if cls is None:
            raise ValueError("Implementation cannot be None for service registration.")

        constructor = cls.__init__  # type: ignore[misc]
        dependencies: tuple[_DependencyPlan, ...] = ()
        if constructor is not object.__init__:
            dependencies = _get_callable_plan(constructor, skip_self=True).dependencies
        property_dependencies = _cached_property_dependencies(cast(Any, cls))
        if registration.typevar_map:
            tv_map = registration.typevar_map
            dependencies = tuple(
                _substitute_dependency_plan(dep, tv_map) for dep in dependencies
            )
            property_dependencies = tuple(
                _substitute_dependency_plan(dep, tv_map)
                for dep in property_dependencies
            )
        plan = _ServicePlan(
            dependencies=dependencies,
            property_dependencies=property_dependencies,
        )
        registration.plan = plan
        return plan

    def _get_factory_plan(self, registration: Registration) -> _FactoryPlan:
        if registration.plan is not None:
            return registration.plan  # type: ignore[return-value]

        factory = registration.factory
        if factory is None:
            raise ValueError("Factory cannot be None for factory registration.")

        dependencies = _get_callable_plan(factory).dependencies
        if registration.typevar_map:
            tv_map = registration.typevar_map
            dependencies = tuple(
                _substitute_dependency_plan(dep, tv_map) for dep in dependencies
            )
        plan = _FactoryPlan(dependencies=dependencies)
        registration.plan = plan
        return plan

    @staticmethod
    def _describe_owner(owner: Any, name: str) -> str:
        return f"{getattr(owner, '__name__', owner)}.{name}"

    @staticmethod
    def _describe_dependency(dependency_plan: _DependencyPlan) -> str:
        detail = _describe_service(dependency_plan.dependency_type)
        key = dependency_plan.dependency_key
        if key is not None and key[1] is not None:
            detail += f" named '{key[1]}'"
        return detail

    def _resolve_dependency_plan(
        self, dependency_plan: _DependencyPlan, scope: Scope, owner: Any
    ) -> Any:
        if dependency_plan.inject_container:
            return self

        dependency_type = dependency_plan.dependency_type
        if dependency_type == inspect.Parameter.empty:
            raise MissingTypeAnnotationException(dependency_plan.name, owner)

        if dependency_type in self._resolving:
            raise CyclicDependencyException(dependency_type)

        dependency_key = dependency_plan.dependency_key
        registrations = None
        if dependency_key is not None:
            registrations = self._lookup_registrations(dependency_key)
            if not registrations and isinstance(dependency_key[0], str):
                # A string annotation (e.g. an unresolved forward reference under
                # `from __future__ import annotations`) resolves by matching a
                # registered class by name — the same rule validate() uses, so
                # resolve() and validate() never disagree about it.
                canonical = self._get_validation_key(
                    dependency_key[0], dependency_key[1]
                )
                if canonical[0] is not dependency_key[0]:
                    dependency_key = (canonical[0], dependency_key[1])
                    registrations = self._lookup_registrations(dependency_key)
        if not registrations:
            collection_key = self._resolve_collection_key(
                dependency_type,
                dependency_key[1] if dependency_key is not None else None,
            )
            if collection_key is not None:
                elem_regs = self._registrations.get(collection_key, [])
                return [
                    self._get_instance_from_registration(reg, scope, collection_key)
                    for reg in elem_regs
                ]
            lazy_fn = self._make_lazy_factory_callable(
                dependency_type,
                dependency_key[1] if dependency_key is not None else None,
                scope,
            )
            if lazy_fn is not None:
                return lazy_fn
        if registrations:
            registration = registrations[0]
            assert dependency_key is not None  # implied by a found registration
            key = dependency_key
            if self._trace_report is not None:
                return self._traced_get_instance(registration, scope, key)
            if registration.kind == RegistrationType.INSTANCE:
                return registration.instance
            if registration.kind == RegistrationType.CONTEXT:
                if key[0] in scope._context:
                    return scope._context[key[0]]
                raise ContextValueMissingException(
                    _describe_service(key[0]),
                    required_by=self._describe_owner(owner, dependency_plan.name),
                )

            instance_key = _instance_key(key, registration)
            lifestyle = registration.lifestyle
            if lifestyle == LifeStyle.SINGLETON:
                existing = self._singletons.get(instance_key, _MISSING)
                if existing is not _MISSING:
                    return existing
                return self._get_or_create_singleton(instance_key, registration, scope)
            if lifestyle == LifeStyle.SCOPED:
                target_scope = self._target_scope(scope, registration, key)
                if instance_key in target_scope._scoped_instances:
                    return target_scope._scoped_instances[instance_key]
                instance = self._create_instance_from_registration(
                    registration, target_scope
                )
                target_scope._scoped_instances[instance_key] = instance
                return instance
            return self._create_instance_from_registration(registration, scope)

        if dependency_plan.has_default:
            return dependency_plan.default
        if dependency_plan.is_optional:
            return None
        raise ServiceNotRegisteredException(
            self._describe_dependency(dependency_plan),
            required_by=self._describe_owner(owner, dependency_plan.name),
        )

    def _invoke_factory_registration(
        self, registration: Registration, scope: Scope
    ) -> Any:
        factory = registration.factory
        if factory is None:
            raise ValueError("Factory cannot be None for factory registration.")
        if registration.is_async or registration.is_resource:
            raise AsyncResolutionRequiredException(factory)
        plan = self._get_factory_plan(registration)
        args = [
            self._resolve_dependency_plan(dependency_plan, scope, factory)
            for dependency_plan in plan.dependencies
        ]
        if registration.is_sync_resource:
            # Generator factory used as a resource: enter its context on the
            # singleton's container stack (closed by close()) or the scope's stack
            # (closed when the scope exits), so teardown runs after the yield.
            if registration.lifestyle == LifeStyle.SINGLETON:
                return self._get_sync_stack().enter_generator(factory(*args))
            return scope._ensure_stack().enter_generator(factory(*args))
        return factory(*args)

    def _get_sync_stack(self) -> _ResilientSyncStack:
        if self._sync_stack is None:
            self._sync_stack = _ResilientSyncStack()
        return self._sync_stack

    def close(self) -> None:
        """Finalize singleton sync resources. Call once at application shutdown
        (or use the container as a context manager)."""
        if self._sync_stack is not None:
            stack, self._sync_stack = self._sync_stack, None
            for instance_key in self._sync_resource_keys:
                self._singletons.pop(instance_key, None)
            self._sync_resource_keys.clear()
            stack.close()

    # ------------------------------------------------------------------ async

    def ascope(
        self, context: dict[Any, Any] | None = None, *, name: str | None = None
    ) -> AsyncScope:
        """Open an async resolution scope. Use as ``async with``; async resources
        resolved inside are finalized when the block exits. ``context`` maps a
        type registered with add_context() to the value for this scope. Pass
        ``name=...`` to enter a named scope level."""
        self._validate_scope_name(name)
        return AsyncScope(self, context, name=name)

    async def acall(self, func: Callable[..., Any], /, **overrides: Any) -> Any:
        """Async counterpart of :meth:`call`. Awaits async dependencies, awaits
        ``func`` if it is a coroutine function, and finalizes any async resources
        opened for the call when it returns."""
        plan = _get_callable_plan(func)
        async with self.ascope() as scope:
            kwargs: dict[str, Any] = dict(overrides)
            for dependency_plan in plan.dependencies:
                if dependency_plan.name in overrides:
                    continue
                if dependency_plan.inject_container:
                    kwargs[dependency_plan.name] = self
                else:
                    kwargs[dependency_plan.name] = await self._aresolve_dependency_plan(
                        dependency_plan, scope, func, set()
                    )
            result = func(**kwargs)
            if inspect.isawaitable(result):
                result = await result
            return result

    @overload
    async def aresolve(self, interface: type[T], name: str | None = None) -> T: ...
    @overload
    async def aresolve(self, interface: str, name: str | None = None) -> Any: ...
    async def aresolve(self, interface: type | str, name: str | None = None) -> Any:
        """Resolve a service through the async path (awaits async factories).

        Convenience wrapper that opens a short-lived scope. Singleton resources
        live until ``await container.aclose()``; scoped/transient resources must
        be resolved inside ``async with container.ascope()`` instead, since the
        short-lived scope here would finalize them before you could use them.
        """
        if name is None:
            # Fully-sync graph (no factories anywhere): reuse the compiled sync
            # creator and skip allocating an async scope + coroutine walk. This
            # is the common FastAPI case — await aresolve() on plain classes.
            try:
                creator = self._noscope_creators[interface]
            except KeyError:
                creator = self._prime_noscope_creator(interface)
            if creator is not None:
                return creator(None)
        acreator = self._get_async_creator(interface, name)
        if acreator is not None:
            creator_fn, creator_needs_scope = acreator
            if not creator_needs_scope:
                # Singletons only: no scope to allocate or finalize, and a
                # top-level transient/scoped resource always needs a scope, so
                # the resource footgun cannot apply here — skip the guard lookup.
                return await creator_fn(None)
            self._guard_top_async_resource(interface, name)
            async with self.ascope() as scope:
                return await creator_fn(scope)
        self._guard_top_async_resource(interface, name)
        async with self.ascope() as scope:
            return await scope.aresolve(interface, name)

    def _guard_top_async_resource(
        self, interface: type | str, name: str | None
    ) -> None:
        found = self._find_non_singleton_resource(interface, name, include_async=True)
        if found is not None:
            trail, registration = found
            target = " -> ".join(trail)
            kind = "async resource" if registration.is_resource else "resource"
            raise ValueError(
                f"{target} requires a {registration.lifestyle} "
                f"{kind}; aresolve() would finalize it immediately. "
                "Resolve it inside 'async with container.ascope() as scope: "
                "await scope.aresolve(...)'."
            )

    async def aclose(self) -> None:
        """Finalize singleton async resources. Call once at application shutdown."""
        if self._async_stack is not None:
            stack, self._async_stack = self._async_stack, None
            # Evict the finalized singleton resources so a later resolve rebuilds
            # them instead of handing back a closed object.
            for instance_key in self._async_resource_keys:
                self._singletons.pop(instance_key, None)
            self._async_resource_keys.clear()
            await stack.aclose()

    def _get_async_stack(self) -> _ResilientAsyncStack:
        if self._async_stack is None:
            self._async_stack = _ResilientAsyncStack()
        return self._async_stack

    async def _aresolve_one(
        self,
        interface: type | str,
        scope: AsyncScope,
        name: str | None,
        resolving: set[Any],
    ) -> Any:
        key = (interface, name)
        registrations = self._lookup_registrations(key)
        if not registrations:
            interface_name = _describe_service(interface)
            if name is not None:
                interface_name += f" with name '{name}'"
            raise ServiceNotRegisteredException(interface_name)
        return await self._aget_instance_from_registration(
            registrations[0], scope, key, resolving
        )

    async def _aresolve_all(
        self,
        interface: type | str,
        scope: AsyncScope,
        name: str | None,
        resolving: set[Any],
    ) -> list[Any]:
        key = (interface, name)
        registrations = self._registrations.get(key)
        if not registrations:
            return []
        return [
            await self._aget_instance_from_registration(reg, scope, key, resolving)
            for reg in registrations
        ]

    async def _traced_aget_instance(
        self,
        registration: Registration,
        scope: AsyncScope,
        key: tuple[type | str, str | None],
        resolving: set[Any],
    ) -> Any:
        report = self._trace_report
        assert report is not None
        depth = self._trace_depth
        slot = len(report.events)
        report.events.append(
            TraceEvent(
                service=self._trace_service_label(key),
                lifestyle=registration.lifestyle,
                cached=False,
                duration_ms=0.0,
                depth=depth,
                async_resolved=True,
            )
        )
        start = time.perf_counter()
        cached = False
        kind = registration.kind
        lifestyle = (
            "instance"
            if kind == RegistrationType.INSTANCE
            else (
                "context"
                if kind == RegistrationType.CONTEXT
                else registration.lifestyle
            )
        )
        self._trace_depth = depth + 1
        try:
            if kind == RegistrationType.INSTANCE:
                cached = True
                return registration.instance
            if kind == RegistrationType.CONTEXT:
                if key[0] in scope._context:
                    cached = True
                    return scope._context[key[0]]
                raise ContextValueMissingException(_describe_service(key[0]))

            instance_key = _instance_key(key, registration)
            if registration.lifestyle == LifeStyle.SINGLETON:
                existing = self._singletons.get(instance_key, _MISSING)
                if existing is not _MISSING:
                    cached = True
                    return existing
                return await self._aget_or_create_singleton(
                    instance_key, registration, scope, resolving
                )
            if registration.lifestyle == LifeStyle.SCOPED:
                target_scope = self._target_ascope(scope, registration, key)
                if instance_key in target_scope._scoped_instances:
                    cached = True
                    return target_scope._scoped_instances[instance_key]
                instance = await self._acreate_instance_from_registration(
                    registration, target_scope, resolving, singleton=False
                )
                target_scope._scoped_instances[instance_key] = instance
                return instance
            return await self._acreate_instance_from_registration(
                registration, scope, resolving, singleton=False
            )
        finally:
            self._trace_depth = depth
            duration_ms = (time.perf_counter() - start) * 1000.0
            report.events[slot] = TraceEvent(
                service=self._trace_service_label(key),
                lifestyle=lifestyle,
                cached=cached,
                duration_ms=duration_ms,
                depth=depth,
                async_resolved=True,
            )

    async def _aget_instance_from_registration(
        self,
        registration: Registration,
        scope: AsyncScope,
        key: tuple[type | str, str | None],
        resolving: set[Any],
    ) -> Any:
        if self._trace_report is not None:
            return await self._traced_aget_instance(registration, scope, key, resolving)
        if registration.kind == RegistrationType.INSTANCE:
            return registration.instance
        if registration.kind == RegistrationType.CONTEXT:
            if key[0] in scope._context:
                return scope._context[key[0]]
            raise ContextValueMissingException(_describe_service(key[0]))

        instance_key = _instance_key(key, registration)
        lifestyle = registration.lifestyle
        if lifestyle == LifeStyle.SINGLETON:
            existing = self._singletons.get(instance_key, _MISSING)
            if existing is not _MISSING:
                return existing
            return await self._aget_or_create_singleton(
                instance_key, registration, scope, resolving
            )
        if lifestyle == LifeStyle.SCOPED:
            target_scope = self._target_ascope(scope, registration, key)
            if instance_key in target_scope._scoped_instances:
                return target_scope._scoped_instances[instance_key]
            instance = await self._acreate_instance_from_registration(
                registration, target_scope, resolving, singleton=False
            )
            target_scope._scoped_instances[instance_key] = instance
            return instance
        return await self._acreate_instance_from_registration(
            registration, scope, resolving, singleton=False
        )

    async def _aget_or_create_singleton(
        self,
        instance_key: Any,
        registration: Registration,
        scope: AsyncScope,
        resolving: set[Any],
    ) -> Any:
        # Guard against a singleton factory/service transitively awaiting its own
        # in-flight task, which would otherwise deadlock permanently.
        if instance_key in resolving:
            service = (
                instance_key[0][0]
                if isinstance(instance_key, tuple)
                and instance_key
                and isinstance(instance_key[0], tuple)
                else instance_key
            )
            raise CyclicDependencyException(
                service if isinstance(service, (type, str)) else str(service)
            )

        # asyncio is single-threaded, so reserving the in-flight task before the
        # first await is atomic: a coroutine that arrives while a build is pending
        # awaits the same shielded task instead of starting its own. Shielding
        # prevents cancelling one waiter from aborting the shared build for others.
        task = self._async_inflight.get(instance_key)
        if task is None:
            child_resolving = resolving | {instance_key}

            async def _build() -> Any:
                try:
                    instance = await self._acreate_instance_from_registration(
                        registration, scope, child_resolving, singleton=True
                    )
                    self._singletons[instance_key] = instance
                    if registration.is_resource:
                        self._async_resource_keys.add(instance_key)
                    elif registration.is_sync_resource:
                        self._sync_resource_keys.add(instance_key)
                    return instance
                finally:
                    self._async_inflight.pop(instance_key, None)

            def _consume_unretrieved(done: asyncio.Future[Any]) -> None:
                if not done.cancelled():
                    done.exception()

            task = asyncio.ensure_future(_build())
            task.add_done_callback(_consume_unretrieved)
            self._async_inflight[instance_key] = task

        return await asyncio.shield(task)

    async def _acreate_instance_from_registration(
        self,
        registration: Registration,
        scope: AsyncScope,
        resolving: set[Any],
        singleton: bool,
    ) -> Any:
        if registration.kind == RegistrationType.SERVICE:
            if registration.implementation is None:
                raise ValueError(
                    "Implementation cannot be None for service registration."
                )
            return await self._acreate_service_from_registration(
                registration, scope, resolving
            )
        if registration.kind == RegistrationType.FACTORY:
            if registration.factory is None:
                raise ValueError("Factory cannot be None for factory registration.")
            return await self._ainvoke_factory_registration(
                registration, scope, resolving, singleton
            )
        raise ValueError(f"Invalid registration kind: {registration.kind}")

    async def _acreate_service_from_registration(
        self, registration: Registration, scope: AsyncScope, resolving: set[Any]
    ) -> Any:
        cls = registration.implementation
        if cls is None:
            raise ValueError("Implementation cannot be None for service registration.")
        if cls in resolving:
            raise CyclicDependencyException(cls)

        plan = self._get_service_plan(registration)
        resolving.add(cls)
        try:
            if plan.dependencies:
                args = [
                    await self._aresolve_dependency_plan(
                        dependency_plan, scope, cls, resolving
                    )
                    for dependency_plan in plan.dependencies
                ]
                instance = cls(*args)
            else:
                instance = cls()
            if plan.property_dependencies:
                await self._ainject_property_dependencies(
                    instance, scope, plan.property_dependencies, resolving
                )
            return instance
        finally:
            resolving.discard(cls)

    async def _ainvoke_factory_registration(
        self,
        registration: Registration,
        scope: AsyncScope,
        resolving: set[Any],
        singleton: bool,
    ) -> Any:
        factory = registration.factory
        if factory is None:
            raise ValueError("Factory cannot be None for factory registration.")
        plan = self._get_factory_plan(registration)
        args = [
            await self._aresolve_dependency_plan(
                dependency_plan, scope, factory, resolving
            )
            for dependency_plan in plan.dependencies
        ]
        if registration.is_resource:
            stack = (
                self._get_async_stack() if singleton else scope._ensure_async_stack()
            )
            return await stack.enter_async_generator(factory(*args))
        if registration.is_sync_resource:
            if singleton:
                return self._get_sync_stack().enter_generator(factory(*args))
            return scope._ensure_async_stack().enter_generator(factory(*args))
        if registration.is_async:
            return await factory(*args)
        return factory(*args)

    async def _aresolve_dependency_plan(
        self,
        dependency_plan: _DependencyPlan,
        scope: AsyncScope,
        owner: Any,
        resolving: set[Any],
    ) -> Any:
        if dependency_plan.inject_container:
            return self

        dependency_type = dependency_plan.dependency_type
        if dependency_type == inspect.Parameter.empty:
            raise MissingTypeAnnotationException(dependency_plan.name, owner)
        if dependency_type in resolving:
            raise CyclicDependencyException(dependency_type)

        dependency_key = dependency_plan.dependency_key
        registrations = None
        if dependency_key is not None:
            registrations = self._lookup_registrations(dependency_key)
            if not registrations and isinstance(dependency_type, str):
                fallback = self._get_validation_key(dependency_type, dependency_key[1])
                dependency_key = (fallback[0], dependency_key[1])
                registrations = self._lookup_registrations(dependency_key)
        if not registrations:
            collection_key = self._resolve_collection_key(
                dependency_type,
                dependency_key[1] if dependency_key is not None else None,
            )
            if collection_key is not None:
                elem_regs = self._registrations.get(collection_key, [])
                return [
                    await self._aget_instance_from_registration(
                        reg, scope, collection_key, resolving
                    )
                    for reg in elem_regs
                ]
            lazy_fn = self._make_lazy_factory_callable(
                dependency_type,
                dependency_key[1] if dependency_key is not None else None,
                scope,
            )
            if lazy_fn is not None:
                return lazy_fn
        if registrations and dependency_key is not None:
            return await self._aget_instance_from_registration(
                registrations[0], scope, dependency_key, resolving
            )

        if dependency_plan.has_default:
            return dependency_plan.default
        if dependency_plan.is_optional:
            return None
        raise ServiceNotRegisteredException(
            self._describe_dependency(dependency_plan),
            required_by=self._describe_owner(owner, dependency_plan.name),
        )

    async def _ainject_property_dependencies(
        self,
        instance: object,
        scope: AsyncScope,
        property_dependencies: tuple[_DependencyPlan, ...],
        resolving: set[Any],
    ) -> None:
        existing = getattr(instance, "__dict__", None)
        for dependency_plan in property_dependencies:
            if existing is not None and dependency_plan.name in existing:
                continue
            dependency_type = dependency_plan.dependency_type
            if dependency_type in resolving:
                raise CyclicDependencyException(dependency_type)
            dependency = await self._aresolve_dependency_plan(
                dependency_plan, scope, type(instance), resolving
            )
            try:
                setattr(instance, dependency_plan.name, dependency)
            except AttributeError as exc:
                raise PropertyInjectionException(
                    type(instance), dependency_plan.name
                ) from exc

    def _inject_property_dependencies(
        self,
        instance: object,
        scope: Scope,
        property_dependencies: tuple[_DependencyPlan, ...],
    ) -> None:
        # `__dict__` is absent on __slots__ types; getattr keeps the
        # "already set?" check working without raising on those.
        existing = getattr(instance, "__dict__", None)
        for dependency_plan in property_dependencies:
            if existing is not None and dependency_plan.name in existing:
                continue
            dependency_type = dependency_plan.dependency_type
            if dependency_type in self._resolving:
                raise CyclicDependencyException(dependency_type)

            dependency = self._resolve_dependency_plan(
                dependency_plan, scope, type(instance)
            )

            try:
                setattr(instance, dependency_plan.name, dependency)
            except AttributeError as exc:
                # __slots__ without the slot, or a frozen dataclass
                # (FrozenInstanceError subclasses AttributeError).
                raise PropertyInjectionException(
                    type(instance), dependency_plan.name
                ) from exc

    def _create_service_from_registration(
        self, registration: Registration, scope: Scope
    ) -> Any:
        cls = registration.implementation
        if cls is None:
            raise ValueError("Implementation cannot be None for service registration.")
        if cls in self._resolving:
            raise CyclicDependencyException(cls)

        plan = self._get_service_plan(registration)
        self._resolving.add(cls)
        try:
            if plan.dependencies:
                args = [
                    self._resolve_dependency_plan(dependency_plan, scope, cls)
                    for dependency_plan in plan.dependencies
                ]
                instance = cls(*args)
            else:
                instance = cls()
            if plan.property_dependencies:
                self._inject_property_dependencies(
                    instance, scope, plan.property_dependencies
                )
            return instance
        finally:
            self._resolving.discard(cls)

    def _add_with_lifestyle(
        self,
        lifestyle: str,
        interface: type,
        implementation: Any | None = None,
        name: str | None = None,
        *,
        factory: Callable[..., Any] | None = None,
        instance: Any | None = None,
        provides: type | Iterable[type] | None = None,
        allow_multiple: bool = False,
        scope: str | None = None,
    ) -> None:
        provided = sum(
            value is not None for value in (implementation, factory, instance)
        )
        if provided > 1:
            raise ValueError(
                "Provide only one registration target: "
                "implementation, factory, or instance."
            )
        if instance is not None:
            self.add_instance(
                interface,
                instance,
                name=name,
                provides=provides,
                allow_multiple=allow_multiple,
            )
            return
        if factory is not None:
            self.register_factory(
                interface,
                factory,
                lifestyle=lifestyle,
                name=name,
                provides=provides,
                allow_multiple=allow_multiple,
                scope=scope,
            )
            return
        if (
            implementation is not None
            and not isinstance(implementation, type)
            and not isinstance(get_origin(implementation), type)
            and callable(implementation)
        ):
            self.register_factory(
                interface,
                implementation,
                lifestyle=lifestyle,
                name=name,
                provides=provides,
                allow_multiple=allow_multiple,
                scope=scope,
            )
            return
        self.register(
            interface,
            implementation,
            lifestyle=lifestyle,
            name=name,
            provides=provides,
            allow_multiple=allow_multiple,
            scope=scope,
        )

    def add_singleton(
        self,
        interface: type,
        implementation: Any | None = None,
        name: str | None = None,
        *,
        factory: Callable[..., Any] | None = None,
        instance: Any | None = None,
        provides: type | Iterable[type] | None = None,
        allow_multiple: bool = False,
    ) -> None:
        """Register a singleton class, factory, or pre-built instance."""
        self._add_with_lifestyle(
            LifeStyle.SINGLETON,
            interface,
            implementation,
            name=name,
            factory=factory,
            instance=instance,
            provides=provides,
            allow_multiple=allow_multiple,
        )

    def add_transient(
        self,
        interface: type,
        implementation: Any | None = None,
        name: str | None = None,
        *,
        factory: Callable[..., Any] | None = None,
        provides: type | Iterable[type] | None = None,
        allow_multiple: bool = False,
    ) -> None:
        """Register a transient class or factory (fresh on every resolve)."""
        self._add_with_lifestyle(
            LifeStyle.TRANSIENT,
            interface,
            implementation,
            name=name,
            factory=factory,
            provides=provides,
            allow_multiple=allow_multiple,
        )

    def add_scoped(
        self,
        interface: type,
        implementation: Any | None = None,
        name: str | None = None,
        *,
        factory: Callable[..., Any] | None = None,
        provides: type | Iterable[type] | None = None,
        allow_multiple: bool = False,
        scope: str | None = None,
    ) -> None:
        """Register a scoped class or factory (once per scope). Pass
        ``scope="action"`` to bind it to a named scope level."""
        self._add_with_lifestyle(
            LifeStyle.SCOPED,
            interface,
            implementation,
            name=name,
            factory=factory,
            provides=provides,
            allow_multiple=allow_multiple,
            scope=scope,
        )

    def add_singleton_factory(
        self,
        interface: type,
        factory: Callable[..., Any],
        name: str | None = None,
        *,
        provides: type | Iterable[type] | None = None,
        allow_multiple: bool = False,
    ) -> None:
        """Register a factory whose result is built once and shared (singleton)."""
        self.register_factory(
            interface,
            factory,
            lifestyle=LifeStyle.SINGLETON,
            name=name,
            provides=provides,
            allow_multiple=allow_multiple,
        )

    def add_transient_factory(
        self,
        interface: type,
        factory: Callable[..., Any],
        name: str | None = None,
        *,
        provides: type | Iterable[type] | None = None,
        allow_multiple: bool = False,
    ) -> None:
        """Register a factory invoked on every resolve (transient)."""
        self.register_factory(
            interface,
            factory,
            lifestyle=LifeStyle.TRANSIENT,
            name=name,
            provides=provides,
            allow_multiple=allow_multiple,
        )

    def add_scoped_factory(
        self,
        interface: type,
        factory: Callable[..., Any],
        name: str | None = None,
        *,
        provides: type | Iterable[type] | None = None,
        allow_multiple: bool = False,
        scope: str | None = None,
    ) -> None:
        """Register a factory invoked once per scope (scoped). Async-generator
        factories yield a scoped resource finalized when the scope exits."""
        self.register_factory(
            interface,
            factory,
            lifestyle=LifeStyle.SCOPED,
            name=name,
            provides=provides,
            allow_multiple=allow_multiple,
            scope=scope,
        )

    def decorate(
        self,
        interface: Any,
        decorator: Any,
        *,
        name: str | None = None,
        lifestyle: str | None = None,
    ) -> None:
        """Wrap an existing registration for ``interface`` with ``decorator``.

        ``decorator`` may be a class (e.g. ``CachedRepo(inner: Repo, cache: Cache)``)
        or a sync/async factory function. Any parameter typed as ``interface``
        receives the previously registered implementation; all other parameters
        are resolved from the container normally. Repeated calls stack in order.
        """
        key: tuple[type | str, str | None] = (interface, name)
        existing = self._registrations.get(key)
        if not existing:
            desc = _describe_service(interface)
            if name is not None:
                desc += f" named '{name}'"
            raise ServiceNotRegisteredException(desc)

        effective_lifestyle = lifestyle or existing[-1].lifestyle
        effective_scope = (
            existing[-1].scope if effective_lifestyle == LifeStyle.SCOPED else None
        )
        if effective_lifestyle not in (
            LifeStyle.TRANSIENT,
            LifeStyle.SINGLETON,
            LifeStyle.SCOPED,
        ):
            raise InvalidLifestyleException(effective_lifestyle)

        self._decorate_counter += 1
        inner_token = (
            f"__injex_decorated__:{_describe_service(interface)}"
            f"#{self._decorate_counter}"
        )
        inner_key: tuple[type | str, str | None] = (inner_token, None)
        self._registrations[inner_key] = list(existing)

        iface_tv_map: dict[Any, Any] = {interface: inner_token}
        if not isinstance(interface, str):
            iface_tv_map[_describe_service(interface)] = inner_token

        if isinstance(decorator, type) or isinstance(get_origin(decorator), type):
            impl_cls, base_tv_map = _unwrap_generic_class(decorator)
            tv_map = {**(base_tv_map or {}), **iface_tv_map}
            registration = Registration(
                RegistrationType.SERVICE,
                implementation=impl_cls,
                lifestyle=effective_lifestyle,
                typevar_map=tv_map,
                scope=effective_scope,
            )
        elif callable(decorator):
            registration = Registration(
                RegistrationType.FACTORY,
                factory=decorator,
                lifestyle=effective_lifestyle,
                typevar_map=iface_tv_map,
                scope=effective_scope,
            )
            if inspect.isasyncgenfunction(decorator):
                registration.is_async = True
                registration.is_resource = True
            elif inspect.iscoroutinefunction(decorator):
                registration.is_async = True
            elif inspect.isgeneratorfunction(decorator):
                registration.is_sync_resource = True
        else:
            raise TypeError(
                f"Decorator for {_describe_service(interface)} "
                "must be a class or callable."
            )

        self._evict_singletons_affected_by(key)
        self._registrations[key] = [registration]
        self._invalidate_fast_creators()
