"""Single composition root shared by FastAPI, the background worker, and tests.

Validate in CI without opening any pool or session:
    python -m injex check examples.shared_graph.bootstrap:build_container
    python -m injex check examples.shared_graph.bootstrap:build_container --format json
"""

from __future__ import annotations

from collections.abc import Iterator

from injex import Container

from .services import (
    AuditLogger,
    ConnectionPool,
    Mailer,
    OperationContext,
    ReceiptRepository,
    SendReceipt,
    Session,
    Settings,
)


def open_pool(settings: Settings) -> Iterator[ConnectionPool]:
    pool = ConnectionPool(settings.dsn)
    try:
        yield pool
    finally:
        pool.close()


def open_session(pool: ConnectionPool) -> Iterator[Session]:
    session = pool.acquire()
    try:
        yield session
    except Exception:
        session.rollback()
        raise
    else:
        session.commit()
    finally:
        session.close()


def build_container(dsn: str = "sqlite:///:memory:") -> Container:
    container = Container()
    container.add_instance(Settings, Settings(dsn=dsn))
    container.add_singleton_factory(ConnectionPool, open_pool)
    container.add_scoped_factory(Session, open_session)
    container.add_context(OperationContext)
    container.add_singleton(Mailer)
    container.add_transient(ReceiptRepository)
    container.add_transient(AuditLogger)
    container.add_transient(SendReceipt)
    return container
