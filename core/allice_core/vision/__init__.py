"""Vision: on-demand camera capture for the ``vision`` model slot (SP-7 node 5.1).

Import surface for the rest of the sidecar::

    app.py  →  vision.webcam  →  allice_core.config (SettingsProvider)
                              →  allice_core.paths  (clips_dir)

OpenCV is imported *inside* the service's methods, never at module import, so importing this
package costs nothing and cannot fail on a machine without ``cv2`` or with a broken DLL. The
service is the only place in the Python tree that opens the camera; the routes in ``app.py``
call it, and node 5.2's vision turn captures through it too.
"""

from __future__ import annotations

from allice_core.vision.webcam import (
    CAMERA_INDEX,
    CLIP_SECONDS,
    JPEG_QUALITY,
    WARMUP_FRAMES,
    WATCH_FPS,
    Clip,
    Frame,
    WatchState,
    WebcamService,
)

__all__ = [
    "CAMERA_INDEX",
    "CLIP_SECONDS",
    "JPEG_QUALITY",
    "WARMUP_FRAMES",
    "WATCH_FPS",
    "Clip",
    "Frame",
    "WatchState",
    "WebcamService",
]
