from __future__ import annotations

from dataclasses import replace
from typing import Any

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QVBoxLayout,
    QWidget,
)

from autoexectool.notification.models import Rule
from autoexectool.notification.sanitize import mask_email
from autoexectool.ui.pages.notification.common import (
    CheckList,
    FormDialog,
    ListTab,
    button,
    confirm,
    fill_table,
    muted,
    state_text,
)
from autoexectool.ui.pages.notification.form import Collapsible


def _group(title: str) -> tuple[QGroupBox, QVBoxLayout]:
    box = QGroupBox(title)
    return box, QVBoxLayout(box)


class RuleDialog(FormDialog):
    def __init__(self, parent: QWidget | None, service: Any, rule: Rule | None = None) -> None:
        super().__init__(parent, "编辑推送规则" if rule and rule.id else "新增推送规则", 860)
        self.service = service
        self.dispatcher = service.dispatcher
        catalog = self.dispatcher.catalog
        self.rule = rule or Rule("", events=[e.code for e in catalog.all() if e.default_selected])
        self.saved: Rule | None = None

        head = QHBoxLayout()
        self.name_edit = QLineEdit(self.rule.name)
        self.name_edit.setMaxLength(64)
        self.name_edit.setPlaceholderText("例如：生产发布失败告警")
        self.enabled_box = QCheckBox("启用")
        self.enabled_box.setChecked(self.rule.enabled)
        head.addWidget(QLabel("名称 *"))
        head.addWidget(self.name_edit, 1)
        head.addWidget(self.enabled_box)
        self.body.addLayout(head)

        box, lay = _group("推送事件")
        self.event_boxes: dict[str, QCheckBox] = {}
        groups = [(g, [(e.code, e.label, e.description) for e in items])
                  for g, items in catalog.groups().items()]
        unknown = [(c, c, "当前版本不认识的事件") for c in self.rule.events if not catalog.get(c)]
        if unknown:
            groups.append(("未知事件", unknown))
        for group, items in groups:
            row = QHBoxLayout()
            label = QLabel(group)
            label.setFixedWidth(80)
            row.addWidget(label)
            for code, text, tip in items:
                cb = QCheckBox(text)
                cb.setToolTip(tip)
                cb.setChecked(code in self.rule.events)
                cb.toggled.connect(self._events_changed)
                self.event_boxes[code] = cb
                row.addWidget(cb)
            row.addStretch(1)
            lay.addLayout(row)
        self.excerpt_box = QCheckBox("失败通知附带最后几行错误输出")
        self.excerpt_box.setChecked(self.rule.include_error_output)
        self.excerpt_box.clicked.connect(self._excerpt_clicked)
        lay.addWidget(self.excerpt_box)
        self.body.addWidget(box)

        cols = QHBoxLayout()
        box, lay = _group("推送渠道")
        self.channels = CheckList(150)
        for c in service.list_channels():
            text = f"{c.name}（{c.type_label}）" + ("" if c.enabled else "［已停用］")
            self.channels.add(c.id, text, c.id in self.rule.channel_ids)
        lay.addWidget(self.channels)
        lay.addStretch(1)
        cols.addWidget(box, 1)

        box, lay = _group("接收人")
        search = QLineEdit()
        search.setPlaceholderText("搜索接收人")
        search.setClearButtonEnabled(True)
        self.people = CheckList(104)
        for r in service.list_recipients():
            text = r.name + (f"  {mask_email(r.email)}" if r.email else "")
            text += "" if r.enabled else "［已停用］"
            self.people.add(r.id, text, r.id in self.rule.recipient_ids,
                            f"{r.name} {r.email} {r.mobile}")
        search.textChanged.connect(self.people.filter)
        lay.addWidget(search)
        lay.addWidget(self.people)
        cols.addWidget(box, 1)
        self.body.addLayout(cols)

        self.coverage = muted()
        self.body.addWidget(self.coverage)
        self.channels.itemChanged.connect(lambda *_: self._update_coverage())
        self.people.itemChanged.connect(lambda *_: self._update_coverage())

        box, lay = _group("消息模板")
        row = QHBoxLayout()
        self.template_combo = QComboBox()
        for t in service.templates.list():
            self.template_combo.addItem(t.name, t.id)
        idx = self.template_combo.findData(self.rule.template_id)
        if idx < 0:
            self.template_combo.addItem(f"{self.rule.template_id}（不存在）", self.rule.template_id)
            idx = self.template_combo.count() - 1
        self.template_combo.setCurrentIndex(idx)
        self.preview_combo = QComboBox()
        row.addWidget(self.template_combo)
        row.addStretch(1)
        row.addWidget(QLabel("预览"))
        row.addWidget(self.preview_combo)
        lay.addLayout(row)
        self.preview = QPlainTextEdit()
        self.preview.setReadOnly(True)
        self.preview.setFixedHeight(150)
        lay.addWidget(self.preview)
        self.body.addWidget(box)
        self.template_combo.currentIndexChanged.connect(lambda *_: self._update_preview())
        self.preview_combo.currentIndexChanged.connect(lambda *_: self._update_preview())

        filters = QWidget()
        form = QFormLayout(filters)
        form.setContentsMargins(0, 0, 0, 0)
        row = QHBoxLayout()
        self.trigger_boxes: dict[str, QCheckBox] = {}
        for key, text in self.dispatcher.triggers.items():
            cb = QCheckBox(text)
            cb.setChecked(key in self.rule.triggers)
            self.trigger_boxes[key] = cb
            row.addWidget(cb)
        row.addStretch(1)
        form.addRow("触发方式", row)
        self.paths_edit = QPlainTextEdit("\n".join(self.rule.paths))
        self.paths_edit.setFixedHeight(56)
        self.paths_edit.setPlaceholderText("每行一条，相对流程目录，例如 deploy-prod/*")
        form.addRow("流程路径", self.paths_edit)
        row.insertWidget(row.count() - 1, QLabel("（留空表示不过滤）"))
        self.body.addWidget(Collapsible("过滤条件", filters,
                                        bool(self.rule.triggers or self.rule.paths)))
        self.finish_layout()
        self._events_changed()
        self._update_coverage()

    def _events(self) -> list[str]:
        return [c for c, cb in self.event_boxes.items() if cb.isChecked()]

    def _events_changed(self) -> None:
        events = self._events()
        self.excerpt_box.setVisible(self.dispatcher.excerpt_event in events)
        keep = self.preview_combo.currentData()
        self.preview_combo.blockSignals(True)
        self.preview_combo.clear()
        catalog = self.dispatcher.catalog
        for code in events or [e.code for e in catalog.all()]:
            self.preview_combo.addItem(catalog.label(code), code)
        self.preview_combo.setCurrentIndex(max(0, self.preview_combo.findData(keep)))
        self.preview_combo.blockSignals(False)
        self._update_preview()

    def _excerpt_clicked(self, checked: bool) -> None:
        if checked and not confirm(
            self, "错误输出可能包含内部地址、业务数据等脱敏无法识别的内容，"
                  "并将发送到所选渠道。\n确定开启吗？", "附带错误输出"
        ):
            self.excerpt_box.setChecked(False)
        self._update_preview()

    def _update_preview(self) -> None:
        self.preview.setPlainText(self.dispatcher.preview(
            self.template_combo.currentData(), self.preview_combo.currentData() or "",
            self.excerpt_box.isChecked()))

    def _update_coverage(self) -> None:
        lines = self.service.coverage(self.channels.checked(), self.people.checked())
        self.coverage.setText("；".join(lines))
        self.coverage.setVisible(bool(lines))

    def collect(self) -> Rule:
        events = self._events()
        return Rule(
            id=self.rule.id,
            name=self.name_edit.text().strip(),
            enabled=self.enabled_box.isChecked(),
            events=events,
            channel_ids=self.channels.checked(),
            recipient_ids=self.people.checked(),
            template_id=self.template_combo.currentData(),
            triggers=[k for k, cb in self.trigger_boxes.items() if cb.isChecked()],
            paths=[p for p in self.paths_edit.toPlainText().splitlines() if p.strip()],
            include_error_output=(self.excerpt_box.isChecked()
                                  and self.dispatcher.excerpt_event in events),
        )

    def save(self) -> bool:
        rule = self.collect()
        self.service.check_rule(rule)
        warnings = self.service.rule_warnings(rule)
        if warnings and not confirm(self, "\n".join(warnings) + "\n\n仍然保存吗？"):
            return False
        rule.id = self.service.save_rule(rule)
        self.saved = rule
        return True


