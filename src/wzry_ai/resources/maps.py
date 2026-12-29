"""Reviewed map bundles. A grid cell is either free (0) or blocked (1)."""

from __future__ import annotations

from dataclasses import dataclass, asdict
from hashlib import sha256
import io
import json
from math import ceil, isfinite
from pathlib import Path
import re

import cv2
import numpy as np

from wzry_ai.config.model_manifest import digest
from wzry_ai.detection.map_preprocessor import (
    MapLayers,
    generate_clearance_map,
    generate_inflated_map,
    generate_skeleton_graph,
)
from wzry_ai.detection.pathfinding_optimized import OptimizedAStarPathfinder
from wzry_ai.runtime.layout import MINIMAP, _rotate
from .catalog import dump_json, entries

BUILTIN = {
    "map_binary_grid.npy": "b18bca0fe171624b778cc5b70e6d0bc32dc84966e26f8824caa69690a89d1fb8",
    "map_inflated.npy": "8d9956ca76d858038793ca73df5dba9a6a7fad3d588eefd57c05c4a0f1050ee8",
    "map_clearance.npy": "09b0a24028b9751c216fbbfef56efe58b7a1610eaabaa0bf62006771a8da667a",
}


@dataclass(frozen=True)
class Anchors:
    """Top left and bottom right of the reviewed map in the canonical minimap."""

    rect: tuple[int, int, int, int] = (0, 0, 349, 349)
    rotation: int = 0

    def __post_init__(self):
        x, y, u, v = self.rect
        if not (
            0 <= x < u < MINIMAP[0] and 0 <= y < v < MINIMAP[1] and self.rotation in (0, 90, 180, 270)
        ):
            raise ValueError("地图锚点或方向错误")
        object.__setattr__(self, "rect", tuple(self.rect))

    def to_grid(self, point, shape):
        x, y, u, v = self.rect
        px, py = point
        if not (x <= px <= u and y <= py <= v):
            return None
        gx, gy = _rotate(((px - x) / (u - x), (py - y) / (v - y)), self.rotation)
        return round(gx * (shape[1] - 1)), round(gy * (shape[0] - 1))

    def to_map(self, cell, shape):
        x, y, u, v = self.rect
        gx, gy = cell
        px, py = _rotate((gx / (shape[1] - 1), gy / (shape[0] - 1)), -self.rotation)
        return x + px * (u - x), y + py * (v - y)


def _binary(grid):
    if (
        not isinstance(grid, np.ndarray)
        or grid.ndim != 2
        or min(grid.shape) < 2
        or max(grid.shape) > 1024
    ):
        raise ValueError("地图尺寸不支持")
    if grid.dtype.kind not in "biuf" or set(np.unique(grid)) != {0, 1}:
        raise ValueError("地图必须同时含有 0 和 1，不能使用空图")
    return grid.astype(np.uint8)


def _polygons(doc, reviewed):
    w, h = (doc["image_size"][k] for k in ("width", "height"))
    cell = doc["grid_size"]
    if not all(type(n) is int and 0 < n <= 8192 for n in (w, h, cell)) or max(w, h) > cell * 1024:
        raise ValueError("原图尺寸或网格间距错误")
    playable = doc.get("walkable_polygons", [])
    if not playable and not reviewed:
        raise ValueError("需要标注可玩范围，或明确审核整个图幅")
    grid = np.full((ceil(h / cell), ceil(w / cell)), int(bool(playable)), dtype=np.uint8)
    for value, group in enumerate((playable, doc["obstacle_polygons"])):
        for poly in group:
            points = np.array(poly, dtype=float)
            if (
                points.ndim != 2
                or len(poly) < 3
                or points.shape[1] != 2
                or not ((points >= 0).all() and (points <= [w, h]).all())
            ):
                raise ValueError("多边形坐标越界")
            pix = np.minimum((points / cell).astype(np.int32), np.array(grid.shape[::-1], np.int32) - 1)
            cv2.fillPoly(grid, [pix], value)
    return grid


