"""The ``GET /events`` server-sent-events generator."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Mapping, Sequence
from typing import Final

from allice_core.ipc.bus import EventBus
from allice_core.ipc.events import Event, encode_sse

__all__ = ["KEEP_ALIVE_FRAME", "event_stream"]

#: SSE comment frame: ignored by clients, keeps proxies and the OS from idling the socket out.
KEEP_ALIVE_FRAME: Final = ": keep-alive\n\n"


async def event_stream(
    bus: EventBus,
    *,
    initial: Sequence[tuple[str, Mapping[str, object]]] = (),
    keep_alive_seconds: float = 15.0,
) -> AsyncGenerator[str, None]:
    """Yield SSE frames for everything published to ``bus``.

    ``initial`` is replayed to the freshly connected subscriber (the frontend needs the
    current backend status immediately, it cannot wait for the next transition). The
    subscription is released when the client disconnects and this generator is closed.
    """
    with bus.subscribe() as queue:
        for name, payload in initial:
            yield encode_sse(Event(name=name, payload=payload))
        while True:
            try:
                event = await asyncio.wait_for(queue.get(), timeout=keep_alive_seconds)
            except TimeoutError:
                yield KEEP_ALIVE_FRAME
                continue
            yield encode_sse(event)
