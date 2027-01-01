"""Sync and async resolution scopes and resilient LIFO teardown stacks."""

from __future__ import annotations

import builtins
from typing import TYPE_CHECKING, Any, TypeVar, overload

if TYPE_CHECKING:
    from .container import Container

T = TypeVar("T")


def _raise_teardown_errors(errors: list[BaseException]) -> None:
    if not errors:
        return
    if len(errors) == 1:
        raise errors[0]
    exc_group_cls: Any = getattr(builtins, "ExceptionGroup", None)
    base_exc_group_cls: Any = getattr(builtins, "BaseExceptionGroup", None)
    if exc_group_cls is not None and all(isinstance(err, Exception) for err in errors):
        raise exc_group_cls("Multiple errors during resource teardown", errors)
    if base_exc_group_cls is not None:
        raise base_exc_group_cls("Multiple errors during resource teardown", errors)
    raise errors[-1] from errors[0]


def _exit_sync_generator(
    gen: Any,
    cur_type: Any,
    cur_exc: Any,
    errors: list[BaseException],
) -> tuple[bool, Any, Any]:
    """Finalize a sync generator resource with contextmanager semantics."""
    if cur_type is None:
        try:
            next(gen)
        except StopIteration:
            return False, None, None
        except BaseException as err:
            errors.append(err)
            return False, None, None
        errors.append(RuntimeError("generator didn't stop"))
        return False, None, None

    exc = cur_type() if cur_exc is None else cur_exc
    try:
        gen.throw(exc)
    except StopIteration as stop:
        if stop is not exc:
            return True, None, None
        return False, cur_type, cur_exc
    except RuntimeError as rerr:
        if rerr is exc or (cur_type is StopIteration and rerr.__cause__ is exc):
            return False, cur_type, cur_exc
        errors.append(rerr)
        return False, cur_type, cur_exc
    except BaseException as err:
        if err is not exc:
            errors.append(err)
        return False, cur_type, cur_exc
    errors.append(RuntimeError("generator didn't stop after throw()"))
    return False, cur_type, cur_exc


async def _aexit_async_generator(
    agen: Any,
    cur_type: Any,
    cur_exc: Any,
    errors: list[BaseException],
) -> tuple[bool, Any, Any]:
    """Finalize an async generator resource with asynccontextmanager semantics."""
    if cur_type is None:
        try:
            await agen.__anext__()
        except StopAsyncIteration:
            return False, None, None
        except BaseException as err:
            errors.append(err)
            return False, None, None
        errors.append(RuntimeError("generator didn't stop"))
        return False, None, None

    exc = cur_type() if cur_exc is None else cur_exc
    try:
        await agen.athrow(exc)
    except StopAsyncIteration as stop:
        if stop is not exc:
            return True, None, None
        return False, cur_type, cur_exc
    except RuntimeError as rerr:
        if rerr is exc or (
            cur_type in (StopIteration, StopAsyncIteration) and rerr.__cause__ is exc
        ):
            return False, cur_type, cur_exc
        errors.append(rerr)
        return False, cur_type, cur_exc
    except BaseException as err:
        if err is not exc:
            errors.append(err)
        return False, cur_type, cur_exc
    errors.append(RuntimeError("generator didn't stop after athrow()"))
    return False, cur_type, cur_exc


class _ResilientSyncStack:
    """LIFO sync context stack that finalizes every resource even if one raises."""

    __slots__ = ("_entries",)

    def __init__(self) -> None:
        self._entries: list[tuple[bool, Any]] = []

    def enter_context(self, cm: Any) -> Any:
        result = cm.__enter__()
        self._entries.append((False, cm))
        return result

    def enter_generator(self, gen: Any) -> Any:
        try:
            result = next(gen)
        except StopIteration:
            raise RuntimeError("generator didn't yield") from None
        self._entries.append((True, gen))
        return result

    def _exit_collecting(
        self, exc_type: Any, exc: Any, traceback: Any
    ) -> tuple[bool, list[BaseException]]:
        errors: list[BaseException] = []
        suppressed = False
        cur_type, cur_exc, cur_tb = exc_type, exc, traceback
        while self._entries:
            is_gen, item = self._entries.pop()
            if is_gen:
                did_suppress, cur_type, cur_exc = _exit_sync_generator(
                    item, cur_type, cur_exc, errors
                )
                if did_suppress:
                    suppressed = True
                    cur_tb = None
            else:
                try:
                    if item.__exit__(cur_type, cur_exc, cur_tb):
                        suppressed = True
                        cur_type = cur_exc = cur_tb = None
                except BaseException as err:
                    errors.append(err)
        return suppressed, errors

    def __exit__(self, exc_type: Any, exc: Any, traceback: Any) -> bool | None:
        suppressed, errors = self._exit_collecting(exc_type, exc, traceback)
        _raise_teardown_errors(errors)
        return suppressed or None

    def close(self) -> None:
        self.__exit__(None, None, None)