class RulesTab(ListTab):
    headers = ("名称", "状态", "事件", "渠道", "接收人", "模板", "过滤条件")
    goto_channels = Signal()
    rule_enabled = Signal()

    def __init__(self, service: Any) -> None:
        super().__init__(service)
        self.guide = QWidget()
        row = QHBoxLayout(self.guide)
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(muted("还没有推送渠道。请先添加一个渠道，再配置推送规则。"), 1)
        row.addWidget(button("去添加渠道", self.goto_channels.emit))
        self.layout_.insertWidget(0, self.guide)
        self.add_actions(("新增", self.add), ("编辑", self.edit), ("复制", self.copy),
                         ("启用/停用", self.toggle), ("删除", self.delete))
        self.layout_.addWidget(self.table, 1)

    def load(self) -> None:
        d = self.service.dispatcher
        channels = {c.id: c.name for c in self.service.list_channels()}
        people = {r.id: r.name for r in self.service.list_recipients()}
        self.guide.setVisible(not channels)
        rules = self.service.list_rules()
        self._items = {r.id: r for r in rules}
        rows = []
        for r in rules:
            t = self.service.templates.get(r.template_id)
            filters = [d.triggers.get(k, k) for k in r.triggers] + r.paths
            rows.append((r.id, (
                r.name, state_text(r.enabled),
                "、".join(d.catalog.label(e) for e in r.events),
                "、".join(channels.get(c, "?") for c in r.channel_ids),
                "、".join(people.get(p, "?") for p in r.recipient_ids) or "—",
                t.name if t else "默认模板",
                "、".join(filters) or "全部",
            )))
        fill_table(self.table, rows)

    def _open(self, rule: Rule | None) -> None:
        if not self.service.list_channels():
            if confirm(self, "还没有推送渠道，现在去添加吗？"):
                self.goto_channels.emit()
            return
        dialog = RuleDialog(self, self.service, rule)
        if dialog.exec() and dialog.saved:
            self.refresh()
            if dialog.saved.enabled:
                self.rule_enabled.emit()

    def add(self) -> None:
        self._open(None)

    def edit(self) -> None:
        rule = self.current()
        if rule:
            self._open(rule)

    def copy(self) -> None:
        rule = self.current()
        if rule:
            self._open(replace(rule, id="", name=f"{rule.name[:60]} 副本",
                               include_error_output=False))

    def toggle(self) -> None:
        rule = self.current()
        if rule and self.act(lambda: self.service.set_rule_enabled(rule.id, not rule.enabled)):
            if not rule.enabled:
                self.rule_enabled.emit()

    def delete(self) -> None:
        rule = self.current()
        if rule and confirm(self, f"确定删除推送规则「{rule.name}」？"):
            self.act(lambda: self.service.delete_rule(rule.id))
