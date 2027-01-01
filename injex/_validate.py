"""Static container graph validation and GraphNode extraction."""

from __future__ import annotations

import inspect
from collections.abc import Callable, Iterable
from typing import TYPE_CHECKING, Any, cast, get_args, get_origin

from .entrypoints import (
    collect_entrypoints as _collect_entrypoints,
)
from .entrypoints import (
    extract_entrypoint_dependencies as _extract_entrypoint_dependencies,
)
from .errors import ValidationError, _describe_service
from .graph import (
    ForbiddenRule,
    GraphNode,
)
from .graph import (
    find_forbidden_dependencies as _find_forbidden_dependencies,
)
from .graph import (
    find_unreachable_nodes as _find_unreachable_nodes,
)
from .planning import (
    _cached_injected_properties,
    _cached_type_hints,
    _DependencyPlan,
    _extract_lazy_factory,
    _get_parameters,
    _get_type_hints,
    _has_typevar,
    _normalize_dependency_type,
    _substitute_typevars,
)
from .registry import LifeStyle, Registration, RegistrationType

if TYPE_CHECKING:
    from .container import Container


def _substitute_dependency_plan(
    dep: _DependencyPlan, typevar_map: dict[Any, Any]
) -> _DependencyPlan:
    new_type = _substitute_typevars(dep.dependency_type, typevar_map)
    if new_type is dep.dependency_type:
        return dep
    if isinstance(new_type, str) and new_type.startswith("__injex_decorated__:"):
        new_key: tuple[type | str, str | None] | None = (new_type, None)
    else:
        new_key = (
            (new_type, dep.dependency_key[1])
            if dep.dependency_key is not None
            else None
        )
    return _DependencyPlan(
        name=dep.name,
        dependency_type=new_type,
        dependency_key=new_key,
        is_optional=dep.is_optional,
        has_default=dep.has_default,
        default=dep.default,
        inject_container=dep.inject_container,
    )


def _format_generic_alias(tp: Any) -> str | None:
    origin = get_origin(tp)
    if origin is None:
        return None
    args = get_args(tp)
    origin_name = getattr(origin, "__name__", None)
    if not origin_name or not args:
        return None
    arg_names = [getattr(arg, "__name__", str(arg)) for arg in args]
    return f"{origin_name}[{', '.join(arg_names)}]"


def get_validation_key(
    container: Container, dependency_type: Any, name: str | None = None
) -> tuple[type | str, None]:
    if isinstance(dependency_type, str):
        for registered_service, registered_name in container._registrations:
            if registered_name == name and (
                registered_service == dependency_type
                or getattr(registered_service, "__name__", None) == dependency_type
                or _format_generic_alias(registered_service) == dependency_type
            ):
                return (registered_service, None)
    return (dependency_type, None)


def validate_container(
    container: Container,
    *,
    roots: Iterable[type | str] | None = None,
    forbidden_rules: Iterable[ForbiddenRule] = (),
    entrypoints: Any = (),
) -> list[ValidationError]:
    errors: list[ValidationError] = []
    seen: set[tuple[Any, str | None, str]] = set()
    validated_clean: set[tuple[Any, int, bool, str | None]] = set()
    for key, registrations in container._registrations.items():
        for registration in registrations:
            for error in validate_registration(
                container,
                key,
                registration,
                [],
                validated_clean=validated_clean,
            ):
                # A shared dependency is reached from several roots; report
                # each distinct problem once (ignoring the path detail, so
                # the same missing binding isn't listed once per route).
                marker = (error.service, error.name, error.message)
                if marker not in seen:
                    seen.add(marker)
                    errors.append(error)

    if entrypoints is None:
        entrypoint_list: list[Any] = []
    elif isinstance(entrypoints, Iterable) and not isinstance(
        entrypoints, (str, bytes)
    ):
        entrypoint_list = list(entrypoints)
    else:
        entrypoint_list = [entrypoints]
    if entrypoint_list:
        for error in validate_entrypoints(container, *entrypoint_list):
            marker = (error.service, error.name, error.message)
            if marker not in seen:
                seen.add(marker)
                errors.append(error)

    all_rules = [*container._forbidden_rules, *forbidden_rules]
    nodes: list[GraphNode] | None = None
    if all_rules:
        nodes = build_graph_nodes(container)
        for violation in _find_forbidden_dependencies(nodes, all_rules):
            chain = " -> ".join(violation.path)
            rule = violation.rule
            message = (
                f"Forbidden dependency '{rule.source}' -> '{rule.target}': {chain}."
            )
            if rule.reason:
                message += f" ({rule.reason})"
            errors.append(
                ValidationError(
                    service=violation.path[0],
                    name=None,
                    message=message,
                    code="forbidden_dependency",
                    path=violation.path,
                )
            )

    if roots is not None:
        if nodes is None:
            nodes = build_graph_nodes(container)
        root_labels = [r if isinstance(r, str) else _describe_service(r) for r in roots]
        seen_unused: set[str] = set()
        for node in _find_unreachable_nodes(nodes, root_labels):
            if node.label in seen_unused:
                continue
            seen_unused.add(node.label)
            errors.append(
                ValidationError(
                    service=node.label,
                    name=None,
                    message=(
                        f"Registration '{node.label}' is unreachable from "
                        f"roots: {', '.join(root_labels)}."
                    ),
                    code="unused_registration",
                )
            )

    return errors


