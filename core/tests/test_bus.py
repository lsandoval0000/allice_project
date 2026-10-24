"""Event bus: fan-out, isolation between subscribers, and overflow behaviour."""

from __future__ import annotations

import asyncio

from allice_core.ipc.bus import EventBus
from allice_core.ipc.events import BACKEND_STATUS, REPLY_DELTA, BackendStatus, Event, ReplyDelta


async def test_every_subscriber_receives_every_event() -> None:
    bus = EventBus()
    with bus.subscribe() as first, bus.subscribe() as second:
        await bus.publish(REPLY_DELTA, ReplyDelta(turnId="t1", text="hola"))
        await bus.publish(BACKEND_STATUS, BackendStatus(state="ready", detail="up"))

    assert bus.subscriber_count == 0
    for queue in (first, second):
        events = _drain(queue)
        assert [event.name for event in events] == [REPLY_DELTA, BACKEND_STATUS]
        assert [dict(event.payload) for event in events] == [
            {"turnId": "t1", "text": "hola"},
            {"state": "ready", "detail": "up"},
        ]


async def test_publish_copies_the_payload() -> None:
    bus = EventBus()
    payload: dict[str, object] = {"turnId": "t1", "text": "hola"}
    with bus.subscribe() as queue:
        await bus.publish(REPLY_DELTA, payload)
        payload["text"] = "mutated"

    assert dict(queue.get_nowait().payload) == {"turnId": "t1", "text": "hola"}


async def test_unsubscribed_queue_stops_receiving() -> None:
    bus = EventBus()
    with bus.subscribe() as queue:
        assert bus.subscriber_count == 1
    assert bus.subscriber_count == 0

    await bus.publish(REPLY_DELTA, ReplyDelta(turnId="t1", text="hola"))

    assert queue.empty()
    assert bus.dropped_events == 0


async def test_a_stalled_subscriber_cannot_block_the_others() -> None:
    bus = EventBus(queue_size=2)
    with bus.subscribe() as stalled, bus.subscribe() as healthy:
        for index in range(5):
            await asyncio.wait_for(
                bus.publish(REPLY_DELTA, ReplyDelta(turnId="t", text=f"chunk-{index}")),
                timeout=1.0,
            )
            # The healthy subscriber consumes as it goes; the stalled one never reads.
            assert _drain(healthy)[0].payload["text"] == f"chunk-{index}"

    assert stalled.qsize() == 2
    assert bus.dropped_events == 3


async def test_overflow_keeps_the_newest_events() -> None:
    bus = EventBus(queue_size=2)
    with bus.subscribe() as queue:
        for index in range(4):
            await bus.publish(REPLY_DELTA, ReplyDelta(turnId="t", text=str(index)))

    assert [event.payload["text"] for event in _drain(queue)] == ["2", "3"]
    assert bus.dropped_events == 2


def _drain(queue: asyncio.Queue[Event]) -> list[Event]:
    events: list[Event] = []
    while not queue.empty():
        events.append(queue.get_nowait())
    return events