def grid_from(source, *, reviewed=False):
    if isinstance(source, np.ndarray):
        return _binary(source)
    allow = lambda p: p.name in {"map_grid.txt", "map_annotations.json", "map_binary_grid.npy"}
    if Path(source).suffix.lower() not in {".zip", ""} and not Path(source).is_dir():
        allow = lambda p: p.suffix.lower() in (".txt", ".json", ".npy")
    choices = list(entries(source, accept=allow))
    if len(choices) != 1:
        raise ValueError(f"需要指定唯一的网格或标注文件，发现 {len(choices)} 个")
    path, raw = choices[0]
    if path.suffix.lower() == ".npy":
        return _binary(np.load(io.BytesIO(raw), allow_pickle=False))
    if path.suffix.lower() == ".json":
        return _binary(_polygons(json.loads(raw), reviewed))
    lines = raw.decode("utf-8-sig").strip().splitlines()
    grid = []
    for i, line in enumerate(lines, 1):
        prefix = re.match(r"^\s*(\d+)\s*→", line)
        if prefix and int(prefix[1]) != i:
            raise ValueError("地图行号不连续")
        cells = line[prefix.end() if prefix else 0 :].split()
        if not cells or set(cells) - {"0", "1"} or (grid and len(cells) != len(grid[0])):
            raise ValueError(f"无效网格行 {i}")
        grid.append([int(x) for x in cells])
    return _binary(np.array(grid))


def compare_grids(a, b):
    a, b = grid_from(a), grid_from(b)
    dims = max(a.shape[1], b.shape[1]), max(a.shape[0], b.shape[0])
    diff = cv2.resize(a, dims, interpolation=cv2.INTER_NEAREST) != cv2.resize(
        b, dims, interpolation=cv2.INTER_NEAREST
    )
    return {
        "different": int(diff.sum()),
        "total": diff.size,
        "shape_a": list(a.shape),
        "shape_b": list(b.shape),
        "fraction": float(diff.mean()),
    }


def _graph(layers, clearance):
    graph = generate_skeleton_graph(layers.clearance_map, clearance)
    layers.skeleton_mask = graph["skeleton_mask"]
    layers.skeleton_edges = graph["edges"]
    layers.skeleton_nodes = graph["nodes"]
    layers.skeleton_adjacency = graph["adjacency"]


def _layers(grid, radius, clearance):
    if type(radius) is not int or not 0 <= radius <= 64 or not 0 < clearance <= 128:
        raise ValueError("膨胀半径或净空阈值错误")
    layers = MapLayers()
    layers.binary_grid = _binary(grid)
    layers.inflated_map = generate_inflated_map(layers.binary_grid, radius)
    if layers.inflated_map.all():
        raise ValueError("膨胀后没有可通行区域")
    layers.clearance_map = generate_clearance_map(layers.binary_grid)
    _graph(layers, clearance)
    return layers


def _metadata_id(data):
    return sha256(json.dumps(data, sort_keys=True, allow_nan=False).encode()).hexdigest()


def load_builtin(layers):
    """Ignore historical object-array skeleton and the unrelated text map."""
    from wzry_ai.utils.resource_resolver import resolve_data_path

    arrays = []
    for name, expected in BUILTIN.items():
        path = resolve_data_path(name)
        if digest(path) != expected:
            raise ValueError(f"内置地图版本不一致 {name}")
        arrays.append(np.load(path, allow_pickle=False))
    layers.binary_grid, layers.inflated_map, layers.clearance_map = arrays
    _graph(layers, 3.0)


def build_map(source, output, *, anchors=Anchors(), radius=3, clearance=3.0, reviewed=False):
    """Build all artifacts together into a fresh directory. No pickle files."""
    grid = grid_from(source, reviewed=reviewed)
    layers = _layers(grid, radius, clearance)
    doc = {
        "version": 1,
        "anchors": asdict(anchors),
        "radius": radius,
        "clearance": clearance,
        "shape": list(grid.shape),
        "reviewed_full_image": reviewed,
        "source": sha256(grid.tobytes()).hexdigest()
        if isinstance(source, np.ndarray) or Path(source).is_dir()
        else digest(source),
    }
    root = Path(output)
    root.mkdir(parents=True, exist_ok=False)
    for name, layer in [
        ("binary", grid),
        ("inflated", layers.inflated_map),
        ("clearance", layers.clearance_map),
        ("skeleton", layers.skeleton_mask),
    ]:
        np.save(root / f"{name}.npy", layer, allow_pickle=False)
    dump_json(root / "graph.json", {"nodes": layers.skeleton_nodes, "edges": layers.skeleton_edges})
    doc["files"] = {p.name: digest(p) for p in sorted(root.iterdir())}
    doc["id"] = _metadata_id(doc)
    dump_json(root / "manifest.json", doc)
    return doc


