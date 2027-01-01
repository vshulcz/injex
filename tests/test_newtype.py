"""Tests for typing.NewType distinct dependency keys."""

from __future__ import annotations

import asyncio
from typing import NewType

from injex import Container, Injected

UserId = NewType("UserId", int)
TenantId = NewType("TenantId", int)
ApiKey = NewType("ApiKey", str)


class AuditService:
    def __init__(self, user_id: UserId, tenant_id: TenantId, api_key: ApiKey) -> None:
        self.user_id = user_id
        self.tenant_id = tenant_id
        self.api_key = api_key


def test_newtype_distinct_instances_and_factories() -> None:
    container = Container()
    container.add_instance(UserId, UserId(42))
    container.add_instance(TenantId, TenantId(7))
    container.add_singleton_factory(ApiKey, lambda: ApiKey("secret-key"))
    container.add_transient(AuditService)

    assert container.validate() == []

    svc = container.resolve(AuditService)
    assert svc.user_id == 42
    assert svc.tenant_id == 7
    assert svc.api_key == "secret-key"

    uid: UserId = container.resolve(UserId)
    tid: TenantId = container.resolve(TenantId)
    key: ApiKey = container.resolve(ApiKey)
    assert uid == 42
    assert tid == 7
    assert key == "secret-key"


def test_newtype_context_and_async_resolution() -> None:
    container = Container()
    container.add_context(UserId)
    container.add_context(TenantId)
    container.add_instance(ApiKey, ApiKey("k"))
    container.add_scoped(AuditService)

    assert container.validate() == []

    with container.scope(context={UserId: UserId(101), TenantId: TenantId(202)}) as s:
        svc = s.resolve(AuditService)
        assert svc.user_id == 101
        assert svc.tenant_id == 202

    async def run() -> None:
        async with container.ascope(
            context={UserId: UserId(303), TenantId: TenantId(404)}
        ) as s:
            svc = await s.aresolve(AuditService)
            assert svc.user_id == 303
            assert svc.tenant_id == 404

    asyncio.run(run())


def test_newtype_injected_and_missing_validation_message() -> None:
    container = Container()
    container.add_instance(UserId, UserId(1))
    container.add_instance(ApiKey, ApiKey("k"))
    container.add_transient(AuditService)

    errors = container.validate()
    assert len(errors) == 1
    assert errors[0].code == "missing_dependency"
    assert "TenantId" in errors[0].message

    def handler(uid: Injected[UserId]) -> int:
        return int(uid)

    assert container.validate_entrypoints(handler) == []
    assert container.call(handler) == 1
