from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPushButton,
    QSplitter,
    QTableWidget,
    QVBoxLayout,
    QWidget,
)

from autoexectool.app.container import AppContainer
from autoexectool.application.session_service import SessionService
from autoexectool.orchestrator.timeline import TimelineReader
from autoexectool.ui.notify import show_status
from autoexectool.ui.widgets.log_console import LogConsole
from autoexectool.ui.widgets.table import configure_table, table_item


def _format_started_at(value: datetime | None) -> str:
    if value is None:
        return "-"
    moment = value
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    local = moment.astimezone()
    return local.strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]


class SessionsPage(QWidget):
    def __init__(self, container: AppContainer) -> None:
        super().__init__()
        self.container = container
        self.svc = SessionService(container)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 24, 24, 24)
        title = QLabel("执行记录")
        title.setObjectName("TitleLabel")
        layout.addWidget(title)
        tip = QLabel(
            "展示落库会话与时间线（类别：会话/阶段/节点/执行/返回/输出）。"
            "Interrupted/Failed 可整单重跑或从失败步骤重跑。"
        )
        tip.setObjectName("MutedLabel")
        tip.setWordWrap(True)
        layout.addWidget(tip)

        row = QHBoxLayout()
        refresh = QPushButton("刷新")
        refresh.clicked.connect(self.refresh)
        rerun_full = QPushButton("整单重跑")
        rerun_full.setObjectName("PrimaryButton")
        rerun_full.clicked.connect(lambda: self._rerun(False))
        rerun_failed = QPushButton("从失败步重跑")
        rerun_failed.clicked.connect(lambda: self._rerun(True))
        btn_timeline = QPushButton("重新加载时间线")
        btn_timeline.clicked.connect(self._load_timeline)
        for b in (refresh, rerun_full, rerun_failed, btn_timeline):
            row.addWidget(b)
        row.addStretch(1)
        layout.addLayout(row)

        splitter = QSplitter(Qt.Orientation.Horizontal)

        left = QWidget()
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(0, 0, 0, 0)
        self.table = QTableWidget(0, 7)
        self.table.setHorizontalHeaderLabels(
            ["执行时间", "流程", "状态", "触发", "失败步", "摘要", "ID"]
        )
        configure_table(self.table)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(5, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(6, QHeaderView.ResizeMode.ResizeToContents)
        left_layout.addWidget(self.table, 2)

        self.steps = QTableWidget(0, 4)
        self.steps.setHorizontalHeaderLabels(["步骤", "动作", "状态", "消息"])
        configure_table(self.steps)
        left_layout.addWidget(QLabel("步骤摘要"))
        left_layout.addWidget(self.steps, 1)
        splitter.addWidget(left)

        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.addWidget(QLabel("执行时间线"))
        self.timeline_view = LogConsole()
        self.timeline_view.setPlaceholderText("选中一条会话后，在此查看完整时间线…")
        right_layout.addWidget(self.timeline_view, 1)
        self.timeline_path_label = QLabel("")
        self.timeline_path_label.setObjectName("MutedLabel")
        self.timeline_path_label.setWordWrap(True)
        right_layout.addWidget(self.timeline_path_label)
        splitter.addWidget(right)
        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 4)
        layout.addWidget(splitter, 1)

        self.table.itemSelectionChanged.connect(self._on_select)
        self.refresh()

    def showEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        super().showEvent(event)
        self.refresh()

    def _timeline_file(self, session_id: str) -> Path:
        return self.container.paths.logs_exec / session_id / "timeline.jsonl"

    def refresh(self) -> None:
        selected = self._selected_id()
        self.table.setRowCount(0)
        for s in self.svc.list_sessions():
            i = self.table.rowCount()
            self.table.insertRow(i)
            vals = [
                _format_started_at(s.started_at),
                s.playbook_name,
                s.status,
                s.trigger,
                s.failed_step_key or "-",
                s.summary,
                s.id,
            ]
            for c, v in enumerate(vals):
                item = table_item(v)
                if c == 0:
                    item.setData(Qt.ItemDataRole.UserRole, s.id)
                self.table.setItem(i, c, item)
        restored = False
        if selected:
            for i in range(self.table.rowCount()):
                item = self.table.item(i, 0)
                if item and item.data(Qt.ItemDataRole.UserRole) == selected:
                    self.table.selectRow(i)
                    restored = True
                    break
        if selected and not restored:
            self.steps.setRowCount(0)
            self.timeline_view.clear_log()
            self.timeline_path_label.setText("")

    def _selected_id(self) -> str | None:
        rows = self.table.selectionModel().selectedRows()
        if not rows:
            return None
        item = self.table.item(rows[0].row(), 0)
        if item is None:
            return None
        stored = item.data(Qt.ItemDataRole.UserRole)
        return str(stored) if stored else None

    def _on_select(self) -> None:
        self._load_steps()
        self._load_timeline()

    def _load_steps(self) -> None:
        sid = self._selected_id()
        self.steps.setRowCount(0)
        if not sid:
            return
        for st in self.svc.list_steps(sid):
            i = self.steps.rowCount()
            self.steps.insertRow(i)
            for c, v in enumerate([st.step_key, st.action, st.status, st.message]):
                self.steps.setItem(i, c, table_item(v))

    def _load_timeline(self) -> None:
        sid = self._selected_id()
        self.timeline_view.clear_log()
        if not sid:
            self.timeline_path_label.setText("")
            return
        path = self._timeline_file(sid)
        self.timeline_path_label.setText(str(path))
        if not path.exists():
            self.timeline_view.append_line(
                "该会话尚无 timeline.jsonl（可能为旧记录，仅有步骤摘要与 .out/.err）。",
                "warn",
            )
            # 尝试展示步骤 out 文件摘要
            out_dir = path.parent
            if out_dir.is_dir():
                for f in sorted(out_dir.glob("*.out")):
                    text = f.read_text(encoding="utf-8", errors="replace")
                    if text.strip():
                        self.timeline_view.append_line(f"—— {f.name} ——", "meta")
                        preview = text if len(text) < 4000 else text[:4000] + "\n…"
                        self.timeline_view.append_line(preview, "info")
            return
        reader = TimelineReader(path)
        for event in reader.iter_all():
            data = event.get("data")
            message = str(event.get("message") or "")
            if (isinstance(data, dict) and data.get("heartbeat")) or message.startswith("仍在执行"):
                continue
            self.timeline_view.append_event(event)

    def _rerun(self, from_failed: bool) -> None:
        sid = self._selected_id()
        if not sid:
            QMessageBox.warning(self, "提示", "请先选择一条执行记录。")
            return
        try:
            new_id = self.svc.rerun(sid, from_failed_step=from_failed)
            runtime = self.container.orchestrator.get_status(new_id)
            show_status(
                self,
                f"重跑完成：{runtime.status}。新会话 {new_id[:8]}… {runtime.summary or ''}".strip(),
            )
            self.refresh()
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(self, "重跑失败", str(exc))
