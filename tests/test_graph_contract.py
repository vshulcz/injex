"""Milestone 2: Graph JSON snapshot, diff, explain, architecture rules, and CLI."""

from __future__ import annotations

import json

import pytest

from injex import Container
from injex.graph import diff_graphs, from_json


class DatabasePool:
    pass


class UserRepo:
    def __init__(self, db: DatabasePool) -> None:
        self.db = db


class OrderService:
    def __init__(self, repo: UserRepo) -> None:
        self.repo = repo


def test_graph_json_roundtrip_and_diff_detects_all_structural_changes() -> None:
    c1 = Container()
    c1.add_singleton(DatabasePool)
    c1.add_scoped(UserRepo)
    c1.add_transient(OrderService)

    raw1 = c1.graph("json")
    parsed = json.loads(raw1)
    assert parsed["version"] == 1
    assert [n["label"] for n in parsed["nodes"]] == [
        "DatabasePool",
        "OrderService",
        "UserRepo",
    ]

    nodes1 = from_json(raw1)
    assert diff_graphs(nodes1, nodes1).is_empty

    # Modified graph: change UserRepo lifestyle, add AuditService, drop OrderService
    class AuditService:
        def __init__(self, db: DatabasePool) -> None:
            self.db = db

    c2 = Container()
    c2.add_singleton(DatabasePool)
    c2.add_singleton(UserRepo)  # changed from scoped -> singleton
    c2.add_transient(AuditService)

    nodes2 = from_json(c2.graph("json"))
    diff = diff_graphs(nodes1, nodes2)

    assert not diff.is_empty
    assert diff.added_nodes == ("AuditService",)
    assert diff.removed_nodes == ("OrderService",)
    assert diff.changed_kinds == (("UserRepo", "scoped", "singleton"),)
    assert ("AuditService", "DatabasePool") in diff.added_edges
    assert ("OrderService", "UserRepo") in diff.removed_edges

    text = diff.to_text()
    assert "+ node: AuditService" in text
    assert "- node: OrderService" in text
    assert "~ kind: UserRepo (scoped -> singleton)" in text


def test_explain_renders_resolution_tree_with_lifetimes_and_collections() -> None:
    class Plugin:
        pass

    class AuthPlugin(Plugin):
        pass

    class MetricsPlugin(Plugin):
        pass

    class App:
        def __init__(self, orders: OrderService, plugins: list[Plugin]) -> None:
            self.orders = orders
            self.plugins = plugins

    async def make_db() -> DatabasePool:
        return DatabasePool()

    c = Container()
    c.add_singleton_factory(DatabasePool, make_db)
    c.add_scoped(UserRepo)
    c.add_transient(OrderService)
    c.add_singleton(Plugin, AuthPlugin, allow_multiple=True)
    c.add_transient(Plugin, MetricsPlugin, allow_multiple=True)
    c.add_transient(App)

    tree = c.explain(App)
    assert "App [transient]" in tree
    assert "OrderService [transient]" in tree
    assert "UserRepo [scoped]" in tree
    assert "DatabasePool [singleton, async]" in tree
    assert "Plugin" in tree

    # Also works by string name
    assert c.explain("App") == tree

    # Unknown service raises KeyError / ValueError clearly
    with pytest.raises(ValueError, match="not registered"):
        c.explain("NonExistentService")


def test_forbid_dependency_catches_transitive_module_and_class_violations() -> None:
    class SqlClient:
        pass

    SqlClient.__module__ = "myapp.infra.sql"

    class PaymentGateway:
        def __init__(self, sql: SqlClient) -> None:
            self.sql = sql

    PaymentGateway.__module__ = "myapp.payments.gateway"

    class BillingDomain:
        def __init__(self, gw: PaymentGateway) -> None:
            self.gw = gw

    BillingDomain.__module__ = "myapp.domain.billing"

    c = Container()
    c.add_singleton(SqlClient)
    c.add_transient(PaymentGateway)
    c.add_transient(BillingDomain)
    c.forbid_dependency(
        "myapp.domain", "myapp.infra", reason="domain must not depend on infra"
    )

    errors = c.validate()
    assert len(errors) == 1
    assert errors[0].code == "forbidden_dependency"
    assert errors[0].path == ("BillingDomain", "PaymentGateway", "SqlClient")
    assert "domain must not depend on infra" in errors[0].message

    # Also works with class objects directly
    c2 = Container()
    c2.add_singleton(SqlClient)
    c2.add_transient(PaymentGateway)
    c2.add_transient(BillingDomain)
    c2.forbid_dependency(BillingDomain, SqlClient)
    errors2 = c2.validate()
    assert len(errors2) == 1
    assert errors2[0].code == "forbidden_dependency"


