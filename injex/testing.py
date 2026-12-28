"""Test helpers: ``overrides`` and ``isolated``.

``container.override(...)`` already swaps one binding and restores it on exit,
in sync, async, scoped and nested contexts. ``overrides`` applies several at
once with a single restore, and ``isolated`` guards external dependencies so
unit tests fail fast with ``UnmockedDependencyException`` instead of touching
real I/O::

    from injex.testing import isolated, overrides

    with isolated(container, overrides={Mailer: FakeMailer()}):
        container.resolve(RegisterUser).execute("ada@example.com")
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping
from contextlib import ExitStack, contextmanager
from typing import Any, cast

from .container import Container
from .errors import UnmockedDependencyException


@contextmanager
def overrides(
    container: Container, mapping: Mapping[Any, Any] | None = None
) -> Iterator[Container]:
    """Temporarily replace several bindings with instances, restoring every one
    on exit (LIFO). ``mapping`` maps an interface to the instance to inject."""
    with ExitStack() as stack:
        for interface, instance in (mapping or {}).items():
            stack.enter_context(container.override(interface, instance=instance))
        yield container


def _make_blocker(interface: type | str, name: str | None) -> Any:
    def _blocked() -> Any:
        raise UnmockedDependencyException(interface, name)

    return _blocked


@contextmanager
def isolated(
    container: Container,
    *,
    forbid: Iterable[type | str] = (),
    overrides: Mapping[Any, Any] | None = None,
) -> Iterator[Container]:
    """Run tests with external dependencies guarded against accidental resolution.

    Any service marked with ``container.mark_external(...)`` or listed in
    ``forbid`` raises ``UnmockedDependencyException`` if resolved without an
    explicit override (either via ``overrides={...}`` here or a nested
    ``container.override(...)``). Every override is restored on exit (LIFO).
    """
    override_map = dict(overrides or {})
    targets: set[tuple[type | str, str | None]] = set(container._externals)
    for interface in forbid:
        targets.add((interface, None))

    with ExitStack() as stack:
        for interface, name in targets:
            if name is None and interface in override_map:
                continue
            stack.enter_context(
                container.override(
                    cast(Any, interface),
                    factory=_make_blocker(interface, name),
                    name=name,
                )
            )
        for interface, instance in override_map.items():
            stack.enter_context(container.override(interface, instance=instance))
        yield container
