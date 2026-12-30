from dataclasses import replace
from types import SimpleNamespace

import numpy as np
import pytest

from wzry_ai.detection.vision import Vision, read_icons
from wzry_ai.game_manager.interface import InterfaceReader, classify
from wzry_ai.runtime.layout import Layout, SCREEN
from wzry_ai.runtime.frame_hub import Frame
from wzry_ai.game_manager.state_definitions import GameState
from wzry_ai.config.templates import TEMPLATE_ROI
from wzry_ai.config.heroes.state_configs import HERO_STATE_CONFIGS

layout = Layout(SCREEN, SCREEN)


def test_real_template_ambiguity_and_hall():
    reader = InterfaceReader()
    frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
    assert reader.observe(frame).state == "unknown"

    def paste(name, x=None, y=None):
        box = TEMPLATE_ROI.get(name, {})
        x, y = (x, y) if x is not None else (box["x"] + 10, box["y"] + 10)
        tile = reader.templates[name]
        frame[y : y + tile.shape[0], x : x + tile.shape[1]] = tile[:, :, None]

    paste("game_lobby")
    paste("ranking")
    paste("battle")
    ui = reader.observe(frame)
    assert ui.state == "hall" and "battle" in ui.hits
    paste("close1", 1450, 250)
    assert reader.observe(frame).blocked
    frame.fill(0)
    paste("match_confirm", 800, 820)
    assert reader.observe(frame).state == "unknown"
    paste("select_hero")
    ui = reader.observe(frame)
    assert ui.state == "hero_select" and "hero_confirm" in ui.hits
    assert "match_confirm" not in ui.hits
    assert len(reader.coverage()) == len(GameState) == 28


def test_classification_blocks_false_detections():
    assert classify({"battle": (0.99, (40, 40))}).state == "unknown"
    assert classify({"select_hero": (0.87, (40, 40))}).state == "unknown"
    assert classify({"start_game": (0.98, (40, 40))}).blocked
    assert classify({"rest": (0.98, (40, 40))}).blocked
    assert (
        classify({"ai_mode": (0.89, (10, 10)), "wangzhe_canyon": (0.96, (1, 1))}).state
        == "battle_5v5_type"
    )


class Detector:
    def __init__(self, *boxes):
        self.boxes = boxes
        self.calls = 0

    def predict(self, source, **kwargs):
        self.calls += 1
        b = SimpleNamespace(data=np.array(self.boxes))
        return [SimpleNamespace(boxes=b)]


def fake_detectors():
    from wzry_ai.resources.catalog import catalog

    return {
        "minimap": Detector(
            [100, 100, 120, 120, 0.99, catalog()["yao"].class_id("self")],
            [110, 160, 130, 180, 0.83, catalog()["liubei"].class_id("ally")],
            [30, 20, 50, 50, 0.5, 10],
        ),
        "health": Detector([300, 300, 360, 308, 0.99, 0], [410, 300, 465, 310, 0.93, 2]),
        "events": Detector([400, 220, 440, 280, 0.96, 7], [100, 10, 140, 100, 0.99, 1]),
    }


def test_inference_clock_resize_missing_and_events():
    detectors = fake_detectors()
    view = Vision(detectors=detectors, events=True)
    image = np.zeros((1080, 1920, 3), dtype=np.uint8)
    image[507:517, 900:990] = (0, 255, 0)
    f = Frame(1, 0.01, image)
    obs = view.observe(f, layout)
    assert obs.ui.state == "in_game"
    assert len(obs.minimap) == 2 and obs.minimap[0].key == "yao"
    assert len(obs.bars) == 2 and obs.bars[0].hp == 50 and obs.bars[1].hp is None
    assert obs.bars[0].box[0] == 900
    assert obs.events[0].name == "tower_attack" and obs.events[0].owner == "unknown"
    assert len(obs.events) == 1
    assert image.sum() == 255 * 10 * 90
    assert view.observe(replace(f, number=2, at=0.05), layout).status["events"] == "skipped"
    assert detectors["events"].calls == 1
    view.observe(replace(f, number=3, at=0.61), layout)
    assert detectors["events"].calls == 2
    assert set(obs.timing_ms) >= {"minimap", "health", "events", "ui", "icons"}


def test_optional_failure_and_reconnect():
    detectors = fake_detectors()

    def broken(*args, **kw):
        raise RuntimeError("test failure")

    detectors["events"].predict = broken
    view = Vision(detectors=detectors, events=True)
    f = Frame(1, 1, np.zeros((1080, 1920, 3), dtype=np.uint8))
    result = view.observe(f, layout)
    assert result.status["events"] == "error" and result.minimap
    assert Vision(detectors=detectors).observe(f, layout).status["events"] == "disabled"
    assert view.observe(replace(f, at=0, generation=2), layout).status["events"] == "error"
    with pytest.raises(ValueError):
        view.observe(f, Layout((320, 240), SCREEN))