def test_validate_catches_singleton_depending_on_context() -> None:
    class Request:
        pass

    class AuthHeader:
        def __init__(self, req: Request) -> None:
            self.req = req

    class BadSingleton:
        def __init__(self, auth: AuthHeader) -> None:
            self.auth = auth

    c = Container()
    c.add_context(Request)
    c.add_transient(AuthHeader)
    c.add_singleton(BadSingleton)

    errors = c.validate()
    assert any(e.code == "captive_dependency" for e in errors)


def test_validate_with_roots_detects_unreachable_registrations() -> None:
    class DeadService:
        pass

    class UsedPlugin:
        pass

    class ActiveApp:
        def __init__(self, orders: OrderService, plugins: list[UsedPlugin]) -> None:
            self.orders = orders
            self.plugins = plugins

    c = Container()
    c.add_singleton(DatabasePool)
    c.add_scoped(UserRepo)
    c.add_transient(OrderService)
    c.add_singleton(UsedPlugin)
    c.add_transient(ActiveApp)
    c.add_singleton(DeadService)

    assert c.validate() == []

    errors = c.validate(roots=[ActiveApp])
    assert len(errors) == 1
    assert errors[0].code == "unused_registration"
    assert errors[0].service == "DeadService"


def test_cli_graph_explain_diff_and_check_contract(
    tmp_path: object,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import pathlib

    from injex.cli import main

    assert isinstance(tmp_path, pathlib.Path)
    mod_file = tmp_path / "sample_contract_app.py"
    mod_file.write_text(
        "from injex import Container\n"
        "class Db: pass\n"
        "Db.__module__ = 'sample.infra'\n"
        "class Repo:\n"
        "    def __init__(self, db: Db) -> None: self.db = db\n"
        "Repo.__module__ = 'sample.data'\n"
        "class Service:\n"
        "    def __init__(self, repo: Repo) -> None: self.repo = repo\n"
        "Service.__module__ = 'sample.domain'\n"
        "class Unused: pass\n"
        "container = Container()\n"
        "container.add_singleton(Db)\n"
        "container.add_scoped(Repo)\n"
        "container.add_transient(Service)\n"
        "container.add_singleton(Unused)\n"
    )
    monkeypatch.syspath_prepend(str(tmp_path))

    # 1. injex graph --format json
    rc = main(["graph", "sample_contract_app:container", "--format", "json"])
    assert rc == 0
    snapshot_json = capsys.readouterr().out
    snapshot_path = tmp_path / "graph.json"
    snapshot_path.write_text(snapshot_json)

    # 2. injex explain
    rc = main(["explain", "sample_contract_app:container", "Service"])
    assert rc == 0
    explained = capsys.readouterr().out
    assert "Service [transient]" in explained
    assert "Repo [scoped]" in explained
    assert "Db [singleton]" in explained

    # 3. injex check --snapshot passes when unchanged
    rc = main(
        ["check", "sample_contract_app:container", "--snapshot", str(snapshot_path)]
    )
    assert rc == 0
    capsys.readouterr()

    # 4. injex check --forbid fails on transitive domain -> infra
    rc = main(
        [
            "check",
            "sample_contract_app:container",
            "--forbid",
            "sample.domain:sample.infra",
            "--format",
            "json",
        ]
    )
    assert rc == 1
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is False
    assert out["errors"][0]["code"] == "forbidden_dependency"

    # 5. injex check --root detects unused registration
    rc = main(["check", "sample_contract_app:container", "--root", "Service"])
    assert rc == 1
    err = capsys.readouterr().err
    assert "Unused" in err

    # 6. injex diff detects drift when snapshot differs
    drifted_snapshot = tmp_path / "drifted.json"
    drifted_data = json.loads(snapshot_json)
    for node in drifted_data["nodes"]:
        if node["label"] == "Repo":
            node["kind"] = "singleton"
    drifted_snapshot.write_text(json.dumps(drifted_data))

    rc = main(
        [
            "diff",
            str(drifted_snapshot),
            "sample_contract_app:container",
            "--fail-on-diff",
        ]
    )
    assert rc == 1
    diff_out = capsys.readouterr().out
    assert "~ kind: Repo (singleton -> scoped)" in diff_out

    # 7. injex check --snapshot fails on drifted snapshot
    rc = main(
        ["check", "sample_contract_app:container", "--snapshot", str(drifted_snapshot)]
    )
    assert rc == 1
    assert "snapshot" in capsys.readouterr().err.lower()