class _ResilientAsyncStack:
    """LIFO async/sync stack that finalizes every resource even if one raises."""

    __slots__ = ("_entries",)

    def __init__(self) -> None:
        # Entry kind: 0 = sync cm, 1 = async cm, 2 = sync gen, 3 = async gen
        self._entries: list[tuple[int, Any]] = []

    def enter_context(self, cm: Any) -> Any:
        result = cm.__enter__()
        self._entries.append((0, cm))
        return result

    async def enter_async_context(self, cm: Any) -> Any:
        result = await cm.__aenter__()
        self._entries.append((1, cm))
        return result

    def enter_generator(self, gen: Any) -> Any:
        try:
            result = next(gen)
        except StopIteration:
            raise RuntimeError("generator didn't yield") from None
        self._entries.append((2, gen))
        return result

    async def enter_async_generator(self, agen: Any) -> Any:
        try:
            result = await agen.__anext__()
        except StopAsyncIteration:
            raise RuntimeError("generator didn't yield") from None
        self._entries.append((3, agen))
        return result

    async def _aexit_collecting(
        self, exc_type: Any, exc: Any, traceback: Any
    ) -> tuple[bool, list[BaseException]]:
        errors: list[BaseException] = []
        suppressed = False
        cur_type, cur_exc, cur_tb = exc_type, exc, traceback
        while self._entries:
            kind, item = self._entries.pop()
            if kind == 3:
                did_suppress, cur_type, cur_exc = await _aexit_async_generator(
                    item, cur_type, cur_exc, errors
                )
                if did_suppress:
                    suppressed = True
                    cur_tb = None
            elif kind == 2:
                did_suppress, cur_type, cur_exc = _exit_sync_generator(
                    item, cur_type, cur_exc, errors
                )
                if did_suppress:
                    suppressed = True
                    cur_tb = None
            else:
                try:
                    if kind == 1:
                        did_suppress = await item.__aexit__(cur_type, cur_exc, cur_tb)
                    else:
                        did_suppress = item.__exit__(cur_type, cur_exc, cur_tb)
                    if did_suppress:
                        suppressed = True
                        cur_type = cur_exc = cur_tb = None
                except BaseException as err:
                    errors.append(err)
        return suppressed, errors

    async def __aexit__(self, exc_type: Any, exc: Any, traceback: Any) -> bool | None:
        suppressed, errors = await self._aexit_collecting(exc_type, exc, traceback)
        _raise_teardown_errors(errors)
        return suppressed or None

    async def aclose(self) -> None:
        await self.__aexit__(None, None, None)


