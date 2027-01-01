"""Multi-level named scopes with static captive-scope validation:
- Outer ``session`` scope owns a long-lived connection (e.g. WebSocket or batch)
- Inner ``action`` scope owns per-message / per-item state and resources
- ``Container(scopes=("session", "action"))`` lets ``validate()`` catch any
  outer-scope service accidentally depending on an inner-scope service.

Run directly::

    python examples/named_scopes_ws.py
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator

from injex import Container


class WsSession:
    def __init__(self, session_id: str) -> None:
        self.session_id = session_id


class ActionUnit:
    def __init__(self, session: WsSession, seq: int) -> None:
        self.session = session
        self.seq = seq


async def main() -> None:
    events: list[str] = []
    seq = 0

    async def open_session() -> AsyncIterator[WsSession]:
        events.append("open:session")
        try:
            yield WsSession("ws-42")
        finally:
            events.append("close:session")

    async def open_action(session: WsSession) -> AsyncIterator[ActionUnit]:
        nonlocal seq
        seq += 1
        events.append(f"open:action:{seq}")
        try:
            yield ActionUnit(session, seq)
        finally:
            events.append(f"close:action:{seq}")

    container = Container(scopes=("session", "action"))
    container.add_scoped(WsSession, open_session, scope="session")
    container.add_scoped(ActionUnit, open_action, scope="action")
    container.assert_valid()

    async with container.ascope(name="session") as ws_scope:
        for msg in ("ping", "subscribe"):
            async with ws_scope.ascope(name="action") as action_scope:
                unit = await action_scope.aresolve(ActionUnit)
                print(f"[{unit.session.session_id}] action #{unit.seq} handled '{msg}'")

    print("Lifecycle:", " -> ".join(events))
    assert events == [
        "open:session",
        "open:action:1",
        "close:action:1",
        "open:action:2",
        "close:action:2",
        "close:session",
    ]


if __name__ == "__main__":
    asyncio.run(main())
