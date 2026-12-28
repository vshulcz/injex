"""Pytest integration for Injex.

Auto-registered via the ``pytest11`` entry point (or opt-in via
``pytest_plugins = ["injex.ext.pytest"]``). Has zero effect unless a test
requests ``injex_scope`` or ``injex_isolated``.

Define an ``injex_container`` fixture in your ``conftest.py``::

    import pytest
    from myapp.bootstrap import build_container

    @pytest.fixture
    def injex_container():
        return build_container()

Then use ``injex_scope``, ``injex_isolated``, and
``@pytest.mark.injex_override({...})`` in tests::

    @pytest.mark.injex_override({Mailer: FakeMailer()})
    def test_signup(injex_isolated):
        svc = injex_isolated.resolve(SignupService)
        ...
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from typing import Any

import pytest

from injex import Container, Scope
from injex.testing import isolated, overrides


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers",
        "injex_override(mapping): temporarily override Injex bindings for a test.",
    )


def _collect_marker_overrides(request: pytest.FixtureRequest) -> dict[Any, Any]:
    merged: dict[Any, Any] = {}
    for marker in request.node.iter_markers("injex_override"):
        for arg in marker.args:
            if not isinstance(arg, Mapping):
                raise TypeError(
                    "injex_override expects a mapping of {Interface: instance}"
                )
            merged.update(arg)
    return merged


@pytest.fixture
def injex_scope(
    injex_container: Container, request: pytest.FixtureRequest
) -> Iterator[Scope]:
    """Per-test Injex ``Scope`` with any ``@pytest.mark.injex_override`` applied."""
    mapping = _collect_marker_overrides(request)
    with (
        overrides(injex_container, mapping),
        injex_container.create_scope() as scope,
    ):
        yield scope


@pytest.fixture
def injex_isolated(
    injex_container: Container, request: pytest.FixtureRequest
) -> Iterator[Scope]:
    """Per-test isolated ``Scope`` blocking unmocked external dependencies."""
    mapping = _collect_marker_overrides(request)
    with (
        isolated(injex_container, overrides=mapping),
        injex_container.create_scope() as scope,
    ):
        yield scope
