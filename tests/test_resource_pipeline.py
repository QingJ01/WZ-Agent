"""Regression coverage for selected archive imports, dataset isolation and navigation."""

import hashlib
import io
import json
from zipfile import ZipFile

import numpy as np
from PIL import Image
import pytest

from wzry_ai.resources.catalog import catalog, collect, resolve
from wzry_ai.resources.dataset import generate
from wzry_ai.resources.maps import (
    Anchors,
    NavigationMap,
    build_map,
    compare_grids,
    grid_from,
    route_report,
)
from wzry_ai.detection.map_preprocessor import MapLayers


def image(color):
    stream = io.BytesIO()
    Image.new("RGB", (48, 48), color).save(stream, format="PNG")
    return stream.getvalue()


def test_registry():
    assert len(catalog()) == 129
    ids = [h.class_id(team) for team in ("enemy", "ally", "self") for h in catalog().values()]
    assert ids == list(range(387))
    for h in catalog().values():
        assert resolve(h.display) == h.key
    assert resolve("曜") == "dongfangyao" and resolve("瑶") == "yao"
    assert resolve("53") is None and resolve("105") is None
    assert resolve("梦奇") == "mengqi" and resolve("蒙犽") == "mengya"


def test_review(tmp_path):
    data = image("red")
    sha = hashlib.sha256(data).hexdigest()
    path = tmp_path / "assets.zip"
    with ZipFile(path, "w") as f:
        f.writestr("portraits/105.jpg", data)
        f.writestr("../yao.jpg", data)
        f.writestr("also.exe", b"fake")
    index = {
        "proposed_legacy_matches": [
            dict(old_key="105", portrait_sha256=sha, new_key="lianpo", review="name_conflict")
        ]
    }
    result = collect([path], legacy_index=index)
    assert result.report["statuses"] == {"name_conflict": 1} and not result.portraits
    assert set(collect([path], reviews={sha: "lianpo"}).portraits) == {"lianpo"}
    with pytest.raises(ValueError):
        collect([path], reviews={sha: "unknown"})


def test_generation(tmp_path):
    with ZipFile(tmp_path / "inputs.zip", "w") as f:
        for n, key in enumerate(("yao", "caiwenji", "mingshiyin", "houyi")):
            f.writestr(f"{key}.jpg", image((n, 255, 20)))
            f.writestr(f"backgrounds/{n}.png", image((50, n, 60)))
    assets = collect([tmp_path / "inputs.zip"])
    a = generate(assets, tmp_path / "a", count=40, seed=502)
    b = generate(assets, tmp_path / "b", count=40, seed=502)
    assert a == b
    owners = {}
    assert set(a["partitions"]) == {"train", "val", "test"}
    assert {r["recipe"] for r in a["records"]} == {"crowded", "normal", "partial", "edge", "empty"}
    for r in a["records"]:
        for sha in [r["background"], *(x["portrait"] for x in r["objects"])]:
            assert owners.setdefault(sha, r["split"]) == r["split"]
        for item in r["objects"]:
            x, y, u, v = item["box"]
            assert 0 <= x < u <= 384 and 0 <= y < v <= 384
    while len(assets.backgrounds) > 2:
        assets.backgrounds.popitem()
    assert generate(assets, tmp_path / "c", count=6)["partitions"] == ["train"]


def sample():
    grid = np.zeros((24, 32), dtype=np.uint8)
    grid[:, 14] = 1
    grid[17:23, 14] = 0
    return grid


def test_map_legacy(tmp_path):
    g = sample()
    p = tmp_path / "x.zip"
    with ZipFile(p, "w") as archive:
        archive.writestr(
            "data/map_grid.txt",
            "\n".join(f"  {n + 1}→" + " ".join(map(str, row)) for n, row in enumerate(g)),
        )
    assert np.array_equal(g, grid_from(p))
    assert compare_grids(g, np.kron(g, np.ones((3, 3), dtype=np.uint8)))["different"] == 0
    with pytest.raises(ValueError):
        grid_from(np.zeros_like(g))
    with pytest.raises(ValueError):
        grid_from(g * 2)
    with pytest.raises(ValueError):
        grid_from(np.ones_like(g))


