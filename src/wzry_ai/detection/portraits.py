"""Two-stage minimap reader. Only the current roster can acquire new identities."""

from __future__ import annotations

import re
from collections import Counter
from math import dist

import cv2
import numpy as np

from wzry_ai.runtime.contracts import Detection

_THETA = np.arange(48) * np.pi / 24
_RAY = np.stack((np.cos(_THETA), np.sin(_THETA)), axis=-1)
_SAMPLES = np.linspace(-0.7, 0.7, 13)
_GRID = np.stack(np.meshgrid(_SAMPLES, _SAMPLES), axis=-1)
_GRID = _GRID[np.linalg.norm(_GRID, axis=-1) < 0.71].astype(np.float32)
_COUNTS = {"self": 1, "ally": 4, "enemy": 5}


def circles(image):
    """Fit candidate outlines, then measure coloured arcs on an annulus."""
    h, w = image.shape[:2]
    hsv = cv2.cvtColor(image, cv2.COLOR_BGR2HSV)
    masks = {
        "ally": cv2.inRange(hsv, (88, 70, 100), (128, 255, 255)),
        "self": cv2.inRange(hsv, (41, 70, 85), (81, 255, 255)),
        "enemy": cv2.inRange(hsv, (0, 92, 120), (10, 255, 255))
        | cv2.inRange(hsv, (169, 92, 120), (179, 255, 255)),
    }
    proposals = []
    for team, mask in masks.items():
        contours, _ = cv2.findContours(mask, cv2.RETR_LIST, cv2.CHAIN_APPROX_NONE)
        for c in contours:
            if len(c) < 28:
                continue
            x, y, a, b = cv2.boundingRect(c)
            if min(a, b) < 14 or max(a, b) > 55 or min(a, b) / max(a, b) < 0.75:
                continue
            cx, cy = x + (a - 1) * 0.5, y + (b - 1) * 0.5
            r = (a + b) * 0.25
            if cx < r - 1 or cy < r - 1 or cx + r > w or cy + r > h:
                continue
            # For the inner edge of a thin ring the outer radius is larger.
            radii = np.array([r, r * 1.10, r * 0.94])
            rs = radii[:, None] * np.array([0.84, 0.90, 0.96, 1.13, 0.60])
            samples = np.rint([cx, cy] + rs[:, :, None, None] * _RAY).astype(np.int32)
            present = mask[samples[..., 1].clip(0, h - 1), samples[..., 0].clip(0, w - 1)] > 0
            coverage = present[:, :3].any(axis=1).mean(axis=1)
            contrast = coverage - 0.3 * present[:, 3:].mean(axis=(1, 2))
            j = contrast.argmax()
            if coverage[j] >= 0.77 and contrast[j] >= 0.66:
                proposals.append((float(contrast[j]), team, cx, cy, float(radii[j])))
    result = []
    for quality, team, x, y, r in sorted(proposals, reverse=True):
        if not any(dist((x, y), (u, v)) < 0.8 * min(r, t) for _, _, u, v, t in result):
            result.append((quality, team, x, y, r))
            if len(result) >= 20:
                break
    return result


def _features(image, centres):
    points = np.stack([_GRID * r + [x, y] for x, y, r in centres]).astype(np.float32)
    samples = cv2.remap(
        image, points, None, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REFLECT
    ).astype(np.float32)
    samples -= samples.mean(axis=1, keepdims=True)
    flat = samples.reshape(len(centres), -1)
    return flat / np.maximum(1, np.linalg.norm(flat, axis=1, keepdims=True))


class Gallery:
    def __init__(self, images):
        keys = []
        rows = []
        for key, tiles in sorted(images.items()):
            for tile in tiles:
                h, w = tile.shape[:2]
                if min(h, w) < 12 or tile.std(axis=(0, 1)).max() < 9:
                    raise ValueError("头像模板无效")
                keys.append(key)
                rows.append(_features(tile, [((w - 1) / 2, (h - 1) / 2, min(h, w) / 2)])[0])
        self.keys = np.array(keys)
        self.matrix = np.array(rows)
        self.library = frozenset(keys)

    def identify(self, image, x, y, r, choices=None, *, loading=False):
        allowed = (
            np.isin(self.keys, list(choices))
            if choices is not None
            else np.ones(len(self.keys), bool)
        )
        if not allowed.any():
            return None
        # Slight centre/radius errors are common in small compressed frames.
        offsets = ((0, 0), (-0.8, 0), (0.8, 0), (0, -0.8), (0, 0.8))
        variants = [(x + a, y + b, r * scale) for scale in (0.94, 1.0, 1.06) for a, b in offsets]
        query = _features(image, variants)
        scores = np.einsum("ik,jk->ij", self.matrix[allowed], query).max(axis=1)
        labels = self.keys[allowed]
        best = int(scores.argmax())
        rival = max(scores[labels != labels[best]], default=0.0)
        value = float(scores[best])
        if value < (0.82 if loading else 0.70) or value - rival < 0.095:
            return None
        return str(labels[best]), min(1.0, value)

    def detect(self, image, roster):
        found = []
        # Compare against every member (including opponents) before checking
        # team. A lone green circle must not be forced to the selected hero.
        choices = {key for team in roster.values() for key in team}
        for quality, team, x, y, r in circles(image):
            result = self.identify(image, x, y, r, choices)
            if not result:
                continue
            key, sim = result
            if key not in roster[team]:
                continue
            confidence = min(sim, quality + 0.08)
            found.append(
                Detection(
                    team,
                    x,
                    y,
                    key,
                    confidence=confidence,
                    box=tuple(
                        round(p) for p in (x - r + 0.5, y - r + 0.5, x + r + 0.5, y + r + 0.5)
                    ),
                )
            )
        counts = Counter((d.team, d.key) for d in found)
        return tuple(d for d in found if counts[d.team, d.key] == 1)


