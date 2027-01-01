from dataclasses import dataclass
from typing import Any, get_args, get_origin


class DIException(Exception):
    """Base exception class for dependency injection errors."""


class ServiceNotRegisteredException(DIException):
    def __init__(
        self, interface_description: str, required_by: str | None = None
    ) -> None:
        message = f"Service for interface '{interface_description}' is not registered."
        if required_by is not None:
            message += f" It is required by {required_by}."
        super().__init__(message)


class DuplicateRegistrationException(DIException):
    def __init__(self, interface: type | str, name: str | None = None) -> None:
        desc = _describe_service(interface)
        if name is not None:
            desc += f" named '{name}'"
        super().__init__(
            f"Service for interface '{desc}' is already registered. "
            "Pass allow_multiple=True for multi-bindings or use container.override()."
        )


class CyclicDependencyException(DIException):
    def __init__(self, cls: type | str):
        super().__init__(f"Cyclic dependency detected: {_describe_service(cls)}.")


class MissingTypeAnnotationException(DIException):
    # `owner` is the class or function that declared the parameter.
    def __init__(self, param_name: str, owner: Any):
        super().__init__(
            f"Missing type annotation for parameter '{param_name}' "
            f"in '{getattr(owner, '__name__', owner)}'."
        )


class ContextValueMissingException(DIException):
    def __init__(self, interface_description: str, required_by: str | None = None):
        message = (
            f"No context value for '{interface_description}' in the current scope. "
            "Provide it via create_scope(context={...}) or ascope(context={...})."
        )
        if required_by is not None:
            message += f" It is required by {required_by}."
        super().__init__(message)


class InvalidLifestyleException(DIException):
    def __init__(self, lifestyle: str):
        super().__init__(
            f"Invalid lifestyle '{lifestyle}'. "
            "Valid options are 'transient', 'singleton', or 'scoped'."
        )


class ScopeMismatchException(DIException):
    def __init__(
        self,
        interface: type | str,
        required_scope: str,
        current_scope: str | None = None,
    ) -> None:
        desc = _describe_service(interface)
        current = f"'{current_scope}'" if current_scope is not None else "<default>"
        super().__init__(
            f"Cannot resolve '{desc}': requires active scope '{required_scope}' "
            f"(current scope: {current}). Enter it with "
            f"scope(name='{required_scope}') or ascope(name='{required_scope}')."
        )


class AsyncResolutionRequiredException(DIException):
    def __init__(self, factory: object):
        name = getattr(factory, "__name__", repr(factory))
        super().__init__(
            f"'{name}' is an async factory or resource and cannot be resolved "
            "synchronously. Use 'await container.aresolve(...)' or "
            "'async with container.ascope() as scope: await scope.aresolve(...)'."
        )


class PropertyInjectionException(DIException):
    def __init__(self, cls: type, name: str):
        super().__init__(
            f"Cannot inject property '{name}' on '{getattr(cls, '__name__', cls)}': "
            "the type uses __slots__ or is a frozen dataclass, so attributes "
            "cannot be set after construction. Use constructor injection for "
            "this dependency instead."
        )


@dataclass(frozen=True)
class ValidationError:
    service: type | str
    name: str | None
    message: str
    # Extra context (resolution path, suggestions) rendered after the message
    # but excluded from de-duplication, so the same problem reached by several
    # paths is reported once.
    detail: str = ""
    code: str = "validation_error"
    path: tuple[str, ...] = ()

    @property
    def hint(self) -> str:
        """Actionable fix suggestion for common validation error codes."""
        owner = _describe_service(self.service)
        if self.code == "captive_dependency":
            return (
                f"Register {owner} as scoped or transient, "
                "or pass per-scope data to its methods."
            )
        if self.code == "missing_dependency":
            return (
                "Register the missing type with add_singleton/add_scoped/"
                "add_transient/add_context, or mark the parameter Optional."
            )
        if self.code == "cyclic_dependency":
            return (
                "Break the cycle with a Protocol, extract shared logic into a "
                "third service, or inject a lazy Callable[[], T]."
            )
        if self.code == "missing_annotation":
            return (
                "Add a concrete type annotation to the parameter or provide a "
                "default value."
            )
        if self.code == "forbidden_dependency":
            return (
                "Invert the dependency behind a Protocol in the allowed layer "
                "or update forbid_dependency() rules."
            )
        if self.code == "unused_registration":
            return (
                "Remove the unused registration or pass roots=[...] that "
                "include its consumers."
            )
        if self.code == "invalid_registration":
            return (
                "Ensure the registered implementation or factory has a valid, "
                "inspectable signature."
            )
        return ""

    def __str__(self) -> str:
        service = _describe_service(self.service)
        if self.name is not None:
            service += f" named '{self.name}'"
        return f"{service}: {self.message}{self.detail}"


class ContainerValidationException(DIException):
    def __init__(self, errors: list[ValidationError]):
        self.errors = errors
        lines: list[str] = []
        for error in errors:
            lines.append(f"- {error}")
            if error.path:
                lines.append(f"  Path: {' -> '.join(error.path)}")
            hint = error.hint
            if hint:
                lines.append(f"  Hint: {hint}")
        details = "\n".join(lines)
        super().__init__(
            f"Container validation failed with {len(errors)} error(s):\n{details}"
        )


class UnmockedDependencyException(DIException):
    def __init__(self, interface: type | str, name: str | None = None) -> None:
        desc = _describe_service(interface)
        if name is not None:
            desc += f" named '{name}'"
        super().__init__(
            f"Unmocked external dependency '{desc}' was resolved inside an isolated "
            "test context. Override it explicitly via isolated(..., overrides={...}) "
            "or container.override(...)."
        )


def _describe_service(service: type | str) -> str:
    if isinstance(service, str):
        if service.startswith("__injex_decorated__:"):
            rest = service[len("__injex_decorated__:") :]
            base, sep, idx = rest.rpartition("#")
            if sep and base:
                return f"{base} (inner #{idx})"
            return rest
        return service
    origin = get_origin(service)
    if origin is not None:
        args = get_args(service)
        origin_name = getattr(origin, "__name__", None)
        if origin_name and args:
            arg_names = [_describe_service(arg) for arg in args]
            return f"{origin_name}[{', '.join(arg_names)}]"
    return getattr(service, "__name__", str(service))
