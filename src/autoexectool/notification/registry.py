from __future__ import annotations

from autoexectool.notification.channels.base import ChannelAdapter


class ChannelRegistry:
    def __init__(self) -> None:
        self._items: dict[str, ChannelAdapter] = {}

    def register(self, adapter: ChannelAdapter) -> None:
        self._items[adapter.type] = adapter

    def get(self, type_: str) -> ChannelAdapter | None:
        return self._items.get(type_)

    def all(self) -> list[ChannelAdapter]:
        return list(self._items.values())

    def identities(self) -> dict[str, ChannelAdapter]:
        out: dict[str, ChannelAdapter] = {}
        for adapter in self._items.values():
            if adapter.identity_key:
                out.setdefault(adapter.identity_key, adapter)
        return out


def default_registry() -> ChannelRegistry:
    from autoexectool.notification.channels.dingtalk import DingtalkChannel
    from autoexectool.notification.channels.email import EmailChannel
    from autoexectool.notification.channels.feishu import FeishuChannel
    from autoexectool.notification.channels.system import SystemChannel
    from autoexectool.notification.channels.webhook import WebhookChannel
    from autoexectool.notification.channels.wecom import WecomChannel

    registry = ChannelRegistry()
    for cls in (SystemChannel, EmailChannel, WecomChannel, DingtalkChannel, FeishuChannel,
                WebhookChannel):
        registry.register(cls())
    return registry
