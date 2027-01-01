"""Tests for conditional module inclusion (``when=``) and PEP 695 type aliases."""

from __future__ import annotations

import sys

import pytest

from injex import Container, Module, ServiceNotRegisteredException


class ProdService:
    pass


class DebugService:
    pass


class SharedService:
    pass


def test_module_when_bool_skips_registration():
    mod = Module("debug", when=False)
    mod.add_singleton(DebugService)

    c = Container().include(mod)
    with pytest.raises(ServiceNotRegisteredException):
        c.resolve(DebugService)


def test_module_when_callable_evaluated_at_include_time():
    enabled = False
    mod = Module("feature", when=lambda: enabled)
    mod.add_singleton(ProdService)

    c1 = Container().include(mod)
    with pytest.raises(ServiceNotRegisteredException):
        c1.resolve(ProdService)

    enabled = True
    c2 = Container().include(mod)
    assert isinstance(c2.resolve(ProdService), ProdService)


def test_container_include_when_short_circuits_module_and_registrar():
    called = False

    def registrar(container: Container) -> None:
        nonlocal called
        called = True
        container.add_singleton(ProdService)

    module_when_called = False

    def module_predicate() -> bool:
        nonlocal module_when_called
        module_when_called = True
        return True

    mod = Module("guarded", when=module_predicate)
    mod.add_singleton(DebugService)

    c = Container().include(mod, registrar, when=False)
    assert not called
    assert not module_when_called
    with pytest.raises(ServiceNotRegisteredException):
        c.resolve(ProdService)
    with pytest.raises(ServiceNotRegisteredException):
        c.resolve(DebugService)


def test_nested_module_include_when():
    parent = Module("root")
    child_off = Module("off")
    child_off.add_singleton(DebugService)
    child_on = Module("on")
    child_on.add_singleton(ProdService)

    parent.add_singleton(SharedService)
    parent.include(child_off, when=False)
    parent.include(child_on, when=lambda: True)

    c = Container().include(parent)
    assert isinstance(c.resolve(SharedService), SharedService)
    assert isinstance(c.resolve(ProdService), ProdService)
    with pytest.raises(ServiceNotRegisteredException):
        c.resolve(DebugService)


@pytest.mark.skipif(
    sys.version_info < (3, 12),
    reason="PEP 695 `type Alias = ...` syntax requires Python 3.12+",
)
def test_pep695_type_aliases_resolve_distinct_values():
    ns: dict[str, object] = {}
    exec(
        "\n".join(
            [
                "type DbUrl = str",
                "type CacheUrl = str",
                "class AppConfig:",
                "    def __init__(self, db: DbUrl, cache: CacheUrl) -> None:",
                "        self.db = db",
                "        self.cache = cache",
            ]
        ),
        ns,
    )
    db_url = ns["DbUrl"]
    cache_url = ns["CacheUrl"]
    app_config_cls = ns["AppConfig"]

    c = Container()
    c.add_instance(db_url, "postgres://db")  # type: ignore[arg-type]
    c.add_instance(cache_url, "redis://cache")  # type: ignore[arg-type]
    c.add_transient(app_config_cls)  # type: ignore[arg-type]

    assert c.validate() == []
    cfg = c.resolve(app_config_cls)  # type: ignore[arg-type]
    assert cfg.db == "postgres://db"
    assert cfg.cache == "redis://cache"
