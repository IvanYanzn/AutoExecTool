"""上传/下载进度：格式化，以及本机 scp 命令的文件与字节进度探测。

OpenSSH 的 scp 在 stderr 不是终端时不打印进度条。本机 cmd/shell 执行 scp 时，
管道拿不到百分比，因此按本地文件大小和远端/本地目标大小估算进度。
"""

from __future__ import annotations

import glob
import os
import shlex
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


def format_bytes(n: int | float | None) -> str:
    if n is None:
        return "?"
    value = float(max(0, n))
    units = ("B", "KB", "MB", "GB", "TB")
    for unit in units:
        if value < 1024 or unit == units[-1]:
            if unit == "B":
                return f"{int(value)} B"
            return f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} TB"


def format_progress(info: dict[str, Any]) -> str:
    kind = str(info.get("kind") or "transfer")
    verb = {"upload": "上传", "download": "下载"}.get(kind, "传输")
    local = str(info.get("local") or "")
    remote = str(info.get("remote") or "")
    name = Path(local or remote).name or "文件"
    total = int(info.get("total") or 0)
    done = int(info.get("bytes") or 0)
    phase = str(info.get("phase") or "")
    file_count = info.get("file_count")
    if phase == "start":
        size = format_bytes(total) if total else "大小未知"
        count_text = ""
        if isinstance(file_count, int) and file_count > 0:
            count_text = f"，{file_count} 个文件"
        if kind == "download":
            return f"{verb} {name}（{size}{count_text}） {remote} → {local}".strip()
        return f"{verb} {name}（{size}{count_text}） {local} → {remote}".strip()
    if phase == "done":
        size = format_bytes(total or done)
        return f"{verb}完成 {name}（{size}）"
    pct = f"{min(100, done * 100 // total)}%" if total > 0 else "进度未知"
    total_text = format_bytes(total) if total > 0 else "?"
    speed = info.get("speed")
    speed_text = ""
    if isinstance(speed, (int, float)) and speed > 0:
        speed_text = f"  {format_bytes(speed)}/s"
    return f"{verb} {name} {format_bytes(done)} / {total_text}（{pct}）{speed_text}"


def _split_command(command: str) -> list[str]:
    text = (command or "").strip()
    if not text:
        return []
    try:
        parts = shlex.split(text, posix=True)
    except ValueError:
        parts = text.split()
    cleaned: list[str] = []
    for part in parts:
        if len(part) >= 2 and part[0] == part[-1] and part[0] in "\"'":
            part = part[1:-1]
        cleaned.append(part)
    return cleaned


def _is_windows_drive(spec: str) -> bool:
    return len(spec) >= 3 and spec[0].isalpha() and spec[1] == ":" and spec[2] in "\\/"


def is_remote_spec(spec: str) -> bool:
    text = (spec or "").strip().strip("\"'")
    if not text or _is_windows_drive(text):
        return False
    if ":" not in text:
        return False
    host = text.split(":", 1)[0]
    if not host or "/" in host or "\\" in host:
        return False
    return True


def split_remote_spec(spec: str) -> tuple[str, str]:
    text = spec.strip().strip("\"'")
    host, path = text.split(":", 1)
    return host, path


@dataclass
class ScpTransfer:
    kind: str  # upload | download
    local: str
    remote_target: str
    remote_path: str
    ssh_args: list[str] = field(default_factory=list)

    @property
    def remote(self) -> str:
        return f"{self.remote_target}:{self.remote_path}"


_SCP_TAKES_ARG = {"-c", "-F", "-i", "-J", "-l", "-o", "-P", "-S", "-D"}
_SSH_FORWARD = {"-o", "-i", "-F", "-J"}


def parse_scp_transfer(command: str) -> ScpTransfer | None:
    """从单文件 scp 命令解析上传或下载。多文件或无法识别时返回 None。"""
    tokens = _split_command(command)
    if not tokens:
        return None
    exe = Path(tokens[0]).name.lower()
    if exe not in {"scp", "scp.exe"}:
        return None

    ssh_args: list[str] = []
    i = 1
    while i < len(tokens):
        tok = tokens[i]
        if tok == "--":
            i += 1
            break
        if tok.startswith("-") and tok != "-":
            if tok in _SCP_TAKES_ARG:
                if i + 1 >= len(tokens):
                    return None
                arg = tokens[i + 1]
                if tok == "-P":
                    ssh_args.extend(["-p", arg])
                elif tok in _SSH_FORWARD:
                    ssh_args.extend([tok, arg])
                i += 2
                continue
            if tok.startswith("-o") and len(tok) > 2:
                ssh_args.extend(["-o", tok[2:]])
            i += 1
            continue
        break

    paths = tokens[i:]
    if len(paths) != 2:
        return None
    src, dest = paths
    src_remote = is_remote_spec(src)
    dest_remote = is_remote_spec(dest)
    if not src_remote and dest_remote:
        target, rpath = split_remote_spec(dest)
        return ScpTransfer("upload", src, target, rpath, ssh_args)
    if src_remote and not dest_remote:
        target, rpath = split_remote_spec(src)
        return ScpTransfer("download", dest, target, rpath, ssh_args)
    return None


