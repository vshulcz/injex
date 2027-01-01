from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Iterator

import pytest

from injex import Container, Module, ScopeMismatchException


def test_sync_named_scopes_share_outer_and_isolate_inner_with_teardown() -> None:
    events: list[str] = []

    class Session:
        def __init__(self, idx: int) -> None:
            self.idx = idx

    class Action:
        def __init__(self, session: Session, idx: int) -> None:
            self.session = session
            self.idx = idx

    session_counter = 0
    action_counter = 0

    def open_session() -> Iterator[Session]:
        nonlocal session_counter
        session_counter += 1
        s = Session(session_counter)
        events.append(f"open:session:{s.idx}")
        try:
            yield s
        finally:
            events.append(f"close:session:{s.idx}")

    def open_action(session: Session) -> Iterator[Action]:
        nonlocal action_counter
        action_counter += 1
        a = Action(session, action_counter)
        events.append(f"open:action:{a.idx}")
        try:
            yield a
        finally:
            events.append(f"close:action:{a.idx}")

    c = Container(scopes=("session", "action"))
    c.add_scoped(Session, open_session, scope="session")
    c.add_scoped(Action, open_action, scope="action")
    assert c.validate() == []

    with c.scope(name="session") as ws:
        assert ws.name == "session"
        with ws.scope(name="action") as act1:
            assert act1.name == "action"
            a1 = act1.resolve(Action)
            a1_again = act1.resolve(Action)
            assert a1 is a1_again
            assert a1.session.idx == 1
            assert a1.idx == 1
        assert events == ["open:session:1", "open:action:1", "close:action:1"]

        with ws.scope(name="action") as act2:
            a2 = act2.resolve(Action)
            assert a2.session is a1.session
            assert a2.idx == 2
        assert events == [
            "open:session:1",
            "open:action:1",
            "close:action:1",
            "open:action:2",
            "close:action:2",
        ]

    assert events == [
        "open:session:1",
        "open:action:1",
        "close:action:1",
        "open:action:2",
        "close:action:2",
        "close:session:1",
    ]


def test_async_named_scopes_with_async_resources() -> None:
    events: list[str] = []

    class PoolSession:
        def __init__(self, label: str) -> None:
            self.label = label

    class StepCtx:
        def __init__(self, session: PoolSession, step_id: int) -> None:
            self.session = session
            self.step_id = step_id

    step_seq = 0

    async def open_session() -> AsyncIterator[PoolSession]:
        events.append("open:session")
        try:
            yield PoolSession("s1")
        finally:
            events.append("close:session")

    async def open_step(session: PoolSession) -> AsyncIterator[StepCtx]:
        nonlocal step_seq
        step_seq += 1
        events.append(f"open:step:{step_seq}")
        try:
            yield StepCtx(session, step_seq)
        finally:
            events.append(f"close:step:{step_seq}")

    c = Container(scopes=("session", "step"))
    c.add_scoped(PoolSession, open_session, scope="session")
    c.add_scoped(StepCtx, open_step, scope="step")
    assert c.validate() == []

    async def _run() -> None:
        async with c.ascope(name="session") as sess:
            async with sess.ascope(name="step") as st1:
                x1 = await st1.aresolve(StepCtx)
                x1_same = await st1.aresolve(StepCtx)
                assert x1 is x1_same
            async with sess.ascope(name="step") as st2:
                x2 = await st2.aresolve(StepCtx)
                assert x2.session is x1.session
                assert x2.step_id == 2

    asyncio.run(_run())
    assert events == [
        "open:session",
        "open:step:1",
        "close:step:1",
        "open:step:2",
        "close:step:2",
        "close:session",
    ]


def test_default_outer_scope_shared_across_named_child_scopes() -> None:
    class RequestDb:
        pass

    class ActionAudit:
        def __init__(self, db: RequestDb) -> None:
            self.db = db

    c = Container()
    c.add_scoped(RequestDb)
    c.add_scoped(ActionAudit, scope="action")
    assert c.validate() == []

    with c.scope() as req:
        with req.scope(name="action") as a1:
            audit1 = a1.resolve(ActionAudit)
        with req.scope(name="action") as a2:
            audit2 = a2.resolve(ActionAudit)
        assert audit1 is not audit2
        assert audit1.db is audit2.db
        assert audit1.db is req.resolve(RequestDb)


