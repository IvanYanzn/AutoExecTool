"""把调度记录和对应的执行会话整理成列表展示所需的信息。"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from croniter import croniter
from sqlalchemy import func, or_, select

from autoexectool.storage.models import ExecutionSessionRow, ExecutionStepRow, ScheduleRow

if TYPE_CHECKING:
    from autoexectool.scheduler.service import ActiveRun, SchedulerService

PENDING = "待执行"
RUNNING = "执行中"
DONE = "已执行"
STATE_ORDER = {RUNNING: 0, PENDING: 1, DONE: 2}

RESULT_LABELS = {
    "Succeeded": "成功",
    "Failed": "失败",
    "TriggerFailed": "触发失败",
    "Cancelled": "已中止",
    "Interrupted": "异常中断",
    "RolledBack": "已回滚",
}

_STATUS = re.compile(r"^(\w+)(（[^）]*）)?(?:\s*·\s*session=([0-9A-Za-z-]+))?\s*$")
# 与 SchedulerService.tick_once 的补触发窗口一致
_GRACE_SECONDS = 120


def to_local(dt: datetime | None) -> datetime | None:
    """库内 naive 时刻按 UTC 解释。"""
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone()


def format_seconds(seconds: float | None) -> str:
    if seconds is None:
        return "—"
    if seconds < 1:
        return "不到1秒"
    h, rem = divmod(int(round(seconds)), 3600)
    m, s = divmod(rem, 60)
    if h:
        return f"{h}小时{m}分{s}秒"
    return f"{m}分{s}秒" if m else f"{s}秒"


@dataclass
class ParsedStatus:
    result: str = ""
    note: str = ""
    session_prefix: str = ""
    error: str = ""


def parse_last_status(text: str | None) -> ParsedStatus:
    """解析 ``Succeeded（仅一次，已停用） · session=abcd1234`` 或 ``Failed: 原因``。"""
    text = (text or "").strip()
    if not text:
        return ParsedStatus()
    if text.startswith("Failed:"):
        return ParsedStatus("TriggerFailed", error=text[len("Failed:"):].strip())
    m = _STATUS.match(text)
    if not m:
        return ParsedStatus(error=text)
    return ParsedStatus(m.group(1), (m.group(2) or "").strip("（）"), m.group(3) or "")


@dataclass
class ScheduleView:
    row: ScheduleRow
    state: str = PENDING
    next_run: datetime | None = None
    last_run: datetime | None = None
    result: str = ""
    note: str = ""
    summary: str = ""
    session_id: str = ""
    started_at: datetime | None = None
    ended_at: datetime | None = None
    duration: float | None = None

    @property
    def result_label(self) -> str:
        return RESULT_LABELS.get(self.result, self.result)


def _seconds(start: datetime | None, end: datetime | None) -> float | None:
    if start is None or end is None:
        return None
    return max(0.0, (end - start).total_seconds())


def next_run_time(row: ScheduleRow, now: datetime, last_fire: datetime | None = None,
                  running: bool = False) -> datetime | None:
    if not row.enabled:
        return None
    if (row.mode or "cron").lower() == "once":
        if running or row.last_run_at is not None:
            return None
        return to_local(row.run_at)
    if not row.cron:
        return None
    try:
        prev = to_local(croniter(row.cron, now).get_prev(datetime))
        fired = to_local(last_fire) or to_local(row.last_run_at)
        if (not running and (now - prev).total_seconds() <= _GRACE_SECONDS
                and (fired is None or fired < prev)):
            return prev
        return to_local(croniter(row.cron, now).get_next(datetime))
    except Exception:  # noqa: BLE001  无效表达式由调度器记录失败
        return None


def _running_summary(runtime: Any) -> str:
    if runtime is None:
        return "正在准备执行"
    steps = list(runtime.steps)
    done = sum(1 for s in steps if str(s.status) == "Succeeded")
    current = [s.step_key for s in steps
               if str(s.status) in ("Running", "WaitingUntil", "Pending")]
    text = f"已完成 {done} 步"
    if current:
        more = f" 等 {len(current)} 个步骤" if len(current) > 1 else ""
        text = f"正在执行 {current[0]}{more}，{text}"
    return text


def _finished_summary(status: str, summary: str, failed_step: str,
                      exit_code: int | None, counts: Counter) -> str:
    summary = " ".join((summary or "").split())
    if status == "Succeeded":
        ok = counts.get("Succeeded", 0)
        return f"{summary or '全部步骤成功'}（共 {ok} 步）" if ok else summary
    if status == "Failed" and failed_step:
        head = f"步骤 {failed_step} 失败"
        if exit_code not in (None, 0):
            head += f"（退出码 {exit_code}）"
        return f"{head}：{summary}" if summary else head
    return summary


def _load_sessions(session: Any, prefixes: set[str]) -> tuple[dict, dict, dict]:
    if not prefixes:
        return {}, {}, {}
    S, T = ExecutionSessionRow, ExecutionStepRow
    found: dict[str, Any] = {}
    items = sorted(prefixes)
    for i in range(0, len(items), 200):
        chunk = items[i:i + 200]
        query = select(S.id, S.status, S.summary, S.failed_step_key,
                       S.started_at, S.ended_at).where(
            S.trigger == "schedule",
            or_(*[S.id.startswith(p, autoescape=True) for p in chunk]),
        ).order_by(S.started_at)
        for rec in session.execute(query):
            found[rec.id[:8]] = rec
    counts: dict[str, Counter] = {}
    exits: dict[str, int | None] = {}
    ids = [rec.id for rec in found.values()]
    failed = {rec.id: rec.failed_step_key for rec in found.values() if rec.failed_step_key}
    for i in range(0, len(ids), 500):
        chunk = ids[i:i + 500]
        for sid, status, n in session.execute(
            select(T.session_id, T.status, func.count())
            .where(T.session_id.in_(chunk)).group_by(T.session_id, T.status)
        ):
            counts.setdefault(sid, Counter())[status] = n
        bad = [sid for sid in chunk if sid in failed]
        if bad:
            for sid, key, code in session.execute(
                select(T.session_id, T.step_key, T.exit_code)
                .where(T.session_id.in_(bad), T.status == "Failed")
            ):
                if failed[sid] == key:
                    exits[sid] = code
    return found, counts, exits


def build_overview(scheduler: SchedulerService,
                   now: datetime | None = None) -> list[ScheduleView]:
    now = to_local(now) or datetime.now().astimezone()
    # 先取运行中状态再读库，避免任务恰好结束时短暂显示为待执行
    active: dict[str, ActiveRun] = scheduler.active_runs()
    rows = scheduler.list_schedules()
    parsed = {r.id: parse_last_status(r.last_status) for r in rows}
    prefixes = {p.session_prefix for p in parsed.values() if p.session_prefix}
    with scheduler.container.session_factory() as session:
        found, counts, exits = _load_sessions(session, prefixes)

    views = []
    for row in rows:
        p = parsed[row.id]
        run = active.get(row.id)
        view = ScheduleView(row, last_run=to_local(row.last_run_at))
        view.next_run = next_run_time(row, now, scheduler.last_fire(row.id), run is not None)
        if run is not None:
            runtime = None
            if run.session_id:
                try:
                    runtime = scheduler.container.orchestrator.get_status(run.session_id)
                except Exception:  # noqa: BLE001
                    runtime = None
            view.state = RUNNING
            view.session_id = run.session_id
            view.started_at = to_local(run.started_at)
            view.duration = _seconds(view.started_at, now)
            view.summary = _running_summary(runtime)
            views.append(view)
            continue

        if row.last_run_at is not None:
            view.state = DONE
        view.result, view.note, view.summary = p.result, p.note, p.error
        view.session_id = p.session_prefix
        rec = found.get(p.session_prefix)
        if rec is not None:
            view.session_id = rec.id
            view.result = rec.status or p.result
            view.started_at, view.ended_at = to_local(rec.started_at), to_local(rec.ended_at)
            view.duration = _seconds(view.started_at, view.ended_at)
            view.summary = _finished_summary(view.result, rec.summary, rec.failed_step_key,
                                             exits.get(rec.id), counts.get(rec.id, Counter()))
        elif p.session_prefix:
            view.summary = "对应的执行记录已不存在"
        views.append(view)
    return views
