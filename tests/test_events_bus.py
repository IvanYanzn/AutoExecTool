import pytest

from autoexectool.events import Event, EventBus, NullEventBus


def _boom(*_):
    raise RuntimeError("x")


def test_no_listener_skips_build():
    EventBus().emit_lazy(_boom)
    NullEventBus().emit_lazy(_boom)


def test_errors_are_isolated():
    bus, got = EventBus(), []
    bus.subscribe(_boom)
    bus.subscribe(got.append)
    bus.emit_lazy(_boom)
    bus.emit_lazy(lambda: Event("a.b", {"n": 1}))
    assert [e.data["n"] for e in got] == ["1"]


def test_event_is_readonly_copy():
    src = {"a": "1"}
    event = Event("a.b", src)
    src["a"] = "2"
    assert event.data["a"] == "1"
    with pytest.raises(TypeError):
        event.data["a"] = "3"
