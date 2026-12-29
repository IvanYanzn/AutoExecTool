from __future__ import annotations

from typing import Any

from PySide6.QtWidgets import QCheckBox, QGroupBox, QHBoxLayout, QLineEdit, QWidget

from autoexectool.notification.models import Recipient
from autoexectool.notification.sanitize import mask_email, mask_mobile
from autoexectool.ui.pages.notification.common import (
    FormDialog,
    ListTab,
    add_row,
    confirm,
    fill_table,
    form_layout,
    muted,
    state_text,
)


class RecipientDialog(FormDialog):
    def __init__(self, parent: QWidget | None, service: Any, r: Recipient | None = None) -> None:
        super().__init__(parent, "编辑接收人" if r else "新增接收人", 520)
        self.service = service
        self.r = r or Recipient("", "")
        form = form_layout()
        self.enabled_box = QCheckBox("启用")
        self.enabled_box.setChecked(self.r.enabled)
        self.name_edit = QLineEdit(self.r.name)
        self.name_edit.setMaxLength(64)
        self.email_edit = QLineEdit(self.r.email)
        self.email_edit.setPlaceholderText("name@example.com")
        self.mobile_edit = QLineEdit(self.r.mobile)
        self.mobile_edit.setPlaceholderText("用于在企业微信、钉钉群内 @")
        name_row = QWidget()
        nl = QHBoxLayout(name_row)
        nl.setContentsMargins(0, 0, 0, 0)
        nl.addWidget(self.name_edit, 1)
        nl.addWidget(self.enabled_box)
        add_row(form, "名称 *", name_row, 90)
        add_row(form, "邮箱", self.email_edit, 90)
        add_row(form, "手机号", self.mobile_edit, 90)
        self.body.addLayout(form)

        box = QGroupBox("外部应用 ID（选填）")
        ids = form_layout(box)
        self.id_edits: dict[str, QLineEdit] = {}
        for key, adapter in service.registry.identities().items():
            edit = QLineEdit(self.r.external_ids.get(key, ""))
            edit.setPlaceholderText(adapter.identity_help)
            edit.setToolTip(adapter.identity_help)
            self.id_edits[key] = edit
            add_row(ids, adapter.identity_label, edit, 90)
        self.body.addWidget(box)

        tail = form_layout()
        self.remark_edit = QLineEdit(self.r.remark)
        self.remark_edit.setMaxLength(500)
        self.remark_edit.setPlaceholderText("请勿填写证件号等与工作联系无关的信息")
        add_row(tail, "备注", self.remark_edit, 90)
        self.body.addLayout(tail)
        self.finish_layout()

    def save(self) -> bool:
        self.service.save_recipient(Recipient(
            self.r.id, self.name_edit.text(), self.email_edit.text(), self.mobile_edit.text(),
            {k: e.text() for k, e in self.id_edits.items()}, self.enabled_box.isChecked(),
            self.remark_edit.text(),
        ))
        return True


class RecipientsTab(ListTab):
    headers = ("名称", "状态", "邮箱", "手机号", "已配置的外部 ID", "备注")

    def __init__(self, service: Any) -> None:
        super().__init__(service)
        self.layout_.insertWidget(
            0, muted("仅录入工作联系所需的信息，并确保本人知悉或已获所在组织授权。")
        )
        self.add_actions(("新增", self.add), ("编辑", self.edit), ("启用/停用", self.toggle),
                         ("删除", self.delete))
        self.search = QLineEdit()
        self.search.setPlaceholderText("搜索名称、邮箱、手机号")
        self.search.setClearButtonEnabled(True)
        self.search.setMaximumWidth(260)
        self.search.textChanged.connect(lambda *_: self.refresh())
        self.toolbar.addWidget(self.search)
        self.layout_.addWidget(self.table, 1)

    def load(self) -> None:
        needle = self.search.text().strip().lower()
        labels = {k: a.label for k, a in self.service.registry.identities().items()}
        items = [r for r in self.service.list_recipients()
                 if not needle or needle in f"{r.name} {r.email} {r.mobile}".lower()]
        self._items = {r.id: r for r in items}
        fill_table(self.table, (
            (r.id, (r.name, state_text(r.enabled), mask_email(r.email), mask_mobile(r.mobile),
                    "、".join(labels.get(k, k) for k in r.external_ids), r.remark))
            for r in items
        ))

    def _open(self, r: Recipient | None) -> None:
        if RecipientDialog(self, self.service, r).exec():
            self.refresh()

    def add(self) -> None:
        self._open(None)

    def edit(self) -> None:
        r = self.current()
        if r:
            self._open(r)

    def toggle(self) -> None:
        r = self.current()
        if r:
            self.act(lambda: self.service.set_recipient_enabled(r.id, not r.enabled))

    def delete(self) -> None:
        r = self.current()
        if not r:
            return
        usage = self.service.recipient_usage(r.id)
        text = f"确定删除接收人「{r.name}」？"
        if usage:
            lines = "\n".join(f"· {n}" + ("（删除后将停用）" if off else "") for n, off in usage)
            text += f"\n\n将从以下推送规则中移除该接收人：\n{lines}"
        if confirm(self, text):
            self.act(lambda: self.service.delete_recipient(r.id, detach=True))
