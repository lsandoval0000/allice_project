"""Prints on stdout and fd 1 before, during and after a capability call.

A skill script that prints is a certainty. The sandbox redirects file descriptor 1 to stderr before
this file runs, so the protocol stream must still parse and the run must still finish — and the
noise must show up in the host's stderr tail, which the test asserts.
"""

from __future__ import annotations

import os

import allice_skill  # type: ignore[import-not-found]


def main() -> None:
    print("noise from print")
    os.write(1, b"noise from fd 1\n")
    echoed = allice_skill.call("probe.echo", text="hola")
    print("noise after the call")
    allice_skill.call("probe.report", echoed=echoed)


if __name__ == "__main__":
    main()
