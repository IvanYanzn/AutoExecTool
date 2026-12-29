"""内置事件定义与快照构造。只按属性读取业务对象，不做任何 I/O。"""

from __future__ import annotations

import os
from datetime import UTC, datetime
from typing import Any

from autoexectool.events.bus import Event
from autoexectool.events.catalog import EventCatalog, EventDef

TRIGGERS = {
    "manual": "手动执行",
    "schedule": "定时调度",
    "rerun_full": "整单重跑",
    "rerun_failed": "失败步重跑",
}

_START_FIELDS = ("subject", "session_id", "session_short", "playbook_name", "playbook_path",
                 "host_name", "trigger", "trigger_name", "started_at", "steps_total")
_END_FIELDS = (*_START_FIELDS, "status", "status_name", "ended_at", "duration", "summary",
               "steps_done")
_FAIL_FIELDS = (*_END_FIELDS, "failed_step", "exit_code", "error_excerpt")
_SCHED_FIELDS = ("subject", "schedule_id", "schedule_name", "playbook_path", "trigger",
                 "trigger_name", "summary")

_SAMPLE_START = {
    "subject": "deploy-demo", "session_id": "3f2a9c1e-0000-4000-8000-000000000000",
    "session_short": "3f2a9c1e", "playbook_name": "deploy-demo",
    "playbook_path": "deploy-prod/deploy_demo.yaml", "host_name": "web-01",
    "trigger": "manual", "trigger_name": "手动执行", "started_at": "2026-01-01 10:00:00",
    "steps_total": "8",
}
_SAMPLE_END = {**_SAMPLE_START, "ended_at": "2026-01-01 10:06:12", "duration": "6分12秒"}


def builtin_catalog() -> EventCatalog:
    catalog = EventCatalog()
    for item in (
        EventDef("execution.started", "执行开始", "流程执行", "info", "流程开始执行时",
                 _START_FIELDS, False, _SAMPLE_START, "session_id"),
        EventDef("execution.succeeded", "执行成功", "流程执行", "success", "全部步骤执行成功时",
                 _END_FIELDS, False,
                 {**_SAMPLE_END, "status": "Succeeded", "status_name": "成功",
                  "summary": "全部步骤成功", "steps_done": "8"}, "session_id"),
        EventDef("execution.failed", "执行失败", "流程执行", "error", "流程因错误而结束时",
                 _FAIL_FIELDS, True,
                 {**_SAMPLE_END, "status": "Failed", "status_name": "失败", "summary": "命令失败",
                  "steps_done": "5", "failed_step": "restart_service", "exit_code": "1",
                  "error_excerpt": "Job for demo.service failed."}, "session_id"),
        EventDef("execution.cancelled", "执行中止", "流程执行", "warning", "流程被手动中止时",
                 _END_FIELDS, False,
                 {**_SAMPLE_END, "status": "Cancelled", "status_name": "已中止",
                  "summary": "任务已被取消。", "steps_done": "3"}, "session_id"),
        EventDef("schedule.trigger_failed", "定时任务触发失败", "任务调度", "error",
                 "定时任务到点但未能启动流程，例如流程文件丢失或主机被占用",
                 _SCHED_FIELDS, True,
                 {"subject": "每日巡检", "schedule_id": "demo", "schedule_name": "每日巡检",
                  "playbook_path": "ops/daily.yaml", "trigger": "schedule",
                  "trigger_name": "定时调度", "summary": "流程文件不存在"}, "schedule_id"),
    ):
        catalog.register(item)
    return catalog


def format_time(dt: datetime | None) -> str:
    if dt is None:
        return ""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone().strftime("%Y-%m-%d %H:%M:%S")


def format_duration(start: datetime | None, end: datetime | None) -> str:
    if not start or not end:
        return ""
    total = int(round(max(0.0, (end - start).total_seconds())))
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    if h:
        return f"{h}小时{m}分{s}秒"
    return f"{m}分{s}秒" if m else f"{s}秒"


def display_path(path: str, base: Any = None) -> str:
    if not path:
        return ""
    full = os.path.abspath(str(path))
    if base:
        root = os.path.abspath(str(base))
        prefix = root.rstrip("\\/") + os.sep
        if os.path.normcase(full).startswith(os.path.normcase(prefix)):
            return full[len(prefix):].replace("\\", "/")
    return os.path.basename(full)


def _base(runtime: Any, playbook: Any, host: Any, path: str, trigger: str, base: Any) -> dict:
    return {
        "subject": playbook.name,
        "session_id": runtime.id,
        "session_short": runtime.id[:8],
        "playbook_name": playbook.name,
        "playbook_path": display_path(path, base),
        "host_name": host.name,
        "trigger": trigger,
        "trigger_name": TRIGGERS.get(trigger, trigger),
        "started_at": format_time(runtime.started_at),
        "steps_total": sum(len(stage.steps) for stage in playbook.stages),
    }


def build_execution_started(runtime: Any, playbook: Any, host: Any, path: str, trigger: str,
                            base: Any = None) -> Event:
    return Event("execution.started", _base(runtime, playbook, host, path, trigger, base))


_OUTCOMES = {
    "Succeeded": ("execution.succeeded", "Succeeded", "成功"),
    "Cancelled": ("execution.cancelled", "Cancelled", "已中止"),
    "Failed": ("execution.failed", "Failed", "失败"),
}


def build_execution_finished(runtime: Any, playbook: Any, host: Any, path: str, trigger: str,
                             cancel_requested: bool, base: Any = None) -> Event | None:
    status = str(runtime.status)
    if status == "Failed" and cancel_requested:
        status = "Cancelled"
    outcome = _OUTCOMES.get(status)
    if outcome is None:
        return None
    code, status, status_name = outcome
    steps = list(runtime.steps)
    data = _base(runtime, playbook, host, path, trigger, base)
    data.update(
        status=status,
        status_name=status_name,
        ended_at=format_time(runtime.ended_at),
        duration=format_duration(runtime.started_at, runtime.ended_at),
        summary=(runtime.summary or "")[:4000],
        steps_done=sum(1 for s in steps if str(s.status) == "Succeeded"),
    )
    internal: dict[str, str] = {}
    if status == "Failed":
        step = next((s for s in steps if str(s.status) == "Failed"), None) or next(
            (s for s in steps if str(s.status) not in ("Succeeded", "Skipped")), None
        )
        if step is not None:
            label = next(
                ((s.display_path or "").strip() for st in playbook.stages for s in st.steps
                 if s.id == step.step_key),
                "",
            )
            data["failed_step"] = label or step.step_key
            data["exit_code"] = "" if step.exit_code is None else step.exit_code
            internal["step_key"] = step.step_key
    return Event(code, data, internal=internal)


def build_schedule_failed(row: Any, exc: BaseException, base: Any = None) -> Event:
    summary = str(exc) or type(exc).__name__
    path = display_path(row.playbook_path, base)
    if row.playbook_path:
        # 文件类异常常带完整路径
        raw = str(row.playbook_path)
        for variant in {raw, os.path.abspath(raw), str(raw).replace("\\", "\\\\")}:
            summary = summary.replace(variant, path)
    return Event(
        "schedule.trigger_failed",
        {
            "subject": row.name,
            "schedule_id": row.id,
            "schedule_name": row.name,
            "playbook_path": path,
            "trigger": "schedule",
            "trigger_name": TRIGGERS["schedule"],
            "summary": summary[:4000],
        },
        dedup_key=f"{row.id}|{row.last_run_at or ''}|{summary[:500]}",
    )