def _valid(roster, library):
    if not isinstance(roster, dict) or roster.keys() != _COUNTS.keys():
        return False
    return all(
        isinstance(r, (tuple, list))
        and len(r) == _COUNTS[k]
        and all(isinstance(x, str) and x in library for x in r)
        for k, r in roster.items()
    ) and (len(set(roster["self"]) | set(roster["ally"])) == 5 and len(set(roster["enemy"])) == 5)


class PortraitReader:
    """Resolve a fixed roster or require the same loading assignment twice."""

    def __init__(self, config, template):
        if not (
            isinstance(config, dict)
            and config.keys() <= {"library", "roster", "slots", "mode"}
            and isinstance(config.get("library"), dict)
            and 5 <= len(config["library"]) <= 250
            and ("roster" in config) != ("slots" in config)
        ):
            raise ValueError("请提供头像库以及本局阵容或十个加载页区域")
        self.mode = config.get("mode", "supplement")
        if self.mode not in ("supplement", "roster"):
            raise ValueError("头像识别模式无效")
        images = {}
        for key, names in sorted(config["library"].items()):
            if isinstance(names, str):
                names = [names]
            if not (
                re.fullmatch("[a-z][a-z0-9_]{0,39}", key)
                and isinstance(names, list)
                and 1 <= len(names) <= 4
                and all(isinstance(n, str) for n in names)
            ):
                raise ValueError("头像键或模板无效")
            images[key] = [template(name, 512) for name in names]
        self.gallery = Gallery(images)
        self.fixed = config.get("roster")
        self.slots = config.get("slots", [])
        if "roster" in config:
            if not _valid(self.fixed, self.gallery.library):
                raise ValueError("阵容需含自己、四名队友和五名对手")
        else:
            if not isinstance(self.slots, list) or len(self.slots) != 10:
                raise ValueError("加载页需十个头像槽")
            for row in self.slots:
                if not (
                    isinstance(row, dict)
                    and row.keys() == {"team", "roi"}
                    and isinstance(row["team"], str)
                    and row["team"] in _COUNTS
                    and isinstance(row["roi"], list)
                    and len(row["roi"]) == 4
                    and all(type(n) is int for n in row["roi"])
                ):
                    raise ValueError("加载页头像槽无效")
                x, y, w, h = row["roi"]
                if not (
                    0 <= x <= 1920 - w
                    and 0 <= y <= 1080 - h
                    and min(w, h) >= 12
                    and max(w, h) <= 300
                ):
                    raise ValueError("加载页头像区域越界")
            if Counter(row["team"] for row in self.slots) != _COUNTS:
                raise ValueError("加载页阵营计数不符")
        self.reset()

    def reset(self):
        self.roster = self.fixed
        self.pending = None
        self.loading = False
        self.last = ()

    def observe(self, mini, image, ui, baseline):
        if ui.state in {"game_end", "hall", "hero_select", "battle_room", "return_to_room"}:
            self.reset()
            return baseline
        if ui.blocked:
            self.pending = None
            return baseline if self.mode == "supplement" else ()
        if ui.state == "game_loading_vs" and self.slots:
            if not self.loading:
                self.reset()
                self.loading = True
            draft = {k: [] for k in _COUNTS}
            for row in self.slots:
                x, y, w, h = row["roi"]
                result = self.gallery.identify(
                    image, x + (w - 1) / 2, y + (h - 1) / 2, min(w, h) / 2, loading=True
                )
                if not result:
                    self.pending = None
                    return baseline
                draft[row["team"]].append(result[0])
            if not _valid(draft, self.gallery.library):
                self.pending = None
                return baseline
            self.roster = draft if draft == self.pending else None
            self.pending = draft
            return baseline
        if not self.roster:
            return baseline if self.mode == "supplement" else ()
        self.loading = False
        self.last = self.gallery.detect(mini, self.roster)
        if self.mode == "roster":
            return tuple(d for d in self.last if d.confidence >= 0.8)
        return supplement(baseline, self.last)


def supplement(baseline, roster):
    """Keep original detections, especially the executing identity. Fill only empty locations."""
    result = list(baseline)
    for d in roster:
        if d.team == "self" or d.confidence < 0.82:
            continue
        if any(dist(d.point, b.point) < 14 or (d.key, d.team) == (b.key, b.team) for b in result):
            continue
        result.append(d)
    return tuple(result)
