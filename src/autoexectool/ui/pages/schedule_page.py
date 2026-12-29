from __future__ import annotations

import re
import threading
from datetime import datetime, timezone
from functools import cmp_to_key
from pathlib import Path

from croniter import croniter
from PySide6.QtCore import QCollator, QDate, QLocale, Qt, QTime, QTimer, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDateEdit,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTimeEdit,
    QVBoxLayout,
    QWidget,
)

from autoexectool.app.container import AppContainer
from autoexectool.application.host_service import HostService
from autoexectool.runtime_paths import playbooks_dir, templates_dir
from autoexectool.scheduler.overview import (
    PENDING,
    RUNNING,
    STATE_ORDER,
    ScheduleView,
    build_overview,
    format_seconds,
)
from autoexectool.ui.notify import show_status
from autoexectool.ui.widgets.table import configure_table, table_item

_WEEKDAY_LABELS = [
    ("周日", 0),
    ("周一", 1),
    ("周二", 2),
    ("周三", 3),
    ("周四", 4),
    ("周五", 5),
    ("周六", 6),
]


def default_once_at() -> datetime:
    """默认：今天本地 18:00:00。即使这个时刻已过，也保持当天，不自动跳到明天。"""
    now = datetime.now().astimezone()
    return now.replace(hour=18, minute=0, second=0, microsecond=0)


def _local_tz():
    return datetime.now().astimezone().tzinfo


def _set_date_edit(edit: QDateEdit, dt: datetime) -> None:
    local = dt.astimezone() if dt.tzinfo is not None else dt.replace(tzinfo=_local_tz())
    edit.setDate(QDate(local.year, local.month, local.day))


def _set_time_edit(edit: QTimeEdit, dt: datetime) -> None:
    local = dt.astimezone() if dt.tzinfo is not None else dt.replace(tzinfo=_local_tz())
    edit.setTime(QTime(local.hour, local.minute, local.second))


def _local_from_date_time(date_edit: QDateEdit, time_edit: QTimeEdit) -> datetime:
    """日期和时间分开取，改时间不会带动日期。"""
    date = date_edit.date()
    time = time_edit.time()
    return datetime(
        date.year(),
        date.month(),
        date.day(),
        time.hour(),
        time.minute(),
        time.second(),
        tzinfo=_local_tz(),
    )


def _local_from_db(dt: datetime) -> datetime:
    """库内时刻 → 本地。naive 按 UTC（与 SchedulerService 存库约定一致）。"""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone()


def humanize_cron(expr: str) -> str:
    """把常见 Cron 转成中文说明；认不出则原样返回。"""
    expr = (expr or "").strip()
    if not expr:
        return "—"
    m = re.fullmatch(r"\*/(\d+) \* \* \* \*", expr)
    if m:
        return f"每 {m.group(1)} 分钟"
    m = re.fullmatch(r"0 \*/(\d+) \* \* \*", expr)
    if m:
        return f"每 {m.group(1)} 小时"
    m = re.fullmatch(r"(\d+) (\d+) \* \* \*", expr)
    if m:
        return f"每天 {int(m.group(2)):02d}:{int(m.group(1)):02d}"
    m = re.fullmatch(r"(\d+) (\d+) \* \* 1-5", expr)
    if m:
        return f"工作日 {int(m.group(2)):02d}:{int(m.group(1)):02d}"
    m = re.fullmatch(r"(\d+) (\d+) \* \* ([0-6])", expr)
    if m:
        names = {d: n for n, d in _WEEKDAY_LABELS}
        return f"每{names.get(int(m.group(3)), m.group(3))} {int(m.group(2)):02d}:{int(m.group(1)):02d}"
    return expr


def detect_freq_from_cron(expr: str) -> tuple[str, dict]:
    """从 Cron 反推频率 UI 状态；(freq_key, params)。"""
    expr = (expr or "").strip()
    m = re.fullmatch(r"\*/(\d+) \* \* \* \*", expr)
    if m:
        return "interval", {"every": int(m.group(1)), "unit": "minute"}
    m = re.fullmatch(r"0 \*/(\d+) \* \* \*", expr)
    if m:
        return "interval", {"every": int(m.group(1)), "unit": "hour"}
    m = re.fullmatch(r"(\d+) (\d+) \* \* \*", expr)
    if m:
        return "daily", {"minute": int(m.group(1)), "hour": int(m.group(2))}
    m = re.fullmatch(r"(\d+) (\d+) \* \* 1-5", expr)
    if m:
        return "weekdays", {"minute": int(m.group(1)), "hour": int(m.group(2))}
    m = re.fullmatch(r"(\d+) (\d+) \* \* ([0-6])", expr)
    if m:
        return "weekly", {
            "minute": int(m.group(1)),
            "hour": int(m.group(2)),
            "dow": int(m.group(3)),
        }
    return "cron", {"cron": expr}


