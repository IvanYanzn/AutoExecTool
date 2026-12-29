from __future__ import annotations

from collections.abc import Callable
from typing import Any

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QVBoxLayout,
    QWidget,
)

from autoexectool.notification.channels.base import RecipientMode
from autoexectool.notification.models import (
    STATUS_LABELS,
    AuthRequired,
    ChannelDraft,
    ChannelView,
    DeliveryResult,
)
from autoexectool.ui.dialogs import master_password
from autoexectool.ui.pages.notification.common import (
    Background,
    CheckList,
    FormDialog,
    ListTab,
    add_row,
    button,
    confirm,
    fill_table,
    form_layout,
    guarded,
    muted,
    state_text,
)
from autoexectool.ui.pages.notification.form import ConfigForm


def result_text(result: DeliveryResult) -> str:
    text = f"{STATUS_LABELS[str(result.status)]}：{result.detail}"
    if result.delivered_to:
        text += "\n已覆盖：" + "、".join(result.delivered_to)
    if result.missed:
        text += "\n未覆盖：" + "；".join(result.missed)
    return text


class ChannelDialog(FormDialog):
    def __init__(self, parent: QWidget | None, service: Any, master_keys: Any,
                 channel: ChannelView | None = None) -> None:
        super().__init__(parent, "编辑渠道" if channel else "新增渠道", 600)
        self.service = service
        self.master_keys = master_keys
        self.channel = channel
        self.grant = ""
        self._bg = Background(self)

        top = form_layout()
        self.name_edit = QLineEdit(channel.name if channel else "")
        self.name_edit.setMaxLength(64)
        self.name_edit.setPlaceholderText("例如：运维告警群")
        self.type_combo = QComboBox()
        for adapter in service.registry.all():
            self.type_combo.addItem(adapter.label, adapter.type)
        if channel:
            self.type_combo.setCurrentIndex(self.type_combo.findData(channel.type))
            self.type_combo.setEnabled(False)
        self.enabled_box = QCheckBox("启用")
        self.enabled_box.setChecked(channel.enabled if channel else True)
        name_row = QWidget()
        nl = QHBoxLayout(name_row)
        nl.setContentsMargins(0, 0, 0, 0)
        nl.addWidget(self.name_edit, 1)
        nl.addWidget(self.enabled_box)
        add_row(top, "名称 *", name_row)
        add_row(top, "类型", self.type_combo)
        self.body.addLayout(top)
        self.guide = muted()
        self.body.addWidget(self.guide)
        if channel and channel.secrets_broken:
            warn = QLabel("已保存的密钥无法在本机解密，请重新填写。")
            warn.setStyleSheet("color: #B42318;")
            self.body.addWidget(warn)

        self.holder = QVBoxLayout()
        self.body.addLayout(self.holder)
        self.form: ConfigForm | None = None

        bottom = form_layout()
        self.remark_edit = QLineEdit(channel.remark if channel else "")
        add_row(bottom, "备注", self.remark_edit)
        self.body.addLayout(bottom)

        test_box = self.test_box = QGroupBox("发送测试")
        tl = QVBoxLayout(test_box)
        self.test_email = QLineEdit()
        self.test_email.setPlaceholderText("测试收件地址，留空则使用发件地址")
        self.test_people = CheckList(80)
        for r in service.list_recipients():
            if r.enabled:
                self.test_people.add(r.id, r.name)
        self.test_people_tip = muted("可勾选接收人，验证 @ 或透传是否生效：")
        tl.addWidget(self.test_email)
        tl.addWidget(self.test_people_tip)
        tl.addWidget(self.test_people)
        row = QHBoxLayout()
        self.btn_test = button("发送测试", self.run_test)
        self.test_result = QLabel("")
        self.test_result.setWordWrap(True)
        self.test_result.setTextFormat(Qt.TextFormat.PlainText)
        row.addWidget(self.btn_test)
        row.addWidget(self.test_result, 1)
        tl.addLayout(row)
        self.body.addWidget(test_box)
        self.finish_layout()

        self.type_combo.currentIndexChanged.connect(self._rebuild)
        self._rebuild()

    def _rebuild(self) -> None:
        if self.form is not None:
            self.holder.removeWidget(self.form)
            self.form.hide()
            self.form.deleteLater()
        adapter = self.service.registry.get(self.type_combo.currentData())
        ch = self.channel
        hints = ch.secret_hints if ch and not ch.secrets_broken else {}
        self.form = ConfigForm(adapter, ch.config if ch else {}, hints, self._reveal)
        self.holder.addWidget(self.form)
        self.guide.setText(adapter.guide)
        self.test_email.setVisible(adapter.accepts_email)
        pick = (adapter.recipient_mode in (RecipientMode.MENTION, RecipientMode.PASSTHROUGH)
                and self.test_people.count() > 0)
        self.test_people.setVisible(pick)
        self.test_people_tip.setVisible(pick)
        self.test_result.clear()
        if self.isVisible():
            self.form.show()
            self.fit()

    def _authorize(self) -> bool:
        assert self.channel is not None
        cid = self.channel.id
        if self.service.is_authorized(cid, self.grant):
            return True
        self.grant = master_password.prompt_verify_master(
            self, lambda pwd: self.service.authorize(cid, pwd)
        )
        return bool(self.grant)

    def _reveal(self, key: str) -> Any:
        if not self._authorize():
            return None
        out: list[Any] = []
        guarded(self, lambda: out.append(
            self.service.reveal_secret(self.channel.id, key, self.grant)))
        return out[0] if out else None

    def draft(self) -> ChannelDraft:
        assert self.form is not None
        return ChannelDraft(
            id=self.channel.id if self.channel else "",
            name=self.name_edit.text(),
            type=self.type_combo.currentData(),
            config=self.form.config(),
            secrets=self.form.secrets(),
            enabled=self.enabled_box.isChecked(),
            remark=self.remark_edit.text(),
        )

    def _with_auth(self, fn: Callable[[], Any]) -> bool:
        try:
            fn()
        except AuthRequired:
            if not self._authorize():
                return False
            fn()
        return True

    def save(self) -> bool:
        draft = self.draft()
        if self.service.needs_password_setup(draft):
            if not confirm(self, "保存密钥前需要先设置主密码，"
                           "之后查看密钥时要用它验证。\n现在设置吗？",
                           "尚未设置主密码"):
                return False
            if not master_password.prompt_initialize_master(self, self.master_keys):
                return False
        return self._with_auth(lambda: self.service.save_channel(draft, self.grant))

    def begin_test(self) -> None:
        """从列表进入测试：无需补充信息时直接发送，否则定位到测试区域。"""
        self._scroll.ensureWidgetVisible(self.test_box)
        if not self.test_email.isHidden():
            self.test_email.setFocus()
        elif not self.test_people.isHidden():
            self.btn_test.setFocus()
        else:
            self.run_test()

    def run_test(self) -> None:
        if self._bg.busy:
            return
        guarded(self, self._start_test)

    def _start_test(self) -> None:
        draft = self.draft()
        adapter = self.form.adapter  # type: ignore[union-attr]
        email = ""
        people: list[str] = []
        if adapter.accepts_email:
            email = self.test_email.text().strip() or draft.config.get("from_addr", "")
        elif not self.test_people.isHidden():
            people = self.test_people.checked()
        grant = self.grant
        self.btn_test.setEnabled(False)
        self.test_result.setStyleSheet("")
        self.test_result.setText("正在发送…")
        self._bg.run(
            lambda: self.service.test_channel(draft, grant=grant, recipient_ids=people,
                                              test_email=email),
            self._tested,
        )

    def _tested(self, result: DeliveryResult | None, error: Exception | None) -> None:
        self.btn_test.setEnabled(True)
        if isinstance(error, AuthRequired):
            self.test_result.clear()
            if self._authorize():
                self.run_test()
            return
        if error is not None:
            self.test_result.setStyleSheet("color: #B42318;")
            self.test_result.setText(str(error))
            return
        assert result is not None
        color = {"success": "#067647", "failed": "#B42318"}.get(str(result.status), "#B54708")
        self.test_result.setStyleSheet(f"color: {color};")
        self.test_result.setText(result_text(result))

    def done(self, code: int) -> None:
        self.service.revoke(self.grant)
        self.grant = ""
        super().done(code)


