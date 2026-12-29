"""按渠道串行、跨渠道并行的后台投递队列。"""

from __future__ import annotations

import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from autoexectool.logging.setup import get_logger

logger = get_logger("notification.delivery")


class RateLimiter:
    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._hits: dict[str, deque[float]] = {}

    def acquire(self, key: str, limit: tuple[int, int] | None, min_interval: float = 0.0) -> float:
        """取得名额返回 0；否则返回还需等待的秒数。"""
        if not limit and not min_interval:
            return 0.0
        count, window = limit or (0, 0)
        with self._lock:
            now = self._clock()
            hits = self._hits.setdefault(key, deque())
            wait = 0.0
            if min_interval and hits and now - hits[-1] < min_interval:
                wait = hits[-1] + min_interval - now
            while hits and now - hits[0] >= max(window, min_interval):
                hits.popleft()
            if limit and len(hits) >= count:
                wait = max(wait, hits[0] + window - now)
            if wait > 0:
                return wait
            hits.append(now)
            return 0.0


@dataclass
class Defer:
    delay: float
    retry: bool = False


@dataclass
class Job:
    channel_id: str
    payload: Any
    enqueued: float = 0.0
    attempts: int = 0
    state: dict[str, Any] = field(default_factory=dict)


@dataclass
class _Lane:
    jobs: deque[Job] = field(default_factory=deque)
    busy: bool = False
    ready_at: float = 0.0


class DeliveryQueue:
    def __init__(
        self,
        run: Callable[[Job], Defer | None],
        drop: Callable[[Job, str], None],
        *,
        workers: int = 4,
        capacity: int = 100,
        max_wait: float = 300.0,
    ) -> None:
        self._run = run
        self._drop = drop
        self._max_workers = workers
        self._capacity = capacity
        self._max_wait = max_wait
        self._cv = threading.Condition()
        self._lanes: dict[str, _Lane] = {}
        self._threads = 0
        self._pending = 0
        self._closed = False
        self._deadline: float | None = None
        self._abandoned = False

    @property
    def closing(self) -> bool:
        return self._deadline is not None

    def put(self, channel_id: str, payload: Any) -> bool:
        with self._cv:
            if self._closed:
                return False
            lane = self._lanes.setdefault(channel_id, _Lane())
            if len(lane.jobs) >= self._capacity:
                logger.warning("delivery queue full, dropped channel=%s", channel_id)
                return False
            lane.jobs.append(Job(channel_id, payload, time.monotonic()))
            self._pending += 1
            active = sum(1 for x in self._lanes.values() if x.jobs or x.busy)
            if self._threads < min(self._max_workers, active):
                self._threads += 1
                threading.Thread(target=self._worker, name="aet-notify", daemon=True).start()
            self._cv.notify_all()
            return True

    def _next(self) -> tuple[_Lane, Job, str] | None:
        """在持锁状态下取下一个可执行任务。"""
        while True:
            if self._abandoned:
                return None
            now = time.monotonic()
            soonest: float | None = None
            for lane in self._lanes.values():
                if lane.busy or not lane.jobs:
                    continue
                job = lane.jobs[0]
                reason = ""
                expires = job.enqueued + self._max_wait
                if not job.attempts and now > expires:
                    reason = "排队超时，已放弃发送"
                elif lane.ready_at > now:
                    if self._deadline is not None and lane.ready_at > self._deadline:
                        reason = "程序退出，已放弃发送"
                    else:
                        wake = lane.ready_at if job.attempts else min(lane.ready_at, expires + 0.01)
                        soonest = wake if soonest is None else min(soonest, wake)
                        continue
                lane.jobs.popleft()
                lane.busy = True
                return lane, job, reason
            if self._closed and not self._pending:
                return None
            self._cv.wait(None if soonest is None else max(0.0, soonest - now))

    def _worker(self) -> None:
        while True:
            with self._cv:
                picked = self._next()
            if picked is None:
                return
            lane, job, reason = picked
            defer: Defer | None = None
            try:
                if reason:
                    self._drop(job, reason)
                else:
                    defer = self._run(job)
            except Exception as exc:  # noqa: BLE001
                logger.error("delivery job crashed: %s", type(exc).__name__)
            with self._cv:
                lane.busy = False
                if defer is not None and not self._abandoned:
                    lane.jobs.appendleft(job)
                    lane.ready_at = time.monotonic() + defer.delay
                else:
                    lane.ready_at = 0.0
                    self._pending -= 1
                self._cv.notify_all()

    def flush(self, timeout: float) -> bool:
        with self._cv:
            return self._cv.wait_for(lambda: self._pending == 0, max(0.0, timeout))

    def shutdown(self, timeout: float) -> None:
        with self._cv:
            if self._closed:
                return
            self._closed = True
            self._deadline = time.monotonic() + timeout
            self._cv.notify_all()
            done = self._cv.wait_for(lambda: self._pending == 0, max(0.0, timeout))
            if not done:
                logger.warning("shutdown dropped %s pending deliveries", self._pending)
                self._abandoned = True
                self._cv.notify_all()
