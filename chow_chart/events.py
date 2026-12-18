"""In-process pub/sub bus for Server-Sent Events.

Zero dependencies and thread-safe. Publishers never block: each subscriber has
a bounded queue. A subscriber whose queue fills up is dropped cleanly so a
slow or dead client cannot hold up a request thread.

Wire-up hook for the HTTP layer::

    from .events import BUS

    # GET /api/events
    headers: Content-Type: text/event-stream, Cache-Control: no-cache
    for chunk in BUS.stream(heartbeat_seconds=15.0):
        write(chunk); flush()

    # after any mutation
    BUS.publish("shopping_updated", {"reason": "check"})
"""

from __future__ import annotations

import itertools
import json
import queue
import threading
import time

EVENT_TYPES = (
    "shopping_updated",
    "week_updated",
    "pantry_updated",
    "media_progress",
    "recipe_updated",
)

KEEPALIVE = ": ping\n\n"
DEFAULT_QUEUE_SIZE = 50


def format_sse(event_type: str, payload) -> str:
    """Encode one typed Server-Sent Event frame."""
    data = json.dumps(payload, separators=(",", ":"), ensure_ascii=False, default=str)
    return f"event: {event_type}\ndata: {data}\n\n"


def keepalive() -> str:
    return KEEPALIVE


class Subscriber:
    """One listening client. Iterate or call ``next_event`` to read frames."""

    __slots__ = ("id", "queue", "maxsize", "alive", "dropped")

    def __init__(self, subscriber_id: int, maxsize: int = DEFAULT_QUEUE_SIZE):
        self.id = subscriber_id
        self.maxsize = maxsize
        self.queue: queue.Queue = queue.Queue(maxsize=maxsize)
        self.alive = True
        self.dropped = 0

    def next_event(self, timeout: float | None = None):
        """Return ``(event_type, payload)``, or ``None`` on timeout, or ``False`` when closed."""
        if not self.alive and self.queue.empty():
            return False
        try:
            return self.queue.get(timeout=timeout)
        except queue.Empty:
            return None

    def close(self) -> None:
        self.alive = False
        while True:
            try:
                self.queue.get_nowait()
            except queue.Empty:
                break
        try:
            self.queue.put_nowait(None)
        except queue.Full:
            pass


class EventBus:
    """Thread-safe fan-out bus with bounded per-subscriber queues."""

    def __init__(self, max_queue_size: int = DEFAULT_QUEUE_SIZE):
        self.max_queue_size = max_queue_size
        self._lock = threading.RLock()
        self._subscribers: dict[int, Subscriber] = {}
        self._ids = itertools.count(1)

    def subscribe(self, maxsize: int | None = None) -> Subscriber:
        size = self.max_queue_size if maxsize is None else max(1, int(maxsize))
        with self._lock:
            sub = Subscriber(next(self._ids), size)
            self._subscribers[sub.id] = sub
            return sub

    def unsubscribe(self, sub: Subscriber | int | None) -> bool:
        if sub is None:
            return False
        sub_id = sub.id if isinstance(sub, Subscriber) else int(sub)
        with self._lock:
            found = self._subscribers.pop(sub_id, None)
        if found is not None:
            found.close()
            return True
        if isinstance(sub, Subscriber):
            sub.close()
        return False

    def publish(self, event_type: str, payload=None) -> int:
        """Deliver to every live subscriber. Full queues drop that subscriber."""
        item = (str(event_type), payload if payload is not None else {})
        dead: list[Subscriber] = []
        delivered = 0
        with self._lock:
            subscribers = list(self._subscribers.values())
            for sub in subscribers:
                if not sub.alive:
                    dead.append(sub)
                    continue
                try:
                    sub.queue.put_nowait(item)
                    delivered += 1
                except queue.Full:
                    sub.dropped += 1
                    sub.alive = False
                    dead.append(sub)
            for sub in dead:
                self._subscribers.pop(sub.id, None)
        for sub in dead:
            sub.close()
        return delivered

    def listener_count(self) -> int:
        with self._lock:
            return sum(1 for sub in self._subscribers.values() if sub.alive)

    def stream(
        self,
        heartbeat_seconds: float = 15.0,
        maxsize: int | None = None,
        *,
        stop_event: threading.Event | None = None,
        is_disconnected=None,
    ):
        """Generator of SSE text chunks for one HTTP response.

        Yields keepalive comments while idle. Cleans up on close, GeneratorExit,
        a set ``stop_event`` (server shutdown), or ``is_disconnected()`` returning
        true (client socket closed). The subscriber is always removed in finally.
        """
        sub = self.subscribe(maxsize=maxsize)
        interval = max(0.05, float(heartbeat_seconds))
        try:
            yield ": connected\n\n"
            last_keepalive = time.monotonic()
            while sub.alive:
                if stop_event is not None and stop_event.is_set():
                    break
                if is_disconnected is not None:
                    try:
                        if is_disconnected():
                            break
                    except Exception:  # noqa: BLE001 — a probe error means the socket is unusable
                        break
                # Wake regularly so a closed client or shutdown is noticed promptly
                # even when the keepalive interval is long.
                slice_timeout = min(interval, 0.5)
                item = sub.next_event(timeout=slice_timeout)
                if item is False:
                    break
                if item is None:
                    if not sub.alive:
                        break
                    if stop_event is not None and stop_event.is_set():
                        break
                    now = time.monotonic()
                    if now - last_keepalive >= interval:
                        yield KEEPALIVE
                        last_keepalive = now
                    continue
                event_type, payload = item
                if event_type is None:
                    break
                yield format_sse(event_type, payload)
                last_keepalive = time.monotonic()
        finally:
            self.unsubscribe(sub)

    def close(self) -> None:
        with self._lock:
            subscribers = list(self._subscribers.values())
            self._subscribers.clear()
        for sub in subscribers:
            sub.close()


BUS = EventBus()


def emit(event_type: str, payload=None, bus: EventBus | None = None) -> int:
    """Publish to the process-wide bus (or a supplied one). Never raises."""
    target = BUS if bus is None else bus
    try:
        return target.publish(event_type, payload)
    except Exception:  # noqa: BLE001 — events must never break a mutation
        return 0


def stream_events(heartbeat_seconds: float = 15.0, bus: EventBus | None = None):
    target = BUS if bus is None else bus
    return target.stream(heartbeat_seconds=heartbeat_seconds)


def now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
