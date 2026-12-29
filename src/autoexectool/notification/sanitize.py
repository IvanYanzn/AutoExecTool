"""外发内容脱敏与截断。"""

from __future__ import annotations

import re
from collections.abc import Iterable

MASK = "******"

_KEYS = (
    r"password|passwd|passphrase|pwd|secret|token|api[_-]?key|access[_-]?key"
    r"|private[_-]?key|credential"
)

_PEM_BLOCK = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)", re.S
)
_PEM_TAIL = re.compile(r"\A.*?-----END [A-Z ]*PRIVATE KEY-----", re.S)
_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")
_HEADER = re.compile(
    r"""((?:authorization|cookie)["']?\s*[=:]\s*)("[^"\n]*"|'[^'\n]*'|[^\r\n]+)""", re.I
)
_BEARER = re.compile(r"(\bBearer\s+)[A-Za-z0-9._~+/=-]+", re.I)
_URL_USER = re.compile(r"(://[^\s:/@]*:)[^\s/@]+@", re.I)
_URL_PARAM = re.compile(r"([?&](?:key|sign|signature|sig)=)[^&\s\"'#]+", re.I)
_HOOK_PATH = re.compile(r"(/hook/)[A-Za-z0-9_-]+", re.I)
_KV = re.compile(
    rf"""((?:{_KEYS})[\w-]{{0,20}}["']?\s*[=:：]\s*)"""
    r"""("(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*'|[^\s"'&,;}]+)""",
    re.I,
)
_FLAG = re.compile(
    rf"""(--?[\w-]{{0,20}}(?:{_KEYS})[\w-]{{0,20}}\s+)("[^"\n]*"|'[^'\n]*'|[^\s-]\S*)""",
    re.I,
)
_ID_CARD = re.compile(
    r"(?<![0-9A-Za-z])[1-9]\d{5}(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])"
    r"\d{3}[\dXx](?![0-9A-Za-z])"
)
_MOBILE = re.compile(r"(?<![0-9A-Za-z.])1[3-9]\d{9}(?![0-9A-Za-z])")


def _mask_value(match: re.Match[str]) -> str:
    value = match.group(2)
    if value[:1] in "\"'" and len(value) >= 2:
        return f"{match.group(1)}{value[0]}{MASK}{value[0]}"
    return match.group(1) + MASK


def strip_ansi(text: str) -> str:
    return _ANSI.sub("", text)


def sanitize(text: str, *, personal: bool = False) -> str:
    if not text:
        return ""
    out = _PEM_BLOCK.sub("[私钥已隐藏]", str(text))
    if "PRIVATE KEY-----" in out:
        out = _PEM_TAIL.sub("[私钥已隐藏]", out)
    out = _URL_USER.sub(rf"\1{MASK}@", out)
    out = _URL_PARAM.sub(rf"\1{MASK}", out)
    out = _HOOK_PATH.sub(rf"\1{MASK}", out)
    out = _HEADER.sub(_mask_value, out)
    out = _BEARER.sub(rf"\1{MASK}", out)
    out = _KV.sub(_mask_value, out)
    out = _FLAG.sub(_mask_value, out)
    if personal:
        out = _ID_CARD.sub(MASK, out)
        out = _MOBILE.sub(MASK, out)
    return out


def scrub(text: str, values: Iterable[str]) -> str:
    """把已知的敏感值从文本中抹掉。"""
    for value in sorted({v for v in values if v and len(v) >= 3}, key=len, reverse=True):
        text = text.replace(value, MASK)
    return text


def truncate(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 1)] + "…"


def truncate_bytes(text: str, limit: int) -> str:
    raw = text.encode("utf-8")
    if len(raw) <= limit:
        return text
    return raw[: max(0, limit - 3)].decode("utf-8", "ignore") + "…"


def one_line(text: str) -> str:
    return " ".join(str(text).split())


def mask_mobile(mobile: str) -> str:
    if not mobile:
        return ""
    if len(mobile) < 8:
        return mobile[:1] + "****"
    return f"{mobile[:3]}****{mobile[-4:]}"


def mask_email(email: str) -> str:
    if not email:
        return ""
    local, sep, domain = email.partition("@")
    if not sep:
        return email[:1] + "***"
    return f"{local[:1]}***@{domain}"