_COLUMNS = [
    ("id", "ID"),
    ("name", "名称"),
    ("mode", "类型"),
    ("plan", "计划"),
    ("enabled", "启用"),
    ("state", "运行状态"),
    ("next", "下次执行"),
    ("last", "上次运行"),
    ("result", "执行结果"),
    ("duration", "耗时"),
    ("summary", "执行结果摘要"),
    ("session", "会话"),
    ("host", "默认主机"),
    ("path", "流程"),
]
COL = {key: i for i, (key, _) in enumerate(_COLUMNS)}

_HEADER_TIPS = {
    "state": "待执行：尚未执行过；执行中：正在运行；已执行：最近一次已结束",
    "next": "已停用或已执行完的一次性任务没有下次执行时间",
    "last": "最近一次执行结束的时间",
    "duration": "最近一次执行的耗时；执行中显示已运行时长",
    "session": "对应「执行记录」中的会话 ID 前 8 位",
}

_COLORS = {
    RUNNING: "#0B6E99",
    PENDING: "#B54708",
    "Succeeded": "#067647",
    "Failed": "#B42318",
    "TriggerFailed": "#B42318",
    "Cancelled": "#B54708",
    "Interrupted": "#B54708",
}
_RESULT_ORDER = ["Failed", "TriggerFailed", "Interrupted", "Cancelled", "RolledBack", "Succeeded"]
_MAX_WIDTH = {"name": 220, "plan": 220, "summary": 320, "host": 160, "path": 260}


def _plan_key(view: ScheduleView) -> tuple:
    """一次性任务按时间排在前面，周期任务按频率和时刻排列。"""
    row = view.row
    if (row.mode or "cron").lower() == "once":
        return (0, _local_from_db(row.run_at).timestamp() if row.run_at else 0.0, "")
    freq, p = detect_freq_from_cron(row.cron or "")
    if freq == "interval":
        return (1, float(p["every"] * (60 if p["unit"] == "hour" else 1)), "")
    minute = float(p.get("hour", 0) * 60 + p.get("minute", 0))
    if freq == "daily":
        return (2, minute, "")
    if freq == "weekdays":
        return (3, minute, "")
    if freq == "weekly":
        return (4, ((p["dow"] - 1) % 7) * 1440 + minute, "")
    return (5, 0.0, row.cron or "")


def sort_views(views: list[ScheduleView], key, descending: bool = False) -> list[ScheduleView]:
    """按 key 排序；空值无论升降序都排在最后。"""
    collator = QCollator(QLocale(QLocale.Language.Chinese, QLocale.Country.China))
    collator.setNumericMode(True)
    collator.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)

    def compare(a, b) -> int:
        if isinstance(a, str):
            return collator.compare(a, b)
        return (a > b) - (a < b)

    keyed = [(key(v), v) for v in views]
    present = [(k, v) for k, v in keyed if k not in (None, "")]
    missing = [v for k, v in keyed if k in (None, "")]
    present.sort(key=cmp_to_key(lambda x, y: compare(x[0], y[0])), reverse=descending)
    return [v for _, v in present] + missing


