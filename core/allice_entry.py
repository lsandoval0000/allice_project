"""Entry point of the **frozen** sidecar (PyInstaller).

``uv run python -m allice_core.main`` from a checkout and ``allice-core.exe`` from the installed
resource directory run the same function; only the launcher differs. Both keep the contract the
Rust supervisor depends on (``src-tauri/src/sidecar.rs``): bind loopback on an ephemeral port,
print **exactly one** ``ALICE_PORT=<n>`` line on stdout, then serve until asked to stop.

Nothing is imported before :func:`allice_core.main.main` — the freeze's import graph starts where
the real entry point starts, and a package that only ``allice_core`` pulls in cannot end up in the
bundle by accident.

This file is not part of the ``allice_core`` package on purpose: PyInstaller executes the script
it is given as ``__main__``, and a module inside the package would make the freeze depend on the
package's own layout.
"""

from __future__ import annotations

import sys

from allice_core.main import main

if __name__ == "__main__":
    sys.exit(main())
