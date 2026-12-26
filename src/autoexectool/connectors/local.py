from __future__ import annotations

import os
import shutil
import subprocess
import threading
import time
from collections.abc import Callable
from pathlib import Path

from autoexectool.connectors.base import ExecResult, RemoteSession
from autoexectool.domain.errors import AppError, ErrorCode
from autoexectool.domain.models import Credential, Host

# 本机 ssh/scp 不分配终端，并在空闲连接上保活。多标签同时发布时，
# 远端命令已经结束的会话也能自己退出，不必再共用一个隐藏控制台。
_SSH_HARDEN_OPTIONS: tuple[tuple[str, str], ...] = (
    ("RequestTTY", "no"),
    ("ServerAliveInterval", "15"),
    ("ServerAliveCountMax", "4"),
)
_SSH_EXE_NAMES = {"ssh", "scp", "ssh.exe", "scp.exe"}
_CMD_STARTERS_AFTER = {"/c", "/k"}


def no_window_kwargs() -> dict:
    """直接启动的短进程（探测用 ssh、taskkill）不分配可见窗口。"""
    if os.name != "nt":
        return {}
    return {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)}


def _ssh_exe_name(token: str) -> str:
    text = (token or "").strip().strip("\"'")
    if not text:
        return ""
    return Path(text.replace("\\", "/")).name.lower()


def _is_ssh_exe_token(token: str) -> bool:
    return _ssh_exe_name(token) in _SSH_EXE_NAMES


def missing_ssh_harden_flags(span: str) -> list[str]:
    """返回这段 ssh/scp 调用里还没有的加固选项。"""
    lower = (span or "").lower()
    flags: list[str] = []
    for key, value in _SSH_HARDEN_OPTIONS:
        if key.lower() not in lower:
            flags.append(f"-o {key}={value}")
    return flags


def harden_ssh_argv(args: list[str]) -> list[str]:
    """给已拆好的 ssh/scp 参数补上无终端和保活选项。"""
    if not args or not _is_ssh_exe_token(args[0]):
        return list(args)
    flags = missing_ssh_harden_flags(" ".join(args))
    if not flags:
        return list(args)
    extra: list[str] = []
    for flag in flags:
        extra.extend(["-o", flag.split(" ", 1)[1]])
    return [args[0], *extra, *args[1:]]


def _read_cmd_token(text: str, start: int) -> tuple[str, int]:
    n = len(text)
    if start >= n:
        return "", start
    if text[start] in "\"'":
        quote = text[start]
        end = start + 1
        while end < n and text[end] != quote:
            end += 1
        if end < n:
            end += 1
        return text[start:end], end
    end = start
    while end < n and text[end] not in " \t\r\n&|()":
        end += 1
    return text[start:end], end


def _invocation_span_end(text: str, start: int) -> int:
    """从 ssh/scp 参数起点扫到下一条未加引号的命令分隔符。"""
    i = start
    n = len(text)
    in_single = False
    in_double = False
    while i < n:
        ch = text[i]
        if in_single:
            if ch == "'":
                in_single = False
            i += 1
            continue
        if in_double:
            if ch == '"':
                in_double = False
            i += 1
            continue
        if ch == "'":
            in_single = True
        elif ch == '"':
            in_double = True
        elif ch in "&|\n;":
            return i
        i += 1
    return n


def harden_local_ssh_command(command: str) -> str:
    """给本机命令中的 ssh/scp 补上 RequestTTY 和保活，已有的选项不重复添加。"""
    text = command or ""
    lowered = text.lower()
    if "ssh" not in lowered and "scp" not in lowered:
        return command

    out: list[str] = []
    i = 0
    n = len(text)
    at_command = True
    in_single = False
    in_double = False
    while i < n:
        ch = text[i]
        if in_single or in_double:
            out.append(ch)
            if in_single and ch == "'":
                in_single = False
            elif in_double and ch == '"':
                in_double = False
            i += 1
            continue
        if ch in " \t\r":
            out.append(ch)
            i += 1
            continue
        if ch in "&|\n;(":
            out.append(ch)
            at_command = True
            i += 1
            continue
        if ch == ")":
            out.append(ch)
            at_command = False
            i += 1
            continue

        token, end = _read_cmd_token(text, i)
        if not token:
            out.append(ch)
            i += 1
            continue
        if token[0] == "'":
            in_single = False
        elif token[0] == '"':
            in_double = False

        if at_command and _is_ssh_exe_token(token):
            span_end = _invocation_span_end(text, end)
            flags = missing_ssh_harden_flags(text[i:span_end])
            out.append(token)
            if flags:
                out.append(" ")
                out.append(" ".join(flags))
            i = end
            at_command = False
            continue

        out.append(token)
        at_command = token.lower() in _CMD_STARTERS_AFTER
        i = end
    return "".join(out)


def _kill_process_tree(proc: subprocess.Popen[str]) -> None:
    if proc.poll() is not None:
        return
    try:
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                capture_output=True,
                check=False,
                **no_window_kwargs(),
            )
        else:
            proc.kill()
    except Exception:  # noqa: BLE001
        try:
            proc.kill()
        except Exception:  # noqa: BLE001
            pass


def _drain_pipe(stream, bucket: list[str], on_chunk: Callable[[str], None] | None = None) -> None:
    """持续读管道，避免子进程写满缓冲区后死锁。"""
    try:
        if stream is None:
            return
        while True:
            chunk = stream.read(65536)
            if not chunk:
                break
            bucket.append(chunk)
            if on_chunk is not None:
                try:
                    on_chunk(chunk)
                except Exception:  # noqa: BLE001
                    pass
    except Exception:  # noqa: BLE001
        pass


