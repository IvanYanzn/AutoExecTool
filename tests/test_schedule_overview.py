import os
import threading
import time
from datetime import UTC, datetime, timedelta

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPoint, Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from autoexectool.app.container import build_container  # noqa: E402
from autoexectool.scheduler.overview import (  # noqa: E402
    DONE,
    PENDING,
    RUNNING,
    build_overview,
    format_seconds,
    next_run_time,
    parse_last_status,
)
from autoexectool.storage.models import ScheduleRow  # noqa: E402
from autoexectool.ui.pages.schedule_page import COL, SchedulePage  # noqa: E402


def test_parse_last_status():
    p = parse_last_status("Succeeded（仅一次，已停用） · session=81fa6a21")
    assert (p.result, p.note, p.session_prefix) == ("Succeeded", "仅一次，已停用", "81fa6a21")
    assert parse_last_status("Failed · session=abcd1234").result == "Failed"
    p = parse_last_status("Failed: no such file")
    assert (p.result, p.error) == ("TriggerFailed", "no such file")
    assert parse_last_status("").result == ""


def test_format_seconds():
    assert format_seconds(None) == "—"
    assert format_seconds(125) == "2分5秒"
    assert format_seconds(3725) == "1小时2分5秒"


def test_next_run_time():
    now = datetime(2026, 12, 29, 10, 1).astimezone()
    row = ScheduleRow(mode="cron", cron="0 * * * *", enabled=1)
    slot = now.replace(minute=0)
    assert next_run_time(row, now) == slot
    assert next_run_time(row, now, last_fire=slot) == slot + timedelta(hours=1)
    assert next_run_time(row, now + timedelta(minutes=5)) == slot + timedelta(hours=1)
    assert next_run_time(ScheduleRow(mode="cron", cron="bad", enabled=1), now) is None
    assert next_run_time(ScheduleRow(mode="cron", cron="0 * * * *", enabled=0), now) is None


@pytest.fixture
def env(tmp_path, fake_action):
    c = build_container(tmp_path / "data")
    c.actions.register(fake_action)

    def add(name, offset=-60, fail=0, **kw):
        pb = tmp_path / f"{name}.yaml"
        pb.write_text("name: t\nstages:\n  - name: m\n    steps:\n"
                      "      - {id: prep, action: test.fake}\n"
                      f"      - {{id: deploy, action: test.fake, fail: {fail}}}\n", "utf-8")
        args = kw or {"mode": "once", "run_at": datetime.now(UTC) + timedelta(
            seconds=offset)}
        return c.scheduler.upsert(name=name, playbook_path=str(pb), **args)

    return c, add


def views(c):
    return {v.row.name: v for v in build_overview(c.scheduler)}


def test_lifecycle(env, fake_action):
    c, add = env
    add("ok")
    add("bad", fail=1)
    add("later", offset=3600)
    assert views(c)["ok"].state == PENDING

    gate, entered = threading.Event(), threading.Event()
    fake_action.hook = lambda ctx: (entered.set(), gate.wait(10))
    t = threading.Thread(target=c.scheduler.tick_once)
    t.start()
    assert entered.wait(10)
    time.sleep(0.2)
    v = views(c)["ok"]
    assert v.state == RUNNING and v.session_id and v.next_run is None
    assert "prep" in v.summary
    assert c.scheduler.tick_once() == []  # 执行中的任务不会被再次触发
    gate.set()
    t.join(10)

    got = views(c)
    assert got["ok"].state == DONE and got["ok"].result_label == "成功"
    assert got["ok"].duration is not None and "共 2 步" in got["ok"].summary
    assert got["bad"].result_label == "失败"
    assert "deploy" in got["bad"].summary and "退出码 3" in got["bad"].summary
    assert got["later"].state == PENDING and got["later"].next_run is not None
    assert c.scheduler.active_runs() == {}


def test_table_sorting_and_selection(env):
    app = QApplication.instance() or QApplication([])
    c, add = env
    add("job10", offset=7200)
    add("job2", offset=3600)
    done = add("alpha")
    c.scheduler.tick_once()
    page = SchedulePage(c)
    page.resize(1400, 800)
    page.show()
    app.processEvents()
    header = page.table.horizontalHeader()

    def col(key):
        return [page.table.item(i, COL[key]).text() for i in range(page.table.rowCount())]

    def click(key):
        x = header.sectionViewportPosition(COL[key]) + 10
        QTest.mouseClick(header.viewport(), Qt.MouseButton.LeftButton, pos=QPoint(x, 5))
        assert page.table.horizontalHeaderItem(COL[key]).text()[-1] in "↑↓"

    assert col("name") == ["alpha", "job2", "job10"]
    assert col("state") == [DONE, PENDING, PENDING] and col("result")[0] == "成功"
    page.table.selectRow(0)
    click("name")
    assert col("name") == ["job10", "job2", "alpha"]
    assert page.table.horizontalHeaderItem(COL["name"]).text() == "名称 ↓"
    assert page._selected().row.id == done
    click("plan")
    assert col("name") == ["alpha", "job2", "job10"]
    click("next")
    assert col("name") == ["job2", "job10", "alpha"]
    click("next")
    assert col("name") == ["job10", "job2", "alpha"]
    page.refresh()
    assert col("name") == ["job10", "job2", "alpha"]

    page.table.selectRow(1)
    assert page.name_edit.text() == "job2" and page.path_edit.text().endswith("job2.yaml")
    page.name_edit.setText("unsaved")
    page._auto_refresh()
    assert page.name_edit.text() == "unsaved"
    page._toggle_enabled()
    assert not views(c)["job2"].row.enabled and not page.enabled_check.isChecked()
    page.close()


def test_manual_tick_in_background(env):
    app = QApplication.instance() or QApplication([])
    c, add = env
    add("now")
    page = SchedulePage(c)
    page.table.selectRow(0)
    page.tick_btn.click()
    end = time.monotonic() + 10
    while not page.tick_btn.isEnabled():
        assert time.monotonic() < end
        app.processEvents()
        time.sleep(0.01)
    assert page.table.item(0, COL["state"]).text() == DONE
    assert not page.enabled_check.isChecked()
    page.close()
