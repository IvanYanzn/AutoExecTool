import threading
import time
from datetime import datetime, timedelta

import pytest

from autoexectool.app.container import build_container
from autoexectool.domain.errors import AppError, ErrorCode
from autoexectool.domain.models import SessionRuntime, StepRuntime
from autoexectool.events import EventBus
from autoexectool.events.builtin import build_execution_finished
from autoexectool.notification.models import ChannelDraft, Rule


@pytest.fixture
def env(tmp_path, fake_action):
    c = build_container(tmp_path / "data")
    c.actions.register(fake_action)
    c.event_bus = c.orchestrator.event_bus = EventBus()
    events = []
    c.event_bus.subscribe(events.append)
    return c, events


def codes(events):
    return [e.code for e in events]


def test_success(env, make_spec, local_host):
    c, events = env
    path = str(c.paths.playbooks / "prod" / "a.yaml")
    c.orchestrator.start(make_spec({}, {}), local_host, playbook_path=path, trigger="schedule")
    assert codes(events) == ["execution.started", "execution.succeeded"]
    d = events[1].data
    assert d["playbook_path"] == "prod/a.yaml" and d["steps_done"] == "2"
    assert d["trigger_name"] == "定时调度"


def test_failure(env, make_spec, local_host, tmp_path):
    c, events = env
    spec = make_spec({}, {"fail": 1})
    spec.stages[0].steps[1].display_path = "部署 / 重启"
    c.orchestrator.start(spec, local_host, playbook_path=str(tmp_path / "x.yaml"))
    e = events[1]
    assert e.code == "execution.failed" and e.data["failed_step"] == "部署 / 重启"
    assert e.data["exit_code"] == "3" and e.internal["step_key"] == "s1"
    assert e.data["playbook_path"] == "x.yaml"


def test_failure_before_run(env, make_spec, local_host):
    c, events = env
    c.orchestrator.start(make_spec({"invalid": 1}), local_host)
    assert events[1].data["failed_step"] == "s0"


def test_cancel(env, make_spec, local_host, fake_action):
    c, events = env

    def cancel(ctx):
        ctx.cancel.set()
        raise AppError(ErrorCode.CANCELLED)

    fake_action.hook = cancel
    c.orchestrator.start(make_spec(), local_host)
    fake_action.hook = lambda ctx: ctx.cancel.set()
    sid = c.orchestrator.start(make_spec({"fail": 1}), local_host)
    assert str(c.orchestrator.get_status(sid).status) == "Failed"
    assert codes(events)[1::2] == ["execution.cancelled"] * 2


def test_dry_run_silent(env, make_spec, local_host):
    c, events = env
    c.orchestrator.start(make_spec(), local_host, dry_run=True)
    assert events == []


def test_schedule_failure(env):
    c, events = env
    c.scheduler.upsert(name="job", mode="once", run_at=datetime.now() - timedelta(minutes=1),
                       playbook_path=str(c.paths.playbooks / "gone.yaml"))
    c.scheduler.tick_once()
    c.scheduler.tick_once()
    assert codes(events) == ["schedule.trigger_failed"] * 2
    assert events[0].dedup_key == events[1].dedup_key
    assert str(c.paths.root) not in events[0].data["summary"]


def test_listener_error_isolated(env, make_spec, local_host):
    c, _ = env
    c.event_bus.subscribe(lambda e: 1 / 0)
    sid = c.orchestrator.start(make_spec(), local_host)
    assert str(c.orchestrator.get_status(sid).status) == "Succeeded"


def test_blocked_channel_does_not_block(env, notify, make_spec, local_host):
    c, _ = env
    c.orchestrator.event_bus = notify.bus
    cid = notify.save_channel(ChannelDraft("f", "fake"))
    notify.save_rule(Rule("r", ["execution.started"], [cid]))
    notify.set_enabled(True)
    notify.fake.gate = threading.Event()
    sid = c.orchestrator.start(make_spec(), local_host)
    assert str(c.orchestrator.get_status(sid).status) == "Succeeded"
    assert notify.fake.sent == []
    notify.fake.gate.set()
    assert notify.flush(5) and len(notify.fake.sent) == 1


def test_init_failure_degrades(tmp_path, monkeypatch, make_spec, local_host, fake_action):
    def boom(*a, **k):
        raise RuntimeError("x")

    monkeypatch.setattr("autoexectool.notification.bootstrap.build_notification", boom)
    c = build_container(tmp_path / "d")
    assert c.notification is None and c.notification_error
    c.actions.register(fake_action)
    sid = c.orchestrator.start(make_spec(), local_host)
    assert str(c.orchestrator.get_status(sid).status) == "Succeeded"


def test_hook_cost(make_spec, local_host):
    spec = make_spec(*[{}] * 100)
    rt = SessionRuntime("id", "demo", "Failed",
                        [StepRuntime(f"s{i}", "Succeeded") for i in range(100)])
    rt.steps[-1].status = "Failed"
    t = time.perf_counter()
    for _ in range(100):
        build_execution_finished(rt, spec, local_host, "a/b.yaml", "manual", False, "a")
    assert (time.perf_counter() - t) / 100 < 0.005