def _track_proc(session: RemoteSession, proc: subprocess.Popen[str]) -> None:
    handle = session.handle
    if not isinstance(handle, dict):
        return
    lock = handle.get("proc_lock")
    procs = handle.setdefault("procs", set())
    if lock is not None:
        with lock:
            procs.add(proc)
            handle["proc"] = proc
        return
    procs.add(proc)
    handle["proc"] = proc


def _untrack_proc(session: RemoteSession, proc: subprocess.Popen[str]) -> None:
    handle = session.handle
    if not isinstance(handle, dict):
        return
    lock = handle.get("proc_lock")

    def _drop() -> None:
        procs = handle.get("procs")
        if isinstance(procs, set):
            procs.discard(proc)
            if handle.get("proc") is proc:
                handle["proc"] = next(iter(procs), None)
        elif handle.get("proc") is proc:
            handle["proc"] = None

    if lock is not None:
        with lock:
            _drop()
        return
    _drop()


def running_local_procs(session: RemoteSession) -> list[subprocess.Popen[str]]:
    """会话上仍在跟踪的本地进程（并行步骤可能同时有多个）。"""
    handle = session.handle
    if not isinstance(handle, dict):
        return []
    lock = handle.get("proc_lock")

    def _snapshot() -> list[subprocess.Popen[str]]:
        procs = handle.get("procs")
        found: list[subprocess.Popen[str]] = []
        if isinstance(procs, set):
            found.extend(procs)
        current = handle.get("proc")
        if current is not None and current not in found:
            found.append(current)
        return found

    if lock is not None:
        with lock:
            return _snapshot()
    return _snapshot()


def _copy_with_progress(
    src: Path,
    dest: Path,
    on_progress: Callable[[int, int], None] | None,
) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    total = src.stat().st_size if src.is_file() else 0
    copied = 0
    with src.open("rb") as rf, dest.open("wb") as wf:
        while True:
            chunk = rf.read(1024 * 1024)
            if not chunk:
                break
            wf.write(chunk)
            copied += len(chunk)
            if on_progress is not None:
                try:
                    on_progress(copied, total)
                except Exception:  # noqa: BLE001
                    pass
    if on_progress is not None and copied == 0:
        try:
            on_progress(0, total)
        except Exception:  # noqa: BLE001
            pass
    try:
        shutil.copystat(src, dest)
    except OSError:
        pass


class LocalConnector:
    protocol = "local"

    def connect(self, host: Host, credential: Credential | None) -> RemoteSession:
        return RemoteSession(
            host=host,
            handle={
                "cwd": Path.cwd(),
                "proc": None,
                "procs": set(),
                "proc_lock": threading.Lock(),
            },
        )

    def exec(
        self,
        session: RemoteSession,
        command: str,
        timeout: float | None = None,
        cancel: threading.Event | None = None,
        on_output: Callable[[str, str], None] | None = None,
    ) -> ExecResult:
        command = harden_local_ssh_command(command)
        popen_kwargs: dict = {
            "shell": True,
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.PIPE,
            "text": True,
            "encoding": "utf-8",
            "errors": "replace",
            "bufsize": 1,
        }
        popen_kwargs.update(no_window_kwargs())
        proc = subprocess.Popen(command, **popen_kwargs)
        _track_proc(session, proc)

        out_parts: list[str] = []
        err_parts: list[str] = []
        def _out(chunk: str) -> None:
            if on_output is not None:
                on_output("stdout", chunk)

        def _err(chunk: str) -> None:
            if on_output is not None:
                on_output("stderr", chunk)

        readers = [
            threading.Thread(
                target=_drain_pipe, args=(proc.stdout, out_parts, _out), daemon=True
            ),
            threading.Thread(
                target=_drain_pipe, args=(proc.stderr, err_parts, _err), daemon=True
            ),
        ]
        for t in readers:
            t.start()

        deadline = (time.monotonic() + float(timeout)) if timeout else None
        try:
            while True:
                if cancel is not None and cancel.is_set():
                    _kill_process_tree(proc)
                    raise AppError(ErrorCode.CANCELLED, "本地命令已中止")
                if deadline is not None and time.monotonic() >= deadline:
                    _kill_process_tree(proc)
                    raise AppError(
                        ErrorCode.STEP_TIMEOUT,
                        f"步骤执行超时（已等待 {int(timeout)} 秒）。"
                        f"若构建仍在跑且未写满日志，请检查命令是否卡住；"
                        f"确需更长时间可增大 timeout_sec。",
                        detail=f"本地命令超时（{timeout}s）",
                    )
                rc = proc.poll()
                if rc is not None:
                    for t in readers:
                        t.join(timeout=5)
                    return ExecResult(
                        exit_code=int(rc),
                        stdout="".join(out_parts),
                        stderr="".join(err_parts),
                    )
                time.sleep(0.2)
        finally:
            _untrack_proc(session, proc)

    def upload(
        self,
        session: RemoteSession,
        local: Path,
        remote: str,
        on_progress: Callable[[int, int], None] | None = None,
    ) -> None:
        _copy_with_progress(local, Path(remote), on_progress)

    def download(
        self,
        session: RemoteSession,
        remote: str,
        local: Path,
        on_progress: Callable[[int, int], None] | None = None,
    ) -> None:
        _copy_with_progress(Path(remote), local, on_progress)

    def disconnect(self, session: RemoteSession) -> None:
        for proc in running_local_procs(session):
            _kill_process_tree(proc)
        if isinstance(session.handle, dict):
            procs = session.handle.get("procs")
            if isinstance(procs, set):
                procs.clear()
            session.handle["proc"] = None
