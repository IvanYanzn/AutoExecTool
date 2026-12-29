"""敏感配置的加密存储、脱敏显示与查看授权。"""

from __future__ import annotations

import base64
import json
import os
import secrets as _random
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

from autoexectool.logging.setup import get_logger
from autoexectool.notification.models import AuthRequired, invalid

logger = get_logger("notification.secrets")

FULL_MASK = "********"
_DPAPI = "dpapi:v1:"
_FERNET = "fernet:v1:"
_ENTROPY = b"autoexectool.notification.v1"


class SecretError(Exception):
    pass


def _dpapi(data: bytes, *, protect: bool) -> bytes:
    import ctypes
    from ctypes import wintypes

    class Blob(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    def make(raw: bytes) -> tuple[Blob, Any]:
        buf = ctypes.create_string_buffer(raw, len(raw))
        return Blob(len(raw), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), buf

    src, _keep1 = make(data)
    ent, _keep2 = make(_ENTROPY)
    out = Blob()
    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    func = crypt32.CryptProtectData if protect else crypt32.CryptUnprotectData
    ptr = ctypes.POINTER(Blob)
    func.argtypes = [ptr, ctypes.c_void_p, ptr, ctypes.c_void_p, ctypes.c_void_p,
                     wintypes.DWORD, ptr]
    func.restype = wintypes.BOOL
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p
    # 0x1 = CRYPTPROTECT_UI_FORBIDDEN
    if not func(ctypes.byref(src), None, ctypes.byref(ent), None, None, 0x1, ctypes.byref(out)):
        raise SecretError("DPAPI 调用失败")
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        kernel32.LocalFree(ctypes.cast(out.pbData, ctypes.c_void_p))


class SecretBox:
    def __init__(self, keys_dir: Path, *, use_dpapi: bool | None = None) -> None:
        self._key_path = Path(keys_dir) / "notify.key"
        self._use_dpapi = sys.platform == "win32" if use_dpapi is None else use_dpapi

    def _fernet(self, *, create: bool):  # type: ignore[no-untyped-def]
        from cryptography.fernet import Fernet

        if create and not self._key_path.exists():
            self._key_path.parent.mkdir(parents=True, exist_ok=True)
            try:
                fd = os.open(self._key_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            except FileExistsError:
                pass
            else:
                with os.fdopen(fd, "wb") as fh:
                    fh.write(Fernet.generate_key())
        return Fernet(self._key_path.read_bytes().strip())

    def encrypt(self, data: dict[str, Any]) -> str:
        if not data:
            return ""
        raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
        if self._use_dpapi:
            return _DPAPI + base64.b64encode(_dpapi(raw, protect=True)).decode("ascii")
        return _FERNET + self._fernet(create=True).encrypt(raw).decode("ascii")

    def decrypt(self, blob: str) -> dict[str, Any]:
        if not blob:
            return {}
        try:
            if blob.startswith(_DPAPI) and sys.platform == "win32":
                raw = _dpapi(base64.b64decode(blob[len(_DPAPI):]), protect=False)
            elif blob.startswith(_FERNET):
                raw = self._fernet(create=False).decrypt(blob[len(_FERNET):].encode("ascii"))
            else:
                raise SecretError("不支持的密文格式")
            data = json.loads(raw.decode("utf-8"))
            if not isinstance(data, dict):
                raise SecretError("密文内容无效")
            return data
        except SecretError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise SecretError("密钥解密失败") from exc


def url_secret_part(url: str) -> str:
    parts = urlsplit(url)
    query = parse_qs(parts.query)
    for name in ("key", "access_token", "token"):
        if query.get(name):
            return query[name][0]
    return parts.path.rstrip("/").rsplit("/", 1)[-1]


def mask_secret(value: Any, mode: str = "full") -> str:
    if mode != "tail" or not isinstance(value, str):
        return FULL_MASK
    try:
        parts = urlsplit(value)
        tail = url_secret_part(value)
    except ValueError:
        return FULL_MASK
    if len(tail) < 16 or not parts.hostname:
        return FULL_MASK
    return f"{parts.scheme}://{parts.hostname}/…****{tail[-4:]}"


def secret_values(data: dict[str, Any]) -> list[str]:
    """展开所有需要从错误信息中抹掉的敏感片段。"""
    out: list[str] = []
    for value in data.values():
        if isinstance(value, dict):
            out.extend(str(v) for v in value.values())
        elif value:
            text = str(value)
            out.append(text)
            if text.startswith(("http://", "https://")):
                try:
                    parts = urlsplit(text)
                    out.append(parts.query)
                    out.extend(v for vs in parse_qs(parts.query).values() for v in vs)
                    tail = url_secret_part(text)
                    if len(tail) >= 8:
                        out.append(tail)
                except ValueError:
                    pass
    return out


class GrantKeeper:
    """校验主密码并签发绑定到单个渠道的短期授权。"""

    TTL = 300.0
    MAX_FAILURES = 5
    LOCKOUT = 60.0

    def __init__(
        self,
        verify: Callable[[str], bool] | None,
        is_set: Callable[[], bool] | None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._verify = verify
        self._is_set = is_set
        self._clock = clock
        self._lock = threading.Lock()
        self._grants: dict[str, tuple[str, float]] = {}
        self._failures = 0
        self._locked_until = 0.0

    @property
    def password_set(self) -> bool:
        return bool(self._is_set and self._is_set())

    def authorize(self, channel_id: str, password: str) -> str:
        with self._lock:
            now = self._clock()
            if now < self._locked_until:
                wait = int(self._locked_until - now) + 1
                raise invalid(f"密码错误次数过多，请 {wait} 秒后再试。")
            if not self.password_set or self._verify is None:
                raise invalid("尚未设置主密码。")
            if not self._verify(password):
                self._failures += 1
                logger.warning("secret auth failed channel=%s", channel_id)
                if self._failures >= self.MAX_FAILURES:
                    self._failures = 0
                    self._locked_until = now + self.LOCKOUT
                    raise invalid(f"密码错误次数过多，请 {int(self.LOCKOUT)} 秒后再试。")
                raise invalid("主密码不正确。")
            self._failures = 0
            self._grants = {k: v for k, v in self._grants.items() if v[1] > now}
            token = _random.token_urlsafe(24)
            self._grants[token] = (channel_id, now + self.TTL)
            logger.info("secret auth ok channel=%s", channel_id)
            return token

    def valid(self, channel_id: str, token: str | None) -> bool:
        if not token:
            return False
        with self._lock:
            grant = self._grants.get(token)
            return bool(grant and grant[0] == channel_id and grant[1] > self._clock())

    def require(self, channel_id: str, token: str | None) -> None:
        if not self.valid(channel_id, token):
            raise AuthRequired()

    def revoke(self, token: str | None) -> None:
        if token:
            with self._lock:
                self._grants.pop(token, None)
