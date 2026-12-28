"""Milestone 3: isolated(), mark_external(), UnmockedDependencyException, pytest ext."""

from __future__ import annotations

import asyncio

import pytest

from injex import Container, Module, UnmockedDependencyException
from injex.testing import isolated, overrides


class RealStripeClient:
    def charge(self, amount: int) -> str:
        return f"real:{amount}"


class FakeStripeClient(RealStripeClient):
    def charge(self, amount: int) -> str:
        return f"fake:{amount}"


class RealDb:
    def query(self) -> str:
        return "real-db"


class FakeDb(RealDb):
    def query(self) -> str:
        return "fake-db"


class CheckoutService:
    def __init__(self, stripe: RealStripeClient, db: RealDb) -> None:
        self.stripe = stripe
        self.db = db

    def run(self, amount: int) -> str:
        return f"{self.db.query()}|{self.stripe.charge(amount)}"


def test_isolated_blocks_forbid_and_restores_on_exit() -> None:
    container = Container()
    container.add_singleton(RealStripeClient)
    container.add_singleton(RealDb)
    container.add_transient(CheckoutService)

    with isolated(container, forbid=[RealStripeClient]):
        with pytest.raises(UnmockedDependencyException, match="RealStripeClient"):
            container.resolve(CheckoutService)

        # Nested override unblocks it
        with container.override(RealStripeClient, instance=FakeStripeClient()):
            assert container.resolve(CheckoutService).run(10) == "real-db|fake:10"

    # Restored after exiting isolated()
    assert container.resolve(CheckoutService).run(10) == "real-db|real:10"


def test_mark_external_on_container_and_module_with_isolated_sync_and_async() -> None:
    infra = Module()
    infra.add_singleton(RealStripeClient)
    infra.add_singleton(RealDb)
    infra.mark_external(RealStripeClient, RealDb)

    container = Container().include(infra)
    container.add_transient(CheckoutService)

    with isolated(container, overrides={RealDb: FakeDb()}):
        # RealDb is overridden, RealStripeClient is still blocked
        with pytest.raises(UnmockedDependencyException, match="RealStripeClient"):
            container.resolve(CheckoutService)

        async def check_async() -> None:
            with pytest.raises(UnmockedDependencyException, match="RealStripeClient"):
                await container.aresolve(CheckoutService)

        asyncio.run(check_async())

    # Passing both overrides succeeds
    with isolated(
        container, overrides={RealDb: FakeDb(), RealStripeClient: FakeStripeClient()}
    ):
        assert container.resolve(CheckoutService).run(42) == "fake-db|fake:42"

    # Existing overrides() helper continues to work as before
    with overrides(container, {RealStripeClient: FakeStripeClient()}):
        assert container.resolve(CheckoutService).run(7) == "real-db|fake:7"


def test_pytest_plugin_fixtures_and_marker_end_to_end(tmp_path: object) -> None:
    import pathlib

    assert isinstance(tmp_path, pathlib.Path)
    test_file = tmp_path / "test_plugin_sample.py"
    test_file.write_text(
        "import pytest\n"
        "from injex import Container, UnmockedDependencyException\n\n"
        "class ExternalApi:\n"
        "    def fetch(self) -> str:\n"
        "        return 'live'\n\n"
        "class FakeApi(ExternalApi):\n"
        "    def fetch(self) -> str:\n"
        "        return 'mock'\n\n"
        "class Service:\n"
        "    def __init__(self, api: ExternalApi) -> None:\n"
        "        self.api = api\n\n"
        "@pytest.fixture\n"
        "def injex_container() -> Container:\n"
        "    c = Container()\n"
        "    c.add_singleton(ExternalApi)\n"
        "    c.add_transient(Service)\n"
        "    c.mark_external(ExternalApi)\n"
        "    return c\n\n"
        "@pytest.mark.injex_override({ExternalApi: FakeApi()})\n"
        "def test_scope_applies_marker_override(injex_scope) -> None:\n"
        "    assert injex_scope.resolve(Service).api.fetch() == 'mock'\n\n"
        "def test_isolated_blocks_unmocked_external(injex_isolated) -> None:\n"
        "    with pytest.raises(UnmockedDependencyException):\n"
        "        injex_isolated.resolve(Service)\n\n"
        "@pytest.mark.injex_override({ExternalApi: FakeApi()})\n"
        "def test_isolated_respects_marker_override(injex_isolated) -> None:\n"
        "    assert injex_isolated.resolve(Service).api.fetch() == 'mock'\n"
    )
    rc = pytest.main(
        [
            str(test_file),
            "-p",
            "no:injex",
            "-p",
            "injex.ext.pytest",
            "-q",
            "--no-cov",
            "-o",
            "addopts=",
        ]
    )
    assert rc == 0
