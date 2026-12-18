from __future__ import annotations

import time
from collections.abc import Callable
from pathlib import Path

import paramiko

from autoexectool.connectors.base import ExecResult, RemoteSession
from autoexectool.domain.errors import AppError, ErrorCode
from autoexectool.domain.models import Credential, Host
from autoexectool.logging.setup import get_logger

logger = get_logger("connectors.ssh")


class SshConnector:
    protocol = "ssh"

    def connect(self, host: Host, credential: Credential | None) -> RemoteSession:
        if credential is None:
            raise AppError(ErrorCode.AUTH_FAILED, "SSH 连接需要凭证。")
        client = paramiko.SSHClient()
        client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        connect_kwargs: dict = {
            "hostname": host.address,
            "port": host.port or 22,
            "username": credential.username,
            "timeout": 15,
            "allow_agent": False,
            "look_for_keys": False,
        }
        try:
            if credential.private_key_pem:
                from autoexectool.security.ssh_keys import load_private_key

                connect_kwargs["pkey"] = load_private_key(
                    credential.private_key_pem,
                    credential.private_key_passphrase or "",
                )
            else:
                connect_kwargs["password"] = credential.password
            client.connect(**connect_kwargs)
        except paramiko.AuthenticationException as exc:
            raise AppError(ErrorCode.AUTH_FAILED) from exc
        except Exception as exc:  # noqa: BLE001
            raise AppError(ErrorCode.HOST_UNREACHABLE, detail=str(exc)) from exc
        return RemoteSession(host=host, handle=client)

    def exec(
        self,
        session: RemoteSession,
        command: str,
        timeout: float | None = None,
        cancel=None,
        on_output: Callable[[str, str], None] | None = None,
    ) -> ExecResult:
        client: paramiko.SSHClient = session.handle  # type: ignore[assignment]
        try:
            _stdin, stdout, stderr = client.exec_command(command)
        except Exception as exc:  # noqa: BLE001
            raise AppError(ErrorCode.STEP_FAILED, detail=str(exc)) from exc

        channel = stdout.channel
        out_parts: list[str] = []
        err_parts: list[str] = []
        deadline = (time.monotonic() + float(timeout)) if timeout else None

        def _take(stream: str, data: bytes, bucket: list[str]) -> None:
            if not data:
                return
            text = data.decode("utf-8", errors="replace")
            bucket.append(text)
            if on_output is not None:
                try:
                    on_output(stream, text)
                except Exception:  # noqa: BLE001
                    pass

        try:
            while True:
                if cancel is not None and cancel.is_set():
                    channel.close()
                    raise AppError(ErrorCode.CANCELLED, "远程命令已中止")
                if deadline is not None and time.monotonic() >= deadline:
                    channel.close()
                    raise AppError(
                        ErrorCode.STEP_TIMEOUT,
                        f"步骤执行超时（已等待 {int(timeout or 0)} 秒）。",
                        detail=f"SSH 命令超时（{timeout}s）",
                    )
                progressed = False
                if channel.recv_ready():
                    _take("stdout", channel.recv(65536), out_parts)
                    progressed = True
                if channel.recv_stderr_ready():
                    _take("stderr", channel.recv_stderr(65536), err_parts)
                    progressed = True
                if (
                    channel.exit_status_ready()
                    and not channel.recv_ready()
                    and not channel.recv_stderr_ready()
                ):
                    break
                if not progressed:
                    time.sleep(0.05)
            while channel.recv_ready():
                _take("stdout", channel.recv(65536), out_parts)
            while channel.recv_stderr_ready():
                _take("stderr", channel.recv_stderr(65536), err_parts)
            exit_code = channel.recv_exit_status()
        except AppError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise AppError(ErrorCode.STEP_FAILED, detail=str(exc)) from exc
        return ExecResult(
            exit_code=int(exit_code),
            stdout="".join(out_parts),
            stderr="".join(err_parts),
        )

    def upload(
        self,
        session: RemoteSession,
        local: Path,
        remote: str,
        on_progress: Callable[[int, int], None] | None = None,
    ) -> None:
        client: paramiko.SSHClient = session.handle  # type: ignore[assignment]
        sftp = client.open_sftp()
        try:
            callback = None
            if on_progress is not None:

                def callback(done: int, total: int) -> None:
                    try:
                        on_progress(int(done), int(total))
                    except Exception:  # noqa: BLE001
                        pass

            sftp.put(str(local), remote, callback=callback)
        finally:
            sftp.close()

    def download(
        self,
        session: RemoteSession,
        remote: str,
        local: Path,
        on_progress: Callable[[int, int], None] | None = None,
    ) -> None:
        client: paramiko.SSHClient = session.handle  # type: ignore[assignment]
        local.parent.mkdir(parents=True, exist_ok=True)
        sftp = client.open_sftp()
        try:
            callback = None
            if on_progress is not None:

                def callback(done: int, total: int) -> None:
                    try:
                        on_progress(int(done), int(total))
                    except Exception:  # noqa: BLE001
                        pass

            sftp.get(remote, str(local), callback=callback)
        finally:
            sftp.close()

    def disconnect(self, session: RemoteSession) -> None:
        client: paramiko.SSHClient = session.handle  # type: ignore[assignment]
        client.close()
