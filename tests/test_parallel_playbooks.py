from __future__ import annotations

import time
from pathlib import Path

from autoexectool.actions.registry import default_action_registry
from autoexectool.connectors.registry import default_connector_registry
from autoexectool.domain.enums import ExecutionStatus, OsType, ProtocolType
from autoexectool.domain.models import Host
from autoexectool.orchestrator.engine import Orchestrator
from autoexectool.orchestrator.loader import load_playbook_yaml
from autoexectool.storage.paths import resolve_data_paths


def _host() -> Host:
    return Host(
        id="local",
        name="local",
        address="127.0.0.1",
        port=0,
        os_type=OsType.WINDOWS,
        protocol=ProtocolType.LOCAL,
    )


def _orch(tmp_path: Path) -> Orchestrator:
    return Orchestrator(
        actions=default_action_registry(),
        connectors=default_connector_registry(),
        data_paths=resolve_data_paths(tmp_path / "data"),
        lock_hosts=False,
    )


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_parallel_includes_keep_own_commands_and_overlap(tmp_path: Path) -> None:
    _write(
        tmp_path / "a.yaml",
        """
name: a
variables:
  BUILD_CMD: from-a
stages:
  - name: 打包A
    steps:
      - id: first
        action: delay
        seconds: 0.6
      - id: second
        action: cmd.exec
        command: echo {{BUILD_CMD}}
""",
    )
    _write(
        tmp_path / "b.yaml",
        """
name: b
variables:
  BUILD_CMD: from-b
stages:
  - name: 打包B
    steps:
      - id: first
        action: delay
        seconds: 0.6
      - id: second
        action: cmd.exec
        command: echo {{BUILD_CMD}}
""",
    )
    parent = tmp_path / "parent.yaml"
    _write(
        parent,
        """
name: parent
stages:
  - name: 并行打包
    steps:
      - id: lane_a
        use_playbook: a.yaml
        parallel_group: build
      - id: lane_b
        use_playbook: b.yaml
        parallel_group: build
  - name: 之后
    steps:
      - id: after
        action: cmd.exec
        command: echo both-done
""",
    )
    orch = _orch(tmp_path)
    spec = load_playbook_yaml(parent)
    plan = orch.dry_run(spec, _host(), playbook_path=str(parent))
    text = "\n".join(plan)
    assert "from-a" in text
    assert "from-b" in text
    assert "并行路=lane_a" in text
    assert "并行路=lane_b" in text
    assert text.index("阶段：并行打包") < text.index("阶段：之后")

    started = time.monotonic()
    session_id = orch.start(spec, _host(), playbook_path=str(parent))
    elapsed = time.monotonic() - started
    runtime = orch.get_status(session_id)
    assert runtime.status == ExecutionStatus.SUCCEEDED
    # 两路各 0.6 秒；并行应明显短于串行（约 1.2 秒再加命令开销）
    assert elapsed < 1.25


def test_vben_java_parallel_plans() -> None:
    root = Path(__file__).resolve().parents[1]
    orch = Orchestrator(
        actions=default_action_registry(),
        connectors=default_connector_registry(),
        data_paths=resolve_data_paths(root / "data"),
        lock_hosts=False,
    )
    cases = [
        (
            "deploy-prod-27/deploy_prod27_vben_java_parallel.yaml",
            "pnpm build:antd",
        ),
        (
            "deploy-prod/deploy_prod_vben_java_parallel.yaml",
            "pnpm build:antd",
        ),
        (
            "deploy-test/deploy_test_vben_java_parallel.yaml",
            "pnpm build:antd:test",
        ),
    ]
    for rel, vben_cmd in cases:
        path = root / "data" / "config" / "playbooks" / rel
        plan = orch.dry_run(load_playbook_yaml(path), _host(), playbook_path=str(path))
        text = "\n".join(plan)
        assert vben_cmd in text, rel
        assert "mvn clean package" in text, rel
        assert "并行路=vben_build" in text, rel
        assert "并行路=java_build" in text, rel
        assert "并行路=vben_deploy" in text, rel
        assert "并行路=java_deploy" in text, rel
        assert text.index("阶段：并行打包") < text.index("阶段：并行上传发布"), rel
        assert text.index(vben_cmd) < text.index("阶段：并行上传发布"), rel
        assert text.index("mvn clean package") < text.index("阶段：并行上传发布"), rel