def validate_entrypoints(container: Container, *targets: Any) -> list[ValidationError]:
    errors: list[ValidationError] = []
    seen: set[tuple[Any, str | None, str]] = set()
    validated_clean: set[tuple[Any, int, bool, str | None]] = set()
    for target in targets:
        for label, func in _collect_entrypoints(target):
            source_key: tuple[type | str, str | None] = (label, None)
            path: list[tuple[type | str, str | None]] = [source_key]
            for (
                param_name,
                dep_type,
                has_default,
            ) in _extract_entrypoint_dependencies(func):
                if dep_type == inspect.Parameter.empty:
                    err = ValidationError(
                        label,
                        None,
                        f"Missing type annotation for dependency '{param_name}'.",
                        code="missing_annotation",
                        path=(label,),
                    )
                    marker = (err.service, err.name, err.message)
                    if marker not in seen:
                        seen.add(marker)
                        errors.append(err)
                    continue
                for error in validate_dependency(
                    container,
                    dep_type,
                    source_key,
                    path,
                    param_name,
                    has_default=has_default,
                    validated_clean=validated_clean,
                ):
                    marker = (error.service, error.name, error.message)
                    if marker not in seen:
                        seen.add(marker)
                        errors.append(error)
    return errors


def build_graph_nodes(container: Container) -> list[GraphNode]:
    nodes: list[GraphNode] = []
    for (interface, name), registrations in container._registrations.items():
        for registration in registrations:
            label = _describe_service(interface)
            if name is not None:
                label += f" named '{name}'"

            if (
                registration.kind == RegistrationType.SERVICE
                and registration.implementation is not None
            ):
                service_plan = container._get_service_plan(registration)
                plan_deps = (
                    *service_plan.dependencies,
                    *service_plan.property_dependencies,
                )
                module_name = getattr(registration.implementation, "__module__", "")
            elif (
                registration.kind == RegistrationType.FACTORY
                and registration.factory is not None
            ):
                plan_deps = container._get_factory_plan(registration).dependencies
                module_name = getattr(registration.factory, "__module__", "")
            elif (
                registration.kind == RegistrationType.INSTANCE
                and registration.instance is not None
            ):
                plan_deps = ()
                module_name = getattr(type(registration.instance), "__module__", "")
            else:
                plan_deps = ()
                module_name = getattr(interface, "__module__", "")

            deps: list[tuple[str, bool, bool]] = []
            for dep in plan_deps:
                if registration.typevar_map:
                    dep = _substitute_dependency_plan(dep, registration.typevar_map)
                if (
                    dep.inject_container
                    or dep.dependency_type is inspect.Parameter.empty
                ):
                    continue
                dep_name = dep.dependency_key[1] if dep.dependency_key else None
                base_key = get_validation_key(container, dep.dependency_type, dep_name)
                registered = (base_key[0], dep_name) in container._registrations
                dep_target: Any = base_key[0] if registered else dep.dependency_type
                if not registered:
                    collection_key = container._resolve_collection_key(
                        dep.dependency_type, dep_name
                    )
                    if collection_key is not None:
                        registered = True
                        dep_target = collection_key[0]
                dep_label = _describe_service(dep_target)
                if dep_name is not None:
                    dep_label += f" named '{dep_name}'"
                deps.append((dep_label, registered, dep.is_optional or dep.has_default))

            if registration.kind == RegistrationType.INSTANCE:
                kind = "instance"
            elif registration.kind == RegistrationType.CONTEXT:
                kind = "context"
            elif (
                registration.lifestyle == LifeStyle.SCOPED
                and registration.scope is not None
            ):
                kind = f"scoped:{registration.scope}"
            else:
                kind = registration.lifestyle
            nodes.append(
                GraphNode(
                    label=label,
                    kind=kind,
                    deps=tuple(deps),
                    module=module_name,
                    is_async=registration.is_async,
                    is_resource=registration.is_resource,
                )
            )
    return nodes


