from __future__ import annotations

from typing import Any

from autoexectool.notification.channels.base import (
    ChannelAdapter,
    IdOrMobileMixin,
    RecipientMode,
    SendOutcome,
    Target,
    compose,
    webhook_field,
)
from autoexectool.notification.channels.http import bot_outcome, check_bot_url, post_json
from autoexectool.notification.models import Message
from autoexectool.notification.sanitize import truncate_bytes

PREFIX = "https://qyapi.weixin.qq.com/cgi-bin/webhook/send"


class WecomChannel(IdOrMobileMixin, ChannelAdapter):
    type = "wecom"
    label = "企业微信"
    guide = "在企业微信群设置中添加群机器人，复制其 Webhook 地址。所选接收人会在群内被 @。"
    fields = (webhook_field(PREFIX + "?key=..."),)
    recipient_mode = RecipientMode.MENTION
    identity_key = "wecom"
    identity_label = "企业微信 userid"
    identity_help = "管理后台成员详情中的「账号」"
    missing_hint = "企业微信 userid 和手机号"
    rate_limit = (18, 60)

    def validate(self, config: dict[str, Any]) -> dict[str, Any]:
        check_bot_url(config["webhook_url"], (PREFIX,), "key")
        return config

    def send(self, config: dict[str, Any], message: Message, targets: list[Target]) -> SendOutcome:
        text: dict[str, Any] = {"content": truncate_bytes(compose(message), 2048)}
        ids = [t.value for t in targets if t.kind == "id"]
        mobiles = [t.value for t in targets if t.kind == "mobile"]
        if ids:
            text["mentioned_list"] = ids
        if mobiles:
            text["mentioned_mobile_list"] = mobiles
        reply = post_json(config["webhook_url"], {"msgtype": "text", "text": text})
        return bot_outcome(reply, retry_codes=("-1",), hints={
            "93000": "Webhook 地址无效或机器人已被移除",
            "45009": "发送过于频繁",
        })
