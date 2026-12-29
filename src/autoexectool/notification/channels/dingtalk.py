from __future__ import annotations

import base64
import hashlib
import hmac
import time
from typing import Any
from urllib.parse import parse_qsl, quote_plus, urlencode, urlsplit, urlunsplit

from autoexectool.notification.channels.base import (
    ChannelAdapter,
    FieldSpec,
    IdOrMobileMixin,
    RecipientMode,
    SendOutcome,
    Target,
    compose,
    webhook_field,
)
from autoexectool.notification.channels.http import bot_outcome, check_bot_url, post_json
from autoexectool.notification.models import Message
from autoexectool.notification.sanitize import truncate

PREFIX = "https://oapi.dingtalk.com/robot/send"


def sign(timestamp_ms: str, secret: str) -> str:
    digest = hmac.new(secret.encode(), f"{timestamp_ms}\n{secret}".encode(), hashlib.sha256)
    return base64.b64encode(digest.digest()).decode()


def signed_url(url: str, secret: str, timestamp_ms: str) -> str:
    parts = urlsplit(url)
    query = [(k, v) for k, v in parse_qsl(parts.query) if k not in ("timestamp", "sign")]
    qs = f"{urlencode(query)}&timestamp={timestamp_ms}&sign="
    qs += quote_plus(sign(timestamp_ms, secret))
    return urlunsplit((parts.scheme, parts.netloc, parts.path, qs, ""))


class DingtalkChannel(IdOrMobileMixin, ChannelAdapter):
    type = "dingtalk"
    label = "钉钉"
    guide = "在钉钉群设置中添加自定义机器人。按机器人的安全设置填写加签密钥或关键词。"
    fields = (
        webhook_field(PREFIX + "?access_token=..."),
        FieldSpec("sign_secret", "加签密钥", "secret", secret=True, placeholder="SEC...",
                  help="机器人启用加签时填写"),
        FieldSpec("keyword", "关键词", help="机器人启用关键词校验时填写"),
    )
    recipient_mode = RecipientMode.MENTION
    identity_key = "dingtalk"
    identity_label = "钉钉 userid"
    identity_help = "企业内部的 userId"
    missing_hint = "钉钉 userid 和手机号"
    rate_limit = (18, 60)

    def validate(self, config: dict[str, Any]) -> dict[str, Any]:
        check_bot_url(config["webhook_url"], (PREFIX,), "access_token")
        config["keyword"] = config["keyword"][:50]
        return config

    def send(self, config: dict[str, Any], message: Message, targets: list[Target]) -> SendOutcome:
        url = config["webhook_url"]
        if config.get("sign_secret"):
            url = signed_url(url, config["sign_secret"], str(int(time.time() * 1000)))
        payload = {
            "msgtype": "text",
            "text": {"content": truncate(compose(message, config.get("keyword", "")), 4000)},
            "at": {
                "atMobiles": [t.value for t in targets if t.kind == "mobile"],
                "atUserIds": [t.value for t in targets if t.kind == "id"],
                "isAtAll": False,
            },
        }
        return bot_outcome(post_json(url, payload), retry_codes=("-1",), hints={
            "310000": "安全设置校验未通过，请检查加签密钥、关键词或 IP 白名单",
            "300001": "机器人不存在或地址无效",
            "300005": "机器人不存在或地址无效",
            "400101": "机器人不存在或地址无效",
            "410100": "发送过于频繁，已被钉钉限流",
        })
