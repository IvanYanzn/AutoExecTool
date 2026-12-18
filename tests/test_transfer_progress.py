from __future__ import annotations

from pathlib import Path

from autoexectool.connectors.local import LocalConnector
from autoexectool.domain.enums import OsType, ProtocolType
from autoexectool.domain.models import Host
from autoexectool.orchestrator.transfer_watch import (
    format_progress,
    inspect_local_payload,
    is_remote_spec,
    is_tree_source,
    parse_scp_transfer,
    remote_size_command,
    should_log_progress,
)


def test_parse_scp_upload_with_ssh_opts() -> None:
    cmd = (
        'scp -o BatchMode=yes -o ConnectTimeout=15 -o StrictHostKeyChecking=accept-new '
        '"D:/codespace/ricom-office/ricom-office-java/yudao-server/target/yudao-server.jar" '
        "root@36.248.63.27:/tmp/yudao-server-prod27.jar"
    )
    parsed = parse_scp_transfer(cmd)
    assert parsed is not None
    assert parsed.kind == "upload"
    assert parsed.local.endswith("yudao-server.jar")
    assert parsed.remote_target == "root@36.248.63.27"
    assert parsed.remote_path == "/tmp/yudao-server-prod27.jar"
    assert parsed.ssh_args[:2] == ["-o", "BatchMode=yes"]


def test_parse_scp_download() -> None:
    parsed = parse_scp_transfer(
        "scp -P 2222 user@10.0.0.8:/var/log/app.log D:/tmp/app.log"
    )
    assert parsed is not None
    assert parsed.kind == "download"
    assert parsed.ssh_args == ["-p", "2222"]
    assert parsed.local.replace("\\", "/").endswith("D:/tmp/app.log") or parsed.local.endswith(
        "app.log"
    )


def test_scp_dist_glob_is_tree_and_counts_files(tmp_path: Path) -> None:
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text("hello", encoding="utf-8")
    (dist / "app.js").write_bytes(b"12345")
    pattern = str(dist / "*")
    parsed = parse_scp_transfer(
        f'scp -r "{pattern}" root@10.0.0.1:/tmp/vben/'
    )
    assert parsed is not None
    assert parsed.kind == "upload"
    assert is_tree_source(parsed.local) is True
    count, total = inspect_local_payload(parsed.local)
    assert count == 2
    assert total == len("hello".encode("utf-8")) + 5
    text = format_progress(
        {
            "kind": "upload",
            "phase": "start",
            "local": parsed.local,
            "remote": parsed.remote,
            "bytes": 0,
            "total": total,
            "file_count": count,
        }
    )
    assert "2 个文件" in text


def test_windows_drive_is_not_remote() -> None:
    assert is_remote_spec("D:/codespace/a.jar") is False
    assert is_remote_spec(r"D:\codespace\a.jar") is False
    assert is_remote_spec("root@10.0.0.1:/tmp/a.jar") is True


def test_remote_size_command_does_not_mask_stat_failure() -> None:
    cmd = remote_size_command("/tmp/yudao-server-prod27.jar")
    assert "stat -c%s" in cmd
    assert "|| echo 0" not in cmd
    assert "[ -f /tmp/yudao-server-prod27.jar ]" in cmd


def test_progress_log_skips_unchanged_and_tiny_steps() -> None:
    assert should_log_progress(
        phase="start", now=10, last_t=0, pct=0, last_pct=-1, done=0, last_done=-1, total=100
    )
    assert not should_log_progress(
        phase="", now=12, last_t=10, pct=1, last_pct=1, done=1, last_done=1, total=100
    )
    assert not should_log_progress(
        phase="", now=15, last_t=10, pct=3, last_pct=1, done=3, last_done=1, total=100
    )
    assert should_log_progress(
        phase="", now=21, last_t=10, pct=3, last_pct=1, done=3, last_done=1, total=100
    )
    assert should_log_progress(
        phase="", now=12, last_t=10, pct=8, last_pct=1, done=8, last_done=1, total=100
    )


def test_format_progress_start_and_percent() -> None:
    start = format_progress(
        {
            "kind": "upload",
            "phase": "start",
            "local": "D:/out/yudao-server.jar",
            "remote": "root@host:/tmp/yudao-server.jar",
            "bytes": 0,
            "total": 2 * 1024 * 1024,
        }
    )
    assert "上传 yudao-server.jar" in start
    assert "2.0 MB" in start
    mid = format_progress(
        {
            "kind": "upload",
            "local": "D:/out/yudao-server.jar",
            "remote": "root@host:/tmp/yudao-server.jar",
            "bytes": 1024 * 1024,
            "total": 2 * 1024 * 1024,
            "speed": 512 * 1024,
        }
    )
    assert "50%" in mid
    assert "/s" in mid


def test_local_exec_streams_output() -> None:
    host = Host(
        id="l",
        name="local",
        address="127.0.0.1",
        port=0,
        os_type=OsType.WINDOWS,
        protocol=ProtocolType.LOCAL,
    )
    conn = LocalConnector()
    session = conn.connect(host, None)
    chunks: list[str] = []

    def _on(stream: str, text: str) -> None:
        chunks.append(f"{stream}:{text}")

    result = conn.exec(session, "echo stream-ok", on_output=_on)
    assert result.exit_code == 0
    assert any("stream-ok" in c for c in chunks)


def test_local_upload_reports_progress(tmp_path: Path) -> None:
    src = tmp_path / "src.bin"
    dest = tmp_path / "nested" / "dest.bin"
    src.write_bytes(b"abc" * 1000)
    seen: list[tuple[int, int]] = []
    conn = LocalConnector()
    host = Host(
        id="l",
        name="local",
        address="127.0.0.1",
        port=0,
        os_type=OsType.WINDOWS,
        protocol=ProtocolType.LOCAL,
    )
    session = conn.connect(host, None)
    conn.upload(session, src, str(dest), on_progress=lambda d, t: seen.append((d, t)))
    assert dest.read_bytes() == src.read_bytes()
    assert seen
    assert seen[-1][0] == seen[-1][1] == src.stat().st_size
