"""Map information must be derived only from the explicitly selected calibration."""

import json
from dataclasses import asdict, replace

import cv2
import numpy as np
import pytest

from wzry_ai.app.operator import preflight
from wzry_ai.detection.arena import ArenaReader
from wzry_ai.detection.vision import Vision
from wzry_ai.replay.redact import redact
from wzry_ai.resources.maps import NavigationMap
from wzry_ai.runtime.contracts import Detection, Event, Observation
from wzry_ai.runtime.frame_hub import Frame
from wzry_ai.runtime.layout import SCREEN, Layout


@pytest.fixture
def profile(tmp_path):
    nav = NavigationMap.load()
    data = {
        "version": 1,
        "map": nav.version,
        "sites": [
            {
                "kind": "tower",
                "team": "enemy",
                "x": 120,
                "y": 100,
                "radius": 26,
                "visible": "alive.png",
                "gone": "gone.png",
            },
            {"kind": "base", "team": "ally", "x": 25, "y": 325},
            {"kind": "camp", "team": "neutral", "x": 125, "y": 235},
        ],
        "markers": [{"kind": "minion", "team": "ally", "template": "mob.png"}],
        "hud": {
            "tower_self": {"roi": [455, 220, 20, 20], "template": "mine.png"},
            "shield_intact": {"roi": [545, 220, 20, 20], "template": "intact.png"},
        },
    }
    rng = np.random.default_rng(83)
    tiles = {
        n: rng.integers(0, 256, size=(12, 12, 3), dtype=np.uint8)
        for n in ("alive", "gone", "mine", "mob", "intact")
    }
    for name, tile in tiles.items():
        (tmp_path / f"{name}.png").write_bytes(cv2.imencode(".png", tile)[1].tobytes())
    path = tmp_path / "profile.json"
    path.write_text(json.dumps(data))
    return path, data, tiles, nav


def test_local_tower_and_hud_evidence(profile):
    path, _data, tiles, nav = profile
    reader = ArenaReader(path, nav)
    assert preflight(arena=path, inspect_vision=False)["arena"] == reader.summary()
    vision = Vision(
        detectors={}, events=True, arena=reader, icon_reader=lambda *_: {"form": "attached"}
    )
    assert str(path.parent) not in json.dumps(vision.resources)
    facts = {
        "events": (Event("tower_attack", 0.97),),
        "health": (Detection("ally", 900, 515),),
        "minimap": (Detection("self", 112, 121, "yao"), Detection("ally", 115, 120, "liubei")),
    }
    vision._detect = lambda role, image: facts[role]
    image = np.zeros((1080, 1920, 3), np.uint8)
    layout = Layout(SCREEN, SCREEN)

    def frame(n):
        return vision.observe(Frame(n, float(n), image), layout)

    obs = frame(1)
    assert obs.events[0].owner == "unknown" and obs.cues[0].state == "unknown"
    assert (
        obs.cues[1].state == "visible"
        and obs.cues[2].state == "unknown"
        and "shield" not in obs.signals
    )
    image[94:106, 114:126] = tiles["alive"]
    image[105:117, 130:142] = tiles["mob"]
    image[220:232, 455:467] = tiles["mine"]
    image[220:232, 545:557] = tiles["intact"]
    obs = frame(2)
    assert obs.cues[0].state == "visible" and obs.events[0].owner == "self"
    assert obs.signals["shield"] == "intact" and obs.cues[-1].kind == "minion"
    assert Observation.from_dict(asdict(obs)) == obs
    assert redact(obs, 1, 1, 0).cues == obs.cues
    assert redact(replace(obs, arena_map="/secret"), 1, 1, 0).arena_map == ""
    image[94:106, 114:126] = tiles["gone"]
    facts["events"] = (Event("tower_attack", 0.94),)
    obs = frame(3)
    assert obs.cues[0].state == "gone" and obs.events[0].owner == "unknown"
    (path.parent / "alive.png").write_bytes((path.parent / "mob.png").read_bytes())
    assert reader.fingerprint != ArenaReader(path, nav).fingerprint


@pytest.mark.parametrize(
    "key,value", [("map", "old"), ("sites", [{}]), ("hud", {"x": {}}), ("markers", ["123"])]
)
def test_bad_calibration(profile, key, value):
    path, data, _, nav = profile
    data[key] = value
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError):
        ArenaReader(path, nav)
    assert not preflight(arena=path, inspect_vision=False)["ok"]


def test_reject_escape_and_bad_cue(profile):
    path, data, _, nav = profile
    data["sites"][0]["visible"] = "../private.png"
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError):
        ArenaReader(path, nav)
    with pytest.raises(ValueError):
        Observation(1, 1, cues=({},))


