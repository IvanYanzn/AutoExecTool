from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Any

from autoexectool.domain.errors import AppError, ErrorCode


def invalid(message: str) -> AppError:
    return AppError(ErrorCode.VALIDATION_ERROR, message)


class AuthRequired(AppError):
    """该操作需要先验证主密码。"""

    def __init__(self, message: str = "请先验证主密码。") -> None:
        super().__init__(ErrorCode.AUTH_FAILED, message)


class Level(StrEnum):
    INFO = "info"
    SUCCESS = "success"
    WARNING = "warning"
    ERROR = "error"


class DeliveryStatus(StrEnum):
    SUCCESS = "success"
    PARTIAL = "partial"
    FAILED = "failed"
    SKIPPED = "skipped"


STATUS_LABELS = {
    "success": "成功",
    "partial": "部分成功",
    "failed": "失败",
    "skipped": "已跳过",
}


@dataclass(frozen=True)
class Message:
    title: str
    body: str
    level: Level = Level.INFO
    context: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class Recipient:
    id: str
    name: str
    email: str = ""
    mobile: str = ""
    external_ids: Mapping[str, str] = field(default_factory=dict)
    enabled: bool = True
    remark: str = ""


@dataclass
class DeliveryResult:
    channel_id: str
    status: DeliveryStatus
    detail: str = ""
    delivered_to: list[str] = field(default_factory=list)
    missed: list[str] = field(default_factory=list)
    attempts: int = 0
    duration_ms: int = 0


@dataclass(frozen=True)
class ChannelView:
    """不含明文密钥的渠道信息。"""

    id: str
    name: str
    type: str
    type_label: str
    enabled: bool
    config: Mapping[str, Any]
    secret_hints: Mapping[str, str]
    summary: str = ""
    remark: str = ""
    supported: bool = True
    secrets_broken: bool = False


@dataclass
class ChannelDraft:
    """保存或测试渠道时提交的内容。

    secrets 中缺少某个键表示保持原值；值为 None 表示清除；其他值表示替换。
    """

    name: str
    type: str
    config: dict[str, Any] = field(default_factory=dict)
    secrets: dict[str, Any] = field(default_factory=dict, repr=False)
    id: str = ""
    enabled: bool = True
    remark: str = ""


@dataclass
class Rule:
    name: str
    events: list[str] = field(default_factory=list)
    channel_ids: list[str] = field(default_factory=list)
    recipient_ids: list[str] = field(default_factory=list)
    template_id: str = "default"
    triggers: list[str] = field(default_factory=list)
    paths: list[str] = field(default_factory=list)
    include_error_output: bool = False
    enabled: bool = True
    id: str = ""


@dataclass(frozen=True)
class DeliveryMeta:
    source: str = "api"
    event_id: str = ""
    event_code: str = ""
    ref_id: str = ""
    rule_id: str = ""
    rule_name: str = ""
    template_id: str = ""
    note: str = ""


@dataclass(frozen=True)
class Record:
    id: str
    created_at: datetime
    source: str
    event_id: str
    event_code: str
    ref_id: str
    rule_id: str
    rule_name: str
    channel_id: str
    channel_name: str
    channel_type: str
    template_id: str
    title: str
    body: str
    status: str
    detail: str
    delivered: tuple[str, ...]
    missed: tuple[str, ...]
    attempts: int
    duration_ms: int
