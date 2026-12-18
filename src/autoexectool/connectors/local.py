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

_hidden_console_ready = False


def ensure_hidden_console() -> None:
    """窗口程序下准备一个隐藏控制台，让 scp/ssh 子进程继承它，避免反复弹出黑窗口。"""
    global _hidden_console_ready
    if os.name != "nt" or _hidden_console_ready:
        return
    import ctypes

    kernel = ctypes.windll.kernel32
    user = ctypes.windll.user32
    if kernel.GetConsoleWindow():
        # 从已有命令行启动时沿用该控制台，不隐藏开发者窗口
        _hidden_console_ready = True
        return
    if kernel.AllocConsole():
        hwnd = kernel.GetConsoleWindow()
        if hwnd:
            user.ShowWindow(hwnd, 0)  # SW_HIDE
    _hidden_console_ready = True


def no_window_kwargs() -> dict:
    """直接启动的短进程（探测用 ssh、taskkill）不分配可见窗口。"""
    ensure_hidden_console()
    if os.name != "nt":
        return {}
    return {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)}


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
        ensure_hidden_console()
        proc = subprocess.Popen(
            command,
            shell=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
        )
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
