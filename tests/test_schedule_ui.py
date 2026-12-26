from __future__ import annotations

import os
from datetime import datetime
from pathlib import Path

from autoexectool.ui.pages.schedule_page import default_once_at, humanize_cron
from autoexectool.ui.widgets.table import table_item


def test_default_once_at_is_today_180000() -> None:
    now = datetime.now().astimezone()
    target = default_once_at()
    assert target.date() == now.date()
    assert (target.hour, target.minute, target.second) == (18, 0, 0)


def test_humanize_daily_cron_keeps_minute_precision() -> None:
    assert humanize_cron("0 18 * * *") == "每天 18:00"


def test_table_item_sets_hover_tooltip() -> None:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    item = table_item(r"D:/Install/AutoExecTool/data/config/playbooks/deploy-prod-27/java/x.yaml")
    assert item.text().endswith("x.yaml")
    assert item.toolTip() == item.text()
    assert app is not None


def test_schedule_time_change_keeps_date(tmp_path: Path) -> None:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtCore import QDate, QTime
    from PySide6.QtWidgets import QApplication

    from autoexectool.app.container import build_container
    from autoexectool.ui.pages.schedule_page import SchedulePage

    app = QApplication.instance() or QApplication([])
    container = build_container(tmp_path / "data")
    page = SchedulePage(container)
    page.run_date_edit.setDate(QDate(2026, 12, 25))
    page.run_time_edit.setTime(QTime(19, 40, 0))
    page.run_time_edit.setTime(QTime(8, 0, 0))
    assert page.run_date_edit.date() == QDate(2026, 12, 25)
    assert page.run_time_edit.time() == QTime(8, 0, 0)
    assert page.run_time_edit.displayFormat() == "HH:mm:ss"
    tip_item = page.table.item(0, 8) if page.table.rowCount() else None
    if tip_item is not None:
        assert tip_item.toolTip() == tip_item.text()
    page.close()
    assert app is not None
