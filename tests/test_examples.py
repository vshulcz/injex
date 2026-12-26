"""Import every example so they can't silently rot as the API changes.

FastAPI examples are skipped unless FastAPI is installed; the rest must import
and run their module-level code without error.
"""

import importlib.util
import json
import sys
from pathlib import Path

import pytest

from injex.cli import main as cli_main

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"
_NEEDS_FASTAPI = {"fastapi_app", "fastapi_async", "fastapi_lifespan", "fastapi_ext"}

example_files = sorted(p for p in EXAMPLES.glob("*.py") if p.stem != "__init__")


@pytest.mark.parametrize("path", example_files, ids=lambda p: p.stem)
def test_example_runs(path: Path, monkeypatch, tmp_path) -> None:
    if path.stem in _NEEDS_FASTAPI and importlib.util.find_spec("fastapi") is None:
        pytest.skip("FastAPI not installed")

    # Run in a temp dir so examples that write files don't litter the repo.
    monkeypatch.chdir(tmp_path)
    spec = importlib.util.spec_from_file_location(f"example_{path.stem}", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    try:
        spec.loader.exec_module(module)
    finally:
        sys.modules.pop(spec.name, None)


def test_worker_shares_entries_only_within_each_job() -> None:
    from examples.worker import run_worker

    # The repeated entry counts once. Another job can use its ID at a new rate.
    assert run_worker(
        {"first": [("A", 30, 101), ("A", 30, 101)], "second": [("A", 30, 200)]}
    ) == {"first": 51, "second": 100}
    with pytest.raises(ValueError, match="Conflicting time entries"):
        run_worker({"first": [("A", 30, 101), ("A", 30, 200)]})


def test_shared_graph_worker_and_ci_check(capsys) -> None:
    from examples.shared_graph.bootstrap import build_container
    from examples.shared_graph.services import ConnectionPool, Mailer
    from examples.shared_graph.worker import process_job

    assert (
        cli_main(
            [
                "check",
                "examples.shared_graph.bootstrap:build_container",
                "--format",
                "json",
            ]
        )
        == 0
    )
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert payload["errors"] == []

    container = build_container()
    try:
        first = process_job(container, "job-1", "ada@example.com", 42)
        second = process_job(container, "job-2", "grace@example.com", 99)
        assert first["shared_session"] is True
        assert second["shared_session"] is True
        assert first["operation_id"] == "job-1"
        assert second["operation_id"] == "job-2"

        pool = container.resolve(ConnectionPool)
        assert pool.sessions_opened == 2
        assert pool.commits == 2
        assert pool.rollbacks == 0

        with pytest.raises(ValueError, match="Amount must be positive"):
            process_job(container, "job-3", "bad@example.com", -5)
        assert pool.commits == 2
        assert pool.rollbacks == 1

        fake_mailer = Mailer()
        with container.override(Mailer, instance=fake_mailer):
            process_job(container, "job-4", "test@example.com", 10)
        assert fake_mailer.sent == [("test@example.com", "Receipt for 10")]
        assert container.resolve(Mailer) is not fake_mailer
    finally:
        container.close()

    assert pool.closed is True


def test_shared_graph_fastapi_entrypoint() -> None:
    if (
        importlib.util.find_spec("fastapi") is None
        or importlib.util.find_spec("httpx") is None
    ):
        pytest.skip("FastAPI or httpx not installed")

    from fastapi.testclient import TestClient

    from examples.shared_graph.api import create_app
    from examples.shared_graph.bootstrap import build_container
    from examples.shared_graph.services import ConnectionPool

    container = build_container()
    app = create_app(container)
    with TestClient(app) as client:
        response = client.post(
            "/receipts",
            json={"email": "ada@example.com", "amount": 50},
            headers={"x-request-id": "req-42"},
        )
        assert response.status_code == 200
        data = response.json()
        assert data["source"] == "http"
        assert data["operation_id"] == "req-42"
        assert data["shared_session"] is True
        pool = container.resolve(ConnectionPool)
        assert pool.commits == 1
        assert pool.closed is False

    assert pool.closed is True
