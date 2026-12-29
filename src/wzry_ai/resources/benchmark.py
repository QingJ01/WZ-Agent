"""Detector diagnostics against generated boxes. Never used as a release evaluation."""

from __future__ import annotations

from collections import Counter, defaultdict
import json
from math import dist
from pathlib import Path
import re

from wzry_ai.config.model_manifest import digest, load_detector, verify_model, MODELS


def _iou(a, b):
    def area(box):
        return max(0, box[2] - box[0]) * max(0, box[3] - box[1])

    both = area([max(a[0], b[0]), max(a[1], b[1]), min(a[2], b[2]), min(a[3], b[3])])
    return both / max(1, area(a) + area(b) - both)


def score(truth, detections, *, iou=0.5):
    """Match by location before looking at team or hero. Count duplicates as extra boxes."""
    pairs = sorted(
        [(_iou(t["box"], d[2]), i, j) for i, t in enumerate(truth) for j, d in enumerate(detections)],
        reverse=True,
    )
    used = set()
    taken = set()
    stats = Counter(truth=len(truth), predicted=len(detections))
    for value, i, j in pairs:
        if value < iou:
            break
        if i in used or j in taken:
            continue
        used.add(i)
        taken.add(j)
        expected = truth[i]["class_id"]
        predicted, _, box = detections[j]
        stats["matched"] += 1
        stats["wrong_team"] += expected // 129 != predicted // 129
        stats["wrong_hero"] += expected % 129 != predicted % 129
        stats["correct"] += expected == predicted

        def center(b):
            return ((b[0] + b[2]) / 2, (b[1] + b[3]) / 2)

        stats["error_sum"] += dist(center(truth[i]["box"]), center(box))
    stats.update(missed=len(truth) - len(used), extra=len(detections) - len(taken))
    return stats


def summary(counts):
    result = {
        k: counts[k]
        for k in (
            "images",
            "truth",
            "predicted",
            "matched",
            "wrong_team",
            "wrong_hero",
            "correct",
            "missed",
            "extra",
        )
    }
    for name, n, d in [
        ("precision", "correct", "predicted"),
        ("recall", "correct", "truth"),
        ("mean_center_error_px", "error_sum", "matched"),
    ]:
        result[name] = round(counts[n] / counts[d], 6) if counts[d] else None
    return result


def benchmark(root, *, weights=None, split=None, max_frames=0, confidence=None):
    import cv2
    import numpy as np
    from wzry_ai.detection.vision import _boxes

    confidence = MODELS["minimap"].threshold if confidence is None else confidence
    if not 0 < confidence <= 1:
        raise ValueError("检测阈值应大于 0 且不超过 1")
    root = Path(root)
    manifest = root / "manifest.json"
    data = json.loads(manifest.read_text(encoding="utf-8"))
    if data.get("synthetic") is not True or data["version"] not in {1, 2}:
        raise ValueError("请指定合成数据集的根目录")
    size = data["size"]
    model = load_detector("minimap", weights)
    total = Counter()
    scenarios = defaultdict(Counter)
    examples = []
    for row in data["records"]:
        name, part = row["sample"], row["split"]
        if not re.fullmatch("[0-9]{6,}", name) or part not in {"train", "val", "test"}:
            raise ValueError("非法样本路径")
        if split and split != part:
            continue
        path = root / "images" / part / f"{name}.jpg"
        if digest(path) != row["image_sha256"]:
            raise ValueError(f"样本文件与清单不匹配 {name}")
        frame = cv2.imdecode(np.fromfile(path, dtype=np.uint8), cv2.IMREAD_COLOR)
        if frame is None or frame.shape[:2] != (size, size):
            raise ValueError(f"图片尺寸不符 {name}")
        predictions = list(_boxes(model, "minimap", frame, confidence=confidence))
        result = score(row["objects"], predictions)
        result["images"] = 1
        total.update(result)
        scenarios[row["recipe"]].update(result)
        if result["correct"] != result["truth"] or result["extra"]:
            examples.append(
                {
                    "sample": name,
                    "recipe": row["recipe"],
                    "split": part,
                    "predictions": predictions,
                    "summary": summary(result),
                }
            )
        if max_frames and total["images"] >= max_frames:
            break
    if not total["images"]:
        raise ValueError("所选分区没有样本")
    return {
        "synthetic": True,
        "release_evidence": False,
        "model": verify_model("minimap", weights),
        "dataset": digest(manifest),
        "split": split or "all",
        "target": MODELS["minimap"].input_size,
        "confidence": confidence,
        "iou": 0.5,
        "center_plane": [size, size],
        "total": summary(total),
        "by_recipe": {k: summary(v) for k, v in scenarios.items()},
        "failed_cases": examples,
    }
