from __future__ import annotations

import threading
import time
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from types import MappingProxyType
from typing import Any

from autoexectool.logging.setup import get_logger

logger = get_logger("events")


def _freeze(data: Mapping[str, Any]) -> Mapping[str, str]:
    return MappingProxyType({str(k): "" if v is None else str(v) for k, v in data.items()})


@dataclass(frozen=True)
class Event:
    code: str
    data: Mapping[str, str]
    dedup_key: str = ""
    internal: Mapping[str, str] = field(default_factory=dict)
    id: str = field(default_factory=lambda: str(uuid.uuid4()))
    occurred_at: datetime = field(default_factory=lambda: datetime.now(UTC))

    def __post_init__(self) -> None:
        object.__setattr__(self, "data", _freeze(self.data))
        object.__setattr__(self, "internal", _freeze(self.internal))


Listener = Callable[[Event], None]


class EventBus:
    def __init__(self) -> None:
        self._listeners: tuple[Listener, ...] = ()
        self._lock = threading.Lock()
        self._last_logged: dict[str, float] = {}

    def subscribe(self, listener: Listener) -> None:
        with self._lock:
            self._listeners = (*self._listeners, listener)

    def unsubscribe(self, listener: Listener) -> None:
        with self._lock:
            self._listeners = tuple(x for x in self._listeners if x != listener)

    def emit_lazy(self, build: Callable[[], Event | None]) -> None:
        """构造并分发事件；任何异常都不会传回业务代码。"""
        listeners = self._listeners
        if not listeners:
            return
        try:
            event = build()
        except Exception as exc:  # noqa: BLE001
            self._log(exc)
            return
        if event is None:
            return
        for listener in listeners:
            try:
                listener(event)
            except Exception as exc:  # noqa: BLE001
                self._log(exc)

    def _log(self, exc: Exception) -> None:
        try:
            key = type(exc).__name__
            now = time.monotonic()
            with self._lock:
                last = self._last_logged.get(key)
                if last is not None and now - last < 60:
                    return
                self._last_logged[key] = now
            logger.warning("event hook failed: %s", key, exc_info=exc)
        except Exception:  # noqa: BLE001
            pass


class NullEventBus(EventBus):
    def subscribe(self, listener: Listener) -> None:
        return None

    def emit_lazy(self, build: Callable[[], Event | None]) -> None:
        return None
