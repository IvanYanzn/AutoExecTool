from __future__ import annotations

import re
from datetime import datetime
from typing import Any

from autoexectool.notification.channels.base import (
    ChannelAdapter,
    FieldSpec,
    RecipientMode,
    SendOutcome,
    Target,
    is_intranet,
)
from autoexectool.notification.channels.http import parse_url, post_json
from autoexectool.notification.models import Message, invalid

_NAME = re.compile(r"^[A-Za-z0-9!#$%&'*+.^_`|~-]+$")
_FORBIDDEN = {"host", "content-length", "content-type", "transfer-encoding"}


class WebhookChannel(ChannelAdapter):
    type = "webhook"
    label = "通用 Webhook"
    guide = "以固定 JSON 格式 POST 到指定地址。只附带接收人的名称和外部系统 ID。"
    fields = (
        FieldSpec("url", "请求地址", "url", required=True, secret=True, mask="tail",
                  placeholder="https://example.com/hook",
                  help="默认要求 https；http 仅限内网 IP 且不能带自定义请求头"),
        FieldSpec("headers", "自定义请求头", "kv", secret=True,
                  placeholder="Authorization: Bearer xxx", help="每行一项，格式为 名称: 值"),
    )
    recipient_mode = RecipientMode.PASSTHROUGH
    identity_key = "webhook"
    identity_label = "外部系统 ID"
    identity_help = "对接系统中的用户标识"
    missing_hint = "外部系统 ID"
    rate_limit = (60, 60)

    def validate(self, config: dict[str, Any]) -> dict[str, Any]:
        parts = parse_url(config["url"])
        headers: dict[str, str] = config["headers"]
        if parts.scheme == "http":
            if not is_intranet(parts.hostname or ""):
                raise invalid("请使用 https 地址。http 只能用于内网 IP 地址或 localhost。")
            if headers:
                raise invalid("配置了自定义请求头时必须使用 https 地址。")
        if len(headers) > 10:
            raise invalid("自定义请求头最多 10 项。")
        for name, value in headers.items():
            if not _NAME.match(name):
                raise invalid("请求头名称格式不正确。")
            if name.lower() in _FORBIDDEN:
                raise invalid(f"不能自定义请求头 {name}。")
            if not value or not value.isascii() or any(ord(c) < 32 or ord(c) == 127 for c in value):
                raise invalid(f"请求头 {name} 的值无效，只能包含可见的 ASCII 字符。")
        return config

    def send(self, config: dict[str, Any], message: Message, targets: list[Target]) -> SendOutcome:
        payload = {
            "title": message.title,
            "body": message.body,
            "level": str(message.level),
            "sent_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "recipients": [{"name": t.name, "id": t.value} for t in targets],
            "context": dict(message.context),
        }
        reply = post_json(config["url"], payload, config.get("headers") or {})
        if isinstance(reply, SendOutcome):
            return reply
        return SendOutcome(True, f"HTTP {reply.status}") if reply.ok else reply.failure()
