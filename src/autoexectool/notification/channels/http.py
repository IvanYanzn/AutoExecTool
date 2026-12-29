from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from typing import Any
from urllib.parse import SplitResult, parse_qs, urlsplit

import httpx

from autoexectool.notification.channels.base import SendOutcome
from autoexectool.notification.models import invalid

TIMEOUT = httpx.Timeout(10.0, connect=5.0)
MAX_BODY = 64 * 1024

# 测试时替换为 httpx.MockTransport
transport: httpx.BaseTransport | None = None


def quiet_http_logs() -> None:
    for name in ("httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.WARNING)


@dataclass
class HttpReply:
    status: int
    text: str

    @property
    def ok(self) -> bool:
        return 200 <= self.status < 300

    def json(self) -> dict[str, Any] | None:
        try:
            data = json.loads(self.text)
        except ValueError:
            return None
        return data if isinstance(data, dict) else None

    def failure(self) -> SendOutcome:
        return SendOutcome(False, f"HTTP {self.status}", retryable=self.status in (429, 503))


def parse_url(url: str) -> SplitResult:
    if any(ch.isspace() or ord(ch) < 32 for ch in url) or "\\" in url:
        raise invalid("地址中不能包含空白或反斜杠。")
    try:
        parts = urlsplit(url)
        parts.port  # noqa: B018  触发端口校验
    except ValueError:
        raise invalid("地址格式不正确。") from None
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise invalid("地址必须以 https:// 开头。")
    if parts.username is not None or parts.password is not None or "@" in parts.netloc:
        raise invalid("地址中不能包含用户名和密码。")
    return parts


def check_bot_url(url: str, prefixes: tuple[str, ...], param: str = "") -> None:
    parts = parse_url(url)
    hint = f"地址应以 {prefixes[0]} 开头。"
    if parts.scheme != "https" or parts.port not in (None, 443):
        raise invalid(hint)
    for prefix in prefixes:
        want = urlsplit(prefix)
        if parts.hostname != want.hostname:
            continue
        if prefix.endswith("/"):
            rest = parts.path[len(want.path):]
            if parts.path.startswith(want.path) and rest and "/" not in rest and ".." not in rest:
                return
        elif parts.path == want.path:
            if param and not parse_qs(parts.query).get(param):
                raise invalid(f"地址缺少 {param} 参数。")
            return
    raise invalid(hint)


def post_json(
    url: str, payload: dict[str, Any], headers: dict[str, str] | None = None
) -> HttpReply | SendOutcome:
    """发送请求；网络层失败时直接返回 SendOutcome。"""
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    merged = {**(headers or {}), "Content-Type": "application/json; charset=utf-8"}
    try:
        with httpx.Client(timeout=TIMEOUT, follow_redirects=False, verify=True,
                          transport=transport) as client:
            with client.stream("POST", url, content=body, headers=merged) as resp:
                chunks = bytearray()
                for chunk in resp.iter_bytes():
                    chunks.extend(chunk)
                    if len(chunks) >= MAX_BODY:
                        break
                return HttpReply(
                    resp.status_code, bytes(chunks[:MAX_BODY]).decode("utf-8", "replace")
                )
    except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout) as exc:
        reason = "证书校验失败" if "CERTIFICATE" in str(exc).upper() else "无法连接服务器"
        return SendOutcome(False, reason, retryable=reason != "证书校验失败")
    except httpx.TimeoutException:
        return SendOutcome(False, "等待响应超时，消息可能已送达")
    except httpx.HTTPError as exc:
        return SendOutcome(False, f"网络请求失败（{type(exc).__name__}）")


def bot_outcome(
    reply: HttpReply | SendOutcome,
    *,
    code_keys: tuple[str, ...] = ("errcode",),
    msg_key: str = "errmsg",
    retry_codes: tuple[str, ...] = (),
    hints: dict[str, str] | None = None,
) -> SendOutcome:
    if isinstance(reply, SendOutcome):
        return reply
    if reply.status in (429, 503):
        return reply.failure()
    data = reply.json()
    code = None
    if data is not None:
        code = next((str(data[k]) for k in code_keys if data.get(k) is not None), None)
    if code is None:
        return SendOutcome(False, "响应格式无法识别") if reply.ok else reply.failure()
    if code == "0":
        return SendOutcome(True, "发送成功") if reply.ok else reply.failure()
    msg = str((data or {}).get(msg_key) or "")
    hint = (hints or {}).get(code, "")
    detail = f"{hint}（{code}：{msg}）" if hint else f"平台返回错误 {code}：{msg}"
    return SendOutcome(False, detail, retryable=code in retry_codes)
