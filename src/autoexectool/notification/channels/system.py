from __future__ import annotations

from collections.abc import Callable
from typing import Any

from autoexectool.notification.channels.base import (
    ChannelAdapter,
    FieldSpec,
    SendOutcome,
    Target,
)
from autoexectool.notification.models import Message
from autoexectool.notification.sanitize import truncate

# (标题, 正文, 级别, 秒) -> 是否已交给系统
DesktopNotifier = Callable[[str, str, str, int], bool]


class SystemChannel(ChannelAdapter):
    type = "system"
    label = "系统通知"
    guide = "在本机桌面弹出通知，仅在图形界面运行时有效。系统开启免打扰时可能不显示。"
    fields = (
        FieldSpec("duration_sec", "显示时长（秒）", "int", default=8, minimum=3, maximum=30,
                  advanced=True, help="实际显示时长由操作系统决定"),
    )
    rate_limit = (10, 60)

    def __init__(self) -> None:
        self.notifier: DesktopNotifier | None = None

    def describe(self, config: dict[str, Any]) -> str:
        return "本机桌面通知"

    def send(self, config: dict[str, Any], message: Message, targets: list[Target]) -> SendOutcome:
        notifier = self.notifier
        if notifier is None:
            return SendOutcome(False, "当前环境不支持系统通知（需在图形界面中运行）", skipped=True)
        shown = notifier(truncate(message.title, 60), truncate(message.body, 250),
                         str(message.level), int(config.get("duration_sec") or 8))
        if not shown:
            return SendOutcome(False, "系统托盘通知不可用", skipped=True)
        return SendOutcome(True, "已交给系统显示")