def test_map_polygon(tmp_path):
    p = tmp_path / "map_annotations.json"
    raw = {
        "image_size": {"width": 100, "height": 80},
        "grid_size": 5,
        "obstacle_polygons": [[[20, 20], [40, 20], [30, 40]]],
        "auto_walkable": True,
    }
    p.write_text(json.dumps(raw))
    with pytest.raises(ValueError, match="可玩"):
        grid_from(p)
    raw["walkable_polygons"] = [[[10, 10], [90, 10], [90, 70], [10, 70]]]
    p.write_text(json.dumps(raw))
    grid = grid_from(p)
    assert grid.shape == (16, 20) and grid[0, 0] and not grid[10, 5] and grid[5, 6]


@pytest.mark.parametrize("orientation", [0, 90, 180, 270])
def test_transform(orientation):
    a = Anchors((10, 20, 348, 350), orientation)
    pos = (105, 140)
    assert a.to_map(a.to_grid(pos, (210, 210)), (210, 210)) == pytest.approx(pos, abs=1)
    assert a.to_grid((5, 140), (210, 210)) is None


@pytest.mark.practice("P6")
def test_map_rebuild_and_revision(tmp_path):
    a, b, c = [tmp_path / n for n in "abc"]
    g = sample()
    first = build_map(g, a, radius=1)
    assert first == build_map(g, b, radius=1)
    g[5, 5] = 1
    other = build_map(g, c, radius=1)
    assert first["id"] != other["id"]
    with pytest.raises(ValueError):
        NavigationMap.load(a, expected=other["id"])
    (a / "inflated.npy").write_bytes((c / "inflated.npy").read_bytes())
    with pytest.raises(ValueError, match="inflated"):
        NavigationMap.load(a)


def test_safe_navigation():
    nav = NavigationMap.from_grid(sample(), radius=0)
    paths = [((13, 5), (15, 5)), ((12, 5), (15, 5)), ((13, 4), (15, 3)), ((0, 1), (1, 2))]
    for a, b in paths:
        line = nav.finder.find_path(a, b)
        assert line and line[0] == a and line[-1] == b
        assert all(nav.finder._line_of_sight(x, y) for x, y in zip(line, line[1:]))
    assert route_report(nav, paths)["crossings"] == 0
    g = sample()
    g[:, 14] = 1
    nav = NavigationMap.from_grid(g, radius=0)
    assert nav.finder.find_path((13, 5), (15, 5)) is None
    g[1, 0] = g[0, 1] = 1
    finder = NavigationMap.from_grid(g, radius=0).finder
    assert not finder._line_of_sight((0, 0), (1, 1))
    assert finder.find_path((0, 0), (1, 1)) is None


def test_builtin_or_missing_map(tmp_path, monkeypatch):
    nav = NavigationMap.load()
    assert nav.layers.binary_grid.shape == (210, 210)
    monkeypatch.setattr("wzry_ai.utils.resource_resolver.resolve_data_path", lambda p: tmp_path / p)
    with pytest.raises(FileNotFoundError):
        MapLayers()._load()


def test_match_before_classification_duplicate_and_miss():
    from wzry_ai.resources.benchmark import score, summary

    truth = [
        {"class_id": 1, "box": [10, 20, 20, 30]},
        {"class_id": 0, "box": [20, 5, 30, 15]},
        {"class_id": 129, "box": [40, 50, 60, 70]},
    ]
    predictions = [
        (130, 0.92, (10, 20, 20, 30)),
        (1, 0.95, (11, 20, 21, 30)),
        (5, 0.96, (20, 5, 30, 15)),
    ]
    r = summary(score(truth, predictions))
    assert (r["matched"], r["extra"], r["missed"]) == (2, 1, 1)
    assert (r["wrong_team"], r["wrong_hero"], r["correct"]) == (1, 1, 0)
    assert r["mean_center_error_px"] == 0
    assert summary(score([], []))["precision"] is None
    assert summary(score(truth, []))["recall"] == 0


