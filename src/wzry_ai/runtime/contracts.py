"""Portable, JSON-roundtrippable facts, proposals and receipts.

'frame' is monotonically increasing within a source generation. 'at' uses the
source clock in seconds; no wall clock is consulted by replayable decisions.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from math import isfinite
from typing import Any


@dataclass(frozen=True)
class Detection:
    team: str
    x: float
    y: float
    key: str = ""
    hp: float | None = None
    confidence: float = 1.0
    box: tuple[int, ...] = ()

    def __post_init__(self):
        if self.team not in {"self", "ally", "enemy"}:
            raise ValueError("未知阵营")
        if not (isfinite(self.x) and isfinite(self.y) and 0 <= self.confidence <= 1):
            raise ValueError("无效检测值")
        if self.hp is not None and not 0 <= self.hp <= 100:
            raise ValueError("无效血量")
        object.__setattr__(self, "box", tuple(self.box))

    @property
    def point(self):
        return (self.x, self.y)


@dataclass(frozen=True)
class Event:
    name: str
    confidence: float
    owner: str = "unknown"
    box: tuple[int, ...] = ()

    def __post_init__(self):
        object.__setattr__(self, "box", tuple(self.box))
        if not 0 <= self.confidence <= 1:
            raise ValueError("无效事件置信度")


@dataclass(frozen=True)
class Interface:
    state: str = "unknown"
    confidence: float = 0.0
    # Only visible and verified targets may be proposed, in 1920x1080 coordinates.
    hits: dict[str, tuple[int, int]] = field(default_factory=dict)
    selected: str = ""
    blocked: str = ""
    source: str = "template"

    def __post_init__(self):
        if not 0 <= self.confidence <= 1:
            raise ValueError("无效界面置信度")
        object.__setattr__(self, "hits", {k: tuple(v) for k, v in self.hits.items()})


@dataclass(frozen=True)
class MapCue:
    """A map observation in the same 360x380 plane as portraits."""

    kind: str
    team: str
    x: float
    y: float
    state: str = "visible"
    confidence: float = 1.0
    radius: float = 0.0

    def __post_init__(self):
        if not isinstance(self.kind, str) or self.kind not in {
            "tower",
            "base",
            "minion",
            "recall",
            "tyrant",
            "overlord",
            "camp",
            "bush",
        }:
            raise ValueError("未知地图要素")
        if (
            not isinstance(self.team, str)
            or not isinstance(self.state, str)
            or self.team not in {"ally", "enemy", "neutral"}
            or self.state not in {"visible", "unknown", "gone"}
        ):
            raise ValueError("地图要素阵营或状态错误")
        if not all(
            type(v) in (int, float) and isfinite(v)
            for v in (self.x, self.y, self.confidence, self.radius)
        ):
            raise ValueError("地图要素值错误")
        if not (
            0 <= self.x < 360
            and 0 <= self.y < 380
            and 0 <= self.confidence <= 1
            and 0 <= self.radius <= 80
        ):
            raise ValueError("地图要素超出范围")
        if self.kind == "tower" and not (2 <= self.radius <= 80 and self.team != "neutral"):
            raise ValueError("缺少有效塔半径或阵营")

    @property
    def point(self):
        return (self.x, self.y)


@dataclass(frozen=True)
class Observation:
    frame: int
    at: float
    generation: int = 1
    layout: str = ""
    ui: Interface = field(default_factory=Interface)
    minimap: tuple[Detection, ...] = ()
    bars: tuple[Detection, ...] = ()
    events: tuple[Event, ...] = ()
    # Signals must have explicit unknown states. No detection is not a successful cast.
    signals: dict[str, str] = field(default_factory=dict)
    # Deliberately skipped, expired and failed observations are distinct from empty ones.
    status: dict[str, str] = field(default_factory=dict)
    age_ms: dict[str, float] = field(default_factory=dict)
    timing_ms: dict[str, float] = field(default_factory=dict)
    cues: tuple[MapCue, ...] = ()
    arena_map: str = ""

    def __post_init__(self):
        if (
            not isinstance(self.arena_map, str)
            or len(self.cues) > 192
            or not all(isinstance(c, MapCue) for c in self.cues)
        ):
            raise ValueError("地图观测格式错误")
        object.__setattr__(self, "cues", tuple(self.cues))
        if self.frame < 0 or self.generation < 1 or not isfinite(self.at) or self.at < 0:
            raise ValueError("观测时刻或代次无效")
        if any(v < 0 or not isfinite(v) for v in self.age_ms.values()):
            raise ValueError("观测年龄无效")

    def fresh(self, role: str, ttl_ms: int = 250) -> bool:
        return self.status.get(role, "ok") == "ok" and self.age_ms.get(role, 0) <= ttl_ms

    @classmethod
    def from_dict(cls, row: dict) -> Observation:
        data = dict(row)
        data["ui"] = Interface(**data.get("ui", {}))
        for key in ("minimap", "bars"):
            data[key] = tuple(Detection(**item) for item in data.get(key, ()))
        data["cues"] = tuple(MapCue(**item) for item in data.get("cues", ()))
        data["events"] = tuple(Event(**item) for item in data.get("events", ()))
        return cls(**data)


@dataclass(frozen=True)
class Intent:
    action: str
    reason: str
    priority: int = 0
    scope: str = "battle"
    target: str = ""
    # Screen point for UI taps. Unit direction for movement.
    point: tuple[float, ...] = ()
    ttl_ms: int = 250
    source: str = "rule"
    expected: tuple[str, ...] = ()
    aim: tuple[float, ...] = ()

    def __post_init__(self):
        object.__setattr__(self, "aim", tuple(self.aim))
        if any(type(v) not in (int, float) or not isfinite(v) for v in self.aim):
            raise ValueError("瞄准向量无效")
        object.__setattr__(self, "point", tuple(self.point))
        object.__setattr__(self, "expected", tuple(self.expected))
        if self.ttl_ms <= 0 or not self.action or any(not isfinite(n) for n in self.point):
            raise ValueError("无效动作")


@dataclass(frozen=True)
class Receipt:
    request_id: str
    action: str
    outcome: str
    reason: str
    target: str = ""
    feedback: str = "unknown"
    latency_ms: float | None = None
    duration_ms: float | None = None
    feedback_frame: int | None = None


@dataclass(frozen=True)
class Decision:
    frame: int
    generation: int
    episode: int
    hero: str
    stage: str
    world: dict[str, Any] = field(default_factory=dict)
    proposed: tuple[Intent, ...] = ()
    accepted: tuple[Intent, ...] = ()
    rejected: tuple[tuple[str, str], ...] = ()
    blocked: str = ""
    state: dict[str, Any] = field(default_factory=dict)
    candidate: dict[str, Any] = field(default_factory=dict)

    def request_id(self, i: int) -> str:
        return f"{self.generation}/{self.episode}/{self.frame}/{i}"

    def signature(self):
        # Timing and transport results do not participate in policy comparisons.
        return {
            "episode": self.episode,
            "hero": self.hero,
            "stage": self.stage,
            "actions": [asdict(x) for x in self.accepted],
            "rejected": self.rejected,
            "blocked": self.blocked,
            "target": self.world.get("follow"),
            "protect": self.world.get("protect"),
            "battle": self.world.get("battle"),
            "events": self.world.get("events", []),
        }
