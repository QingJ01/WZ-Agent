"""Main loop frame processing handlers."""

from __future__ import annotations

import os
import logging
from pathlib import Path
import time
import cv2

logger = logging.getLogger(__name__)


class MinimapPreviewWriter:
    """Writes the latest minimap crop for the Tk GUI preview panel."""

    def __init__(
        self,
        *,
        path: str | Path,
        enabled: bool,
        interval: float = 0.25,
    ):
        self.path = Path(path)
        self.enabled = enabled
        self.interval = interval
        self._last_write_time = 0.0

    def write(self, image, *, now: float | None = None) -> bool:
        if not self.enabled or image is None:
            return False
        now = time.time() if now is None else now
        if now - self._last_write_time < self.interval:
            return False

        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp_path = self.path.with_name(f"{self.path.stem}.tmp{self.path.suffix}")
            ok, encoded = cv2.imencode(self.path.suffix, image)
            if not ok:
                return False
            tmp_path.write_bytes(encoded.tobytes())
            os.replace(tmp_path, self.path)
            self._last_write_time = now
            return True
        except (OSError, cv2.error) as exc:
            logger.debug("minimap preview write skipped: %s", exc)
            return False


class LoopHandlers:
    """Backwards-compatible image helpers. Session owns frame consumption."""

    @staticmethod
    def _prepare_state_detection_frame(frame):
        """Return grayscale frame for template matching and optional BGR frame."""
        if frame.ndim == 3:
            return cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY), frame
        return frame, None
