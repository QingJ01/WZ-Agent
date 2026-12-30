"""Calibration checks and read-only assertions against the local solo training capture."""

from pathlib import Path
import os
import subprocess
import sys

import pytest

from wzry_ai.battle.engine import Engine
from wzry_ai.control.permissions import Gate, RunOptions
from wzry_ai.detection.fusion import Entity
from wzry_ai.device.practice_guard import PracticeGuard
from wzry_ai.movement.field import Field
from wzry_ai.movement.navigation import Navigator
from wzry_ai.replay.player import engine_for
from wzry_ai.replay.trace import read_trace
from wzry_ai.resources.maps import NavigationMap
from wzry_ai.runtime.contracts import Decision, Observation
from wzry_ai.runtime.layout import Layout


ROOT = Path(__file__).resolve().parents[1]
LAYOUT = ROOT / "data/layouts/phone-2400x1080-scrcpy.json"


@pytest.fixture(scope="module")
def phone_map(tmp_path_factory):
    dest = tmp_path_factory.mktemp("phone") / "map"
    subprocess.run(
        [sys.executable, str(ROOT / "scripts/build_phone_map.py"), str(dest)], check=True
    )
    return NavigationMap.load(dest)


def test_phone_calibration(phone_map):
    layout = Layout.load(LAYOUT)
    assert layout.video == (1920, 864) and layout.touch == (2400, 1080)
    assert tuple(map(round, layout.to_video(layout.joystick[:2]))) == (285, 685)
    assert tuple(map(round, layout.to_video(layout.taps["1"]))) == (1345, 667)
    assert phone_map.layers.binary_grid[175, 57]
    assert phone_map.layers.is_walkable(*phone_map.cell((150, 197)))
    assert Engine(nav=phone_map, practice=True, rally=(150, 197)).rally == (150, 197)
    with pytest.raises(ValueError):
        Engine(nav=phone_map, practice=False, rally=(150, 197))
    with pytest.raises(ValueError):
        Engine(nav=phone_map, practice=True, rally=tuple(map(round, phone_map.pixel((57, 175)))))


@pytest.mark.parametrize(
    "point,hp,expected",
    [
        # Recorded at spawn and outside the middle high-ground tower.
        ((33, 325.5), 100, "clear_margin"),
        ((106, 265.5), 83, "clear_margin"),
        ((106, 265), 86.944, "clear_margin"),
        ((106, 265.5), 87.999, "clear_margin"),
        ((88.5, 275.5), None, "rally_blocked"),
        ((67.5, 227.5), 94, "rally_blocked"),  # Raw obstacle in this map.
    ],
)
def test_recorded_phone_margin_geometry(phone_map, point, hp, expected):
    layout = Layout.load(LAYOUT)
    scale = (1920 / layout.view[0], 1080 / layout.view[1])
    field = Field(phone_map, scale)
    nav = Navigator(phone_map, scale, {"follow_distance": 0})
    me = Entity("s1", "yao", "self", point, (969, 407), hp, 0.94, "both")
    result = nav.rendezvous(me, (150, 197), 0, field, ())
    assert result.reason == expected
    if expected == "rally_blocked":
        assert result.intent is None
        return
    a, b = (phone_map.cell(p) for p in result.path)
    assert phone_map.layers.is_walkable(*b)
    assert (a[0] == b[0]) != (a[1] == b[1])
    assert phone_map.layers.clearance_map[b[::-1]] > phone_map.layers.clearance_map[a[::-1]]


@pytest.fixture(scope="module")
def capture():
    folder = os.getenv("WZRY_PHONE_CAPTURE_200549")
    if not folder:
        pytest.skip("Requires the private 20:05:49 scrcpy training recording")
    return Path(folder)


def test_actual_phone_end_boundary(capture, phone_map):
    path = capture / "match.jsonl"
    assert engine_for(path, nav=phone_map).rally == (150, 197)
    with pytest.raises(ValueError, match="--map-dir"):
        engine_for(path)
    guard = PracticeGuard("", Gate(RunOptions()))
    records = read_trace(path)
    assert next(records)["resources"]["layout"] == Layout.load(LAYOUT).fingerprint
    first_stop = None
    for n, row in enumerate(records, 1):
        obs = Observation.from_dict(row["observation"])
        decision = Decision(**row["decision"])
        if guard.finish_reason(obs, decision, ("yao",)) and first_stop is None:
            first_stop = obs.frame
    assert (n, first_stop) == (8472, 17794)


def test_actual_phone_skill_patches(capture):
    import cv2
    from wzry_ai.detection.vision import read_icons

    layout = Layout.load(LAYOUT)
    frames = sorted(capture.glob("game-*.jpg"))
    assert len(frames) == 39
    for path in frames:
        frame = int(path.stem.split("-")[1])
        image = cv2.resize(cv2.imread(str(path)), (1920, 1080))
        hud = read_icons(image, layout, "yao")
        if frame in {1095, 2544, 7434, 17184, 17663}:
            assert hud["form"] == "unknown"
        elif frame <= 6694:
            assert hud["form"] == "normal" and hud["r"] != "ready"
            assert "ready" in {hud["q"], hud["e"]}
        elif frame <= 8969:
            assert hud["form"] == "normal"
        else:
            assert hud["form"] == "attached"