class Scope:
    __slots__ = (
        "_async_stack",
        "_context",
        "_name",
        "_parent",
        "_scoped_instances",
        "_stack",
        "container",
    )

    def __init__(
        self,
        container: Container,
        context: dict[Any, Any] | None = None,
        *,
        name: str | None = None,
        parent: Scope | None = None,
    ):
        self.container = container
        self._scoped_instances: dict[Any, Any] = {}
        # Per-scope values supplied by the caller (e.g. the request), read by
        # dependencies registered with add_context().
        self._context: dict[Any, Any] = context or {}
        self._name: str | None = name
        self._parent: Scope | None = parent
        # Created lazily so a scope that opens no resources (the common request
        # scope) pays nothing for the teardown stacks.
        self._stack: _ResilientSyncStack | None = None
        self._async_stack: _ResilientAsyncStack | None = None

    @property
    def name(self) -> str | None:
        return self._name

    def _resolve_target_scope(self, required_scope: str | None) -> Scope | None:
        if required_scope is None:
            cur: Scope | None = self
            while cur is not None:
                if cur._name is None:
                    return cur
                cur = cur._parent
            return self
        cur = self
        while cur is not None:
            if cur._name == required_scope:
                return cur
            cur = cur._parent
        return None

    def __enter__(self) -> Scope:
        return self

    def __exit__(self, exc_type: Any, exc: Any, traceback: Any) -> bool | None:
        # Finalize sync resources (LIFO) with exception context, then drop
        # per-scope instances.
        try:
            if self._stack is not None:
                return self._stack.__exit__(exc_type, exc, traceback)
            return None
        finally:
            self._scoped_instances.clear()

    async def __aenter__(self) -> Scope:
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, traceback: Any) -> bool | None:
        try:
            suppressed = False
            errors: list[BaseException] = []
            if self._async_stack is not None:
                (
                    async_suppressed,
                    async_errors,
                ) = await self._async_stack._aexit_collecting(exc_type, exc, traceback)
                suppressed = suppressed or async_suppressed
                errors.extend(async_errors)
            if self._stack is not None:
                sync_suppressed, sync_errors = self._stack._exit_collecting(
                    exc_type, exc, traceback
                )
                suppressed = suppressed or sync_suppressed
                errors.extend(sync_errors)
            _raise_teardown_errors(errors)
            return suppressed or None
        finally:
            self._scoped_instances.clear()

    def _ensure_stack(self) -> _ResilientSyncStack:
        if self._stack is None:
            self._stack = _ResilientSyncStack()
        return self._stack

    def _ensure_async_stack(self) -> _ResilientAsyncStack:
        if self._async_stack is None:
            self._async_stack = _ResilientAsyncStack()
        return self._async_stack

    def scope(
        self, context: dict[Any, Any] | None = None, *, name: str | None = None
    ) -> Scope:
        """Open a nested child scope inheriting this scope's context values.

        Values in ``context`` override parent keys for the child scope without
        mutating the parent. Scoped services and resources in the child are
        isolated and finalized when the child exits. Pass ``name=...`` to enter
        a named scope level (e.g. ``scope(name="action")``).
        """
        self.container._validate_scope_nesting(self, name)
        merged = {**self._context, **context} if context else dict(self._context)
        return Scope(self.container, merged, name=name, parent=self)

    def create_scope(
        self, context: dict[Any, Any] | None = None, *, name: str | None = None
    ) -> Scope:
        """Alias for :meth:`scope`."""
        return self.scope(context, name=name)

    def ascope(
        self, context: dict[Any, Any] | None = None, *, name: str | None = None
    ) -> AsyncScope:
        """Open a nested async child scope inheriting this scope's context."""
        self.container._validate_scope_nesting(self, name)
        merged = {**self._context, **context} if context else dict(self._context)
        return AsyncScope(self.container, merged, name=name, parent=self)

    @overload
    def resolve(self, interface: type[T], name: str | None = None) -> T: ...
    @overload
    def resolve(self, interface: str, name: str | None = None) -> Any: ...
    def resolve(self, interface: type | str, name: str | None = None) -> Any:
        """Resolve one service from this scope."""
        container = self.container
        if name is None:
            # A noscope creator only exists for graphs with no scoped services,
            # so it is safe to use inside a scope too (nothing is per-scope).
            try:
                creator = container._noscope_creators[interface]
            except KeyError:
                creator = container._prime_noscope_creator(interface)
            if creator is not None:
                return creator(None)
            # Graph needs a scope: run the compiled scope-aware creator with this
            # scope (scoped instances cache in it) instead of the interpreted walk.
            if self._name is None and not container._has_named_scopes:
                try:
                    scope_creator = container._scope_creators[interface]
                except KeyError:
                    scope_creator = container._prime_scope_creator(interface)
                if scope_creator is not None:
                    return scope_creator(self)
        return container._resolve_one(interface, self, name)

    @overload
    def resolve_all(self, interface: type[T], name: str | None = None) -> list[T]: ...
    @overload
    def resolve_all(self, interface: str, name: str | None = None) -> list[Any]: ...
    def resolve_all(self, interface: type | str, name: str | None = None) -> list[Any]:
        """Resolve all unnamed implementations registered for a type."""
        return self.container._resolve_in_scope(interface, self, name)

    @overload
    async def aresolve(self, interface: type[T], name: str | None = None) -> T: ...
    @overload
    async def aresolve(self, interface: str, name: str | None = None) -> Any: ...
    async def aresolve(self, interface: type | str, name: str | None = None) -> Any:
        """Resolve one service asynchronously from this scope."""
        container = self.container
        if name is None:
            try:
                creator = container._noscope_creators[interface]
            except KeyError:
                creator = container._prime_noscope_creator(interface)
            if creator is not None:
                return creator(None)
        if self._name is None and not container._has_named_scopes:
            acreator = container._get_async_creator(interface, name)
            if acreator is not None:
                return await acreator[0](self)
        return await container._aresolve_one(interface, self, name, set())  # type: ignore[arg-type]

    @overload
    async def aresolve_all(
        self, interface: type[T], name: str | None = None
    ) -> list[T]: ...
    @overload
    async def aresolve_all(
        self, interface: str, name: str | None = None
    ) -> list[Any]: ...
    async def aresolve_all(
        self, interface: type | str, name: str | None = None
    ) -> list[Any]:
        """Resolve all implementations registered for a type asynchronously."""
        return await self.container._aresolve_all(interface, self, name, set())  # type: ignore[arg-type]


