"""Read local files only. No fallback to cameras, streams or device discovery."""

from __future__ import annotations

import math
from pathlib import Path

from wzry_ai.runtime.frame_hub import Frame

VIDEO_SUFFIXES = {".avi", ".mp4", ".m4v", ".mov", ".mkv", ".webm"}
IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".bmp"}


def frames(path: str | Path):
    import cv2
    import numpy as np

    p = Path(path)
    if not p.is_file():
        raise FileNotFoundError(p)
    suffix = p.suffix.lower()
    if suffix in IMAGE_SUFFIXES:
        image = cv2.imdecode(np.fromfile(p, dtype=np.uint8), cv2.IMREAD_COLOR)
        if image is None:
            raise ValueError("无法解码图像")
        image.setflags(write=False)
        yield Frame(1, 0, image)
        return
    if suffix not in VIDEO_SUFFIXES:
        raise ValueError(f"不支持的录像格式 {suffix}")
    stream = cv2.VideoCapture(str(p.resolve()))
    try:
        fps = stream.get(cv2.CAP_PROP_FPS)
        if not stream.isOpened() or not math.isfinite(fps) or fps <= 0:
            raise ValueError("无法打开录像或缺少帧率")
        index = 0
        last = -1.0
        while True:
            ok, img = stream.read()
            if not ok:
                break
            at = stream.get(cv2.CAP_PROP_POS_MSEC) / 1000
            if not math.isfinite(at) or at <= last or at < 0:
                at = last + 1 / fps if index else 0
            last = at
            index += 1
            img.setflags(write=False)
            yield Frame(index, round(at, 6), img)
        if not index:
            raise ValueError("录像没有有效帧")
    finally:
        stream.release()
