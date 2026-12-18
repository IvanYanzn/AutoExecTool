"""步骤执行中的增量日志缓冲，避免每个管道块都写一条时间线。"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable

from autoexectool.orchestrator.timeline import preview_text


class LiveStepLog:
    def __init__(self, emit: Callable[[str, str], None], *, flush_interval: float = 0.4) -> None:
        self._emit = emit
        self._flush_interval = flush_interval
        self._lock = threading.Lock()
        self._buf = {"stdout": "", "stderr": ""}
        self._last_flush = 0.0
        self.streamed = False
        self.last_activity = time.monotonic()

    def on_output(self, stream: str, text: str) -> None:
        if not text:
            return
        self.last_activity = time.monotonic()
        self.streamed = True
        key = "stderr" if stream == "stderr" else "stdout"
        with self._lock:
            self._buf[key] += text
        self.flush(force=False)

    def touch(self) -> None:
        self.last_activity = time.monotonic()

    def flush(self, *, force: bool = False) -> None:
        now = time.monotonic()
        ready: list[tuple[str, str]] = []
        with self._lock:
            huge = any(len(v) >= 8000 for v in self._buf.values())
            if not force and not huge and (now - self._last_flush) < self._flush_interval:
                return
            self._last_flush = now
            for stream, text in list(self._buf.items()):
                if not text:
                    continue
                if force or huge:
                    take, rest = text, ""
                else:
                    nl = text.rfind("\n")
                    if nl < 0:
                        continue
                    take, rest = text[: nl + 1], text[nl + 1 :]
                self._buf[stream] = rest
                if take.strip():
                    ready.append((stream, take))
        for stream, take in ready:
            preview = preview_text(take.rstrip("\n"), max_chars=2000, max_lines=30)
            if preview:
                self._emit(stream, preview)
