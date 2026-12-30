"""Build a local starting calibration from the two indexed reference maps.

Coordinates are measurements in the 434x436 reference. The radius is an
operator parameter, not a measurement of game-world attack distance.
"""

from __future__ import annotations

import itertools
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

import cv2
import numpy as np

from wzry_ai.detection.arena import ArenaReader
from wzry_ai.runtime.layout import MINIMAP

from .catalog import dump_json

REFERENCE_MAPS = (
    "fb0869054b5c7214e8ddd260d3f859c99422c6fe765ffe84942a2a2e25441e33",
    "abefc9c32857c887e525f3d5fafb07b7ff7a631f350a7e188498152bb3639ccf",
)
TOWERS = {
    "ally": (
        (11, 132),
        (14, 244),
        (18, 323),
        (78, 352),
        (135, 305),
        (167, 251),
        (105, 411),
        (203, 410),
        (316, 408),
    ),
    "enemy": (
        (131, 22),
        (225, 20),
        (322, 20),
        (349, 80),
        (292, 126),
        (260, 181),
        (409, 106),
        (414, 187),
        (411, 319),
    ),
}
BASES = {"ally": (38, 392), "enemy": (389, 40)}
CAMPS = (
    (142, 63),
    (268, 87),
    (76, 131),
    (223, 141),
    (58, 194),
    (342, 177),
    (87, 254),
    (368, 236),
    (204, 288),
    (351, 300),
    (159, 343),
    (284, 366),
    (198, 91),
    (118, 203),
    (310, 225),
    (229, 336),
)


def _extent(nav, rect):
    a, b, c, d = nav.anchors.rect
    if rect is None:
        rect = nav.anchors.rect
    if (
        not isinstance(rect, (list, tuple))
        or len(rect) != 4
        or not all(type(k) is int for k in rect)
    ):
        raise ValueError("参考图边界需四个整数")
    x, y, u, v = rect
    if not (a <= x < u <= c and b <= y < v <= d):
        raise ValueError("参考图边界超出导航标定")
    return x, y, u, v


def register_map(raw, nav, rect=None):
    x, y, u, v = _extent(nav, rect)
    if nav.anchors.rotation != 0 or min(u - x, v - y) < 260:
        raise ValueError("参考地图需要横向未旋转的完整小地图标定")
    if not raw:
        raise ValueError("参考底图为空")
    source = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_COLOR)
    if source is None:
        raise ValueError("参考底图无法解码")
    mini = np.zeros((MINIMAP[1], MINIMAP[0], 3), np.uint8)
    mini[y : v + 1, x : u + 1] = cv2.resize(
        source, (u - x + 1, v - y + 1), interpolation=cv2.INTER_AREA
    )
    return mini


def _add_evidence(directory, profile, files):
    """Only copy explicitly labelled templates. ArenaReader validates the assembled profile."""
    root = Path(directory)
    if not root.is_dir():
        raise ValueError("战场证据目录不存在")

    def include(name):
        path = root / name
        if not path.exists():
            return None
        if (
            path.is_symlink()
            or not path.is_file()
            or not 0 < path.stat().st_size <= 2 * 1024 * 1024
        ):
            raise ValueError("无效的战场模板")
        ref = "evidence/" + name
        files[ref] = path.read_bytes()
        return ref

    count = 0
    for site in profile["sites"]:
        if site["kind"] == "tower" and site["team"] == "enemy":
            name = Path(site["visible"]).stem + "-gone.png"
            if ref := include(name):
                site["gone"] = ref
                count += 1
    if ref := include("ally-minion.png"):
        profile["markers"] = [dict(kind="minion", team="ally", template=ref)]
    elif not count:
        raise ValueError("未提供可识别的倒塔或己方小兵模板")


