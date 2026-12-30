"""Versioned, causal follow ranking. Scores are diagnostics, never transport intents."""

from __future__ import annotations

import json
from hashlib import sha256
from math import isfinite
from pathlib import Path

import numpy as np

from wzry_ai.resources.catalog import catalog

SCHEMA = "follow-v3"
HEROES = tuple(sorted(catalog()))
FEATURES = (
    "self_hp",
    "self_hp_known",
    "ally_hp",
    "ally_hp_known",
    "ally_low",
    "near",
    "distance",
    "relative_x",
    "relative_y",
    "role_priority",
    "pressure",
    "damage",
    "displacement",
    "has_previous",
    "closing_speed",
    "hp_change",
    "was_followed",
    "self_low_x_distance",
    "unknown_self_x_near",
    "is_protected",
    "in_combat",
    "unknown_hero",
    *("hero/" + k for k in HEROES),
)


def fingerprint(value):
    data = json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    )
    return sha256(data.encode()).hexdigest()


def _number(v, lo, hi):
    if type(v) not in (int, float) or not isfinite(v) or not lo <= v <= hi:
        raise ValueError("跟随特征超出范围")
    return v


class History:
    """Request only current or past information. Reset across gaps and identity changes."""

    def __init__(self):
        self.previous = {}
        self.context = None
        self.at = None

    def encode(self, world, at, context):
        current = {}
        dt = at - self.at if self.at is not None else 0
        if self.context != context or not 0 < dt <= 0.6:
            self.previous = {}
        own = world.get("hp_filtered")
        hp = 0 if own is None else _number(own, 0, 100) / 100
        rows = world.get("follow_candidates", [])
        if not isinstance(rows, list) or len(rows) > 32:
            raise ValueError("候选列表无效")
        features = {}
        for row in rows:
            if (
                not isinstance(row, dict)
                or not {
                    "id",
                    "key",
                    "distance",
                    "offset",
                    "pressure",
                    "preference",
                    "hurt",
                    "displacement",
                }
                <= row.keys()
            ):
                raise ValueError("候选格式无效")
            tid = row.get("id")
            key = row.get("key")
            if not isinstance(key, str) or not key:
                continue
            if not isinstance(tid, str) or not tid or tid in current:
                raise ValueError("重复或缺失目标编号")
            value = row.get("hp")
            health = 0 if value is None else _number(value, 0, 100) / 100
            if value == 0:
                continue
            distance = _number(row["distance"], 0, 1e6)
            x, y = row["offset"]
            x, y = (_number(z, -1e6, 1e6) for z in (x, y))
            if abs(np.hypot(x, y) - distance) > 0.1:
                raise ValueError("距离与相对位置不一致")
            near = 1 / (1 + distance / 550)
            prev = self.previous.get(tid)
            if prev and prev[0] != key:
                prev = None
            closing = np.clip((prev[1] - distance) / (dt * 1000), -1, 1) if prev else 0
            delta = (
                (health - prev[2] / 100)
                if prev and prev[2] is not None and value is not None
                else 0
            )
            d = min(1, distance / 3000)
            values = (
                hp,
                own is not None,
                health,
                value is not None,
                value is not None and 0 < value < 45,
                near,
                d,
                x / max(1, distance),
                y / max(1, distance),
                _number(row["preference"], 0, 1),
                _number(row["pressure"], 0, 1),
                _number(row["hurt"], 0, 1),
                min(_number(row["displacement"], 0, 1000) / 60, 1),
                bool(prev),
                closing,
                delta,
                row.get("previous") is True,
                d if own is not None and own < 45 else 0,
                near if own is None else 0,
                tid == world.get("protect"),
                world.get("battle") == "fight",
                key not in HEROES,
                *(key == hero for hero in HEROES),
            )
            features[tid] = tuple(round(float(v), 6) for v in values)
            current[tid] = (key, distance, value)
        self.at, self.context, self.previous = at, context, current
        return features


def scores(weights, features):
    if not features:
        return {}
    values = np.array(list(features.values())) @ weights
    return {name: round(float(value), 6) for name, value in zip(features, values)}


class Ranker:
    """No executable serialization, file references or activation flag."""

    def __init__(self, doc):
        if not isinstance(doc, dict) or set(doc) != {
            "version",
            "features",
            "weights",
            "data",
            "shadow_only",
            "digest",
        }:
            raise ValueError("跟随排序模型结构无效")
        if (
            doc["version"] != SCHEMA
            or doc["features"] != list(FEATURES)
            or doc["shadow_only"] is not True
            or not isinstance(doc["weights"], list)
            or len(doc["weights"]) != len(FEATURES)
            or not isinstance(doc["data"], str)
            or len(doc["data"]) != 64
            or fingerprint({k: v for k, v in doc.items() if k != "digest"}) != doc["digest"]
        ):
            raise ValueError("跟随特征版本或摘要不一致")
        self.weights = np.asarray([_number(v, -100, 100) for v in doc["weights"]])
        self.fingerprint = doc["digest"]
        self.data = doc["data"]
        self.history = History()

    @classmethod
    def open(cls, path):
        path = Path(path)
        if path.stat().st_size > 256 * 1024:
            raise ValueError("跟随模型过大")
        return cls(json.loads(path.read_text(encoding="utf-8")))

    def compare(self, world, at, context):
        features = self.history.encode(world, at, context)
        ranked = scores(self.weights, features)
        baseline = world.get("follow")
        result = {"rule": baseline, "scores": ranked, "shadow_only": True}
        if (
            len(ranked) < 2
            or baseline not in ranked
            or world.get("battle") not in {"fight", "follow"}
            or world.get("form") in {"attached", "deer"}
        ):
            return dict(result, abstain="not_comparable")
        order = sorted(ranked, key=ranked.get, reverse=True)
        margin = ranked[order[0]] - ranked[order[1]]
        if margin < 0.08:
            return dict(result, abstain="ambiguous")
        return dict(result, candidate=order[0], margin=round(margin, 6), agree=order[0] == baseline)
