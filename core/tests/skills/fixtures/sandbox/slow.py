"""A 2-second run that never finishes: writes a heartbeat, then sleeps past the timeout.

It never touches anything outside the workspace (which the test passes explicitly), so the timeout
test can prove the process died by watching the heartbeat stop rather than by trusting a return
code.
"""

from __future__ import annotations

import time


def main() -> None:
    for _ in range(400):
        with open("heartbeat.txt", "w", encoding="utf-8") as handle:
            handle.write(str(time.time()))
        time.sleep(0.05)


if __name__ == "__main__":
    main()