def test_reference_builder_and_crosswalk(tmp_path, monkeypatch):
    from hashlib import sha256
    from types import SimpleNamespace

    from wzry_ai.resources import arena_builder as builder

    nav = NavigationMap.load()
    raw = cv2.imencode(
        ".png", np.random.default_rng(52).integers(0, 256, (436, 434, 3), dtype=np.uint8)
    )[1].tobytes()
    key = sha256(raw).hexdigest()
    source = SimpleNamespace(backgrounds={key: raw})
    out = tmp_path / "provisional"
    with pytest.raises(ValueError, match="参考地图"):
        builder.build(source, nav, out, radius=24)
    monkeypatch.setattr(builder, "REFERENCE_MAPS", (key,))
    rect = (10, 10, 324, 307)
    report = builder.build(source, nav, out, radius=24, rect=rect)
    assert report["sites"] == report["matched_reference"] == 38
    assert report["without_gone"] == 9 and not report["ally_minion"]
    assert len(preflight(arena=out / "arena.json", inspect_vision=False)["warnings"]) >= 2
    evidence = tmp_path / "evidence"
    evidence.mkdir()
    enhanced = tmp_path / "enhanced"
    with pytest.raises(ValueError):
        builder.build(source, nav, enhanced, radius=24, rect=rect, evidence=evidence)
    data = json.loads((out / "arena.json").read_text())
    rng = np.random.default_rng(99)
    for name in ["ally-minion.png"] + [
        s["visible"].split("/")[-1].replace(".png", "-gone.png")
        for s in data["sites"]
        if s["team"] == "enemy" and s["kind"] == "tower"
    ]:
        cv2.imwrite(str(evidence / name), rng.integers(0, 255, (12, 12, 3), dtype=np.uint8))
    complete = builder.build(source, nav, enhanced, radius=24, rect=rect, evidence=evidence)
    assert complete["ally_minion"] and complete["without_gone"] == 0 and not complete["warnings"]
    assert complete["id"] != report["id"]
    assert report["rect"] == list(rect) and report["calibration_required"]
    assert report["unwalkable_areas"] == [] and not report["release_evidence"]
    cues, _ = ArenaReader(out / "arena.json", nav).observe(
        builder.register_map(raw, nav, rect), None
    )
    assert sum(c.kind == "tower" and c.radius == 24 for c in cues) == 18
    for bad in [
        (1, 2, 3),
        (2, 3, 180, 150),
        (-1, 5, 324, 300),
        (0, 0, 360, 380),
        (None, 2, 324, 320),
    ]:
        with pytest.raises(ValueError):
            builder.register_map(raw, nav, bad)
    with pytest.raises(FileExistsError):
        builder.build(source, nav, out, radius=24)
    with pytest.raises(ValueError):
        builder.build(source, nav, out, radius=0)
    with pytest.raises(ValueError):
        builder.build(source, nav, out, radius=24, roster={}, slots=[])
    with pytest.raises(ValueError):
        builder.register_map(b"", nav)


def test_bad_types_cannot_enable_arena_or_ranker(profile):
    path, data, _, nav = profile
    data["sites"][0]["kind"] = []
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError):
        ArenaReader(path, nav)
    report = preflight(arena=path, follow_model=path, inspect_vision=False)
    assert not report["ok"] and len(report["errors"]) == 2 and report["device_writes"] == 0
    data["sites"][0]["kind"] = "tower"
    path.write_text(json.dumps(data))
    (path.parent / "alive.png").write_bytes(b"")
    with pytest.raises(ValueError):
        ArenaReader(path, nav)


@pytest.fixture
def recall_view(profile):
    from types import SimpleNamespace

    from wzry_ai.runtime.contracts import Interface

    path, data, tiles, nav = profile
    locations = {"casting": (420, "alive"), "finished": (485, "intact"), "cancelled": (520, "gone")}
    data["sites"] = []
    data["markers"] = []
    data["hud"] = {
        f"recall_{result}": {"roi": [x, 405, 20, 20], "template": f"{name}.png"}
        for result, (x, name) in locations.items()
    }
    path.write_text(json.dumps(data))
    vision = Vision(
        detectors={},
        arena=ArenaReader(path, nav),
        icon_reader=lambda *_: {"recall": "ready", "form": "normal", "r": "cooldown"},
        reader=SimpleNamespace(fingerprint="test", observe=lambda _: Interface("in_game", 1.0)),
        ui_hz=30,
    )
    layout = Layout(SCREEN, SCREEN)

    def read(n, *parts, at=None, generation=1, hero="yao"):
        image = np.zeros((1080, 1920, 3), np.uint8)
        for part in parts:
            x, name = locations[part]
            image[405:417, x : x + 12] = tiles[name]
        facts = {
            "minimap": (Detection("self", 112, 121, hero), Detection("ally", 130, 121, "houyi")),
            "health": (
                Detection("self", 920, 500, hp=24 + n % 3),
                Detection("ally", 1262, 500, hp=80),
            ),
        }
        vision._detect = lambda role, _: facts[role]
        frame = Frame(n, at if at is not None else n / 8, image, generation)
        return vision.observe(frame, layout)

    return read


