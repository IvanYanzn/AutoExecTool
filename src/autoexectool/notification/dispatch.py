"""事件订阅层：把业务事件按规则转成投递。"""

from __future__ import annotations

import fnmatch
import socket
import threading
import time
from collections import deque
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path

from autoexectool import APP_NAME_ZH
from autoexectool.events import Event, EventBus, EventCatalog
from autoexectool.events.builtin import TRIGGERS, format_time
from autoexectool.logging.setup import get_logger
from autoexectool.notification.models import DeliveryMeta, Level, Message, Rule
from autoexectool.notification.sanitize import sanitize, strip_ansi, truncate
from autoexectool.notification.service import NotificationService

logger = get_logger("notification.dispatch")

EXCERPT_EVENT = "execution.failed"
DEDUP_SECONDS = 3600.0


def matches(rule: Rule, event: Event) -> bool:
    if not rule.enabled or event.code not in rule.events:
        return False
    trigger = event.data.get("trigger")
    if rule.triggers and trigger and trigger not in rule.triggers:
        return False
    if rule.paths:
        path = event.data.get("playbook_path", "").lower()
        return bool(path) and any(fnmatch.fnmatchcase(path, p.lower()) for p in rule.paths)
    return True


def read_excerpt(root: Path, session_id: str, step_key: str) -> str:
    if not session_id or not step_key:
        return ""
    try:
        base = root.resolve()
        folder = (base / session_id).resolve()
        if folder.parent != base:
            return ""
        for suffix in (".err", ".out"):
            path = (folder / f"{step_key}{suffix}").resolve()
            if not path.is_relative_to(folder) or not path.is_file():
                continue
            with path.open("rb") as fh:
                size = fh.seek(0, 2)
                fh.seek(max(0, size - 16 * 1024))
                text = fh.read().decode("utf-8", "replace")
            text = sanitize(strip_ansi(text), personal=True)
            lines = [ln.rstrip() for ln in text.splitlines() if ln.strip()]
            if lines:
                out = "\n".join(lines[-5:])
                return out if len(out) <= 800 else "…" + out[-799:]
    except (OSError, ValueError):
        return ""
    return ""


class Dispatcher:
    triggers = TRIGGERS
    excerpt_event = EXCERPT_EVENT

    def __init__(self, service: NotificationService, bus: EventBus, catalog: EventCatalog,
                 logs_dir: Path, capacity: int = 500) -> None:
        self._service = service
        self._bus = bus
        self.catalog = catalog
        self._logs = Path(logs_dir)
        self._capacity = capacity
        self._cv = threading.Condition()
        self._events: deque[Event] = deque()
        self._pending = 0
        self._started = False
        self._stopped = False
        self._seen: dict[str, float] = {}
        self._machine = socket.gethostname()
        bus.subscribe(self.on_event)

    def on_event(self, event: Event) -> None:
        with self._cv:
            if self._stopped:
                return
            if len(self._events) >= self._capacity:
                logger.warning("event queue full, dropped %s", event.code)
                return
            self._events.append(event)
            self._pending += 1
            if not self._started:
                self._started = True
                threading.Thread(target=self._loop, name="aet-notify-dispatch",
                                 daemon=True).start()
            self._cv.notify_all()

    def _loop(self) -> None:
        while True:
            with self._cv:
                self._cv.wait_for(lambda: self._events or self._stopped)
                if not self._events:
                    return
                event = self._events.popleft()
            try:
                self.handle(event)
            except Exception as exc:  # noqa: BLE001
                logger.error("dispatch %s failed: %s", event.code, type(exc).__name__)
            finally:
                with self._cv:
                    self._pending -= 1
                    self._cv.notify_all()

    def _duplicate(self, key: str) -> bool:
        if not key:
            return False
        now = time.monotonic()
        self._seen = {k: t for k, t in self._seen.items() if now - t < DEDUP_SECONDS}
        if key in self._seen:
            return True
        self._seen[key] = now
        return False

    def _context(self, code: str, data: Mapping[str, str], at: datetime) -> dict[str, str]:
        ctx = {k: sanitize(v, personal=k in ("summary", "error_excerpt")) for k, v in data.items()}
        if "summary" in ctx:
            ctx["summary"] = truncate(ctx["summary"], 500)
        ctx.update(app_name=APP_NAME_ZH, event_code=code, event_name=self.catalog.label(code),
                   event_time=format_time(at), machine=self._machine)
        return ctx

    def preview(self, template_id: str, code: str, include_excerpt: bool = False) -> str:
        item = self.catalog.get(code)
        data = dict(item.sample) if item else {}
        if not include_excerpt:
            data.pop("error_excerpt", None)
        ctx = self._context(code, data, datetime.now(UTC))
        title, body = self._service.templates.resolve(template_id).render(code, ctx)
        return f"{title}\n\n{body}"

    def handle(self, event: Event) -> None:
        if not self._service.enabled:
            return
        rules = [r for r in self._service.list_rules() if matches(r, event)]
        if not rules or self._duplicate(event.dedup_key):
            return
        item = self.catalog.get(event.code)
        level = Level(item.level) if item else Level.INFO
        ref = event.data.get(item.ref_field, "") if item and item.ref_field else ""
        base = self._context(event.code, event.data, event.occurred_at)
        base.pop("error_excerpt", None)
        excerpt: str | None = None
        for rule in rules:
            ctx = base
            if rule.include_error_output and event.code == EXCERPT_EVENT:
                if excerpt is None:
                    excerpt = read_excerpt(self._logs, event.data.get("session_id", ""),
                                           event.internal.get("step_key", ""))
                ctx = {**base, "error_excerpt": excerpt}
            template = self._service.templates.resolve(rule.template_id)
            note = "" if template.id == rule.template_id else (
                f"模板 {rule.template_id} 不存在，已使用默认模板"
            )
            title, body = template.render(event.code, ctx)
            message = Message(title, body, level, ctx)
            meta = DeliveryMeta("event", event.id, event.code, ref, rule.id, rule.name,
                                template.id, note)
            for cid in rule.channel_ids:
                self._service.enqueue(cid, message, rule.recipient_ids, meta)

    def flush(self, timeout: float) -> bool:
        with self._cv:
            return self._cv.wait_for(lambda: self._pending == 0, max(0.0, timeout))

    def stop(self, timeout: float) -> None:
        self._bus.unsubscribe(self.on_event)
        with self._cv:
            self._stopped = True
            self._cv.notify_all()
        self.flush(timeout)
