from __future__ import annotations

import atexit
import threading
import time
import weakref
from collections.abc import Callable
from pathlib import Path
from typing import Any

from autoexectool.events import EventBus
from autoexectool.events.builtin import builtin_catalog
from autoexectool.notification.channels.http import quiet_http_logs
from autoexectool.notification.dispatch import Dispatcher
from autoexectool.notification.registry import default_registry
from autoexectool.notification.secrets import GrantKeeper, SecretBox
from autoexectool.notification.service import NotificationService
from autoexectool.notification.storage import NotifyStore
from autoexectool.notification.templating import default_templates

_lock = threading.Lock()
_live: weakref.WeakSet[NotificationService] = weakref.WeakSet()
_hooked = False


def shutdown_all(timeout: float = 5.0) -> None:
    with _lock:
        services = list(_live)
        _live.clear()
    end = time.monotonic() + timeout
    for service in services:
        service.shutdown(max(0.0, end - time.monotonic()))


def build_notification(
    session_factory: Any,
    *,
    keys_dir: Path,
    logs_dir: Path,
    verify: Callable[[str], bool],
    password_set: Callable[[], bool],
) -> tuple[EventBus, NotificationService]:
    global _hooked
    quiet_http_logs()
    service = NotificationService(NotifyStore(session_factory), default_registry(),
                                  default_templates(), SecretBox(keys_dir),
                                  GrantKeeper(verify, password_set))
    bus = EventBus()
    service.dispatcher = Dispatcher(service, bus, builtin_catalog(), logs_dir)
    with _lock:
        _live.add(service)
        if not _hooked:
            atexit.register(shutdown_all)
            _hooked = True
    return bus, service
