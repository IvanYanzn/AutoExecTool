from __future__ import annotations

import os
import sys
import threading
import time

from autoexectool.connectors.local import (
    LocalConnector,
    harden_local_ssh_command,
    harden_ssh_argv,
)
from autoexectool.domain.enums import OsType, ProtocolType
from autoexectool.domain.models import Host


def _local_session():
    host = Host(
        id="l",
        name="local",
        address="127.0.0.1",
        port=0,
        os_type=OsType.WINDOWS,
        protocol=ProtocolType.LOCAL,
    )
    conn = LocalConnector()
    return conn, conn.connect(host, None)


def test_harden_ssh_command_adds_tty_and_keepalive() -> None:
    cmd = (
        'ssh -o BatchMode=yes -o ConnectTimeout=15 '
        'root@10.0.0.1 "echo ok"'
    )
    hardened = harden_local_ssh_command(cmd)
    assert hardened.startswith("ssh -o RequestTTY=no -o ServerAliveInterval=15 ")
    assert "-o ServerAliveCountMax=4" in hardened
    assert "-o BatchMode=yes" in hardened
    assert hardened.endswith('root@10.0.0.1 "echo ok"')


def test_harden_scp_command_and_keep_existing_opts() -> None:
    cmd = (
        "scp -o BatchMode=yes -o ServerAliveInterval=30 "
        '"D:/out/a.jar" root@10.0.0.1:/tmp/a.jar'
    )
    hardened = harden_local_ssh_command(cmd)
    assert hardened.startswith("scp -o RequestTTY=no -o ServerAliveCountMax=4 ")
    assert hardened.count("ServerAliveInterval") == 1
    assert "-o ServerAliveInterval=30" in hardened


def test_harden_does_not_touch_ssh_inside_quotes_or_echo() -> None:
    quoted = 'echo ssh -o BatchMode=yes root@host "echo ok"'
    assert harden_local_ssh_command(quoted) == quoted
    remote = 'ssh root@host "echo ssh && scp file dest"'
    hardened = harden_local_ssh_command(remote)
    assert hardened.count("RequestTTY=no") == 1
    assert '"echo ssh && scp file dest"' in hardened


def test_harden_two_ssh_invocations_and_cmd_c() -> None:
    cmd = 'ssh root@a "echo a" && ssh root@b "echo b"'
    hardened = harden_local_ssh_command(cmd)
    assert hardened.count("RequestTTY=no") == 2
    wrapped = harden_local_ssh_command('cmd /c ssh root@a "echo a"')
    assert wrapped.startswith("cmd /c ssh -o RequestTTY=no ")


def test_harden_ssh_argv_for_probe() -> None:
    args = harden_ssh_argv(
        ["ssh", "-o", "BatchMode=yes", "root@10.0.0.1", "stat -c%s -- /tmp/a"]
    )
    assert args[:7] == [
        "ssh",
        "-o",
        "RequestTTY=no",
        "-o",
        "ServerAliveInterval=15",
        "-o",
        "ServerAliveCountMax=4",
    ]
    assert args[-2:] == ["root@10.0.0.1", "stat -c%s -- /tmp/a"]


def test_local_exec_stdin_is_closed() -> None:
    conn, session = _local_session()
    py = sys.executable
    cmd = f'"{py}" -c "import sys; print(repr(sys.stdin.read()))"'
    result = conn.exec(session, cmd, timeout=10)
    assert result.exit_code == 0
    assert "''" in result.stdout.replace('"', "'")


def test_concurrent_local_exec_do_not_block_each_other() -> None:
    conn, session = _local_session()
    py = sys.executable
    results: list[tuple[int, str]] = []
    errors: list[BaseException] = []

    def _run(tag: str) -> None:
        try:
            cmd = f'"{py}" -c "import time; time.sleep(0.4); print(\'{tag}\')"'
            result = conn.exec(session, cmd, timeout=10)
            results.append((result.exit_code, result.stdout.strip()))
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=_run, args=(f"t{i}",)) for i in range(4)]
    started = time.monotonic()
    for th in threads:
        th.start()
    for th in threads:
        th.join(timeout=10)
    elapsed = time.monotonic() - started
    assert not errors
    assert sorted(text for _code, text in results) == ["t0", "t1", "t2", "t3"]
    assert all(code == 0 for code, _text in results)
    assert elapsed < 5


def test_windows_local_exec_hides_console(monkeypatch) -> None:
    if os.name != "nt":
        return
    seen: dict = {}
    real_popen = __import__("subprocess").Popen

    def _spy(*args, **kwargs):
        seen.update(kwargs)
        return real_popen(*args, **kwargs)

    monkeypatch.setattr("autoexectool.connectors.local.subprocess.Popen", _spy)
    conn, session = _local_session()
    result = conn.exec(session, "echo hide-ok", timeout=10)
    assert result.exit_code == 0
    assert "hide-ok" in result.stdout
    assert seen.get("stdin") is __import__("subprocess").DEVNULL
    assert seen.get("creationflags") == __import__("subprocess").CREATE_NO_WINDOW
