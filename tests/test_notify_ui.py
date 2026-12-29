import os
import time
from types import SimpleNamespace

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtWidgets import QApplication, QMessageBox, QPushButton  # noqa: E402

from autoexectool.notification.models import ChannelDraft, Message, Recipient  # noqa: E402
from autoexectool.ui.dialogs import master_password  # noqa: E402
from autoexectool.ui.pages.notification import (  # noqa: E402
    NotificationPage,  # noqa: E402
    channels_tab,
    page,
    rules_tab,
)
from autoexectool.ui.pages.notification.channels_tab import ChannelDialog  # noqa: E402
from autoexectool.ui.pages.notification.recipients_tab import RecipientDialog  # noqa: E402
from autoexectool.ui.pages.notification.rules_tab import RuleDialog  # noqa: E402

URL = "https://oapi.dingtalk.com/robot/send?access_token=0123456789abcdef0123"


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture(autouse=True)
def popups(app, monkeypatch):
    seen = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *a: seen.append(a[2]))
    monkeypatch.setattr(QMessageBox, "information", lambda *a: seen.append(a[2]))
    for mod in (channels_tab, page, rules_tab):
        monkeypatch.setattr(mod, "confirm", lambda *a: True)
    return seen


def wait(app, cond, timeout=5):
    end = time.monotonic() + timeout
    while not cond():
        assert time.monotonic() < end
        app.processEvents()
        time.sleep(0.01)


def make_page(notify):
    return NotificationPage(SimpleNamespace(notification=notify, master_keys=None))


def test_page_and_switch(notify):
    p = make_page(notify)
    p.show()
    assert p.tabs.count() == 4 and not p.switch.isChecked()
    assert p.rules.guide.isVisible()
    p.rules.add()
    assert p.tabs.currentWidget() is p.channels
    p.switch.click()
    assert notify.enabled
    p._timer.stop()
    p.close()
    assert NotificationPage(SimpleNamespace(notification=None)).service is None


def test_dynamic_form_and_validation(notify, popups):
    d = ChannelDialog(None, notify, None)
    for i in range(d.type_combo.count()):
        d.type_combo.setCurrentIndex(i)
        adapter = notify.registry.get(d.type_combo.currentData())
        assert set(d.form.widgets) == {f.key for f in adapter.fields}
    d.type_combo.setCurrentIndex(d.type_combo.findData("dingtalk"))
    d.name_edit.setText("群")
    d.form.widgets["webhook_url"].edit.setText("https://evil.com/x")
    d.btn_save.click()
    assert popups and notify.list_channels() == []
    d.form.widgets["webhook_url"].edit.setText(URL)
    d.btn_save.click()
    assert notify.find_channel("群") is not None


def test_background_test_send(app, notify, fake_http):
    d = ChannelDialog(None, notify, None)
    d.type_combo.setCurrentIndex(d.type_combo.findData("dingtalk"))
    d.form.widgets["webhook_url"].edit.setText(URL)
    d.btn_test.click()
    assert not d.btn_test.isEnabled()
    wait(app, d.btn_test.isEnabled)
    assert d.test_result.text().startswith("成功")


def test_eye_reveal(notify, monkeypatch):
    cid = notify.save_channel(ChannelDraft("群", "dingtalk", {}, {"webhook_url": URL}))
    d = ChannelDialog(None, notify, None, notify.get_channel(cid))
    w = d.form.widgets["webhook_url"]
    assert URL not in w.edit.text() and w.edit.isReadOnly()
    monkeypatch.setattr(master_password, "prompt_verify_master", lambda *a: "")
    w.eye.click()
    assert not w.shown
    monkeypatch.setattr(master_password, "prompt_verify_master", lambda _, f: f("pass1234"))
    w.eye.click()
    assert w.edit.text() == URL and w.timer.isActive()
    w.timer.timeout.emit()
    assert not w.shown and URL not in w.edit.text()
    assert d.save()
    w.eye.click()
    w.edit.setText(URL + "x")
    w.hide_value()
    grant = d.grant
    d.btn_save.click()
    assert not notify.is_authorized(cid, grant)
    assert notify.reveal_secret(cid, "webhook_url", notify.authorize(cid, "pass1234")) == URL + "x"


def test_recipient_and_rule_dialogs(notify, popups):
    r = RecipientDialog(None, notify)
    r.name_edit.setText("张三")
    r.email_edit.setText("z@e.com")
    r.id_edits["wecom"].setText("zs")
    r.btn_save.click()
    notify.save_recipient(Recipient("", "李四", email="l@e.com"))
    notify.save_channel(ChannelDraft("邮件", "email",
                        {"host": "smtp.e.com", "from_addr": "o@e.com"}))

    d = RuleDialog(None, notify)
    assert d.preview.toPlainText()
    d.name_edit.setText("告警")
    d.channels.item(0).setCheckState(Qt.CheckState.Checked)
    d.btn_save.click()
    assert popups
    for i in range(2):
        d.people.item(i).setCheckState(Qt.CheckState.Checked)
    assert "2/2" in d.coverage.text()
    d.btn_save.click()
    rule = notify.list_rules()[0]
    assert len(rule.recipient_ids) == 2
    assert RuleDialog(None, notify, rule).collect() == rule


def test_failure_badge_and_navigation(app, tmp_path):
    from autoexectool.app.container import build_container
    from autoexectool.ui.main_window import MainWindow
    from autoexectool.ui.pages.settings_page import SettingsPage

    c = build_container(tmp_path / "data")
    win = MainWindow(c)
    win.show()
    home = win.stack.widget(0)
    next(b for b in home.findChildren(QPushButton) if b.text() == "去系统设置").click()
    assert win.stack.currentWidget().findChild(SettingsPage) is not None

    nav = win.nav_buttons[win.page_keys.index("notification")]
    p = win.findChild(NotificationPage)
    wait(app, lambda: not p._bg.busy)
    c.notification.send("missing", Message("t", "b"))
    p.poll_failures()
    wait(app, lambda: nav.text() == "消息推送（1）")
    win.goto_page("notification")
    p.tabs.setCurrentWidget(p.records)
    assert nav.text() == "消息推送"
    p.records.table.selectRow(0)
    assert "渠道不存在" in p.records.detail.toPlainText()
    p._timer.stop()
    win.close()
    c.notification.shutdown(1)