@pytest.mark.parametrize(
    "name,key,state,want",
    [
        ("瑶", "yao", "附身", "attached"),
        ("瑶", "yao", "鹿灵", "deer"),
        ("明世隐", "mingshiyin", "链接队友", "ally"),
        ("蔡文姬", "caiwenji", "冷却中", "cooldown"),
    ],
)
def test_icons(name, key, state, want):
    frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
    config = next(iter(HERO_STATE_CONFIGS[name]["states"].values()))
    x, y, w, h = config["region"]
    assert read_icons(frame, layout, key)["q"] == "unknown"
    frame[y : y + h, x : x + w] = config["colors"][state]["bgr"]
    result = read_icons(frame, layout, key)
    assert result[{"瑶": "form", "蔡文姬": "r", "明世隐": "link"}[name]] == want


@pytest.mark.practice("P3")
def test_bar_unknown_empty_mana_and_eighteen_pixel_red():
    from wzry_ai.detection.model2_detector import blue_health_bar, red_health_bar

    hsv = np.zeros((28, 160, 3), np.uint8)

    def hp(color):
        return color.calculate_health_percentage(hsv, 160, missing=None)

    assert hp(red_health_bar) is None
    hsv[2:20, :] = (179, 200, 205)
    assert hp(red_health_bar) == 100
    hsv[:] = 0
    hsv[22:, :] = (100, 170, 220)
    assert hp(blue_health_bar) is None
    hsv[1:13, :64] = (100, 170, 220)
    assert hp(blue_health_bar) == 40
    hsv[1:13, :] = 0
    hsv[2:16, 60:] = (7, 160, 180)
    assert hp(red_health_bar) is None


def test_diagnostic_threshold_does_not_change_live_detector():
    from wzry_ai.detection.vision import _boxes
    from wzry_ai.config.model_manifest import MODELS
    from wzry_ai.resources.benchmark import benchmark

    seen = []

    class Detector:
        def predict(self, **kwargs):
            seen.append(kwargs["conf"])
            data = np.array([[5.0, 10.0, 20.0, 30.0, 0.70, 7.0]])
            return [SimpleNamespace(boxes=SimpleNamespace(data=data))]

    detector = Detector()
    screen = np.zeros((380, 360, 3), np.uint8)
    assert not list(_boxes(detector, "minimap", screen))
    assert list(_boxes(detector, "minimap", screen, confidence=0.6)) == [(7, 0.7, (5, 10, 20, 30))]
    assert not list(_boxes(detector, "minimap", screen))
    assert seen == [0.8, 0.6, 0.8] and MODELS["minimap"].threshold == 0.8
    for invalid in (0, -1, 1.01, float("nan"), float("inf")):
        with pytest.raises(ValueError, match="阈值"):
            benchmark("does-not-exist", confidence=invalid)


def test_fast_battle_scan_keeps_confirmations_blockers_and_settlement(monkeypatch):
    from wzry_ai.game_manager.interface import BLOCKERS

    reader = InterfaceReader()
    image = np.zeros((1080, 1920, 3), dtype=np.uint8)
    calls = []
    target = "match_confirm"

    def match(name, *_):
        calls.append(name)
        return (1.0, (500, 500)) if name == target else None

    monkeypatch.setattr(reader, "_match", match)
    for target in (
        "match_confirm",
        "close1",
        "rest",
        "victory",
        "defeat",
        "continue",
        "ranking_confirm",
    ):
        reader.previous = "in_game"
        before = reader.observe(image)
        reader.previous = "in_game"
        calls.clear()
        assert reader.observe(image, battle_only=True) == before
        assert set(BLOCKERS).intersection(reader.templates) <= set(calls)
        assert "ai_quick" not in calls
    assert "match_confirm" in calls


def test_battle_reader_uses_full_scan_again_at_one_second(monkeypatch):
    view = Vision(detectors=fake_detectors(), events=False)
    image = np.zeros((1080, 1920, 3), dtype=np.uint8)
    flags = []
    observe = view.reader.observe

    def scan(image, *, battle_only=False):
        flags.append(battle_only)
        return observe(image, battle_only=battle_only)

    monkeypatch.setattr(view.reader, "observe", scan)
    for n in range(5):
        assert view.observe(Frame(n + 1, n / 4, image), layout).ui.state == "in_game"
    assert flags == [False, True, True, True, False]
    assert view.observe(Frame(1, 0, image, generation=2), layout).ui.state == "in_game"
    assert flags[-1] is False
