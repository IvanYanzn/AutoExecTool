from __future__ import annotations

import json
import threading

import httpx
import pytest

from autoexectool.domain.enums import OsType, ProtocolType
from autoexectool.domain.models import ActionResult, Host, PlaybookSpec, StageSpec, StepSpec
from autoexectool.notification.bootstrap import build_notification
from autoexectool.notification.channels import http
from autoexectool.notification.channels.base import ChannelAdapter, SendOutcome
from autoexectool.storage.db import create_engine_for_paths, init_db, make_session_factory
from autoexectool.storage.paths import resolve_data_paths


class FakeChannel(ChannelAdapter):
    type = "fake"
    label = "Fake"

    def __init__(self) -> None:
        self.sent = []
        self.outcomes: list[SendOutcome] = []
        self.gate: threading.Event | None = None

    def send(self, config, message, targets):
        if self.gate is not None:
            self.gate.wait(10)
        self.sent.append(message)
        return self.outcomes.pop(0) if self.outcomes else SendOutcome(True, "ok")


class FakeHttp:
    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.status = 200
        self.reply: object = {"errcode": 0, "code": 0}
        self.error: Exception | None = None

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.error:
            raise self.error
        return httpx.Response(self.status, json=self.reply)

    @property
    def body(self) -> dict:
        return json.loads(self.requests[-1].content)


class FakeAction:
    type = "test.fake"
    os = "any"

    def __init__(self) -> None:
        self.hook = None

    def validate(self, params):
        if params.get("invalid"):
            raise ValueError("bad params")

    def execute(self, ctx, params):
        if self.hook:
            self.hook(ctx)
        if params.get("fail"):
            return ActionResult(False, 3, "命令失败", stderr="line1\nboom password=hunter2")
        return ActionResult(True, 0, "ok")


@pytest.fixture
def fake_http(monkeypatch):
    fake = FakeHttp()
    monkeypatch.setattr(http, "transport", httpx.MockTransport(fake))
    return fake


@pytest.fixture
def notify(tmp_path):
    paths = resolve_data_paths(tmp_path / "data")
    engine = create_engine_for_paths(paths)
    init_db(engine)
    bus, service = build_notification(
        make_session_factory(engine), keys_dir=paths.keys, logs_dir=paths.logs_exec,
        verify=lambda p: p == "pass1234", password_set=lambda: True,
    )
    service.registry.register(FakeChannel())
    service.retry_delay = 0.05
    service.bus = bus
    service.paths = paths
    service.fake = service.registry.get("fake")
    yield service
    if service.fake.gate:
        service.fake.gate.set()
    service.shutdown(2)
    engine.dispose()


@pytest.fixture
def local_host():
    return Host("local", "local", "127.0.0.1", 0, OsType.WINDOWS, ProtocolType.LOCAL)


@pytest.fixture
def make_spec():
    def build(*steps: dict, name: str = "demo") -> PlaybookSpec:
        items = [StepSpec(f"s{i}", "test.fake", dict(p)) for i, p in enumerate(steps or ({},))]
        return PlaybookSpec(name=name, stages=[StageSpec("main", items)])

    return build


@pytest.fixture
def fake_action():
    return FakeAction()