def validate_registration(
    container: Container,
    key: tuple[type | str, str | None],
    registration: Registration,
    path: list[tuple[type | str, str | None]],
    singleton_owner: tuple[type | str, str | None] | None = None,
    scope_owner: tuple[tuple[type | str, str | None], str] | None = None,
    validated_clean: set[tuple[Any, int, bool, str | None]] | None = None,
) -> list[ValidationError]:
    if singleton_owner is not None:
        captive_kind: str | None = None
        if registration.kind == RegistrationType.CONTEXT:
            captive_kind = "context"
        elif registration.lifestyle == LifeStyle.SCOPED:
            captive_kind = (
                f"scoped ('{registration.scope}')"
                if registration.scope is not None
                else "scoped"
            )
        elif (
            registration.is_sync_resource or registration.is_resource
        ) and registration.lifestyle != LifeStyle.SINGLETON:
            captive_kind = f"{registration.lifestyle} resource"
        if captive_kind is not None:
            owner_name = _describe_service(singleton_owner[0])
            dep_name = _describe_service(key[0])
            if key[1] is not None:
                dep_name += f" named '{key[1]}'"
            chain_items = tuple(_describe_service(item[0]) for item in (*path, key))
            chain = " -> ".join(chain_items)
            return [
                ValidationError(
                    singleton_owner[0],
                    singleton_owner[1],
                    f"Singleton {owner_name} depends on {captive_kind} "
                    f"dependency {dep_name}.",
                    detail=(
                        f" Resolution path: {chain}. Register {owner_name} "
                        "as scoped or transient, or pass per-scope data to "
                        "its methods."
                    ),
                    code="captive_dependency",
                    path=chain_items,
                )
            ]

    if (
        scope_owner is not None
        and container._scope_rank
        and registration.lifestyle == LifeStyle.SCOPED
        and registration.scope is not None
    ):
        owner_key, owner_scope = scope_owner
        owner_rank = container._scope_rank.get(owner_scope)
        dep_rank = container._scope_rank.get(registration.scope)
        if owner_rank is not None and dep_rank is not None and dep_rank > owner_rank:
            owner_name = _describe_service(owner_key[0])
            dep_name = _describe_service(key[0])
            if key[1] is not None:
                dep_name += f" named '{key[1]}'"
            chain_items = tuple(_describe_service(item[0]) for item in (*path, key))
            chain = " -> ".join(chain_items)
            return [
                ValidationError(
                    owner_key[0],
                    owner_key[1],
                    f"Scoped service {owner_name} (scope '{owner_scope}') "
                    f"depends on narrower scoped dependency {dep_name} "
                    f"(scope '{registration.scope}').",
                    detail=(
                        f" Resolution path: {chain}. Register {owner_name} "
                        f"in scope '{registration.scope}' or as transient."
                    ),
                    code="captive_dependency",
                    path=chain_items,
                )
            ]

    # Instances are already built; context values are supplied per-scope by
    # the caller. Both are leaves with nothing to validate.
    if registration.kind in (RegistrationType.INSTANCE, RegistrationType.CONTEXT):
        return []

    if key in path:
        cycle = [*path, key]
        cycle_items = tuple(_describe_service(item[0]) for item in cycle)
        return [
            ValidationError(
                key[0],
                key[1],
                "Cyclic dependency detected: " + " -> ".join(cycle_items) + ".",
                code="cyclic_dependency",
                path=cycle_items,
            )
        ]

    next_singleton_owner = (
        key if registration.lifestyle == LifeStyle.SINGLETON else singleton_owner
    )
    if registration.lifestyle == LifeStyle.SCOPED and registration.scope is not None:
        next_scope_owner: tuple[tuple[type | str, str | None], str] | None = (
            key,
            registration.scope,
        )
    else:
        next_scope_owner = scope_owner
    clean_key = (
        key,
        id(registration),
        next_singleton_owner is not None,
        next_scope_owner[1] if next_scope_owner is not None else None,
    )
    if validated_clean is not None and clean_key in validated_clean:
        return []

    if registration.kind == RegistrationType.SERVICE:
        if registration.implementation is None:
            return [
                ValidationError(
                    key[0],
                    key[1],
                    "Service registration has no implementation.",
                    code="invalid_registration",
                    path=tuple(_describe_service(item[0]) for item in (*path, key)),
                )
            ]
        errors = validate_class(
            container,
            registration.implementation,
            key,
            [*path, key],
            singleton_owner=next_singleton_owner,
            scope_owner=next_scope_owner,
            typevar_map=registration.typevar_map,
            validated_clean=validated_clean,
        )
        if not errors and validated_clean is not None:
            validated_clean.add(clean_key)
        return errors

    if registration.kind == RegistrationType.FACTORY:
        if registration.factory is None:
            return [
                ValidationError(
                    key[0],
                    key[1],
                    "Factory registration is empty.",
                    code="invalid_registration",
                    path=tuple(_describe_service(item[0]) for item in (*path, key)),
                )
            ]
        errors = validate_callable(
            container,
            registration.factory,
            key,
            [*path, key],
            singleton_owner=next_singleton_owner,
            scope_owner=next_scope_owner,
            typevar_map=registration.typevar_map,
            validated_clean=validated_clean,
        )
        if not errors and validated_clean is not None:
            validated_clean.add(clean_key)
        return errors

    return [
        ValidationError(
            key[0],
            key[1],
            "Registration kind is not supported.",
            code="invalid_registration",
            path=tuple(_describe_service(item[0]) for item in (*path, key)),
        )
    ]