def local_file_size(path: str) -> int | None:
    try:
        p = Path(path)
        if p.is_file():
            return p.stat().st_size
    except OSError:
        return None
    return None


def is_tree_source(path: str) -> bool:
    """通配符或目录不能按单个远端文件大小估算进度。"""
    text = (path or "").strip().strip("\"'")
    if not text:
        return False
    if any(ch in text for ch in "*?["):
        return True
    try:
        return Path(text).is_dir()
    except OSError:
        return False


def inspect_local_payload(path: str) -> tuple[int, int]:
    """返回 (文件数, 总字节)。通配符按展开后的文件累计。"""
    text = (path or "").strip().strip("\"'")
    files: list[Path] = []
    if any(ch in text for ch in "*?["):
        for hit in glob.glob(text):
            p = Path(hit)
            if p.is_file():
                files.append(p)
            elif p.is_dir():
                files.extend(x for x in p.rglob("*") if x.is_file())
    else:
        p = Path(text)
        if p.is_file():
            files.append(p)
        elif p.is_dir():
            files.extend(x for x in p.rglob("*") if x.is_file())
    total = 0
    for item in files:
        try:
            total += item.stat().st_size
        except OSError:
            continue
    return len(files), total


def remote_size_command(remote_path: str) -> str:
    """文件不存在时打印 0；stat 失败则让 ssh 非 0 退出，避免把失败当成 0 字节。"""
    quoted = shlex.quote(remote_path)
    return f"if [ -f {quoted} ]; then stat -c%s -- {quoted}; else echo 0; fi"


def should_log_progress(
    *,
    phase: str,
    now: float,
    last_t: float,
    pct: int,
    last_pct: int,
    done: int,
    last_done: int,
    total: int,
) -> bool:
    """进度写入时间线的节流：开始/结束必记；字节不变不记；10 秒内涨幅不足 5% 不记。"""
    if phase in ("start", "done"):
        return True
    if done == last_done and pct == last_pct:
        return False
    if (
        now - last_t < 10
        and pct >= 0
        and abs(pct - last_pct) < 5
        and (total <= 0 or done < total)
    ):
        return False
    return True


def probe_remote_size(transfer: ScpTransfer, *, timeout: float = 30) -> int | None:
    """用同一套 ssh 选项查询远端文件字节数。失败返回 None。

    到部分主机的 ssh 握手本身就要十几秒，超时过短会一直读不到大小。
    """
    remote_cmd = remote_size_command(transfer.remote_path)
    try:
        from autoexectool.connectors.local import harden_ssh_argv, no_window_kwargs

        args = harden_ssh_argv(["ssh", *transfer.ssh_args, transfer.remote_target, remote_cmd])
        proc = subprocess.run(
            args,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            shell=False,
            **no_window_kwargs(),
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0:
        return None
    lines = [ln.strip() for ln in (proc.stdout or "").splitlines() if ln.strip()]
    if not lines:
        return None
    try:
        return int(lines[-1])
    except ValueError:
        return None


def current_transfer_bytes(transfer: ScpTransfer) -> int | None:
    if transfer.kind == "download":
        return local_file_size(transfer.local) or 0
    return probe_remote_size(transfer)


def transfer_total_bytes(transfer: ScpTransfer) -> int:
    if transfer.kind == "upload":
        if is_tree_source(transfer.local):
            return inspect_local_payload(transfer.local)[1]
        return local_file_size(transfer.local) or 0
    remote = probe_remote_size(transfer)
    return int(remote or 0)


def command_looks_like_scp(command: str) -> bool:
    tokens = _split_command(command)
    if not tokens:
        return False
    return Path(tokens[0]).name.lower() in {"scp", "scp.exe"}


# 供测试确认 Windows 盘符不会被当成远端
def _debug_is_remote(spec: str) -> bool:
    _ = os.name
    return is_remote_spec(spec)
