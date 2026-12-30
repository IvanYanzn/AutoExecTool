from __future__ import annotations

import os
from pathlib import Path

import yaml

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

FULL_YAML = """
name: props-check
version: 1
stages:
  - name: main
    parallel: true
    steps:
      - id: wait_port
        action: cmd.exec
        timeout_sec: 600
        retries: 2
        retry_interval_sec: 9
        host: local
        parallel_group: g1
        command: echo hello-from-node
        success_when:
          exit_code: 0
          stdout_contains: hello
          stdout_not_contains: error
          stderr_contains: warn
        schedule:
          execute_at: "22:30"
          timezone: Asia/Shanghai
          if_past: skip
          max_wait_sec: 120
      - id: use_child
        use_playbook: child.yaml
        playbook_vars:
          BRANCH: main
        host: local
      - id: use_greet
        use_group: greet_block
""".strip()


def _page(tmp_path: Path):
    from PySide6.QtWidgets import QApplication

    from autoexectool.app.container import build_container
    from autoexectool.ui.pages.playbook_page import PlaybookPage
    from autoexectool.ui.theme.apply import apply_theme

    app = QApplication.instance() or QApplication([])
    apply_theme(app)
    container = build_container(tmp_path / "data")
    page = PlaybookPage(container)
    page.resize(1280, 800)
    page.show()
    app.processEvents()
    return app, page, container


def _close(app, page, container) -> None:
    page.close()
    page.deleteLater()
    app.processEvents()
    if container.scheduler is not None:
        container.scheduler.stop()
    if container.notification is not None:
        container.notification.shutdown(1.0)
    container.engine.dispose()


def test_load_shows_full_step_properties(tmp_path: Path) -> None:
    app, page, container = _page(tmp_path)
    page.yaml_edit.setPlainText(FULL_YAML)
    app.processEvents()
    page.canvas.select(0, 0)
    app.processEvents()

    assert page.step_id.isEnabled()
    assert page.step_id.text() == "wait_port"
    assert page.stage_parallel.isChecked()
    assert page.timeout_sec.value() == 600
    assert page.retries.value() == 2
    assert page.retry_interval.value() == 9
    assert page.host_ref.text() == "local"
    assert page.parallel_group.text() == "g1"
    assert "echo hello-from-node" in page.params_edit.toPlainText()
    assert page.success_exit.value() == 0
    assert page.success_stdout.text() == "hello"
    assert page.success_stdout_not.text() == "error"
    assert page.success_stderr.text() == "warn"
    assert page.sched_enable.isChecked()
    assert page.sched_at.text() == "22:30"
    assert page.params_edit.height() >= 140
    assert page.action_combo.isVisible()
    assert not page.use_playbook.isVisible()
    assert not page.use_group.isVisible()
    _close(app, page, container)
    assert app is not None


def test_apply_preserves_extended_step_fields(tmp_path: Path) -> None:
    app, page, container = _page(tmp_path)
    page.yaml_edit.setPlainText(FULL_YAML)
    app.processEvents()
    page.canvas.select(0, 0)
    app.processEvents()
    assert page._apply_props(silent=True)

    data = yaml.safe_load(page.yaml_edit.toPlainText())
    step = data["stages"][0]["steps"][0]
    assert data["stages"][0]["parallel"] is True
    assert step["command"] == "echo hello-from-node"
    assert step["timeout_sec"] == 600
    assert step["retries"] == 2
    assert step["retry_interval_sec"] == 9
    assert step["success_when"]["exit_code"] == 0
    assert step["success_when"]["stdout_contains"] == "hello"
    assert step["success_when"]["stdout_not_contains"] == "error"
    assert step["success_when"]["stderr_contains"] == "warn"
    assert step["schedule"]["if_past"] == "skip"
    assert step["schedule"]["max_wait_sec"] == 120

    page.canvas.select(0, 1)
    app.processEvents()
    assert page.kind_combo.currentData() == "playbook"
    assert page.use_playbook.isVisible()
    assert page.use_playbook.isEnabled()
    assert "BRANCH: main" in page.playbook_vars_edit.toPlainText()
    assert page._apply_props(silent=True)
    data = yaml.safe_load(page.yaml_edit.toPlainText())
    child = data["stages"][0]["steps"][1]
    assert child["use_playbook"] == "child.yaml"
    assert child["playbook_vars"] == {"BRANCH": "main"}
    _close(app, page, container)
    assert app is not None