def build(assets, nav, output, *, radius, roster=None, slots=None, rect=None, evidence=None):
    if type(radius) not in (float, int) or not 2 <= radius <= 80:
        raise ValueError("塔半径应在 2–80 小地图像素之间")
    raw = next((assets.backgrounds[k] for k in REFERENCE_MAPS if k in assets.backgrounds), None)
    if not raw or sha256(raw).hexdigest() not in REFERENCE_MAPS:
        raise ValueError("未找到已登记的两张参考地图，其他地图需独立标定")
    if roster is not None and slots is not None:
        raise ValueError("固定名单与加载页标定只能选一种")
    mini = register_map(raw, nav, rect)
    x, y, u, v = _extent(nav, rect)
    sites = []
    files = {}

    def site(kind, team, point, r=0):
        px = round(x + point[0] * (u - x) / 433)
        py = round(y + point[1] * (v - y) / 435)
        a, b = (7, 11) if kind == "tower" else (6, 6) if kind == "camp" else (9, 9)
        a = min(a, px, mini.shape[1] - px - 1)
        b = min(b, py, mini.shape[0] - py - 1)
        tile = mini[py - b : py + b + 1, px - a : px + a + 1]
        name = f"sites/{team}-{kind}-{len(sites):02d}.png"
        files[name] = cv2.imencode(".png", tile)[1].tobytes()
        sites.append({"kind": kind, "team": team, "x": px, "y": py, "visible": name, "radius": r})

    for team, p in BASES.items():
        site("base", team, p)
    for team, points in TOWERS.items():
        for p in points:
            site("tower", team, p, radius)
    for p in CAMPS:
        site("camp", "neutral", p)
    site("tyrant", "neutral", (286, 306))
    site("overlord", "neutral", (141, 125))
    profile = {"version": 1, "map": nav.version, "sites": sites}
    if evidence is not None:
        _add_evidence(evidence, profile, files)
    if roster is not None or slots is not None:
        from wzry_ai.detection.portraits import _valid

        if roster is not None and not _valid(roster, assets.portraits):
            raise ValueError("十人名单与已审核的头像库不匹配")
        keys = (
            set(assets.portraits)
            if slots is not None
            else {k for group in roster.values() for k in group}
        )
        library = {}
        for key in sorted(keys):
            library[key] = []
            for digest, content in assets.portraits[key][:4]:
                if not content or sha256(content).hexdigest() != digest:
                    raise ValueError("头像文件摘要不匹配")
                image = cv2.imdecode(np.frombuffer(content, np.uint8), cv2.IMREAD_COLOR)
                if image is None:
                    raise ValueError("头像模板解码失败")
                name = f"library/{digest}.png"
                if max(image.shape[:2]) > 512:
                    scale = 512 / max(image.shape[:2])
                    image = cv2.resize(
                        image, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA
                    )
                files[name] = cv2.imencode(".png", image)[1].tobytes()
                library[key].append(name)
        profile["portraits"] = {
            "library": library,
            "slots" if slots is not None else "roster": slots if slots is not None else roster,
        }
    dest = Path(output)
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists() or dest.is_symlink():
        raise FileExistsError(f"输出已存在 {dest}")
    with TemporaryDirectory(prefix=".arena-", dir=dest.parent) as work:
        pending = Path(work) / "profile"
        pending.mkdir()
        report = _write_review(pending, nav, profile, files, mini, raw, radius, (x, y, u, v))
        if dest.exists() or dest.is_symlink():
            raise FileExistsError(f"输出已存在 {dest}")
        pending.rename(dest)
        return report


def _write_review(dest, nav, profile, files, mini, raw, radius, rect):
    from wzry_ai.movement.field import Field
    from wzry_ai.runtime.contracts import Observation

    for name, blob in files.items():
        file = dest / name
        file.parent.mkdir(exist_ok=True)
        file.write_bytes(blob)
    dump_json(dest / "arena.json", profile)
    reader = ArenaReader(dest / "arena.json", nav)
    cues, _ = reader.observe(mini, None)
    # A tower centre itself may be an obstacle. Count only neighbourhoods
    # with no walkable cell, and do not silently increase the given radius.
    blocked = []
    walkable = np.argwhere(nav.layers.inflated_map == 0)
    a, b, c, d = nav.anchors.rect
    xs = a + walkable[:, 1] * (c - a) / (nav.shape[1] - 1)
    ys = b + walkable[:, 0] * (d - b) / (nav.shape[0] - 1)
    for cue in cues:
        if cue.kind not in {"tower", "base"}:
            continue
        if not np.any((xs - cue.x) ** 2 + (ys - cue.y) ** 2 <= (cue.radius or 18) ** 2):
            blocked.append({"kind": cue.kind, "team": cue.team, "point": cue.point})
    # Validate the actual retreat planner, not just proximity to walkable pixels.
    x, y, u, v = rect
    index = int(np.argmin((xs - (x + u) / 2) ** 2 + (ys - (y + v) / 2) ** 2)) if len(xs) else None
    start = (float(xs[index]), float(ys[index])) if index is not None else None
    routes = []
    if start is not None:
        field = Field(nav, (1.0, 1.0))
        field.update(
            Observation(1, 0.0, cues=cues, arena_map=nav.version), SimpleNamespace(map=start), False
        )
        for cue in cues:
            if cue.kind not in {"base", "tower"} or cue.team != "ally":
                continue
            route = ()
            candidates = field.cover_points(start, cue.point, cue.radius or 18)
            for target in candidates[:5]:
                route = field.safe_route(start, target)
                if route:
                    break
            clear = bool(route) and all(
                nav.finder._line_of_sight(nav.cell(p), nav.cell(q)) and field.clear(p, q)
                for p, q in itertools.pairwise(route)
            )
            routes.append({"site": cue.point, "kind": cue.kind, "clear": clear, "route": route})
    report = dict(
        **reader.summary(),
        reference=sha256(raw).hexdigest(),
        rect=list(rect),
        origin=start,
        friendly_routes=routes,
        reachable=sum(item["clear"] for item in routes),
        matched_reference=sum(c.state == "visible" for c in cues),
        tower_radius=radius,
        unwalkable_areas=blocked,
        calibration_required=True,
        release_evidence=False,
    )
    dump_json(dest / "review.json", report)
    return report
