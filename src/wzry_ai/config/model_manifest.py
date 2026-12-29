"""Offline model provenance and class-order checks. Never import torch on inspection."""

from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from typing import Mapping, Sequence

from . import base


# Fingerprints are paired with ordered label digests, not inferred from filenames.
@dataclass(frozen=True)
class ModelSpec:
    role: str
    weights: str
    count: int
    labels_sha256: str
    accepted: tuple[str, ...]
    threshold: float
    input_size: tuple[int, int]
    source: str


MODELS = {
    "minimap": ModelSpec(
        "minimap",
        base.MODEL1_WEIGHTS,
        387,
        "66b2f23873aec33c18871f09cdbc064a4502a196bf1c90c97fdd22031aa74299",
        (
            "39c70091502b6dd6c46cc2683edb09c417219a429329f31df7ace44195807a7a",
            "8f43ed73b8375fad8ba73e68bac2db83f5a1e005c145d4f19d7b998476518416",
        ),
        base.MODEL1_CONFIDENCE_THRESHOLD,
        (360, 380),
        "A01 / A10 / A12",
    ),
    "health": ModelSpec(
        "health",
        base.MODEL2_WEIGHTS,
        3,
        "072fe945a26415f13bbad19871bdfa7fce999aeb63c478ec9e40e5b426538c77",
        ("f8e198d80f2e6c6bf49b0276cd1ac73e37afd607f720e1e588911a8a1c224a74",),
        base.MODEL2_CONFIDENCE_THRESHOLD,
        (640, 640),
        "A03 / A04 / A10 / A12",
    ),
    "events": ModelSpec(
        "events",
        base.MODEL3_WEIGHTS,
        8,
        "788f4e26ee4e1c926df4829a6a3cf33a7c48ac2871fe2080d0e3bfd9fbe0d263",
        ("648523a2cafdb1539defb276623f8d14ff3b26540882ce7b087f899dd8095d3d",),
        base.MODEL3_CONFIDENCE_THRESHOLD,
        (640, 640),
        "A09 / A10 / A11 / A12",
    ),
}
INCOMPATIBLE = {
    "d90be2cd7fa43619092ac853fcc531f198b95d3cdfcf52bdca9939bccbb25ecb": "旧版 369 类，阵营及编号不兼容",
    "9b09cc8bf347f0fc8a5f7657480587f25db09b34bf33b0652110fb03a8ad4fef": "通用 80 类，不能用于游戏检测",
}


def digest(path: str | Path) -> str:
    h = sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def verify_labels(role: str, labels: Mapping[int, str] | Sequence[str]) -> None:
    spec = MODELS[role]
    if len(labels) != spec.count:
        raise ValueError(f"{role} 需要 {spec.count} 类，实际 {len(labels)} 类")
    try:
        payload = "\n".join(labels[i] for i in range(spec.count)).encode()
    except (KeyError, IndexError, TypeError) as exc:
        raise ValueError(f"{role} 类别编号必须连续且从 0 开始") from exc
    if sha256(payload).hexdigest() != spec.labels_sha256:
        raise ValueError(f"{role} 类别名称或次序不匹配")


def read_labels(path: str | Path = base.CLASS_NAMES_FILE) -> dict[int, tuple[str, str, str]]:
    rows = {}
    for line in Path(path).read_text(encoding="utf-8-sig").splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        index, fields = line.split(":", 1)
        key, display, team = (part.strip() for part in fields.split("|"))
        index = int(index)
        if index in rows or not 0 <= index < 387:
            raise ValueError(f"重复或无效的类别编号 {index}")
        if team != ("敌人", "队友", "自己")[index // 129]:
            raise ValueError(f"类别 {index} 的阵营标注错误")
        rows[index] = (key, display, team)
    verify_labels("minimap", {i: row[0] for i, row in rows.items()})
    for idx in range(129):
        if len({rows[idx + n][1] for n in (0, 129, 258)}) != 1:
            raise ValueError(f"三阵营中文名不一致 {idx}")
    return rows


def verify_model(role: str, path: str | Path | None = None) -> str:
    spec = MODELS[role]
    path = Path(path or spec.weights)
    if not path.is_file():
        raise FileNotFoundError(f"缺少 {role} 权重 {path}")
    value = digest(path)
    if value not in spec.accepted:
        reason = INCOMPATIBLE.get(value)
        if not reason:
            match = next((m.role for m in MODELS.values() if value in m.accepted), None)
            reason = f"误用了 {match} 的权重" if match else "未登记的文件指纹或权重损坏"
        raise ValueError(f"{role} {path.name} · {reason} ({value[:12]})")
    return value


def check_resources(*, events: bool = False, paths: Mapping[str, str] | None = None) -> dict[str, str]:
    read_labels()
    verify_labels("health", base.MODEL2_CLASS_NAMES)
    return {
        role: verify_model(role, (paths or {}).get(role))
        for role in MODELS
        if role != "events" or events
    }


def load_detector(role: str, path: str | Path | None = None):
    """Only load a local, reviewed checkpoint, and verify the parsed names too."""
    import os

    spec = MODELS[role]
    source = Path(path or spec.weights).resolve()
    verify_model(role, source)
    if role == "minimap":
        read_labels()
    os.environ.setdefault("YOLO_AUTOINSTALL", "false")
    os.environ.setdefault("YOLO_OFFLINE", "true")
    from ultralytics.models import YOLO
    from wzry_ai.utils.utils import get_cuda_device

    model = YOLO(str(source))
    verify_labels(role, model.names)
    model.to(get_cuda_device())
    return model
