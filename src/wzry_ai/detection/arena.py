"""Optional, map-bound visual calibration. Inputs are local files selected by the operator."""

from __future__ import annotations

import json
from dataclasses import replace
from hashlib import sha256
from pathlib import Path

import cv2
import numpy as np

from wzry_ai.runtime.contracts import MapCue


def _check(condition):
    if not condition:
        raise ValueError("战场标定字段、范围或模板错误")


def _score(image, tile):
    if tile is None or any(a < b for a, b in zip(image.shape, tile.shape)):
        return 0.0
    return min(cv2.minMaxLoc(cv2.matchTemplate(image, tile, cv2.TM_CCOEFF_NORMED))[1], 1.0)


class ArenaReader:
    """A missing picture of a tower is never evidence that it was destroyed."""

    def __init__(self, path, nav):
        path = Path(path)
        _check(path.is_file() and path.stat().st_size <= 256 * 1024)
        data = json.loads(path.read_text(encoding="utf-8"))
        _check(
            isinstance(data, dict)
            and data.keys() <= {"version", "map", "sites", "markers", "hud", "portraits"}
        )
        if (
            not nav
            or data.get("map") != nav.version
            or type(data.get("version")) is not int
            or data.get("version") != 1
        ):
            raise ValueError("战场标定与导航地图版本不一致")
        self.map = nav.version
        directory = path.resolve().parent
        signature = sha256(json.dumps(data, sort_keys=True, allow_nan=False).encode())
        cache = {}

        def template(name, limit=96):
            if name is None:
                return None
            _check(isinstance(name, str) and name and not Path(name).is_absolute())
            source = (directory / name).resolve()
            _check(
                source.is_relative_to(directory)
                and source.suffix.lower() in {".png", ".jpg", ".jpeg"}
            )
            _check(source.is_file() and source.stat().st_size <= 2 * 1024 * 1024)
            if name not in cache:
                raw = source.read_bytes()
                _check(bool(raw))
                tile = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_COLOR)
                _check(
                    tile is not None
                    and min(tile.shape[:2]) >= 4
                    and tile.std(axis=(0, 1)).max() >= 8
                )
                cache[name] = tile
                signature.update(sha256(raw).digest())
            tile = cache[name]
            _check(max(tile.shape[:2]) <= limit)
            return tile

        sites = data.get("sites", [])
        markers = data.get("markers", [])
        hud = data.get("hud", {})
        _check(
            isinstance(sites, list)
            and len(sites) <= 80
            and isinstance(markers, list)
            and len(markers) <= 6
        )
        _check(
            isinstance(hud, dict)
            and hud.keys()
            <= {
                "tower_self",
                "shield_intact",
                "shield_low",
                "recall_casting",
                "recall_finished",
                "recall_cancelled",
            }
        )
        self.sites = []
        unique = set()
        for row in sites:
            _check(
                isinstance(row, dict)
                and {"kind", "team", "x", "y"}
                <= row.keys()
                <= {"kind", "team", "x", "y", "radius", "visible", "gone"}
            )
            cue = MapCue(row["kind"], row["team"], row["x"], row["y"], radius=row.get("radius", 0))
            _check(
                cue.kind not in {"minion", "recall"}
                and nav.cell(cue.point) is not None
                and type(cue.x) is type(cue.y) is int
            )
            identity = (cue.kind, cue.team) if cue.kind == "base" else (cue.kind, *cue.point)
            _check(identity not in unique and (cue.kind != "base" or cue.team != "neutral"))
            unique.add(identity)
            live = template(row.get("visible"))
            gone = template(row.get("gone"))
            _check(
                gone is None
                or cue.kind == "tower"
                and live is not None
                and not np.array_equal(live, gone)
            )
            self.sites.append((cue, live, gone))
        self.markers = []
        for row in markers:
            _check(
                isinstance(row, dict)
                and row.keys() == {"kind", "team", "template"}
                and row["kind"] in ("minion", "recall")
                and row["team"] in ("ally", "enemy")
            )
            tile = template(row["template"], 40)
            _check(tile is not None)
            self.markers.append((row["kind"], row["team"], tile))
        self.hud = {}
        for key, row in sorted(hud.items()):
            _check(
                isinstance(row, dict)
                and row.keys() == {"roi", "template"}
                and isinstance(row["roi"], list)
                and len(row["roi"]) == 4
                and all(type(v) is int for v in row["roi"])
            )
            x, y, w, h = row["roi"]
            tile = template(row["template"], 150)
            _check(
                tile is not None
                and 0 <= x <= 1920 - w
                and 0 <= y <= 1080 - h
                and tile.shape[1] <= w <= 250
                and tile.shape[0] <= h <= 250
            )
            self.hud[key] = (x, y, w, h, tile)
        self.portraits = None
        if "portraits" in data:
            from .portraits import PortraitReader

            self.portraits = PortraitReader(data["portraits"], template)
        _check(self.sites or self.markers or self.hud or self.portraits)
        self.fingerprint = signature.hexdigest()

    def summary(self):
        towers = [gone for t, _, gone in self.sites if t.kind == "tower" and t.team == "enemy"]
        missing = sum(gone is None for gone in towers)
        cover = any(kind == "minion" and team == "ally" for kind, team, _ in self.markers)
        warnings = []
        if missing:
            warnings.append(f"{missing} 座敌塔缺少摧毁模板，无法确认永久移除。")
        if towers and not cover:
            warnings.append("缺少己方兵线模板，无法判断小兵掩护。")
        return {
            "warnings": warnings,
            "enemy_towers": len(towers),
            "without_gone": missing,
            "ally_minion": cover,
            "id": self.fingerprint,
            "map": self.map,
            "sites": len(self.sites),
            "markers": len(self.markers),
            "hud": sorted(self.hud),
            "portraits": bool(self.portraits),
        }

    def observe(self, mini, image):
        cues = []
        for cue, live, gone in self.sites:

            def score(tile, cue=cue):
                if tile is None:
                    return 0.0
                h, w = tile.shape[:2]
                x, y = cue.x - w // 2, cue.y - h // 2
                return _score(mini[max(0, y - 3) : y + h + 3, max(0, x - 3) : x + w + 3], tile)

            if live is None and cue.kind in {"base", "bush"}:
                cues.append(cue)
                continue
            a, b = score(live), score(gone)
            if a >= 0.95 and a > b + 0.06:
                cues.append(replace(cue, confidence=a))
            elif b >= 0.97 and b > a + 0.06:
                cues.append(replace(cue, state="gone", confidence=b))
            else:
                # The configured site is known. Its current state is not.
                cues.append(replace(cue, state="unknown"))
        for kind, team, tile in self.markers:
            scores = cv2.matchTemplate(mini, tile, cv2.TM_CCOEFF_NORMED)
            h, w = tile.shape[:2]
            for _ in range(16):
                _, score, _, (x, y) = cv2.minMaxLoc(scores)
                if score < 0.97:
                    break
                cues.append(MapCue(kind, team, x + w // 2, y + h // 2, confidence=min(1.0, score)))
                scores[max(0, y - h // 2) : y + h // 2 + 1, max(0, x - w // 2) : x + w // 2 + 1] = 0
        hits = {
            k
            for k, (x, y, w, h, tile) in self.hud.items()
            if _score(image[y : y + h, x : x + w], tile) >= 0.98
        }
        return tuple(cues), hits