def test_yaml_edit_reloads_clean_property_panel(tmp_path: Path) -> None:
    app, page, container = _page(tmp_path)
    page.yaml_edit.setPlainText(FULL_YAML)
    app.processEvents()
    page.canvas.select(0, 0)
    app.processEvents()
    page.yaml_edit.setPlainText(FULL_YAML.replace("timeout_sec: 600", "timeout_sec: 111"))
    app.processEvents()
    assert page.timeout_sec.value() == 111
    assert page.step_id.isEnabled()
    _close(app, page, container)
    assert app is not None


def test_kind_switch_shows_matching_inputs(tmp_path: Path) -> None:
    app, page, container = _page(tmp_path)
    page.yaml_edit.setPlainText(FULL_YAML)
    app.processEvents()
    page.canvas.select(0, 0)
    app.processEvents()

    page.kind_combo.setCurrentIndex(page.kind_combo.findData("playbook"))
    app.processEvents()
    assert page.use_playbook.isVisible()
    assert page.use_playbook.isEnabled()
    assert page.playbook_vars_edit.isVisible()
    assert not page.action_combo.isVisible()

    page.kind_combo.setCurrentIndex(page.kind_combo.findData("group"))
    app.processEvents()
    assert page.use_group.isVisible()
    assert page.use_group.isEnabled()
    assert not page.use_playbook.isVisible()
    _close(app, page, container)
    assert app is not None


def test_invalid_yaml_disables_props_until_reselect(tmp_path: Path) -> None:
    app, page, container = _page(tmp_path)
    page.yaml_edit.setPlainText(FULL_YAML)
    app.processEvents()
    page.canvas.select(0, 0)
    app.processEvents()
    page._load_props(0, 0)
    page.yaml_edit.setPlainText("name: [broken")
    app.processEvents()
    page._load_props(0, 0)
    assert not page.step_id.isEnabled()
    page.yaml_edit.setPlainText(FULL_YAML)
    app.processEvents()
    page.canvas.select(0, 0)
    app.processEvents()
    assert page.step_id.isEnabled()
    assert page.step_id.text() == "wait_port"
    _close(app, page, container)
    assert app is not None


def test_new_resets_to_blank_playbook(tmp_path: Path) -> None:
    app, page, container = _page(tmp_path)
    page.yaml_edit.setPlainText(FULL_YAML)
    page.current_path = tmp_path / "opened.yaml"
    page.path_label.setText(str(page.current_path))
    page._doc_dirty = False
    app.processEvents()
    page.canvas.select(0, 0)
    app.processEvents()

    page._new()
    app.processEvents()

    assert page.current_path is None
    assert page.path_label.text() == "未打开文件"
    assert page.name_edit.text() == "my-playbook"
    assert "name: my-playbook" in page.yaml_edit.toPlainText()
    assert "wait_port" not in page.yaml_edit.toPlainText()
    assert page.canvas.selected is None
    assert not page.step_id.isEnabled()
    assert not page._doc_dirty
    _close(app, page, container)
    assert app is not None


def test_new_keeps_content_when_discard_cancelled(tmp_path: Path, monkeypatch) -> None:
    from PySide6.QtWidgets import QMessageBox

    app, page, container = _page(tmp_path)
    page.yaml_edit.setPlainText(FULL_YAML)
    app.processEvents()
    assert page._doc_dirty

    monkeypatch.setattr(
        QMessageBox,
        "question",
        lambda *args, **kwargs: QMessageBox.StandardButton.No,
    )
    page._new()
    app.processEvents()
    assert "wait_port" in page.yaml_edit.toPlainText()

    monkeypatch.setattr(
        QMessageBox,
        "question",
        lambda *args, **kwargs: QMessageBox.StandardButton.Yes,
    )
    page._new()
    app.processEvents()
    assert "wait_port" not in page.yaml_edit.toPlainText()
    assert page.name_edit.text() == "my-playbook"
    _close(app, page, container)
    assert app is not None
