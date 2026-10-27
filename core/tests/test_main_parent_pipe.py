"""``watch_parent_pipe``: EOF on the inherited pipe means the shell is gone."""

from __future__ import annotations

import io
import os
import threading

from allice_core.main import watch_parent_pipe


def test_eof_requests_exit_once_and_writes_are_ignored() -> None:
    read_fd, write_fd = os.pipe()
    exited = threading.Event()
    calls: list[int] = []

    def on_exit() -> None:
        calls.append(1)
        exited.set()

    with os.fdopen(read_fd, "rb", buffering=0) as stream:
        thread = watch_parent_pipe(stream, on_exit)
        os.write(write_fd, b"noise that must not stop the core")
        assert not exited.wait(0.1)

        os.close(write_fd)
        assert exited.wait(5)
        thread.join(5)

    assert calls == [1]


def test_a_broken_stream_counts_as_a_gone_parent() -> None:
    class Broken(io.RawIOBase):
        def read(self, size: int = -1) -> bytes:
            raise OSError("bad file descriptor")

    exited = threading.Event()
    watch_parent_pipe(Broken(), exited.set).join(5)  # type: ignore[arg-type]
    assert exited.is_set()
