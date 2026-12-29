from __future__ import annotations

from typing import Any

from PySide6.QtCore import QTimer, Signal
from PySide6.QtWidgets import QCheckBox, QHBoxLayout, QLabel, QTabWidget, QVBoxLayout, QWidget

from autoexectool.ui.pages.notification.channels_tab import ChannelsTab
from autoexectool.ui.pages.notification.common import Background, confirm, guarded, muted
from autoexectool.ui.pages.notification.recipients_tab import RecipientsTab
from autoexectool.ui.pages.notification.records_tab import RecordsTab
from autoexectool.ui.pages.notification.rules_tab import RulesTab


def badge(text: str, count: int) -> str:
    if count <= 0:
        return text
    return f"{text}（{'99+' if count > 99 else count}）"


class NotificationPage(QWidget):
    failures_changed = Signal(int)

    def __init__(self, container: Any) -> None:
        super().__init__()
        self.service = getattr(container, "notification", None)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 24, 24, 24)
        head = QHBoxLayout()
        title = QLabel("消息推送")
        title.setObjectName("TitleLabel")
        head.addWidget(title)
        head.addStretch(1)
        layout.addLayout(head)
        if self.service is None:
            layout.addWidget(muted("消息推送模块不可用，请查看应用日志"))
            layout.addStretch(1)
            return

        self.switch = QCheckBox("启用事件推送")
        self.switch.clicked.connect(self._switch_clicked)
        head.addWidget(self.switch)
        layout.addWidget(muted(
            "按规则把执行结果推送到桌面、邮箱或群聊。请勿让流程在错误信息中输出密码等敏感内容。"
        ))

        self.rules = RulesTab(self.service)
        self.channels = ChannelsTab(self.service, container.master_keys)
        self.recipients = RecipientsTab(self.service)
        self.records = RecordsTab(self.service)
        self.tabs = QTabWidget()
        self.tabs.addTab(self.rules, "推送配置")
        self.tabs.addTab(self.channels, "渠道配置")
        self.tabs.addTab(self.recipients, "接收人")
        self.tabs.addTab(self.records, "推送记录")
        layout.addWidget(self.tabs, 1)
        self.tabs.currentChanged.connect(lambda *_: self.refresh())
        self.rules.goto_channels.connect(lambda: self.tabs.setCurrentWidget(self.channels))
        self.rules.rule_enabled.connect(self._offer_enable)

        self._asked = False
        self._bg = Background(self)
        self._timer = QTimer(self)
        self._timer.setInterval(10_000)
        self._timer.timeout.connect(self.poll_failures)
        self._timer.start()
        QTimer.singleShot(0, self.poll_failures)

    def showEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        super().showEvent(event)
        if self.service is not None:
            self.refresh()

    def refresh(self) -> None:
        try:
            self.switch.setChecked(self.service.enabled)
            current = self.tabs.currentWidget()
            current.refresh()  # type: ignore[attr-defined]
            if current is self.records and self.isVisible():
                self.service.mark_failures_seen()
                self._set_failures(0)
        except Exception:  # noqa: BLE001
            pass

    def _switch_clicked(self, checked: bool) -> None:
        guarded(self, lambda: self.service.set_enabled(checked))
        self.refresh()

    def _offer_enable(self) -> None:
        if self._asked or self.service.enabled:
            return
        self._asked = True
        if confirm(self, "「启用事件推送」总开关尚未打开，规则暂不会生效。现在打开吗？"):
            self._switch_clicked(True)

    def poll_failures(self) -> None:
        self._bg.run(self.service.unseen_failures, self._polled)

    def _polled(self, count: int | None, error: Exception | None) -> None:
        if error is not None or count is None:
            return
        if count and self.isVisible() and self.tabs.currentWidget() is self.records:
            self.refresh()
            return
        self._set_failures(count)

    def _set_failures(self, count: int) -> None:
        self.tabs.setTabText(self.tabs.indexOf(self.records), badge("推送记录", count))
        self.failures_changed.emit(count)
