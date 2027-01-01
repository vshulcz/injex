from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import Any

from .planning import _FactoryPlan, _ServicePlan


class LifeStyle:
    TRANSIENT = "transient"
    SINGLETON = "singleton"
    SCOPED = "scoped"


class RegistrationType:
    SERVICE = "service"
    FACTORY = "factory"
    INSTANCE = "instance"
    CONTEXT = "context"  # value supplied per-scope via create_scope(context=...)


_SCAN_ATTR = "__injex_register__"


def injectable(
    cls: type | None = None,
    *,
    lifestyle: str = LifeStyle.TRANSIENT,
    name: str | None = None,
    provides: type | Iterable[type] | None = None,
) -> Any:
    """Mark a class for `container.scan()` to register automatically.

    Usable bare (`@injectable`) or with options
    (`@injectable(lifestyle="singleton", provides=Repository)`). Registration
    still only happens when you call `container.scan(module)` — nothing is
    registered as a side effect of import.
    """

    def wrap(target: type) -> type:
        setattr(
            target,
            _SCAN_ATTR,
            {"lifestyle": lifestyle, "name": name, "provides": provides},
        )
        return target

    return wrap if cls is None else wrap(cls)


class Registration:
    __slots__ = (
        "cache_key",
        "factory",
        "fast_creator",
        "fast_creator_needs_scope",
        "fast_creator_version",
        "implementation",
        "instance",
        "is_async",
        "is_resource",
        "is_sync_resource",
        "kind",
        "lifestyle",
        "plan",
        "scope",
        "typevar_map",
    )

    def __init__(
        self,
        kind: str,  # registration type
        implementation: type | None = None,
        factory: Callable[..., Any] | None = None,
        instance: Any | None = None,
        lifestyle: str = LifeStyle.TRANSIENT,
        typevar_map: dict[Any, Any] | None = None,
        scope: str | None = None,
    ):
        self.kind = kind
        self.implementation = implementation
        self.factory = factory
        self.instance = instance
        self.lifestyle = lifestyle
        self.typevar_map = typevar_map
        self.scope = scope
        self.cache_key: Any = None
        self.plan: _ServicePlan | _FactoryPlan | None = None
        self.fast_creator: Callable[[Any], Any] | None = None
        self.fast_creator_version = -1
        self.fast_creator_needs_scope = False
        # Async support: a coroutine-function factory (is_async) or an
        # async-generator factory used as a resource with teardown (is_resource).
        # Both are resolved only through the async path; sync resolve rejects them.
        self.is_async = False
        self.is_resource = False
        # A sync generator factory (`def f(...): ...; yield x; cleanup()`) used as
        # a resource: finalized when its scope exits, or on container.close() for
        # singletons. Resolved on the normal sync path.
        self.is_sync_resource = False


class OverrideContext:
    def __init__(
        self,
        container: Any,
        key: tuple[type | str, str | None],
        registration: Registration,
    ):
        self.container = container
        self.key = key
        self.registration = registration
        self._previous_registrations: list[Registration] | None = None
        self._previous_singletons: dict[Any, Any] = {}

    def __enter__(self) -> Any:
        self._previous_registrations = list(
            self.container._registrations.get(self.key, [])
        )
        self._previous_singletons = dict(self.container._singletons)
        self.container._evict_singletons_affected_by(self.key)
        self.container._registrations[self.key] = [self.registration]
        self.container._invalidate_fast_creators()
        return self.container

    def __exit__(self, exc_type: Any, exc: Any, traceback: Any) -> None:
        if self._previous_registrations:
            self.container._registrations[self.key] = self._previous_registrations
        else:
            self.container._registrations.pop(self.key, None)
        self.container._singletons.clear()
        self.container._singletons.update(self._previous_singletons)
        self.container._invalidate_fast_creators()


def _should_apply(when: bool | Callable[[], bool]) -> bool:
    return bool(when()) if callable(when) else bool(when)


class Module:
    """Reusable registration blueprint applied to one or more containers.

    Compose large graphs out of plain modules without sharing runtime state::

        db = Module()
        db.add_singleton(PgRepo, provides=[UserReader, UserWriter])

        container = Container().include(db, register_billing)
    """

    __slots__ = ("_steps", "name", "when")

    def __init__(
        self,
        name: str | None = None,
        *,
        when: bool | Callable[[], bool] = True,
    ) -> None:
        self.name = name
        self.when = when
        self._steps: list[tuple[str, tuple[Any, ...], dict[str, Any]]] = []

    def __repr__(self) -> str:
        count = len(self._steps)
        if self.name is not None:
            return f"Module({self.name!r}, {count} steps)"
        return f"Module({count} steps)"

    def _record(self, method: str, *args: Any, **kwargs: Any) -> Module:
        self._steps.append((method, args, kwargs))
        return self

    def register(
        self,
        interface: type,
        implementation: type | None = None,
        lifestyle: str = LifeStyle.TRANSIENT,
        name: str | None = None,
        *,
        provides: type | Iterable[type] | None = None,
        allow_multiple: bool = False,
    ) -> Module:
        return self._record(
            "register",
            interface,
            implementation,
            lifestyle=lifestyle,
            name=name,
            provides=provides,
            allow_multiple=allow_multiple,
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
    ) -> Module:
        return self._record(
            "register_factory",
            interface,
            factory,
            lifestyle=lifestyle,
            name=name,
            provides=provides,
            allow_multiple=allow_multiple,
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
    ) -> Module:
        return self._record(
            "add_singleton",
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
    ) -> Module:
        return self._record(
            "add_transient",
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
    ) -> Module:
        return self._record(
            "add_scoped",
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
    ) -> Module:
        return self._record(
            "add_singleton_factory",
            interface,
            factory,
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
    ) -> Module:
        return self._record(
            "add_transient_factory",
            interface,
            factory,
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
    ) -> Module:
        return self._record(
            "add_scoped_factory",
            interface,
            factory,
            name=name,
            provides=provides,
            allow_multiple=allow_multiple,
            scope=scope,
        )

    def add_instance(
        self,
        interface: type,
        instance: Any,
        name: str | None = None,
        *,
        provides: type | Iterable[type] | None = None,
        allow_multiple: bool = False,
    ) -> Module:
        return self._record(
            "add_instance",
            interface,
            instance,
            name=name,
            provides=provides,
            allow_multiple=allow_multiple,
        )

    def add_context(self, interface: type, *, allow_multiple: bool = False) -> Module:
        return self._record("add_context", interface, allow_multiple=allow_multiple)

    def scan(self, *sources: Any) -> Module:
        return self._record("scan", *sources)

    def include(
        self,
        *registrars: Module | Callable[[Any], Any],
        when: bool | Callable[[], bool] = True,
    ) -> Module:
        return self._record("include", *registrars, when=when)

    def mark_external(self, *interfaces: type | str, name: str | None = None) -> Module:
        return self._record("mark_external", *interfaces, name=name)

    def forbid_dependency(self, source: str, target: str) -> Module:
        return self._record("forbid_dependency", source, target)

    def decorate(
        self,
        interface: Any,
        decorator: Any,
        *,
        name: str | None = None,
        lifestyle: str | None = None,
    ) -> Module:
        return self._record(
            "decorate", interface, decorator, name=name, lifestyle=lifestyle
        )

    def apply(self, container: Any) -> None:
        if not _should_apply(self.when):
            return
        for method, args, kwargs in self._steps:
            getattr(container, method)(*args, **kwargs)