class SchedulePage(QWidget):
    """流程级调度：仅一次 / 间隔 / 频率预设 / 自定义 Cron。"""

    DEFAULT_CRON = "0 18 * * *"
    _tick_done = Signal(object)

    def __init__(self, container: AppContainer) -> None:
        super().__init__()
        self.container = container
        self.host_svc = HostService(container)
        self._editing_id: str | None = None
        self._syncing_freq = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 24, 24, 24)

        title = QLabel("任务调度")
        title.setObjectName("TitleLabel")
        layout.addWidget(title)

        tip = QLabel(
            "定时触发「整份流程」（本机本地时区）。"
            "可选手动选「仅一次 / 按间隔 / 每天 / 工作日 / 每周」，不必手写 Cron；"
            "需要复杂规则时再选「自定义 Cron」。"
            "\n"
            "支持多条调度同时启用；同一时刻到期会并行执行。"
            "执行记录与时间线日志与手动执行相同（触发方式为 schedule）。"
            "节点内等到点请用 YAML 的 schedule.execute_at。"
        )
        tip.setObjectName("MutedLabel")
        tip.setWordWrap(True)
        layout.addWidget(tip)

        form = QFormLayout()
        self._form = form
        self.name_edit = QLineEdit()
        self.name_edit.setPlaceholderText("例如 nightly-deploy")
        self.name_edit.returnPressed.connect(self._save)

        self.mode_combo = QComboBox()
        self.mode_combo.addItem("仅一次（到点执行后停用）", "once")
        self.mode_combo.addItem("按间隔重复", "interval")
        self.mode_combo.addItem("每天固定时刻", "daily")
        self.mode_combo.addItem("工作日固定时刻", "weekdays")
        self.mode_combo.addItem("每周固定时刻", "weekly")
        self.mode_combo.addItem("自定义 Cron", "cron")
        self.mode_combo.currentIndexChanged.connect(self._on_mode_changed)

        # 仅一次：日期和时间分开，改时间时日期保持不动
        once_row = QHBoxLayout()
        once_row.setContentsMargins(0, 0, 0, 0)
        self.run_date_edit = QDateEdit()
        self.run_date_edit.setCalendarPopup(True)
        self.run_date_edit.setDisplayFormat("yyyy-MM-dd")
        self.run_time_edit = QTimeEdit()
        self.run_time_edit.setDisplayFormat("HH:mm:ss")
        default_once = default_once_at()
        _set_date_edit(self.run_date_edit, default_once)
        _set_time_edit(self.run_time_edit, default_once)
        self.run_date_edit.dateChanged.connect(lambda *_: self._refresh_hint())
        self.run_time_edit.timeChanged.connect(lambda *_: self._refresh_hint())
        once_row.addWidget(self.run_date_edit)
        once_row.addWidget(self.run_time_edit)
        once_row.addStretch(1)
        self.run_at_wrap = QWidget()
        self.run_at_wrap.setLayout(once_row)

        # 按间隔
        interval_row = QHBoxLayout()
        self.interval_spin = QSpinBox()
        self.interval_spin.setRange(1, 1440)
        self.interval_spin.setValue(5)
        self.interval_unit = QComboBox()
        self.interval_unit.addItem("分钟", "minute")
        self.interval_unit.addItem("小时", "hour")
        self.interval_spin.valueChanged.connect(self._on_freq_changed)
        self.interval_unit.currentIndexChanged.connect(self._on_freq_changed)
        interval_row.addWidget(QLabel("每隔"))
        interval_row.addWidget(self.interval_spin)
        interval_row.addWidget(self.interval_unit)
        interval_row.addStretch(1)
        self.interval_wrap = QWidget()
        self.interval_wrap.setLayout(interval_row)

        # 每天 / 工作日 / 每周 的时刻
        self.time_edit = QTimeEdit()
        self.time_edit.setDisplayFormat("HH:mm:ss")
        self.time_edit.setTime(QTime(18, 0, 0))
        self.time_edit.timeChanged.connect(self._on_freq_changed)

        self.weekday_combo = QComboBox()
        for label, val in _WEEKDAY_LABELS:
            self.weekday_combo.addItem(label, val)
        self.weekday_combo.setCurrentIndex(self.weekday_combo.findData(1))  # 周一
        self.weekday_combo.currentIndexChanged.connect(self._on_freq_changed)

        # 自定义 / 生成结果 Cron（只读展示 + 自定义时可编辑）
        self.cron_edit = QLineEdit(self.DEFAULT_CRON)
        self.cron_edit.setPlaceholderText("分 时 日 月 周，例如 */5 * * * *")
        self.cron_edit.textChanged.connect(self._on_cron_edited)

        self.time_hint = QLabel("")
        self.time_hint.setObjectName("MutedLabel")
        self.time_hint.setWordWrap(True)

        path_row = QHBoxLayout()
        self.path_edit = QLineEdit()
        self.path_edit.setPlaceholderText("选择要定时执行的流程 YAML…")
        browse_btn = QPushButton("浏览…")
        browse_btn.clicked.connect(self._browse)
        path_row.addWidget(self.path_edit, 1)
        path_row.addWidget(browse_btn)

        self.host_combo = QComboBox()
        self.enabled_check = QCheckBox("启用")
        self.enabled_check.setChecked(True)
        self.edit_hint = QLabel("当前：新建调度")
        self.edit_hint.setObjectName("MutedLabel")

        form.addRow("名称", self.name_edit)
        form.addRow("类型", self.mode_combo)
        form.addRow("执行时间", self.run_at_wrap)
        form.addRow("间隔", self.interval_wrap)
        form.addRow("时刻", self.time_edit)
        form.addRow("星期", self.weekday_combo)
        form.addRow("Cron", self.cron_edit)
        form.addRow("", self.time_hint)
        form.addRow("流程", path_row)
        form.addRow("默认主机", self.host_combo)
        form.addRow("", self.enabled_check)
        form.addRow("", self.edit_hint)
        layout.addLayout(form)

        row = QHBoxLayout()
        save_btn = QPushButton("保存调度")
        save_btn.setObjectName("PrimaryButton")
        save_btn.clicked.connect(self._save)
        new_btn = QPushButton("新建")
        new_btn.clicked.connect(self._clear_form)
        refresh_btn = QPushButton("刷新")
        refresh_btn.clicked.connect(self.refresh)
        toggle_btn = QPushButton("启用/停用选中")
        toggle_btn.clicked.connect(self._toggle_enabled)
        tick_btn = QPushButton("立即扫描一次")
        tick_btn.setToolTip("立即检查是否有到期任务并触发（不等后台轮询）")
        tick_btn.clicked.connect(self._tick)
        self.tick_btn = tick_btn
        self._tick_done.connect(self._on_tick_done, Qt.ConnectionType.QueuedConnection)
        del_btn = QPushButton("删除选中")
        del_btn.clicked.connect(self._delete)
        for b in (save_btn, new_btn, refresh_btn, toggle_btn, tick_btn, del_btn):
            row.addWidget(b)
        row.addStretch(1)
        layout.addLayout(row)

        self._views: list[ScheduleView] = []
        self._by_id: dict[str, ScheduleView] = {}
        self._hosts: dict[str, str] = {}
        self._sort_col = "name"
        self._sort_desc = False

        self.table = QTableWidget(0, len(_COLUMNS))
        self.table.setHorizontalHeaderLabels([label for _, label in _COLUMNS])
        for key, text in _HEADER_TIPS.items():
            self.table.horizontalHeaderItem(COL[key]).setToolTip(f"{text}\n点击表头排序")
        for key, i in COL.items():
            if key not in _HEADER_TIPS:
                self.table.horizontalHeaderItem(i).setToolTip("点击表头排序")
        configure_table(self.table)
        self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        header.setSectionsClickable(True)
        self._mark_sort_header()
        header.sectionClicked.connect(self._on_header_clicked)
        self.table.setMouseTracking(True)
        self.table.setWordWrap(False)
        self.table.setColumnHidden(0, True)
        self.table.itemSelectionChanged.connect(self._on_select)
        layout.addWidget(self.table, 1)

        # 页面可见时自动更新运行状态
        self._auto_timer = QTimer(self)
        self._auto_timer.setInterval(3000)
        self._auto_timer.timeout.connect(self._auto_refresh)

        self._reload_hosts()
        self._on_mode_changed()
        self.refresh()
        self._refresh_hint()

    def showEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        super().showEvent(event)
        self.refresh()
        self._auto_timer.start()

    def hideEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        self._auto_timer.stop()
        super().hideEvent(event)

    def _mode(self) -> str:
        return str(self.mode_combo.currentData() or "once")

    def _set_field_visible(self, field: QWidget, visible: bool) -> None:
        field.setVisible(visible)
        label = self._form.labelForField(field)
        if label is not None:
            label.setVisible(visible)

    def _on_mode_changed(self, *_args: object) -> None:
        mode = self._mode()
        once = mode == "once"
        interval = mode == "interval"
        daily_like = mode in {"daily", "weekdays", "weekly"}
        weekly = mode == "weekly"
        custom = mode == "cron"
        show_cron = mode != "once"

        self._set_field_visible(self.run_at_wrap, once)
        self.run_at_wrap.setEnabled(once)
        self.run_date_edit.setEnabled(once)
        self.run_time_edit.setEnabled(once)
        self._set_field_visible(self.interval_wrap, interval)
        self.interval_wrap.setEnabled(interval)
        self._set_field_visible(self.time_edit, daily_like)
        self.time_edit.setEnabled(daily_like)
        self._set_field_visible(self.weekday_combo, weekly)
        self.weekday_combo.setEnabled(weekly)
        self._set_field_visible(self.cron_edit, show_cron)
        self.cron_edit.setReadOnly(not custom)
        self.cron_edit.setEnabled(show_cron)

        if mode not in {"once", "cron"}:
            self._apply_freq_to_cron()
        self._refresh_hint()

    def _on_freq_changed(self, *_args: object) -> None:
        if self._syncing_freq:
            return
        if self._mode() in {"interval", "daily", "weekdays", "weekly"}:
            self._apply_freq_to_cron()
            self._refresh_hint()

    def _on_cron_edited(self, *_args: object) -> None:
        if self._syncing_freq:
            return
        if self._mode() == "cron":
            self._refresh_hint()

    def _build_cron_from_ui(self) -> str:
        mode = self._mode()
        if mode == "interval":
            n = int(self.interval_spin.value())
            unit = self.interval_unit.currentData()
            if unit == "hour":
                return f"0 */{n} * * *"
            return f"*/{n} * * * *"
        if mode in {"daily", "weekdays", "weekly"}:
            t = self.time_edit.time()
            minute, hour = t.minute(), t.hour()
            if mode == "daily":
                return f"{minute} {hour} * * *"
            if mode == "weekdays":
                return f"{minute} {hour} * * 1-5"
            dow = int(self.weekday_combo.currentData())
            return f"{minute} {hour} * * {dow}"
        return self.cron_edit.text().strip()

    def _apply_freq_to_cron(self) -> None:
        expr = self._build_cron_from_ui()
        self._syncing_freq = True
        try:
            self.cron_edit.setText(expr)
        finally:
            self._syncing_freq = False

    def _apply_cron_to_freq_ui(self, expr: str) -> None:
        freq, params = detect_freq_from_cron(expr)
        self._syncing_freq = True
        try:
            if freq == "interval":
                self.mode_combo.setCurrentIndex(self.mode_combo.findData("interval"))
                self.interval_spin.setValue(int(params.get("every") or 5))
                uidx = self.interval_unit.findData(params.get("unit") or "minute")
                self.interval_unit.setCurrentIndex(uidx if uidx >= 0 else 0)
            elif freq == "daily":
                self.mode_combo.setCurrentIndex(self.mode_combo.findData("daily"))
                self.time_edit.setTime(
                    QTime(int(params.get("hour") or 18), int(params.get("minute") or 0), 0)
                )
            elif freq == "weekdays":
                self.mode_combo.setCurrentIndex(self.mode_combo.findData("weekdays"))
                self.time_edit.setTime(
                    QTime(int(params.get("hour") or 18), int(params.get("minute") or 0), 0)
                )
            elif freq == "weekly":
                self.mode_combo.setCurrentIndex(self.mode_combo.findData("weekly"))
                self.time_edit.setTime(
                    QTime(int(params.get("hour") or 18), int(params.get("minute") or 0), 0)
                )
                didx = self.weekday_combo.findData(int(params.get("dow") or 1))
                self.weekday_combo.setCurrentIndex(didx if didx >= 0 else 1)
            else:
                self.mode_combo.setCurrentIndex(self.mode_combo.findData("cron"))
            self.cron_edit.setText(expr)
        finally:
            self._syncing_freq = False
        self._on_mode_changed()

    def _reload_hosts(self) -> None:
        current = self.host_combo.currentData()
        self.host_combo.clear()
        self.host_combo.addItem("本机（未指定库存主机）", "")
        for h in self.host_svc.list_hosts():
            self.host_combo.addItem(f"{h.name} ({h.protocol.value})", h.id)
        if current:
            idx = self.host_combo.findData(current)
            if idx >= 0:
                self.host_combo.setCurrentIndex(idx)

    def _browse(self) -> None:
        start = playbooks_dir()
        if not any(start.rglob("*.yaml")) and not any(start.rglob("*.yml")):
            start = templates_dir()
        path, _ = QFileDialog.getOpenFileName(
            self,
            "选择要定时执行的流程 YAML",
            str(start),
            "YAML (*.yaml *.yml)",
        )
        if path:
            self.path_edit.setText(path)

    def _refresh_hint(self) -> None:
        if self._mode() == "once":
            dt = _local_from_date_time(self.run_date_edit, self.run_time_edit)
            self.time_hint.setText(
                f"将在 {dt.strftime('%Y-%m-%d %H:%M:%S')}（本地）执行一次，完成后自动停用。"
            )
            return
        expr = self.cron_edit.text().strip()
        if not expr:
            self.time_hint.setText("请选择频率或填写 Cron。")
            return
        try:
            croniter(expr, datetime.now().astimezone())
            base = datetime.now().astimezone()
            itr = croniter(expr, base)
            times: list[str] = []
            for _ in range(3):
                nxt = itr.get_next(datetime)
                if nxt.tzinfo is None:
                    nxt = nxt.replace(tzinfo=base.tzinfo)
                times.append(nxt.astimezone().strftime("%Y-%m-%d %H:%M:%S"))
            label = humanize_cron(expr)
            self.time_hint.setText(
                f"{label}　·　Cron：{expr}\n接下来触发：" + " → ".join(times)
            )
        except (ValueError, KeyError, TypeError):
            self.time_hint.setText("Cron 表达式无效，请检查频率设置或自定义表达式。")

    def _clear_form(self) -> None:
        self._editing_id = None
        self.name_edit.clear()
        self.mode_combo.setCurrentIndex(self.mode_combo.findData("once"))
        default_once = default_once_at()
        _set_date_edit(self.run_date_edit, default_once)
        _set_time_edit(self.run_time_edit, default_once)
        self.interval_spin.setValue(5)
        self.interval_unit.setCurrentIndex(self.interval_unit.findData("minute"))
        self.time_edit.setTime(QTime(18, 0, 0))
        self.weekday_combo.setCurrentIndex(self.weekday_combo.findData(1))
        self.cron_edit.setText(self.DEFAULT_CRON)
        self.path_edit.clear()
        self.host_combo.setCurrentIndex(0)
        self.enabled_check.setChecked(True)
        self.edit_hint.setText("当前：新建调度")
        self.table.clearSelection()
        self._on_mode_changed()

    def _selected(self) -> ScheduleView | None:
        rows = self.table.selectionModel().selectedRows()
        item = self.table.item(rows[0].row(), 0) if rows else None
        return self._by_id.get(item.text()) if item else None

    def _on_select(self) -> None:
        view = self._selected()
        if view is None or view.row.id == self._editing_id:
            return
        r = view.row
        sid = r.id
        self._editing_id = sid
        self.name_edit.setText(r.name)
        mode = (getattr(r, "mode", None) or "cron").lower()
        _, when, _ = self._schedule_when(r)
        if mode == "once" and when:
            self.mode_combo.setCurrentIndex(self.mode_combo.findData("once"))
            try:
                dt = datetime.fromisoformat(str(when))
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=_local_tz())
                _set_date_edit(self.run_date_edit, dt)
                _set_time_edit(self.run_time_edit, dt)
            except ValueError:
                fallback = default_once_at()
                _set_date_edit(self.run_date_edit, fallback)
                _set_time_edit(self.run_time_edit, fallback)
            self._on_mode_changed()
        else:
            self._apply_cron_to_freq_ui(str(when) or self.DEFAULT_CRON)
        self.enabled_check.setChecked(bool(r.enabled))
        hidx = self.host_combo.findData(r.host_id or "")
        self.host_combo.setCurrentIndex(hidx if hidx >= 0 else 0)
        self.path_edit.setText(r.playbook_path)
        self.edit_hint.setText(f"当前：编辑 {sid[:8]}…")

    def _fmt_last_run(self, value: datetime | None) -> str:
        if not value:
            return "—"
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone().strftime("%Y-%m-%d %H:%M:%S")

    def _host_label(self, host_id: str | None) -> str:
        if not host_id:
            return "本机"
        return self._hosts.get(host_id) or f"(已删除) {host_id[:8]}…"

    def _schedule_when(self, row) -> tuple[str, str, str]:
        """返回 (展示文案, 存贮数据, 模式标签)。"""
        mode = (getattr(row, "mode", None) or "cron").lower()
        if mode == "once":
            if row.run_at:
                local = _local_from_db(row.run_at)
                return (
                    local.strftime("%Y-%m-%d %H:%M:%S"),
                    local.isoformat(),
                    "仅一次",
                )
            return "—", "", "仅一次"
        cron = row.cron or ""
        return humanize_cron(cron), cron, "周期"

    def refresh(self) -> None:
        self._reload_hosts()
        self._hosts = {
            self.host_combo.itemData(i): self.host_combo.itemText(i)
            for i in range(1, self.host_combo.count())
        }
        self._load_views()
        self._render(resize=True)

    def _load_views(self) -> None:
        self._views = build_overview(self.container.scheduler)
        self._by_id = {v.row.id: v for v in self._views}

    def _auto_refresh(self) -> None:
        before = {v.row.id: (v.state, bool(v.row.enabled)) for v in self._views}
        try:
            self._load_views()
        except Exception:  # noqa: BLE001  后台刷新失败时保留现有内容
            return
        after = {v.row.id: (v.state, bool(v.row.enabled)) for v in self._views}
        sid = self._editing_id
        if sid in before and sid in after and before[sid][1] != after[sid][1]:
            # 一次性任务执行完会自动停用，同步到表单，避免再次保存时误启用
            self.enabled_check.setChecked(after[sid][1])
        self._render(resize=before != after)

    def _on_header_clicked(self, index: int) -> None:
        key = _COLUMNS[index][0]
        if key == self._sort_col:
            self._sort_desc = not self._sort_desc
        else:
            self._sort_col = key
            # 上次运行、耗时默认从新到旧、从长到短
            self._sort_desc = key in ("last", "duration")
        self._mark_sort_header()
        self._render()

    def _mark_sort_header(self) -> None:
        # 主题样式下原生排序箭头不明显，直接写在表头文字里
        for i, (key, label) in enumerate(_COLUMNS):
            arrow = (" ↓" if self._sort_desc else " ↑") if key == self._sort_col else ""
            self.table.horizontalHeaderItem(i).setText(label + arrow)

    def _sort_key(self, v: ScheduleView):
        r = v.row
        match self._sort_col:
            case "mode":
                return self._schedule_when(r)[2]
            case "plan":
                return _plan_key(v)
            case "enabled":
                return 0 if r.enabled else 1
            case "state":
                return STATE_ORDER[v.state]
            case "next":
                return v.next_run
            case "last":
                return v.last_run
            case "result":
                if not v.result:
                    return None
                return _RESULT_ORDER.index(v.result) if v.result in _RESULT_ORDER else 99
            case "duration":
                return v.duration
            case "summary":
                return v.summary
            case "session":
                return v.session_id
            case "host":
                return self._host_label(r.host_id)
            case "path":
                return r.playbook_path
        return r.name

    def _cells(self, v: ScheduleView) -> dict[str, tuple[str, str, str]]:
        """列 -> (文本, 提示, 颜色)。"""
        r = v.row
        when_text, when_data, mode_label = self._schedule_when(r)
        fmt = self._fmt_last_run
        span = ""
        if v.started_at:
            span = f"开始：{fmt(v.started_at)}"
            if v.ended_at:
                span += f"\n结束：{fmt(v.ended_at)}"
        result = v.result_label or "—"
        result_tip = f"{result}（{v.note}）" if v.note else result
        summary = " ".join(v.summary.split()) or "—"
        state_tip = v.state
        if v.state == PENDING and not r.enabled:
            state_tip = "待执行（已停用，启用后才会执行）"
        cells = {
            "id": r.id, "name": r.name, "mode": mode_label, "plan": when_text,
            "enabled": "是" if r.enabled else "否", "state": v.state,
            "next": fmt(v.next_run), "last": fmt(v.last_run), "result": result,
            "duration": format_seconds(v.duration), "summary": summary,
            "session": v.session_id[:8] or "—", "host": self._host_label(r.host_id),
            "path": r.playbook_path,
        }
        tips = {
            "state": state_tip, "result": result_tip, "summary": v.summary or summary,
            "session": v.session_id or "—",
        }
        if r.cron and when_data:
            tips["plan"] = f"{when_text}\nCron：{when_data}"
        if span:
            tips["duration"] = span
            if v.state != RUNNING:
                tips["last"] = span
        state_color = "#8A96A3" if v.state == PENDING and not r.enabled else _COLORS.get(v.state, "")
        colors = {"state": state_color, "result": _COLORS.get(v.result, "")}
        return {k: (t, tips.get(k, t), colors.get(k, "")) for k, t in cells.items()}

    def _render(self, resize: bool = False) -> None:
        views = sort_views(self._views, self._sort_key, self._sort_desc)
        vbar, hbar = self.table.verticalScrollBar(), self.table.horizontalScrollBar()
        scroll = (vbar.value(), hbar.value())
        self.table.blockSignals(True)
        try:
            self.table.setRowCount(len(views))
            selected = -1
            for i, v in enumerate(views):
                if v.row.id == self._editing_id:
                    selected = i
                for key, (text, tip, color) in self._cells(v).items():
                    item = self.table.item(i, COL[key])
                    if item is not None and (item.text(), item.toolTip(),
                                             item.data(Qt.ItemDataRole.UserRole)) == (
                                                 text, tip, color):
                        continue
                    item = table_item(text, tooltip=tip)
                    item.setData(Qt.ItemDataRole.UserRole, color)
                    if color:
                        item.setForeground(QColor(color))
                    self.table.setItem(i, COL[key], item)
            if selected >= 0:
                rows = self.table.selectionModel().selectedRows()
                if not rows or rows[0].row() != selected:
                    self.table.selectRow(selected)
            else:
                self.table.clearSelection()
        finally:
            self.table.blockSignals(False)
        if resize:
            self.table.resizeColumnsToContents()
            for key, i in COL.items():
                width = self.table.columnWidth(i) + (12 if key == self._sort_col else 20)
                self.table.setColumnWidth(i, min(width, _MAX_WIDTH.get(key, 240)))
        vbar.setValue(scroll[0])
        hbar.setValue(scroll[1])

    def _save(self) -> None:
        name = self.name_edit.text().strip()
        path = self.path_edit.text().strip()
        mode = self._mode()
        if not name:
            QMessageBox.warning(self, "校验", "请填写名称。")
            return
        if not path:
            QMessageBox.warning(self, "校验", "请选择要定时执行的流程 YAML。")
            return
        if not Path(path).is_file():
            QMessageBox.warning(self, "校验", f"流程文件不存在：\n{path}")
            return

        cron = ""
        run_at: datetime | None = None
        save_mode = "once" if mode == "once" else "cron"
        if mode == "once":
            # 本地墙钟；入库由 SchedulerService 转为 UTC
            run_at = _local_from_date_time(self.run_date_edit, self.run_time_edit)
        else:
            if mode != "cron":
                self._apply_freq_to_cron()
            cron = self.cron_edit.text().strip()
            if not cron:
                QMessageBox.warning(self, "校验", "请设置频率或填写 Cron。")
                return
            try:
                croniter(cron, datetime.now().astimezone())
            except (ValueError, KeyError, TypeError) as exc:
                QMessageBox.warning(self, "校验", f"Cron 无效：{exc}")
                return

        host_id = self.host_combo.currentData() or None
        if host_id == "":
            host_id = None
        try:
            sid = self.container.scheduler.upsert(
                name=name,
                mode=save_mode,
                cron=cron,
                run_at=run_at,
                playbook_path=path,
                host_id=host_id,
                enabled=self.enabled_check.isChecked(),
                schedule_id=self._editing_id,
            )
            self._editing_id = sid
            self.edit_hint.setText(f"当前：编辑 {sid[:8]}…")
            show_status(self, "调度已保存。")
            self.refresh()
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(self, "失败", str(exc))

    def _tick(self) -> None:
        # 放到后台执行，界面才能显示「执行中」
        if not self.tick_btn.isEnabled():
            return
        self.tick_btn.setEnabled(False)
        scheduler = self.container.scheduler

        def work() -> None:
            try:
                outcome: object = scheduler.tick_once()
            except Exception as exc:  # noqa: BLE001
                outcome = exc
            try:
                self._tick_done.emit(outcome)
            except RuntimeError:
                pass  # 窗口已关闭

        threading.Thread(target=work, name="aet-sched-manual", daemon=True).start()
        QTimer.singleShot(300, self._auto_refresh)

    def _on_tick_done(self, fired: object) -> None:
        self.tick_btn.setEnabled(True)
        if isinstance(fired, Exception):
            QMessageBox.critical(self, "失败", str(fired))
            self._auto_refresh()
            return
        if fired:
            show_status(self, f"本次触发 {len(fired)} 个任务，可到「执行记录」查看。")
        else:
            show_status(self, "本次没有到期任务。")
        self._auto_refresh()

    def _toggle_enabled(self) -> None:
        view = self._selected()
        if view is None:
            QMessageBox.information(self, "提示", "请先选中一条调度。")
            return
        sid = view.row.id
        enabled_now = bool(view.row.enabled)
        self.container.scheduler.set_enabled(sid, not enabled_now)
        if sid == self._editing_id:
            self.enabled_check.setChecked(not enabled_now)
        show_status(self, "调度已启用。" if not enabled_now else "调度已停用。")
        self.refresh()

    def _delete(self) -> None:
        view = self._selected()
        if view is None:
            QMessageBox.information(self, "提示", "请先选中一条调度。")
            return
        sid, name = view.row.id, view.row.name
        reply = QMessageBox.question(
            self,
            "确认删除",
            f"确定删除调度「{name}」？",
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        self.container.scheduler.delete(sid)
        self._clear_form()
        self.refresh()
        show_status(self, f"已删除调度「{name}」。")
