"""The roster is independently supplied, never derived from evaluation labels."""

import json
from hashlib import sha256
from types import SimpleNamespace

import cv2
import numpy as np
import pytest

from wzry_ai.detection.arena import ArenaReader
from wzry_ai.detection.portraits import PortraitReader
from wzry_ai.resources.catalog import catalog
from wzry_ai.resources.maps import NavigationMap
from wzry_ai.resources.portrait_benchmark import evaluate
from wzry_ai.runtime.contracts import Detection, Interface

names = ["yao", "new_portrait", *list(catalog())[:8]]
lineup = {"self": names[:1], "ally": names[1:5], "enemy": names[5:10]}
ui = Interface("in_game", 0.99)


def portrait(n):
    rng = np.random.default_rng(n + 10)
    return cv2.resize(
        rng.integers(15, 230, (10, 10, 3), np.uint8), (48, 48), interpolation=cv2.INTER_LINEAR
    )


def put(frame, icon, team, center):
    x, y = center
    size = 32
    patch = frame[y - 16 : y + 16, x - 16 : x + 16]
    mask = np.zeros((size, size), np.uint8)
    cv2.circle(mask, (16, 16), 16, 255, -1)
    tile = cv2.resize(icon, (size, size))
    patch[mask != 0] = tile[mask != 0]
    cv2.circle(
        patch,
        (16, 16),
        15,
        {"self": (98, 200, 93), "ally": (255, 196, 123), "enemy": (73, 73, 255)}[team],
        2,
    )


def reader(*, loading=False, mode="roster", duplicate=False):
    library = {name: str(i) for i, name in enumerate(names)}
    if duplicate:
        library[names[2]] = "1"
    kwargs = {"library": library, "mode": mode}
    if loading:
        kwargs["slots"] = [
            {"team": t, "roi": [j * 60, 30, 48, 48]}
            for j, t in enumerate(["self"] + ["ally"] * 4 + ["enemy"] * 5)
        ]
    else:
        kwargs["roster"] = lineup
    return PortraitReader(kwargs, lambda n, _: portrait(int(n)))


def sample():
    img = np.zeros((380, 360, 3), np.uint8)
    put(img, portrait(0), "self", (100, 115))
    put(img, portrait(1), "ally", (165, 190))
    put(img, portrait(6), "enemy", (215, 255))
    return img


def test_independent_ring_roster_and_abstentions():
    img = sample()
    assert names[1] not in catalog()

    def predict(img):
        return {d.team: d.key for d in reader().observe(img, None, ui, ())}

    assert predict(img) == {"self": "yao", "ally": names[1], "enemy": names[6]}
    put(img, portrait(11), "ally", (165, 190))
    assert "ally" not in predict(img)
    put(img, portrait(1), "enemy", (165, 190))
    assert "ally" not in predict(img)
    img[:, 100:150] = 0
    assert "self" not in predict(img)
    assert not reader().observe(np.zeros_like(img), None, ui, ())
    assert not any(d.team == "ally" for d in reader(duplicate=True).observe(sample(), None, ui, ()))


def test_loading_ten_slot_confirmation_cleared_each_match():
    r = reader(loading=True)
    loading = Interface("game_loading_vs", 0.98)
    image = np.zeros((1080, 1920, 3), np.uint8)
    for j in range(10):
        image[30:78, 60 * j : 60 * j + 48] = portrait(j)
    r.observe(sample(), image, loading, ())
    assert r.roster is None
    r.observe(sample(), image, loading, ())
    assert r.roster == lineup and len(r.observe(sample(), image, ui, ())) == 3
    r.observe(sample(), image, Interface("game_end"), ())
    assert r.roster is None
    image[30:78, :48] = 0
    for _ in range(3):
        r.observe(sample(), image, loading, ())
    assert not r.roster and not r.observe(sample(), image, ui, ())


def test_profile_io_and_supplement_no_self_or_replacement(tmp_path):
    nav = NavigationMap.load()
    profile = {"version": 1, "map": nav.version, "portraits": {"library": {}, "roster": lineup}}
    for j, key in enumerate(names):
        source = tmp_path / f"{key}.png"
        source.write_bytes(cv2.imencode(".png", portrait(j))[1].tobytes())
        profile["portraits"]["library"][key] = source.name
    path = tmp_path / "gallery.json"
    path.write_text(json.dumps(profile))
    viewer = ArenaReader(path, nav)
    known = Detection("ally", 166, 191, "known")
    result = viewer.portraits.observe(sample(), None, ui, (known,))
    assert result[0] == known and [d.team for d in result] == ["ally", "enemy"]
    profile["portraits"]["roster"] = {"self": ["yao"]}
    path.write_text(json.dumps(profile))
    with pytest.raises(ValueError):
        ArenaReader(path, nav)


def test_partitioned_reader_diagnostics_without_torch():
    def raw(im):
        return cv2.imencode(".png", im)[1].tobytes()

    data = {}
    for j, key in enumerate(list(catalog())[:23]):
        b = raw(portrait(j))
        data[key] = [(sha256(b).hexdigest(), b)]
    a = SimpleNamespace(
        portraits=data, rings={}, backgrounds={"a": raw(np.zeros((380, 360, 3), np.uint8))}
    )
    report = evaluate(a, games=4, baseline=False)
    groups = {
        p: {
            k
            for row in report["matches"]
            if row["partition"] == p
            for group in row["roster"].values()
            for k in group
        }
        for p in ("validation", "test")
    }
    assert not groups["validation"] & groups["test"]
    assert report["synthetic"] and not report["release_evidence"]
    assert report["scores"]["test"]["total"]["roster"]["images"] == 14
    assert report["scores"]["test"]["visible"]["roster"]["correct"] > 0
