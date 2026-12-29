from __future__ import annotations

from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QComboBox, QPlainTextEdit, QSplitter

from autoexectool.notification.models import STATUS_LABELS
from autoexectool.ui.pages.notification.common import (
    ListTab,
    button,
    confirm,
    fill_table,
    selected_id,
)

_SOURCES = {"test": "发送测试", "api": "接口调用"}


class RecordsTab(ListTab):
    headers = ("时间", "状态", "事件", "规则", "渠道", "耗时", "标题")

    def __init__(self, service: Any) -> None:
        super().__init__(service)
        self.status_combo = QComboBox()
        self.status_combo.addItem("全部状态", "")
        for key, label in STATUS_LABELS.items():
            self.status_combo.addItem(label, key)
        self.channel_combo = QComboBox()
        self.channel_combo.setMinimumWidth(160)
        self.status_combo.activated.connect(lambda *_: self.refresh())
        self.channel_combo.activated.connect(lambda *_: self.refresh())
        self.toolbar.addWidget(self.status_combo)
        self.toolbar.addWidget(self.channel_combo)
        self.toolbar.addWidget(button("刷新", self.refresh))
        self.toolbar.addStretch(1)
        self.toolbar.addWidget(button("清空", self.clear))

        self.detail = QPlainTextEdit()
        self.detail.setReadOnly(True)
        self.detail.setPlaceholderText("选择一条记录查看详情。记录保留最近 30 天。")
        split = QSplitter(Qt.Orientation.Vertical)
        split.addWidget(self.table)
        split.addWidget(self.detail)
        split.setSizes([320, 180])
        self.layout_.addWidget(split, 1)
        self.table.itemSelectionChanged.connect(self._show)

    def load(self) -> None:
        chosen = self.channel_combo.currentData() or ""
        self.channel_combo.clear()
        self.channel_combo.addItem("全部渠道", "")
        for c in self.service.list_channels():
            self.channel_combo.addItem(c.name, c.id)
        self.channel_combo.setCurrentIndex(max(0, self.channel_combo.findData(chosen)))
        items = self.service.list_records(self.status_combo.currentData(),
                                          self.channel_combo.currentData())
        self._items = {r.id: r for r in items}
        catalog = self.service.dispatcher.catalog
        fill_table(self.table, (
            (r.id, (f"{r.created_at.astimezone():%Y-%m-%d %H:%M:%S}",
                    STATUS_LABELS.get(r.status, r.status),
                    catalog.label(r.event_code) if r.event_code
                    else _SOURCES.get(r.source, r.source),
                    r.rule_name or "—", r.channel_name, f"{r.duration_ms} ms", r.title))
            for r in items
        ))
        self._show()

    def _show(self) -> None:
        r = self._items.get(selected_id(self.table))
        if r is None:
            self.detail.clear()
            return
        lines = [f"结果：{STATUS_LABELS.get(r.status, r.status)}　{r.detail}"]
        if r.delivered:
            lines.append("已覆盖：" + "、".join(r.delivered))
        if r.missed:
            lines.append("未覆盖：" + "；".join(r.missed))
        if r.attempts > 1:
            lines.append(f"尝试次数：{r.attempts}")
        if r.ref_id:
            lines.append(f"关联 ID：{r.ref_id}")
        self.detail.setPlainText("\n".join(lines) + f"\n\n{r.title}\n{r.body}")

    def clear(self) -> None:
        if confirm(self, "确定清空全部推送记录？"):
            self.act(self.service.clear_records)
