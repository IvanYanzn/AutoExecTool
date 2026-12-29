from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import time
from typing import Any

from autoexectool.notification.channels.base import (
    ChannelAdapter,
    FieldSpec,
    RecipientMode,
    SendOutcome,
    Target,
    compose,
    webhook_field,
)
from autoexectool.notification.channels.http import bot_outcome, check_bot_url, post_json
from autoexectool.notification.models import Message, invalid
from autoexectool.notification.sanitize import truncate_bytes

PREFIXES = (
    "https://open.feishu.cn/open-apis/bot/v2/hook/",
    "https://open.larksuite.com/open-apis/bot/v2/hook/",
)
MAX_PAYLOAD = 16 * 1024
_AT = re.compile(r"<\s*(/?)\s*at\b", re.I)
_OPEN_ID = re.compile(r"^ou_[A-Za-z0-9_-]+$")


def sign(timestamp: str, secret: str) -> str:
    digest = hmac.new(f"{timestamp}\n{secret}".encode(), b"", hashlib.sha256).digest()
    return base64.b64encode(digest).decode()


def _size(payload: dict[str, Any]) -> int:
    return len(json.dumps(payload, ensure_ascii=False).encode("utf-8"))


class FeishuChannel(ChannelAdapter):
    type = "feishu"
    label = "飞书"
    guide = "在飞书群设置中添加自定义机器人。按机器人的安全设置填写签名密钥或关键词。"
    fields = (
        webhook_field(PREFIXES[0] + "..."),
        FieldSpec("sign_secret", "签名密钥", "secret", secret=True,
                  help="机器人启用签名校验时填写"),
        FieldSpec("keyword", "关键词", help="机器人启用自定义关键词时填写"),
    )
    recipient_mode = RecipientMode.MENTION
    identity_key = "feishu"
    identity_label = "飞书 open_id"
    identity_help = "ou_ 开头，由企业管理员通过飞书开放平台获取，可留空"
    missing_hint = "飞书 open_id"
    rate_limit = (60, 60)
    min_interval = 0.25

    def validate(self, config: dict[str, Any]) -> dict[str, Any]:
        check_bot_url(config["webhook_url"], PREFIXES)
        config["keyword"] = config["keyword"][:50]
        return config

    def validate_identity(self, value: str) -> None:
        if not _OPEN_ID.match(value):
            raise invalid("飞书 open_id 应以 ou_ 开头。")

    def send(self, config: dict[str, Any], message: Message, targets: list[Target]) -> SendOutcome:
        text = _AT.sub(lambda m: f"＜{m.group(1)}at", compose(message, config.get("keyword", "")))
        tags = " ".join(
            '<at user_id="{}">{}</at>'.format(t.value, re.sub(r'[<>"]', "", t.name))
            for t in targets
            if _OPEN_ID.match(t.value)
        )
        suffix = f"\n{tags}" if tags else ""
        payload: dict[str, Any] = {"msg_type": "text", "content": {"text": text + suffix}}
        if config.get("sign_secret"):
            ts = str(int(time.time()))
            payload["timestamp"] = ts
            payload["sign"] = sign(ts, config["sign_secret"])
        budget = len(text.encode("utf-8"))
        while (over := _size(payload) - MAX_PAYLOAD) > 0 and budget > 0:
            budget = max(0, budget - over)
            payload["content"]["text"] = truncate_bytes(text, budget) + suffix
        return bot_outcome(
            post_json(config["webhook_url"], payload),
            code_keys=("code", "StatusCode"),
            msg_key="msg",
            retry_codes=("11232",),
            hints={
                "19021": "签名校验失败，请检查签名密钥和本机时间",
                "19022": "本机 IP 不在机器人白名单内",
                "19024": "消息中缺少机器人要求的关键词",
                "19001": "Webhook 地址无效",
                "11232": "飞书限流",
            },
        )