def validate_class(
    container: Container,
    cls: type,
    source_key: tuple[type | str, str | None],
    path: list[tuple[type | str, str | None]],
    singleton_owner: tuple[type | str, str | None] | None = None,
    scope_owner: tuple[tuple[type | str, str | None], str] | None = None,
    typevar_map: dict[Any, Any] | None = None,
    validated_clean: set[tuple[Any, int, bool, str | None]] | None = None,
) -> list[ValidationError]:
    errors: list[ValidationError] = []
    constructor = cls.__init__  # type: ignore[misc]
    if constructor is not object.__init__:
        errors.extend(
            validate_callable(
                container,
                constructor,
                source_key,
                path,
                skip_self=True,
                singleton_owner=singleton_owner,
                scope_owner=scope_owner,
                typevar_map=typevar_map,
                validated_clean=validated_clean,
            )
        )

    for name, attr in _cached_injected_properties(cast(Any, cls)):
        try:
            type_hints = _cached_type_hints(attr)
        except Exception as exc:
            errors.append(
                ValidationError(
                    source_key[0],
                    source_key[1],
                    f"Cannot read type hints for injected property '{name}': {exc}",
                    code="missing_annotation",
                    path=tuple(_describe_service(item[0]) for item in path),
                )
            )
            continue
        dependency_type = type_hints.get("return")
        if dependency_type is None:
            errors.append(
                ValidationError(
                    source_key[0],
                    source_key[1],
                    f"Injected property '{name}' has no return type annotation.",
                    code="missing_annotation",
                    path=tuple(_describe_service(item[0]) for item in path),
                )
            )
            continue
        if typevar_map:
            dependency_type = _substitute_typevars(dependency_type, typevar_map)
        if _has_typevar(dependency_type):
            continue
        errors.extend(
            validate_dependency(
                container,
                dependency_type,
                source_key,
                path,
                name,
                singleton_owner=singleton_owner,
                scope_owner=scope_owner,
                validated_clean=validated_clean,
            )
        )
    return errors


