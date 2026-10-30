"""Sidecar entrypoint — the process the Rust supervisor spawns.

Contract with the supervisor (``src-tauri/src/sidecar.rs``):

1. bind ``127.0.0.1`` on an ephemeral port (``0``), chosen by the OS;
2. print **exactly one** line ``ALICE_PORT=<n>`` to stdout and flush it — the supervisor parses
   that prefix to learn the port, so nothing else may be written to stdout;
3. serve until SIGINT / SIGTERM (or the console window closing, which CPython raises as
   ``SIGBREAK`` on Windows) and exit cleanly.

stdout stays a protocol channel: uvicorn logs to stderr and the pydantic-ai banner is disabled
by :mod:`allice_core` on import.
"""

from __future__ import annotations

import logging
import signal
import socket
import sys
from types import FrameType
from typing import Final

import uvicorn

from allice_core.app import create_app
from allice_core.diagnostics import Diagnostics, install_error_ring

__all__ = ["HOST", "PORT_MARKER", "main", "open_listener"]

logger = logging.getLogger(__name__)

HOST: Final = "127.0.0.1"

#: Prefix the Rust supervisor greps for; do not change without changing the supervisor.
PORT_MARKER: Final = "ALICE_PORT="


def open_listener(host: str = HOST) -> socket.socket:
    """Bind a loopback socket on an ephemeral port and start listening.

    The socket is created *before* uvicorn starts so the port is known (and printed) before
    the first request can arrive.
    """
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        sock.bind((host, 0))
        sock.listen(128)
    except OSError:
        sock.close()
        raise
    return sock


def _install_extra_signal_handlers(server: uvicorn.Server) -> None:
    """Turn the signals uvicorn does not capture into a graceful shutdown.

    uvicorn already handles SIGINT, SIGTERM and (on Windows) SIGBREAK — the latter is what
    CPython raises for a closed console window. SIGHUP ("the terminal went away") is POSIX
    only and is mapped here so a closed terminal does not leave an orphan sidecar behind.
    """
    sighup = getattr(signal, "SIGHUP", None)
    if sighup is None:
        return

    def _request_exit(_signum: int, _frame: FrameType | None) -> None:
        server.should_exit = True

    signal.signal(sighup, _request_exit)


def main() -> int:
    """Run the sidecar until it is asked to stop."""
    # stderr only: stdout is the port-handshake channel.
    logging.basicConfig(
        level=logging.INFO,
        format="%(levelname)s %(name)s: %(message)s",
        stream=sys.stderr,
    )
    # SP-8 node 5.2: the bounded in-memory error history the Diagnostics tab reads. Installed here
    # — and only here — because this is the one place that owns the process's logging tree; the app
    # factory is built hundreds of times by the tests and must never attach a handler to it. There
    # is no file log: this ring is the only history a person can hand over, and it is bounded.
    ring = install_error_ring()
    sock = open_listener()
    port = sock.getsockname()[1]
    server = uvicorn.Server(
        uvicorn.Config(
            # The port is known before the first request can arrive, and the diagnostics payload
            # reports it: the factory cannot derive it, so it is handed over here.
            create_app(diagnostics=Diagnostics(port=port, ring=ring)),
            host=HOST,
            port=port,
            log_level="info",
            access_log=False,
            # `log_config=None` keeps ONE logging tree: uvicorn's default configuration runs
            # `dictConfig` inside `Server.serve()`, which clears the handlers of every logger it
            # names — an exception traceback logged on `uvicorn.error` would then bypass the root
            # logger the ring is attached to (measured: a handler on `uvicorn` is removed by
            # `serve()`, the root logger's is not). Without it uvicorn's records propagate to root
            # like everything else, so the ring is the whole history rather than half of it, and
            # stderr keeps the single format `basicConfig` set. `log_level` still applies.
            log_config=None,
        )
    )
    _install_extra_signal_handlers(server)

    print(f"{PORT_MARKER}{port}", flush=True)
    logger.info("allice-core listening on http://%s:%s", HOST, port)
    try:
        server.run(sockets=[sock])
    finally:
        sock.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