def test_scope_mismatch_and_runtime_captive_protection() -> None:
    class ActionItem:
        pass

    class LeakySession:
        def __init__(self, item: ActionItem) -> None:
            self.item = item

    c = Container()
    c.add_scoped(ActionItem, scope="action")
    c.add_scoped(LeakySession, scope="session")

    with (
        c.scope() as default_scope,
        pytest.raises(ScopeMismatchException, match="requires active scope 'action'"),
    ):
        default_scope.resolve(ActionItem)

    # Resolving LeakySession from inside 'action' builds it in 'session',
    # so its dependency on 'action' is rejected at runtime too.
    with (
        c.scope(name="session") as sess,
        sess.scope(name="action") as act,
        pytest.raises(ScopeMismatchException, match="action"),
    ):
        act.resolve(LeakySession)

    async def _run_async() -> None:
        async with c.ascope(name="session") as sess:
            with pytest.raises(ScopeMismatchException, match="action"):
                await sess.aresolve(ActionItem)

    asyncio.run(_run_async())


def test_validate_catches_captive_named_scope_and_invalid_names() -> None:
    class ActionState:
        pass

    class Helper:
        def __init__(self, state: ActionState) -> None:
            self.state = state

    class SessionState:
        def __init__(self, helper: Helper) -> None:
            self.helper = helper

    class AppSingleton:
        def __init__(self, state: ActionState) -> None:
            self.state = state

    c = Container(scopes=("session", "request", "action"))
    c.add_scoped(ActionState, scope="action")
    c.add_transient(Helper)
    c.add_scoped(SessionState, scope="session")
    c.add_singleton(AppSingleton)

    errors = c.validate()
    codes = [e.code for e in errors]
    assert codes.count("captive_dependency") == 2
    messages = "\n".join(str(e) for e in errors)
    assert "SessionState" in messages and "action" in messages
    assert "AppSingleton" in messages

    with pytest.raises(ValueError, match="Unknown scope"):
        c.add_scoped(ActionState, scope="bogus", allow_multiple=True)

    with pytest.raises(ValueError, match="Unknown scope"):
        c.scope(name="bogus")

    with pytest.raises(ValueError, match="only valid for scoped"):
        c.register(ActionState, lifestyle="singleton", scope="action")


def test_module_and_decorate_preserve_named_scope() -> None:
    class Repo:
        def get(self) -> str:
            return "base"

    class WrappedRepo(Repo):
        def __init__(self, inner: Repo) -> None:
            self.inner = inner

        def get(self) -> str:
            return f"wrapped:{self.inner.get()}"

    mod = Module("action-mod")
    mod.add_scoped(Repo, scope="action")
    mod.decorate(Repo, WrappedRepo)

    c = Container(scopes=("session", "action"))
    c.include(mod)
    assert c.validate() == []

    with c.scope(name="session") as sess:
        with pytest.raises(ScopeMismatchException):
            sess.resolve(Repo)
        with sess.scope(name="action") as act:
            r1 = act.resolve(Repo)
            r2 = act.resolve(Repo)
            assert r1 is r2
            assert r1.get() == "wrapped:base"

        with c.trace() as report, sess.scope(name="action") as act2:
            assert act2.resolve(Repo).get() == "wrapped:base"
        assert len(report.events) >= 2


def test_override_preserves_named_scope() -> None:
    c = Container(scopes=("session", "action"))

    class ActionSvc:
        pass

    class FakeActionSvc(ActionSvc):
        pass

    c.add_scoped(ActionSvc, scope="action")

    with c.override(ActionSvc, FakeActionSvc), c.scope(name="session") as sess:
        with pytest.raises(ScopeMismatchException, match="action"):
            sess.resolve(ActionSvc)
        with sess.scope(name="action") as act:
            a1 = act.resolve(ActionSvc)
            a2 = act.resolve(ActionSvc)
            assert isinstance(a1, FakeActionSvc)
            assert a1 is a2

    with pytest.raises(ValueError, match="only supported for scoped"):
        c.override(ActionSvc, FakeActionSvc, lifestyle="singleton", scope="action")


def test_inverted_named_scope_nesting_rejected() -> None:
    c = Container(scopes=("session", "action"))

    with (
        c.scope(name="action") as act,
        pytest.raises(ValueError, match="Cannot open outer scope 'session'"),
    ):
        act.scope(name="session")

    async def _run() -> None:
        async with c.ascope(name="action") as act:
            with pytest.raises(ValueError, match="Cannot open outer scope 'session'"):
                act.ascope(name="session")

    asyncio.run(_run())


def test_graph_and_explain_show_named_scopes() -> None:
    c = Container(scopes=("session", "action"))

    class SessionCtx:
        pass

    class ActionSvc:
        def __init__(self, s: SessionCtx) -> None:
            self.s = s

    c.add_scoped(SessionCtx, scope="session")
    c.add_scoped(ActionSvc, scope="action")

    text = c.graph("text")
    assert "SessionCtx [scoped:session]" in text
    assert "ActionSvc [scoped:action]" in text
    assert "scoped:action" in c.explain(ActionSvc)
    assert '"kind": "scoped:action"' in c.graph("json")
    assert "scoped:action" in c.graph("html")