class AsyncScope:
    """Async resolution scope. Async resources opened inside it are finalized
    (LIFO) when the scope exits."""

    __slots__ = (
        "_context",
        "_name",
        "_parent",
        "_scoped_instances",
        "_stack",
        "container",
    )

    def __init__(
        self,
        container: Container,
        context: dict[Any, Any] | None = None,
        *,
        name: str | None = None,
        parent: Scope | AsyncScope | None = None,
    ):
        self.container = container
        self._scoped_instances: dict[Any, Any] = {}
        self._context: dict[Any, Any] = context or {}
        self._name: str | None = name
        self._parent: Scope | AsyncScope | None = parent
        # Created lazily: a scope that opens no async resources pays nothing.
        self._stack: _ResilientAsyncStack | None = None

    @property
    def name(self) -> str | None:
        return self._name

    def _resolve_target_scope(
        self, required_scope: str | None
    ) -> Scope | AsyncScope | None:
        if required_scope is None:
            cur: Scope | AsyncScope | None = self
            while cur is not None:
                if cur._name is None:
                    return cur
                cur = cur._parent
            return self
        cur = self
        while cur is not None:
            if cur._name == required_scope:
                return cur
            cur = cur._parent
        return None

    async def __aenter__(self) -> AsyncScope:
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, traceback: Any) -> bool | None:
        try:
            if self._stack is not None:
                return await self._stack.__aexit__(exc_type, exc, traceback)
            return None
        finally:
            self._scoped_instances.clear()

    def _ensure_stack(self) -> _ResilientAsyncStack:
        if self._stack is None:
            self._stack = _ResilientAsyncStack()
        return self._stack

    def _ensure_async_stack(self) -> _ResilientAsyncStack:
        return self._ensure_stack()

    def ascope(
        self, context: dict[Any, Any] | None = None, *, name: str | None = None
    ) -> AsyncScope:
        """Open a nested async child scope inheriting this scope's context.

        Values in ``context`` override parent keys for the child scope without
        mutating the parent. Scoped services and async resources in the child
        are isolated and finalized when the child exits. Pass ``name=...`` to
        enter a named scope level (e.g. ``ascope(name="action")``).
        """
        self.container._validate_scope_nesting(self, name)
        merged = {**self._context, **context} if context else dict(self._context)
        return AsyncScope(self.container, merged, name=name, parent=self)

    def scope(
        self, context: dict[Any, Any] | None = None, *, name: str | None = None
    ) -> AsyncScope:
        """Alias for :meth:`ascope`."""
        return self.ascope(context, name=name)

    @overload
    async def aresolve(self, interface: type[T], name: str | None = None) -> T: ...
    @overload
    async def aresolve(self, interface: str, name: str | None = None) -> Any: ...
    async def aresolve(self, interface: type | str, name: str | None = None) -> Any:
        """Resolve one service from this async scope (awaits async factories)."""
        container = self.container
        if name is None:
            # A compiled noscope creator only exists for a graph with no
            # factories at all (see _build_fast_creator), so it can contain no
            # async work — resolve it directly and skip the coroutine walk.
            try:
                creator = container._noscope_creators[interface]
            except KeyError:
                creator = container._prime_noscope_creator(interface)
            if creator is not None:
                return creator(None)
        if self._name is None and not container._has_named_scopes:
            acreator = container._get_async_creator(interface, name)
            if acreator is not None:
                return await acreator[0](self)
        return await container._aresolve_one(interface, self, name, set())

    @overload
    async def aresolve_all(
        self, interface: type[T], name: str | None = None
    ) -> list[T]: ...
    @overload
    async def aresolve_all(
        self, interface: str, name: str | None = None
    ) -> list[Any]: ...
    async def aresolve_all(
        self, interface: type | str, name: str | None = None
    ) -> list[Any]:
        """Resolve all implementations registered for a type asynchronously."""
        return await self.container._aresolve_all(interface, self, name, set())
