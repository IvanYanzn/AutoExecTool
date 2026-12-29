from __future__ import annotations

import ipaddress
import re
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Literal

from autoexectool.notification.models import Message, Recipient, invalid


class RecipientMode(StrEnum):
    NONE = "none"
    REQUIRED = "required"
    MENTION = "mention"
    PASSTHROUGH = "passthrough"


@dataclass(frozen=True)
class FieldSpec:
    key: str
    label: str
    kind: Literal["text", "int", "bool", "choice", "url", "secret", "kv"] = "text"
    required: bool = False
    secret: bool = False
    default: Any = None
    choices: tuple[tuple[str, str], ...] = ()
    placeholder: str = ""
    help: str = ""
    advanced: bool = False
    mask: Literal["full", "tail"] = "full"
    binds_secret: bool = False
    minimum: int = 0
    maximum: int = 999999

    def fallback(self) -> Any:
        if self.default is not None:
            return self.default
        return {"int": self.minimum, "bool": False, "kv": {}}.get(self.kind, "")


@dataclass(frozen=True)
class Target:
    name: str
    value: str
    kind: str = "id"  # id / mobile / email


@dataclass
class SendOutcome:
    ok: bool
    detail: str = ""
    retryable: bool = False
    skipped: bool = False
    failed_targets: dict[str, str] = field(default_factory=dict)  # value -> 原因


_EMAIL = re.compile(r"^[^@\s,;<>\"'()\[\]\\]+@[^@\s,;<>\"'()\[\]\\]+\.[^@\s,;<>\"'()\[\]\\.]+$")
_PRIVATE_NETS = tuple(
    ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7")
)


def is_email(value: str) -> bool:
    return bool(value) and len(value) <= 254 and bool(_EMAIL.match(value))


def is_intranet(host: str) -> bool:
    host = (host or "").strip().strip("[]").lower()
    if host == "localhost":
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    return ip.is_loopback or any(ip.version == n.version and ip in n for n in _PRIVATE_NETS)


def compose(message: Message, keyword: str = "") -> str:
    text = f"{message.title}\n{message.body}" if message.body else message.title
    if keyword and keyword not in text:
        text = f"【{keyword}】{text}"
    return text


def is_empty(value: Any) -> bool:
    return value is None or value == "" or value == {}


class ChannelAdapter:
    type: str = ""
    label: str = ""
    guide: str = ""
    fields: tuple[FieldSpec, ...] = ()
    recipient_mode: RecipientMode = RecipientMode.NONE
    identity_key: str | None = None
    identity_label: str = ""
    identity_help: str = ""
    missing_hint: str = "联系方式"
    accepts_email: bool = False
    rate_limit: tuple[int, int] | None = None
    min_interval: float = 0.0
    # 表单辅助：(预设名, 填充值)；(字段, 取值) -> 联动值
    presets: tuple[tuple[str, dict[str, Any]], ...] = ()
    links: dict[tuple[str, str], dict[str, Any]] = {}
    autofill: tuple[tuple[str, str], ...] = ()  # (来源字段, 目标字段)，来源为邮箱时带出

    def coerce(self, raw: dict[str, Any]) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for spec in self.fields:
            value = raw.get(spec.key)
            if value is None or (value == "" and spec.kind in ("int", "choice", "bool")):
                value = spec.fallback()
            if spec.kind == "int":
                try:
                    value = int(value)
                except (TypeError, ValueError):
                    raise invalid(f"「{spec.label}」必须是整数。") from None
                if not spec.minimum <= value <= spec.maximum:
                    raise invalid(f"「{spec.label}」应在 {spec.minimum}–{spec.maximum} 之间。")
            elif spec.kind == "bool":
                value = bool(value)
            elif spec.kind == "kv":
                if not isinstance(value, dict):
                    raise invalid(f"「{spec.label}」格式不正确。")
                value = {str(k).strip(): str(v).strip() for k, v in value.items()}
            else:
                value = str(value)
                if spec.kind != "secret":
                    value = value.strip()
                elif spec.key != "password":
                    value = value.strip()
                if spec.kind == "choice" and value not in {c[0] for c in spec.choices}:
                    raise invalid(f"「{spec.label}」取值无效。")
            if spec.required and is_empty(value):
                raise invalid(f"请填写「{spec.label}」。")
            out[spec.key] = value
        return out

    def normalize(self, raw: dict[str, Any]) -> dict[str, Any]:
        return self.validate(self.coerce(raw))

    def validate(self, config: dict[str, Any]) -> dict[str, Any]:
        return config

    def validate_identity(self, value: str) -> None:
        return None

    def target_of(self, r: Recipient) -> Target | None:
        value = r.external_ids.get(self.identity_key or "", "") if self.identity_key else ""
        return Target(r.name, value) if value else None

    def describe(self, config: dict[str, Any]) -> str:
        return ""

    def send(self, config: dict[str, Any], message: Message, targets: list[Target]) -> SendOutcome:
        raise NotImplementedError


class IdOrMobileMixin:
    def target_of(self, r: Recipient) -> Target | None:
        target = ChannelAdapter.target_of(self, r)  # type: ignore[arg-type]
        if target:
            return target
        return Target(r.name, r.mobile, "mobile") if r.mobile else None


def webhook_field(placeholder: str) -> FieldSpec:
    return FieldSpec("webhook_url", "Webhook 地址", "url", required=True, secret=True,
                     mask="tail", placeholder=placeholder)
