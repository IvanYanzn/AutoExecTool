import threading
import time

from autoexectool.notification.channels.base import SendOutcome
from autoexectool.notification.delivery import Defer, DeliveryQueue, RateLimiter
from autoexectool.notification.models import ChannelDraft, Message


def make(run, **kw):
    dropped = []
    return DeliveryQueue(run, lambda job, why: dropped.append((job.payload, why)), **kw), dropped


def test_order_per_channel():
    done = []
    q, _ = make(lambda job: done.append(job.payload))
    for i in range(30):
        q.put("a", i)
    assert q.flush(5) and done == list(range(30))
    q.shutdown(1)


def test_slow_channel_isolated_and_capacity():
    gate, started, fast = threading.Event(), threading.Event(), threading.Event()

    def run(job):
        if job.channel_id == "slow":
            started.set()
            gate.wait(5)
        else:
            fast.set()

    q, _ = make(run, capacity=2)
    q.put("slow", 0)
    assert started.wait(5)
    assert q.put("slow", 1) and q.put("slow", 2)
    assert not q.put("slow", 3)
    q.put("fast", 0)
    assert fast.wait(5)
    gate.set()
    assert q.flush(5)


def test_deferred_does_not_hold_worker():
    done = []

    def run(job):
        if job.channel_id == "limited" and not job.state:
            job.state["x"] = 1
            return Defer(0.3)
        done.append(job.channel_id)

    q, _ = make(run, workers=1)
    q.put("limited", 0)
    q.put("other", 0)
    assert q.flush(5) and done == ["other", "limited"]


def test_queue_timeout():
    q, dropped = make(lambda job: Defer(60), max_wait=0.1)
    q.put("a", 1)
    assert q.flush(5) and "排队超时" in dropped[0][1]


def test_crash_isolated():
    done = []
    q, _ = make(lambda job: 1 / 0 if job.payload == 0 else done.append(1))
    q.put("a", 0)
    q.put("a", 1)
    assert q.flush(5) and done == [1]


def test_shutdown_bounded():
    gate = threading.Event()
    q, _ = make(lambda job: gate.wait(5))
    q.put("a", 0)
    t = time.monotonic()
    q.shutdown(0.1)
    q.shutdown(0.1)
    assert time.monotonic() - t < 2 and not q.put("a", 1)
    gate.set()


def test_shutdown_drops_long_wait():
    q, dropped = make(lambda job: Defer(60))
    q.put("a", 0)
    q.shutdown(3)
    assert "程序退出" in dropped[0][1]


def test_rate_limiter():
    now = [0.0]
    rl = RateLimiter(lambda: now[0])
    assert rl.acquire("a", (2, 60)) == 0 and rl.acquire("a", (2, 60)) == 0
    assert rl.acquire("a", (2, 60)) == 60 and rl.acquire("b", (2, 60)) == 0
    now[0] = 60
    assert rl.acquire("a", (2, 60)) == 0


def test_service_rate_limit(notify):
    notify.fake.min_interval = 0.2
    cid = notify.save_channel(ChannelDraft("f", "fake"))
    assert notify.send(cid, Message("1", "")).status == "success"
    assert notify.send(cid, Message("2", "")).status == "failed"
    notify.submit(cid, Message("3", ""))
    assert notify.flush(5) and [m.title for m in notify.fake.sent] == ["1", "3"]


def test_retry(notify):
    cid = notify.save_channel(ChannelDraft("f", "fake"))
    again = SendOutcome(False, "busy", retryable=True)
    notify.fake.outcomes = [again]
    notify.submit(cid, Message("t", ""))
    assert notify.flush(5)
    rec = notify.list_records()[0]
    assert rec.status == "success" and rec.attempts == 2
    notify.fake.outcomes = [again, again, again]
    notify.submit(cid, Message("t", ""))
    assert notify.flush(5)
    assert len(notify.fake.sent) == 4
    assert notify.list_records(status="failed")[0].attempts == 2


def test_shutdown_flushes(notify):
    cid = notify.save_channel(ChannelDraft("f", "fake"))
    notify.submit(cid, Message("t", ""))
    notify.shutdown(5)
    assert len(notify.fake.sent) == 1