class ChannelsTab(ListTab):
    headers = ("名称", "类型", "状态", "配置摘要", "最近一次结果")

    def __init__(self, service: Any, master_keys: Any) -> None:
        super().__init__(service)
        self.master_keys = master_keys
        self.add_actions(("新增", self.add), ("编辑", self.edit), ("启用/停用", self.toggle),
                         ("发送测试", self.test), ("删除", self.delete))
        self.layout_.addWidget(self.table, 1)

    def load(self) -> None:
        items = self.service.list_channels()
        latest = self.service.latest_records()
        self._items = {c.id: c for c in items}
        rows = []
        for c in items:
            rec = latest.get(c.id)
            last = (f"{STATUS_LABELS.get(rec.status, rec.status)} · "
                    f"{rec.created_at.astimezone():%m-%d %H:%M}") if rec else "—"
            state = "密钥需重新填写" if c.secrets_broken else state_text(c.enabled)
            rows.append((c.id, (c.name, c.type_label, state, c.summary, last)))
        fill_table(self.table, rows)

    def _open(self, channel: ChannelView | None, test: bool = False) -> None:
        dialog = ChannelDialog(self, self.service, self.master_keys, channel)
        if test:
            QTimer.singleShot(0, dialog.begin_test)
        dialog.exec()
        dialog.deleteLater()
        self.refresh()

    def add(self) -> None:
        self._open(None)

    def edit(self, test: bool = False) -> None:
        ch = self.current()
        if ch is None:
            return
        if not ch.supported:
            QMessageBox.information(self, "提示", "当前版本不支持该渠道类型，只能删除。")
            return
        self._open(ch, test)

    def test(self) -> None:
        self.edit(test=True)

    def toggle(self) -> None:
        ch = self.current()
        if ch:
            self.act(lambda: self.service.set_channel_enabled(ch.id, not ch.enabled))

    def delete(self) -> None:
        ch = self.current()
        if ch and confirm(self, f"确定删除渠道「{ch.name}」？"):
            self.act(lambda: self.service.delete_channel(ch.id))
