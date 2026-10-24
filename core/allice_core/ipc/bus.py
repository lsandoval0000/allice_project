"""In-process event bus: one publisher, N subscribers, no back-pressure on publishers.

Every observable thing the sidecar does (chat deltas, moods, backend state, and later voice
transcript and avatar emotion events) is published here; the single ``GET /events`` SSE stream
fans it out to the frontend. Subscribers are plain bounded :class:`asyncio.Queue` objects, so a
slow or dead consumer can never stall a chat turn or another consumer.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Iterator, Mapping
from contextlib import contextmanager, suppress

from allice_core.ipc.events import Event

__all__ = ["DEFAULT_QUEUE_SIZE", "EventBus"]

logger = logging.getLogger(__name__)

#: Per-subscriber buffer. At ~10 deltas/second this is minutes of slack before a consumer is
#: considered hopeless; overflowing it loses text, never control events.
DEFAULT_QUEUE_SIZE = 1024


class EventBus:
    """Asyncio pub/sub with fan-out to every current subscriber."""

    def __init__(self, *, queue_size: int = DEFAULT_QUEUE_SIZE) -> None:
        self._queue_size = queue_size
        self._subscribers: set[asyncio.Queue[Event]] = set()
        self._dropped = 0

    @property
    def subscriber_count(self) -> int:
        """Number of live subscribers (SSE connections)."""
        return len(self._subscribers)

    @property
    def dropped_events(self) -> int:
        """Number of events dropped for consumers whose queue overflowed."""
        return self._dropped

    @contextmanager
    def subscribe(self) -> Iterator[asyncio.Queue[Event]]:
        """Attach a subscriber for the lifetime of the ``with`` block."""
        queue: asyncio.Queue[Event] = asyncio.Queue(maxsize=self._queue_size)
        self._subscribers.add(queue)
        try:
            yield queue
        finally:
            self._subscribers.discard(queue)

    async def publish(self, name: str, payload: Mapping[str, object]) -> None:
        """Deliver one event to every subscriber.

        Never blocks: a subscriber whose queue is full loses its *oldest* event so the newest
        one — usually the control event that lets the UI finish a turn — still lands.
        """
        event = Event(name=name, payload=dict(payload))
        for queue in tuple(self._subscribers):
            if queue.full():
                with suppress(asyncio.QueueEmpty):
                    queue.get_nowait()
                self._dropped += 1
                if self._dropped == 1 or self._dropped % 100 == 0:
                    logger.warning(
                        "event bus subscriber is not keeping up; dropped %d event(s) so far",
                        self._dropped,
                    )
            queue.put_nowait(event)
