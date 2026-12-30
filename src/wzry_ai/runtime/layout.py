"""Calibrated transforms. Screen observations use the same reference plane everywhere."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from hashlib import sha256
import json
from pathlib import Path
from typing import TypeAlias

Size: TypeAlias = tuple[int, int]
Point: TypeAlias = tuple[float, float]
Rect: TypeAlias = tuple[int, int, int, int]
SCREEN = (1920, 1080)
MINIMAP = (360, 380)


def _rotate(point: Point, degrees: int) -> Point:
    x, y = point
    return {0: (x, y), 90: (1 - y, x), 180: (1 - x, 1 - y), 270: (y, 1 - x)}[degrees % 360]


def _unit(point: Point, size: Size) -> Point:
    return point[0] / (size[0] - 1), point[1] / (size[1] - 1)


def _scale(point: Point, size: Size) -> Point:
    return point[0] * (size[0] - 1), point[1] * (size[1] - 1)


def _inside(rect, bounds):
    x, y, w, h = rect
    if not (x >= 0 and y >= 0 and w > 1 and h > 1 and x + w <= bounds[0] and y + h <= bounds[1]):
        raise ValueError(f"校准区域 {rect} 超出范围 {bounds}")


@dataclass(frozen=True)
class Layout:
    """Crop is measured before rotating video clockwise into landscape.

    Touch dimensions refer to the entire display plane. Raw input devices can
    have an additional rotation, independent of Android's display coordinates.
    """

    video: Size
    touch: Size
    crop: Rect | None = None
    rotation: int = 0
    raw: Size | None = None
    raw_rotation: int = 0
    minimap: Rect = (0, 0, *MINIMAP)
    version: int = 1
    view: Size = (101, 57)
    # Per-key overrides are measured in canonical screen pixels.
    buttons: tuple[tuple[str, int, int], ...] = ()
    joystick: tuple[int, int, int] = (288, 885, 108)
    state_roi: Rect | None = None
    tether_dy: int = 104
    aim_radius: int = 0

    def __post_init__(self):
        if self.version != 1:
            raise ValueError("不支持的布局版本")
        for key in ("video", "touch", "raw", "crop", "minimap", "view", "state_roi"):
            value = getattr(self, key)
            if value is not None:
                if len(value) != (4 if key in {"crop", "minimap", "state_roi"} else 2) or not all(
                    type(x) is int for x in value
                ):
                    raise ValueError(f"无效布局参数 {key}")
                object.__setattr__(self, key, tuple(value))
        if self.rotation not in (0, 90, 180, 270) or self.raw_rotation not in (0, 90, 180, 270):
            raise ValueError("方向必须为 0/90/180/270 度")
        if min(*self.video, *self.touch, *(self.raw or self.touch)) < 2:
            raise ValueError("尺寸至少为 2 像素")
        object.__setattr__(self, "buttons", tuple(tuple(p) for p in self.buttons))
        object.__setattr__(self, "joystick", tuple(self.joystick))
        from wzry_ai.config.keys import TOUCH_RATIOS

        if min(self.view) < 2 or len({k for k, x, y in self.buttons}) != len(self.buttons):
            raise ValueError("无效视野或重复按键")
        for key, x, y in self.buttons:
            if key not in TOUCH_RATIOS or not (
                type(x) is type(y) is int and 0 <= x < 1920 and 0 <= y < 1080
            ):
                raise ValueError("按键校准越界")
        x, y, r = self.joystick
        if not (
            type(x) is type(y) is type(r) is int and r > 0 and r <= x < 1920 - r and r <= y < 1080 - r
        ):
            raise ValueError("摇杆校准越界")
        if self.state_roi:
            _inside(self.state_roi, SCREEN)
        if type(self.tether_dy) is not int or not 0 <= self.tether_dy <= 300:
            raise ValueError("连线相对血条的垂直偏移应为 0–300 像素")
        r = self.aim_radius
        if type(r) is not int or r != 0 and not 24 <= r <= 128:
            raise ValueError("定向拖动半径应为 0 或 24–128 像素")
        if r:
            for key in ("q", "e", "r"):
                x, y = self.taps[key]
                if not (r <= x < 1920 - r and r <= y < 1080 - r):
                    raise ValueError("技能拖动区域越界")
        _inside(self.content, self.video)
        _inside(self.minimap, SCREEN)

    @property
    def content(self) -> Rect:
        return self.crop or (0, 0, *self.video)

    @property
    def landscape(self) -> bool:
        _, _, w, h = self.content
        return w > h if self.rotation % 180 == 0 else h > w

    @property
    def fingerprint(self) -> str:
        data = asdict(self)
        if not self.aim_radius:
            data.pop("aim_radius")  # preserve existing tap-only calibrations
        return sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()[:16]

    def save(self, path: str | Path) -> None:
        dest = Path(path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(json.dumps(asdict(self), indent=2) + "\n", encoding="utf-8")

    @classmethod
    def load(cls, path: str | Path) -> Layout:
        return cls(**json.loads(Path(path).read_text(encoding="utf-8")))

    @property
    def taps(self):
        from wzry_ai.config.keys import TOUCH_RATIOS

        result = {k: (int(x * 1920), int(y * 1080)) for k, (x, y) in TOUCH_RATIOS.items()}
        result.update({k: (x, y) for k, x, y in self.buttons})
        return result

    def to_screen(self, point: Point) -> Point:
        x, y, w, h = self.content
        norm = _unit((point[0] - x, point[1] - y), (w, h))
        return _scale(_rotate(norm, self.rotation), SCREEN)

    def to_video(self, point: Point) -> Point:
        x, y, w, h = self.content
        u, v = _scale(_rotate(_unit(point, SCREEN), -self.rotation), (w, h))
        return x + u, y + v

    def to_touch(self, point: Point) -> Point:
        if not (0 <= point[0] < SCREEN[0] and 0 <= point[1] < SCREEN[1]):
            raise ValueError("控制点在界面区域之外")
        return _scale(_unit(self.to_video(point), self.video), self.touch)

    def from_touch(self, point: Point) -> Point:
        return self.to_screen(_scale(_unit(point, self.touch), self.video))

    def to_raw(self, point: Point) -> Point:
        return _scale(
            _rotate(_unit(self.to_touch(point), self.touch), -self.raw_rotation), self.raw or self.touch
        )

    def from_raw(self, point: Point) -> Point:
        return self.from_touch(
            _scale(_rotate(_unit(point, self.raw or self.touch), self.raw_rotation), self.touch)
        )

    def map_to_screen(self, point: Point) -> Point:
        x, y, w, h = self.minimap
        u, v = _scale(_unit(point, MINIMAP), (w, h))
        return x + u, y + v

    def screen_to_map(self, point: Point) -> Point:
        x, y, w, h = self.minimap
        return _scale(_unit((point[0] - x, point[1] - y), (w, h)), MINIMAP)

    def normalize(self, image):
        import cv2

        if image.shape[1::-1] != self.video:
            raise ValueError("视频分辨率发生变化，需要重新校准")
        x, y, w, h = self.content
        frame = image[y : y + h, x : x + w]
        if self.rotation:
            frame = cv2.rotate(
                frame,
                {90: cv2.ROTATE_90_CLOCKWISE, 180: cv2.ROTATE_180, 270: cv2.ROTATE_90_COUNTERCLOCKWISE}[
                    self.rotation
                ],
            )
        if frame.shape[1::-1] != SCREEN:
            frame = cv2.resize(frame, SCREEN)
        frame = frame.view()
        frame.setflags(write=False)
        return frame

    def crop_minimap(self, frame):
        import cv2

        x, y, w, h = self.minimap
        crop = frame[y : y + h, x : x + w]
        return crop if (w, h) == MINIMAP else cv2.resize(crop, MINIMAP)
