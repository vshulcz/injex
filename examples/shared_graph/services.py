"""Domain and infrastructure classes with zero Injex imports.

The same classes run behind FastAPI, a background worker, and pytest.
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class Settings:
    dsn: str


@dataclass(frozen=True)
class OperationContext:
    operation_id: str
    source: str


@dataclass
class Session:
    pool: ConnectionPool
    records: list[tuple[str, str, int]] = field(default_factory=list)
    committed: bool = False
    rolled_back: bool = False
    closed: bool = False

    def insert(self, kind: str, detail: str, amount: int = 0) -> None:
        if self.closed:
            raise RuntimeError("Cannot write to a closed session")
        self.records.append((kind, detail, amount))

    def commit(self) -> None:
        self.committed = True
        self.pool.commits += 1
        self.pool.stored.extend(self.records)

    def rollback(self) -> None:
        self.rolled_back = True
        self.pool.rollbacks += 1
        self.records.clear()

    def close(self) -> None:
        self.closed = True


class ConnectionPool:
    def __init__(self, dsn: str) -> None:
        self.dsn = dsn
        self.sessions_opened = 0
        self.commits = 0
        self.rollbacks = 0
        self.stored: list[tuple[str, str, int]] = []
        self.closed = False

    def acquire(self) -> Session:
        if self.closed:
            raise RuntimeError("Pool is closed")
        self.sessions_opened += 1
        return Session(pool=self)

    def close(self) -> None:
        self.closed = True


class Mailer:
    def __init__(self) -> None:
        self.sent: list[tuple[str, str]] = []

    def send(self, email: str, body: str) -> None:
        self.sent.append((email, body))


class ReceiptRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def save(self, email: str, amount: int) -> None:
        if amount <= 0:
            raise ValueError("Amount must be positive")
        self.session.insert("receipt", email, amount)


class AuditLogger:
    def __init__(self, session: Session, ctx: OperationContext) -> None:
        self.session = session
        self.ctx = ctx

    def record(self, email: str, amount: int) -> None:
        self.session.insert(
            "audit",
            f"{self.ctx.source}:{self.ctx.operation_id}:{email}",
            amount,
        )


class SendReceipt:
    def __init__(
        self,
        repo: ReceiptRepository,
        audit: AuditLogger,
        mailer: Mailer,
    ) -> None:
        self.repo = repo
        self.audit = audit
        self.mailer = mailer

    def execute(self, email: str, amount: int) -> dict[str, object]:
        self.repo.save(email, amount)
        self.audit.record(email, amount)
        self.mailer.send(email, f"Receipt for {amount}")
        return {
            "email": email,
            "amount": amount,
            "operation_id": self.audit.ctx.operation_id,
            "source": self.audit.ctx.source,
            "shared_session": self.repo.session is self.audit.session,
        }
