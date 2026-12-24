"""Per-request scope benchmark: open a scope, resolve a use-case whose graph has
a request-scoped session, close the scope. That is the shape a web request hits.

Injex vs hand-written wiring only. A fair cross-library scope comparison is hard
because scope semantics differ, so this measures the overhead Injex adds over
doing the same request-scoped wiring by hand. Synthetic and graph-specific;
measure your own app.

    uv run python benchmarks/resolve_scoped.py
"""

import gc
import statistics
import sys
import time
from collections.abc import Callable, Iterator
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from injex import Container


class Settings:
    dsn: str = "sqlite:///:memory:"


class ApiClient:
    def __init__(self, settings: Settings):
        self.settings = settings


class Session:  # request-scoped: one per scope, shared by multiple consumers
    def __init__(self, client: ApiClient):
        self.client = client
        self.closed = False

    def close(self) -> None:
        self.closed = True


class UserRepository:
    def __init__(self, session: Session):
        self.session = session


class AuditLogger:
    def __init__(self, session: Session):
        self.session = session


class RegisterUser:
    def __init__(self, repo: UserRepository, audit: AuditLogger):
        self.repo = repo
        self.audit = audit


settings = Settings()
app_client = ApiClient(settings)  # singleton, shared across requests


def manual_request() -> RegisterUser:
    session = Session(app_client)
    try:
        return RegisterUser(UserRepository(session), AuditLogger(session))
    finally:
        session.close()


def open_session(client: ApiClient) -> Iterator[Session]:
    session = Session(client)
    try:
        yield session
    finally:
        session.close()


def setup_injex() -> Callable[[], RegisterUser]:
    container = Container()
    container.add_instance(Settings, settings)
    container.add_singleton(ApiClient)
    container.add_scoped_factory(Session, open_session)
    container.add_transient(UserRepository)
    container.add_transient(AuditLogger)
    container.add_transient(RegisterUser)
    container.assert_valid()

    def request() -> RegisterUser:
        with container.create_scope() as scope:
            return scope.resolve(RegisterUser)

    request()
    return request


def verify_scoped_invariants(name: str, fn: Callable[[], RegisterUser]) -> None:
    first = fn()
    second = fn()
    assert first is not second, f"{name}: root service must be transient"
    assert first.repo.session is first.audit.session, (
        f"{name}: scoped session must be shared within one request"
    )
    assert first.repo.session is not second.repo.session, (
        f"{name}: scoped session must differ across requests"
    )
    assert first.repo.session.closed is True, (
        f"{name}: scoped session must be closed after scope exit"
    )


def bench(
    name: str,
    fn: Callable[[], RegisterUser],
    *,
    iterations: int = 100_000,
    rounds: int = 9,
) -> tuple[str, float, float, float]:
    verify_scoped_invariants(name, fn)
    for _ in range(5_000):
        fn()

    samples = []
    gc_was_enabled = gc.isenabled()
    gc.disable()
    try:
        for _ in range(rounds):
            start = time.perf_counter_ns()
            for _ in range(iterations):
                obj = fn()
            end = time.perf_counter_ns()
            assert obj is not None
            samples.append((end - start) / iterations)
    finally:
        if gc_was_enabled:
            gc.enable()

    return name, statistics.median(samples), min(samples), max(samples)


def main() -> None:
    cases = [("manual", manual_request), ("injex", setup_injex())]
    results = [bench(name, fn) for name, fn in cases]
    baseline = dict((name, median) for name, median, _, _ in results)["manual"]

    print(
        "Per-request scope: open scope + shared session resource "
        "+ 2 consumers + teardown"
    )
    print(
        f"{'library':<10} {'median µs/op':>14} {'+manual µs':>12} "
        f"{'x manual':>10} {'min..max µs':>18}"
    )
    for name, median, min_value, max_value in sorted(results, key=lambda row: row[1]):
        delta = (median - baseline) / 1000
        print(
            f"{name:<10} {median / 1000:>14.3f} {delta:>+12.3f} "
            f"{median / baseline:>10.2f} "
            f"{min_value / 1000:>8.3f}..{max_value / 1000:<8.3f}"
        )


if __name__ == "__main__":
    main()