def validate_callable(
    container: Container,
    func: Callable[..., Any],
    source_key: tuple[type | str, str | None],
    path: list[tuple[type | str, str | None]],
    skip_self: bool = False,
    singleton_owner: tuple[type | str, str | None] | None = None,
    scope_owner: tuple[tuple[type | str, str | None], str] | None = None,
    typevar_map: dict[Any, Any] | None = None,
    validated_clean: set[tuple[Any, int, bool, str | None]] | None = None,
) -> list[ValidationError]:
    errors: list[ValidationError] = []
    try:
        parameters = _get_parameters(func)
    except Exception as exc:
        return [
            ValidationError(
                source_key[0],
                source_key[1],
                f"Cannot inspect dependencies: {exc}",
                code="invalid_registration",
                path=tuple(_describe_service(item[0]) for item in path),
            )
        ]
    try:
        type_hints = _get_type_hints(func)
    except Exception:
        type_hints = {}

    for name, param in parameters:
        if skip_self and name == "self":
            continue
        if param.annotation == inspect.Parameter.empty and name not in type_hints:
            if name == "container":
                continue
            errors.append(
                ValidationError(
                    source_key[0],
                    source_key[1],
                    f"Missing type annotation for dependency '{name}'.",
                    code="missing_annotation",
                    path=tuple(_describe_service(item[0]) for item in path),
                )
            )
            continue
        dependency_type = type_hints.get(name, param.annotation)
        if isinstance(param.annotation, str):
            raw_dependency_key = get_validation_key(container, param.annotation)
            if raw_dependency_key in container._registrations and (
                isinstance(dependency_type, str)
                or (
                    not (typevar_map and dependency_type in typevar_map)
                    and (dependency_type, None) not in container._registrations
                )
            ):
                dependency_type = raw_dependency_key[0]
        if typevar_map:
            dependency_type = _substitute_typevars(dependency_type, typevar_map)
        if _has_typevar(dependency_type):
            continue
        errors.extend(
            validate_dependency(
                container,
                dependency_type,
                source_key,
                path,
                name,
                has_default=param.default != inspect.Parameter.empty,
                singleton_owner=singleton_owner,
                scope_owner=scope_owner,
                validated_clean=validated_clean,
            )
        )
    return errors


def validate_dependency(
    container: Container,
    dependency_type: Any,
    source_key: tuple[type | str, str | None],
    path: list[tuple[type | str, str | None]],
    dependency_name: str,
    has_default: bool = False,
    singleton_owner: tuple[type | str, str | None] | None = None,
    scope_owner: tuple[tuple[type | str, str | None], str] | None = None,
    validated_clean: set[tuple[Any, int, bool, str | None]] | None = None,
) -> list[ValidationError]:
    dependency_type, is_optional, dep_name = _normalize_dependency_type(dependency_type)

    base_key = get_validation_key(container, dependency_type, dep_name)
    dependency_key = (base_key[0], dep_name)
    registrations = container._lookup_registrations(dependency_key) or []
    if not registrations:
        collection_key = container._resolve_collection_key(dependency_type, dep_name)
        if collection_key is not None:
            dependency_key = collection_key
            registrations = container._registrations.get(collection_key, [])
    if not registrations:
        lazy = _extract_lazy_factory(dependency_type)
        if lazy is not None:
            target_type, _is_async = lazy
            return validate_dependency(
                container,
                target_type,
                source_key,
                path,
                dependency_name,
                has_default=has_default or is_optional,
                singleton_owner=singleton_owner,
                scope_owner=scope_owner,
                validated_clean=validated_clean,
            )
    if not registrations:
        if is_optional or has_default:
            return []
        described = _describe_service(dependency_type)
        if dep_name is not None:
            described += f" named '{dep_name}'"
        trail = container._describe_path(path, dependency_name)
        hint = container._nearest_registration_hint(dependency_type)
        return [
            ValidationError(
                source_key[0],
                source_key[1],
                f"Dependency '{dependency_name}' is not registered: {described}.",
                detail=f"{trail}{hint}",
                code="missing_dependency",
                path=tuple(_describe_service(item[0]) for item in path),
            )
        ]

    errors: list[ValidationError] = []
    for registration in registrations:
        errors.extend(
            validate_registration(
                container,
                dependency_key,
                registration,
                path,
                singleton_owner=singleton_owner,
                scope_owner=scope_owner,
                validated_clean=validated_clean,
            )
        )
    return errors
