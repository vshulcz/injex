"""Background worker entrypoint using the shared graph.

Run directly:
    python -m examples.shared_graph.worker
"""

from __future__ import annotations

from injex import Container

from .bootstrap import build_container
from .services import ConnectionPool, OperationContext, SendReceipt


def process_job(
    container: Container,
    job_id: str,
    email: str,
    amount: int,
) -> dict[str, object]:
    ctx = OperationContext(operation_id=job_id, source="worker")
    with container.create_scope(context={OperationContext: ctx}) as scope:
        use_case = scope.resolve(SendReceipt)
        return use_case.execute(email, amount)


def main() -> None:
    container = build_container()
    container.assert_valid()
    try:
        first = process_job(container, "job-1", "ada@example.com", 42)
        second = process_job(container, "job-2", "grace@example.com", 99)
        pool = container.resolve(ConnectionPool)
        print(
            f"processed 2 jobs: commits={pool.commits}, "
            f"sessions={pool.sessions_opened}, first={first}, second={second}"
        )
    finally:
        container.close()


if __name__ == "__main__":
    main()
