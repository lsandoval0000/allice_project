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
import os
import signal
import socket
import sys
import threading
from collections.abc import Callable
from types import FrameType
from typing import BinaryIO, Final

import uvicorn

from allice_core.app import create_app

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


#: Set by the Rust shell: stdin is a pipe it never writes to and holds open while it lives.
PARENT_PIPE_ENV = "ALLICE_PARENT_PIPE"


def watch_parent_pipe(stream: BinaryIO, on_exit: Callable[[], None]) -> threading.Thread:
    """Call ``on_exit`` once ``stream`` reaches EOF — i.e. the shell that owns it is gone.

    This is how the core notices a parent that died without stopping it (Ctrl+C on
    ``tauri dev``, a crash, SIGKILL): the kernel closes the pipe's write end with the process.
    Anything written to the pipe is ignored.
    """

    def _drain() -> None:
        try:
            while stream.read(4096):
                pass
        except (OSError, ValueError):
            pass  # A closed or broken stdin means the same thing: the parent is gone.
        logger.info("the parent process is gone; shutting down")
        on_exit()

    thread = threading.Thread(target=_drain, name="allice-parent-pipe", daemon=True)
    thread.start()
    return thread


def main() -> int:
    """Run the sidecar until it is asked to stop."""
    # stderr only: stdout is the port-handshake channel.
    logging.basicConfig(
        level=logging.INFO,
        format="%(levelname)s %(name)s: %(message)s",
        stream=sys.stderr,
    )
    sock = open_listener()
    port = sock.getsockname()[1]
    server = uvicorn.Server(
        uvicorn.Config(
            create_app(),
            host=HOST,
            port=port,
            log_level="info",
            access_log=False,
        )
    )
    _install_extra_signal_handlers(server)
    if os.environ.get(PARENT_PIPE_ENV) == "1":

        def _request_exit() -> None:
            server.should_exit = True

        watch_parent_pipe(sys.stdin.buffer, _request_exit)

    print(f"{PORT_MARKER}{port}", flush=True)
    logger.info("allice-core listening on http://%s:%s", HOST, port)
    try:
        server.run(sockets=[sock])
    finally:
        sock.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
