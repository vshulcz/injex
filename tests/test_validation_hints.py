import pytest

from injex import Container
from injex.errors import ContainerValidationException


def test_validation_hints_for_missing_cycle_and_captive() -> None:
    class Missing:
        pass

    class Consumer:
        def __init__(self, m: Missing) -> None:
            self.m = m

    c1 = Container()
    c1.add_singleton(Consumer, Consumer)
    with pytest.raises(ContainerValidationException) as exc1:
        c1.assert_valid()
    msg1 = str(exc1.value)
    assert "Hint:" in msg1
    assert "add_singleton" in msg1

    class A:
        def __init__(self, b: "B") -> None:
            self.b = b

    class B:
        def __init__(self, a: A) -> None:
            self.a = a

    c2 = Container()
    c2.add_singleton(A, A)
    c2.add_singleton(B, B)
    with pytest.raises(ContainerValidationException) as exc2:
        c2.assert_valid()
    msg2 = str(exc2.value)
    assert "Hint:" in msg2
    assert "Callable[[], T]" in msg2
    assert exc2.value.errors[0].hint != ""

    class ScopedDep:
        pass

    class SingletonOwner:
        def __init__(self, dep: ScopedDep) -> None:
            self.dep = dep

    c3 = Container()
    c3.add_scoped(ScopedDep, ScopedDep)
    c3.add_singleton(SingletonOwner, SingletonOwner)
    with pytest.raises(ContainerValidationException) as exc3:
        c3.assert_valid()
    msg3 = str(exc3.value)
    assert "Hint:" in msg3
    assert "scoped or transient" in msg3


def test_validate_large_diamond_dag_is_fast_and_catches_captive() -> None:
    import time
    from typing import Any

    classes: list[type] = []
    for i in range(40):
        if i == 0:

            def init0(self: Any) -> None:
                pass

            cls = type("Dag0", (), {"__init__": init0})
        elif i == 1:
            d0 = classes[0]

            def init1(self: Any, a: Any) -> None:
                self.a = a

            init1.__annotations__ = {"a": d0, "return": None}
            cls = type("Dag1", (), {"__init__": init1})
        else:
            da, db = classes[i - 1], classes[i // 2]

            def init_n(self: Any, a: Any, b: Any) -> None:
                self.a = a
                self.b = b

            init_n.__annotations__ = {"a": da, "b": db, "return": None}
            cls = type(f"Dag{i}", (), {"__init__": init_n})
        classes.append(cls)

    c = Container()
    for i, cls in enumerate(classes):
        if i < 10:
            c.add_singleton(cls)
        else:
            c.add_transient(cls)

    start = time.perf_counter()
    assert c.validate() == []
    elapsed = time.perf_counter() - start
    assert elapsed < 0.5, f"DAG validation took too long: {elapsed:.3f}s"

    # A deep captive dependency in the same diamond DAG is still detected.
    c_captive = Container()
    c_captive.add_scoped(classes[0])
    for i, cls in enumerate(classes[1:], start=1):
        if i == 25:
            c_captive.add_singleton(cls)
        else:
            c_captive.add_transient(cls)
    errors = c_captive.validate()
    assert any(err.code == "captive_dependency" for err in errors)
