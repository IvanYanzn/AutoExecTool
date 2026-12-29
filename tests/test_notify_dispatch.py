import json
import os
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from autoexectool.app.container import build_container
from autoexectool.events import Event
from autoexectool.notification.dispatch import matches, read_excerpt
from autoexectool.notification.models import ChannelDraft, Recipient, Rule
from autoexectool.notification.templating import Template

WECOM = "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=0123456789abcdef0123"


@pytest.fixture
def cid(notify):
    notify.set_enabled(True)
    return notify.save_channel(ChannelDraft("f", "fake"))


def emit(notify, code="execution.failed", dedup="", **data):
    data = {"subject": "demo", "playbook_name": "demo", **data}
    notify.bus.emit_lazy(lambda: Event(code, data, dedup))
    assert notify.flush(5)


def test_switch_off_by_default(notify):
    cid = notify.save_channel(ChannelDraft("f", "fake"))
    notify.save_rule(Rule("r", ["execution.failed"], [cid]))
    emit(notify)
    assert not notify.enabled and notify.fake.sent == []
    notify.set_enabled(True)
    emit(notify, "execution.started")
    assert notify.fake.sent == []
    emit(notify)
    assert notify.fake.sent[0].level == "error"


def test_multiple_rules_and_dedup(notify, cid):
    notify.save_rule(Rule("a", ["schedule.trigger_failed"], [cid]))
    notify.save_rule(Rule("b", ["schedule.trigger_failed"], [cid]))
    notify.save_rule(Rule("c", ["schedule.trigger_failed"], [cid], enabled=False))
    emit(notify, "schedule.trigger_failed", "k")
    emit(notify, "schedule.trigger_failed", "k")
    assert sorted(r.rule_name for r in notify.list_records()) == ["a", "b"]


def test_filters():
    rule = Rule("r", ["e"], ["c"], triggers=["schedule"], paths=["Prod/*"])

    def ev(**kw):
        return Event("e", kw)

    assert matches(rule, ev(trigger="schedule", playbook_path="prod/a/b.yaml"))
    assert not matches(rule, ev(trigger="manual", playbook_path="prod/a.yaml"))
    assert not matches(rule, ev(trigger="schedule", playbook_path="dev/a.yaml"))
    assert not matches(rule, ev(trigger="schedule"))


def test_template_fallback_and_empty_lines(notify, cid):
    notify.save_rule(Rule("r", ["execution.failed", "custom.x"], [cid], template_id="gone"))
    emit(notify, summary="oops token=abc123secret")
    rec = notify.list_records()[0]
    assert rec.template_id == "default" and "gone" in rec.detail
    assert "退出码" not in rec.body and "abc123secret" not in rec.body
    emit(notify, "custom.x")
    assert "对象：demo" in notify.fake.sent[-1].body


def test_placeholder_not_reexpanded():
    t = Template("t", "t", "{{a}}", "{{a}}")
    assert t.render("e", {"a": "{{b}}", "b": "X"}) == ("{{b}}", "{{b}}")


def test_recipients(notify, cid, fake_http):
    wid = notify.save_channel(ChannelDraft("w", "wecom", {}, {"webhook_url": WECOM}))
    a = notify.save_recipient(Recipient("", "甲", external_ids={"wecom": "zhangsan"}))
    b = notify.save_recipient(Recipient("", "乙", email="b@e.com"))
    c = notify.save_recipient(Recipient("", "丙", external_ids={"wecom": "lisi"}))
    notify.save_rule(Rule("r", ["execution.failed"], [wid], [a, b, c]))
    notify.set_recipient_enabled(c, False)
    emit(notify)
    raw = fake_http.requests[-1].content.decode()
    assert "zhangsan" in raw and "lisi" not in raw
    rec = notify.list_records()[0]
    assert rec.status == "partial" and rec.delivered == ("甲",) and len(rec.missed) == 2


def test_excerpt_path_escape(tmp_path):
    (tmp_path / "logs").mkdir()
    (tmp_path / "x.err").write_text("secret")
    assert read_excerpt(tmp_path / "logs", "..", "x") == ""
    (tmp_path / "logs" / "s").mkdir()
    assert read_excerpt(tmp_path / "logs", "s", "../../x") == ""


def test_end_to_end_excerpt(tmp_path, fake_action, make_spec, local_host):
    c = build_container(tmp_path / "data")
    c.actions.register(fake_action)
    svc = c.notification
    svc.set_desktop_notifier(lambda *a: True)
    cid = svc.save_channel(ChannelDraft("sys", "system"))
    svc.save_rule(Rule("with", ["execution.failed"], [cid], include_error_output=True))
    svc.save_rule(Rule("without", ["execution.failed"], [cid]))
    svc.set_enabled(True)
    sid = c.orchestrator.start(make_spec({"fail": 1}), local_host)
    assert svc.flush(5)
    recs = {r.rule_name: r for r in svc.list_records()}
    assert "boom" in recs["with"].body and "hunter2" not in recs["with"].body
    assert "boom" not in recs["without"].body
    assert recs["with"].ref_id == sid and recs["with"].status == "success"
    svc.shutdown(1)


def test_cli_delivers_before_exit_without_unlock(tmp_path):
    got = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            time.sleep(0.3)
            got.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            self.send_response(200)
            self.end_headers()

        def log_message(self, *a):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    secret = "CLIHOOKSECRET0123456789"
    root = tmp_path / "data"
    c = build_container(root)
    c.master_keys.initialize("pass1234")
    url = f"http://127.0.0.1:{server.server_port}/{secret}"
    cid = c.notification.save_channel(ChannelDraft("hook", "webhook", {}, {"url": url}))
    c.notification.save_rule(Rule("r", ["execution.succeeded"], [cid]))
    c.notification.set_enabled(True)
    c.engine.dispose()
    pb = tmp_path / "p.yaml"
    pb.write_text("name: cli\nstages:\n  - name: m\n    steps:\n"
                  "      - {id: a, action: delay, seconds: 0}\n", encoding="utf-8")
    env = {**os.environ, "AUTOEXECTOOL_DATA": str(root), "PYTHONIOENCODING": "utf-8",
           "NO_PROXY": "*",
           "PYTHONPATH": os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src")}
    try:
        proc = subprocess.run(
            [sys.executable, "-c", "from autoexectool.cli.main import main; main()",
             "run", str(pb)], env=env, capture_output=True, timeout=60)
    finally:
        server.shutdown()
    assert proc.returncode == 0, proc.stderr.decode("utf-8", "replace")
    assert len(got) == 1 and got[0]["context"]["event_code"] == "execution.succeeded"
    for f in root.rglob("*"):
        if f.is_file():
            assert secret.encode() not in f.read_bytes(), f