@pytest.mark.parametrize("outcome", ["finished", "cancelled"])
def test_recall_optical_result_requires_a_cast_and_two_unambiguous_frames(recall_view, outcome):
    read = recall_view
    assert read(1, outcome).signals["recall"] == "unknown"
    assert read(2, outcome).signals["recall"] == "unknown"
    assert read(3, "casting").signals["recall"] == "casting"
    assert read(4, "casting", outcome).signals["recall"] == "casting"
    assert read(5, outcome).signals["recall"] == "unknown"
    assert read(6, "finished", "cancelled").signals["recall"] == "unknown"
    assert read(7, outcome).signals["recall"] == "unknown"
    assert read(8).signals["recall"] == "ready"
    assert read(9, outcome).signals["recall"] == "unknown"
    obs = read(10, outcome)
    assert obs.signals["recall"] == outcome
    assert redact(obs, 1, 1, 0).signals["recall"] == outcome
    assert read(11, outcome).signals["recall"] == "unknown"


@pytest.mark.parametrize("change", [{"hero": "caiwenji"}, {"generation": 2}, {"at": 11.0}])
def test_no_recall_credit_after_expiry_or_identity_change(recall_view, change):
    read = recall_view
    assert read(1, "casting").signals["recall"] == "casting"
    assert read(2, "finished").signals["recall"] == "unknown"
    assert read(3, "finished", **change).signals["recall"] == "unknown"
    if "at" in change:
        change["at"] += 0.125
    assert read(4, "finished", **change).signals["recall"] == "unknown"


@pytest.mark.parametrize("outcome", ["finished", "cancelled", "unknown"])
def test_recall_from_video_evidence_through_simulated_writer_and_report(
    tmp_path, recall_view, outcome, monkeypatch
):
    from tests.test_action_writer import Log
    from wzry_ai.battle.engine import Engine
    from wzry_ai.control.dispatch import Dispatcher
    from wzry_ai.control.permissions import Gate, RunOptions
    from wzry_ai.replay.match_report import match_report
    from wzry_ai.replay.trace import Step, TraceWriter

    output = tmp_path / "optical-recall.jsonl"
    engine = Engine(nav=NavigationMap.load(), practice=True)
    log = Log()
    gate = Gate(RunOptions("execute", log.serial, frozenset({"battle"})))
    dispatcher = Dispatcher(gate, log, Layout(SCREEN, SCREEN), 1)
    monkeypatch.setattr("wzry_ai.control.dispatch.monotonic", lambda: now)
    monkeypatch.setattr("wzry_ai.control.permissions.monotonic", lambda: now)
    with TraceWriter(output, {**engine.resources, "synthetic": True}, mode="execute") as trace:
        end = 20 if outcome == "cancelled" else 67
        for n in range(1, end + 1):
            parts = ()
            if 3 <= n < 9:
                parts = ("casting",)
            if n in (end - 1, end):
                parts = ("finished", "cancelled") if outcome == "unknown" else (outcome,)
            o = recall_view(n, *parts)
            now = o.at + 0.04
            d = engine.step(o)
            rs = dispatcher.apply(o, d)
            engine.feedback(o, rs)
            trace.append(Step(o, d, rs))
            if 2 < n < min(66, end):
                assert d.world["battle"] == "recall"
                assert log.calls == ["recall"]
        dispatcher.stop()
    report = match_report(output)
    assert report["synthetic"] and not report["device_writes"]
    counts = report["episodes"][0]["recall"]
    assert counts["sent"] == counts["casting_seen"] == counts[outcome] == 1
    assert counts["finished"] + counts["cancelled"] + counts["unknown"] == 1
    assert not counts["moved_before_8s"]


def test_low_shield_requires_unambiguous_separate_patch(profile):
    path, data, tiles, nav = profile
    data["hud"]["shield_low"] = {"roi": [600, 220, 20, 20], "template": "mob.png"}
    path.write_text(json.dumps(data))
    v = Vision(
        detectors={}, arena=ArenaReader(path, nav), icon_reader=lambda *_: {"form": "attached"}
    )
    v._detect = lambda k, _: (
        (Detection("self", 110, 110, "yao"), Detection("ally", 110, 111, "houyi"))
        if k == "minimap"
        else ()
    )
    image = np.zeros((1080, 1920, 3), np.uint8)
    image[220:232, 600:612] = tiles["mob"]
    obs = v.observe(Frame(1, 0, image), Layout(SCREEN, SCREEN))
    assert obs.signals.get("shield") == "low" and redact(obs, 1, 1, 0).signals["shield"] == "low"
    image[220:232, 545:557] = tiles["intact"]
    assert v.observe(Frame(2, 1, image), Layout(SCREEN, SCREEN)).signals.get("shield") == "unknown"