class NavigationMap:
    def __init__(self, layers, anchors, version):
        self.layers = layers
        self.anchors = anchors
        self.version = version
        self.shape = layers.binary_grid.shape
        for layer in (
            layers.binary_grid,
            layers.inflated_map,
            layers.clearance_map,
            layers.skeleton_mask,
        ):
            layer.setflags(write=False)
        self.finder = OptimizedAStarPathfinder(layers)

    def cell(self, point):
        return self.anchors.to_grid(point, self.shape)

    def pixel(self, cell):
        return self.anchors.to_map(cell, self.shape)

    @classmethod
    def from_grid(cls, source, *, anchors=Anchors(), radius=3, clearance=3.0):
        grid = grid_from(source)
        layers = _layers(grid, radius, clearance)
        return cls(
            layers,
            anchors,
            _metadata_id(
                [sha256(grid.tobytes()).hexdigest(), grid.shape, asdict(anchors), radius, clearance]
            ),
        )

    @classmethod
    def load(cls, root=None, *, expected=None):
        if not root:
            version = _metadata_id([BUILTIN, asdict(Anchors()), 3, 3.0])
            if expected and expected != version:
                raise ValueError("内置地图版本不匹配")
            layers = MapLayers()
            load_builtin(layers)
            return cls(layers, Anchors(), version)
        root = Path(root)
        doc = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
        version = doc.pop("id")
        if doc["version"] != 1 or version != _metadata_id(doc) or (expected and expected != version):
            raise ValueError("地图清单版本不匹配")
        names = ["binary", "inflated", "clearance", "skeleton"]
        for name in [n + ".npy" for n in names] + ["graph.json"]:
            if digest(root / name) != doc["files"].get(name):
                raise ValueError(f"地图层版本不匹配 {name}")
        layers = MapLayers()
        arrays = [np.load(root / (n + ".npy"), allow_pickle=False) for n in names]
        if not all(list(a.shape) == doc["shape"] for a in arrays):
            raise ValueError("地图层尺寸不一致")
        grid, inflated, clearance, mask = arrays
        layers.binary_grid = _binary(grid)
        if (
            not (type(doc["radius"]) is int and 0 <= doc["radius"] <= 64)
            or not np.array_equal(inflated, generate_inflated_map(layers.binary_grid, doc["radius"]))
            or not np.allclose(clearance, generate_clearance_map(layers.binary_grid), atol=0.001)
        ):
            raise ValueError("派生层与原图不匹配")
        layers.inflated_map, layers.clearance_map, layers.skeleton_mask = inflated, clearance, mask
        graph = json.loads((root / "graph.json").read_text(encoding="utf-8"))
        nodes = [tuple(n) for n in graph["nodes"]]
        if not all(
            type(x) is int
            and type(y) is int
            and 0 <= x < grid.shape[1]
            and 0 <= y < grid.shape[0]
            and mask[y, x]
            for x, y in nodes
        ):
            raise ValueError("骨架节点无效")
        adj = {i: [] for i in range(len(nodes))}
        for i, j, cost in graph["edges"]:
            if i not in adj or j not in adj or not isfinite(cost) or cost <= 0:
                raise ValueError("骨架边无效")
            adj[i].append((j, cost))
            adj[j].append((i, cost))
        layers.skeleton_nodes, layers.skeleton_edges, layers.skeleton_adjacency = (
            nodes,
            graph["edges"],
            adj,
        )
        return cls(layers, Anchors(**doc["anchors"]), version)


def route_report(nav, pairs, *, plane="grid"):
    """Use fixed minimap endpoints when comparing maps of different grid sizes."""
    if plane not in {"grid", "minimap"}:
        raise ValueError("路线坐标系应为 grid 或 minimap")
    total = crossings = failed = invalid = 0
    before = nav.finder.complete_searches
    details = []
    for a, b in pairs:
        if not all(
            isinstance(p, (list, tuple)) and len(p) == 2 and all(type(v) is int for v in p)
            for p in (a, b)
        ):
            raise ValueError("路线起终点应分别包含两个整数")
        start, end = (nav.cell(a), nav.cell(b)) if plane == "minimap" else (tuple(a), tuple(b))
        row = {"from": a, "to": b, "start_cell": start, "end_cell": end}
        total += 1
        if not all(
            p is not None
            and 0 <= p[0] < nav.shape[1]
            and 0 <= p[1] < nav.shape[0]
            and nav.layers.is_walkable(*p)
            for p in (start, end)
        ):
            invalid += 1
            failed += 1
            row["reason"] = "invalid_endpoint"
        else:
            line = nav.finder.find_path(start, end)
            if not line:
                failed += 1
                row["reason"] = "unreachable"
            else:
                row["path"] = line
                row["crossings"] = sum(
                    not nav.finder._line_of_sight(p, q) for p, q in zip(line, line[1:])
                )
                crossings += row["crossings"]
        details.append(row)
    return {
        "map": nav.version,
        "shape": nav.shape,
        "plane": plane,
        "routes": total,
        "unreachable": failed,
        "invalid_endpoints": invalid,
        "failure_rate": failed / total if total else None,
        "crossings": crossings,
        "complete_searches": nav.finder.complete_searches - before,
        "details": details,
    }