def test_portrait_review_is_bound_to_one_image_and_protects_unrelated_json(tmp_path):
    from wzry_ai.resources.catalog import review_asset

    path = tmp_path / "101.jpg"
    path.write_bytes(image("red"))
    dest = tmp_path / "portrait.json"
    pending = collect([path]).pending
    assert len(pending) == 1
    sha = next(iter(pending))
    assert review_asset(dest, sha, "瑶") == "yao"
    assert collect([path], reviews=json.loads(dest.read_text())).portraits.keys() == {"yao"}
    path.write_bytes(image("blue"))
    assert not collect([path], reviews=json.loads(dest.read_text())).portraits
    review_asset(dest, sha, None)
    assert json.loads(dest.read_text()) == {sha: None}
    dest.write_text('{"version":1}')
    with pytest.raises(ValueError):
        review_asset(dest, sha, "yao")
    assert dest.read_text() == '{"version":1}'


def _wall_intersections(grid, p, q):
    """Independent closed-square intersection check, including corner grazes."""
    x0, y0 = np.minimum(p, q)
    x1, y1 = np.maximum(p, q)
    ys, xs = np.nonzero(grid[y0 : y1 + 1, x0 : x1 + 1])
    enter = np.zeros(len(xs))
    leave = np.ones(len(xs))
    for a, b, centers in ((p[0], q[0], xs + x0), (p[1], q[1], ys + y0)):
        if a == b:
            continue  # all cells in this slice share that coordinate
        lo = (centers - 0.5 - a) / (b - a)
        hi = (centers + 0.5 - a) / (b - a)
        enter = np.maximum(enter, np.minimum(lo, hi))
        leave = np.minimum(leave, np.maximum(lo, hi))
    return int(np.sum(enter <= leave + 1.0e-10))


def check_route_geometry(nav, report):
    segments = intersections = 0
    for row in report["details"]:
        line = row["path"]
        assert tuple(line[0]) == tuple(row["start_cell"])
        assert tuple(line[-1]) == tuple(row["end_cell"])
        for p, q in zip(line, line[1:]):
            segments += 1
            intersections += _wall_intersections(nav.layers.inflated_map, p, q)
    return segments, intersections


def test_routes_at_common_minimap_anchors_and_wall_intersection():
    from pathlib import Path

    cases = json.loads((Path(__file__).parent / "fixtures" / "route_cases.json").read_text())
    assert _wall_intersections(np.array([[0, 1], [0, 0]]), (0, 0), (1, 1)) == 1
    assert _wall_intersections(np.array([[0, 1], [0, 0]]), (0, 0), (0, 1)) == 0
    nav = NavigationMap.load()
    summary = route_report(nav, cases, plane="minimap")
    assert summary["routes"] == 24 and not summary["unreachable"]
    segments, intersections = check_route_geometry(nav, summary)
    assert segments >= 24 and not intersections
    bad = route_report(nav, [[[-1, 0], [10, 10]]], plane="minimap")
    assert bad["unreachable"] == bad["invalid_endpoints"] == 1
    with pytest.raises(ValueError):
        route_report(nav, [[[0, 0], [2, -0.2]]])


def test_axial_search_if_local_planner_exhausted(monkeypatch):
    grid = np.zeros((40, 40), dtype=np.uint8)
    grid[2:, 17] = 1
    nav = NavigationMap.from_grid(grid, radius=0)
    monkeypatch.setattr(nav.finder, "_skeleton_route", lambda a, b: None)
    monkeypatch.setattr("wzry_ai.detection.pathfinding_optimized.PATHFINDING_MAX_ITERATIONS", 1)
    report = route_report(nav, [((6, 35), (37, 35))])
    assert report["complete_searches"] == 1 and not report["unreachable"]
    assert check_route_geometry(nav, report)[1] == 0
    nav.finder.find_path((6, 35), (37, 35))
    assert nav.finder.complete_searches == 1


def test_runtime_all_hero_keys_match_the_387_labels():
    from wzry_ai.config.heroes.mapping import HERO_NAME_MAP, get_hero_chinese

    assert get_hero_chinese("zhouyu_blue") == "周瑜"
    for hero in catalog().values():
        assert HERO_NAME_MAP[hero.display] == hero.key
        for suffix in ("", "_red", "_blue", "_green"):
            assert get_hero_chinese(hero.key + suffix) == hero.display
    assert HERO_NAME_MAP["赢政"] == HERO_NAME_MAP["嬴政"]
    assert HERO_NAME_MAP["玄策"] == HERO_NAME_MAP["百里玄策"]
