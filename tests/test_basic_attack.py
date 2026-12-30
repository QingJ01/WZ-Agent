"""Phone sword detection, movement and send-time checks for Yao."""

from dataclasses import replace
import json
import os
from pathlib import Path
from struct import unpack
from types import SimpleNamespace

import cv2
import numpy as np
import pytest

from tests.test_action_writer import writer
from tests.test_camera_support import crowd, phone, start
from tests.test_episode_engine import D, Engine, actions, board, sent
from wzry_ai.control.aim import verified
from wzry_ai.control.dispatch import SessionTransport
from wzry_ai.detection.phone import TrainingHUD
from wzry_ai.detection.vision import Vision, read_icons
from wzry_ai.runtime.contracts import Interface, MapCue, Observation, Receipt
from wzry_ai.runtime.frame_hub import Frame
from wzry_ai.runtime.layout import Layout

PHONE = Layout.load(
    Path(__file__).resolve().parents[1] / "data/layouts/phone-2400x1080-scrcpy-v2.json"
)
ENEMY = D("enemy", 1191, 390, hp=58)
ALLY = D("ally", 888, 400, hp=78)
AA = "basic_attack"


def duel(n, **changes):
    options = dict(
        bars=(ENEMY, ALLY),
        mini=(D("ally", 120, 241, "houyi"),),
        q="cooldown",
        e="cooldown",
        attack="ready",
    )
    return phone(n, **{**options, **changes})


def test_calibrated_sword_needs_blade_hilt_and_dark_flanks():
    frame = np.zeros((1080, 1920, 3), np.uint8)
    x, y = PHONE.taps["space"]
    tile = frame[y - 65 : y + 50, x - 75 : x + 45]
    blue = (164, 124, 60)
    tile[15:31, 22:38] = tile[36:50, 44:58] = blue
    assert read_icons(frame, PHONE, "yao")["attack"] == "unknown"
    tile[72:86, 71:85] = blue
    assert read_icons(frame, PHONE, "yao")["attack"] == "ready"
    assert read_icons(frame // 2, PHONE, "yao")["attack"] == "unknown"
    tile[:] = blue
    assert read_icons(frame, PHONE, "yao")["attack"] == "unknown"


def test_phone_sword_before_and_during_second_skill():
    directory = os.environ.get("WZRY_PHONE_CAPTURE_005645")
    if not directory:
        pytest.skip("optional solo match screenshots")
    for n in (925, 926, 948, 950, 972, 995, 1017, 1092):
        image = cv2.imread(str(Path(directory) / f"game-{n:06}.jpg"))
        frame = PHONE.normalize(cv2.resize(image, PHONE.video))
        assert read_icons(frame, PHONE, "yao")["attack"] == (
            "ready" if n < 972 else "unknown"
        )


def test_phone_cover_after_portrait_overlap_with_stub_writer(monkeypatch):
    """Real bar coordinates and crops. Only the test double returns new receipts."""
    directory = os.environ.get("WZRY_PHONE_CAPTURE_021843")
    if not directory:
        pytest.skip("optional solo match HUD and minimap crops")
    folder = Path(directory)
    roster = json.loads((folder / "run.json").read_text())["roster"].split(",")
    hud = TrainingHUD(roster)
    # The recorded detections already include the roster pass.
    hud.locate = lambda im, boxes, bars, at: boxes
    reader = SimpleNamespace(fingerprint="test", previous="unknown", observe=lambda _: Interface())
    vision = Vision(detectors={}, training_hud=hud, reader=reader, ui_hz=30)
    vision._detect = lambda role, im: source.minimap if role == "minimap" else source.bars
    engine = Engine(nav=board(), practice=True, aim=bool(PHONE.aim_radius))
    log, dispatch = writer()
    dispatch.layout = PHONE
    log.backend = "scrcpy"
    monkeypatch.setattr("wzry_ai.control.dispatch.monotonic", lambda: now)
    monkeypatch.setattr("wzry_ai.control.permissions.monotonic", lambda: now)
    events = []
    try:
        with (folder / "match.jsonl").open() as trace:
            for record in map(json.loads, trace):
                if "observation" not in record:
                    continue
                source = Observation.from_dict(record["observation"])
                f = source.frame
                if f < 3284:
                    continue
                if f > 3337:
                    break
                image = np.zeros((864, 1920, 3), np.uint8)
                image[:324, 77:402] = cv2.imread(str(folder / f"mapframes/{f:06}.jpg"))
                strip = cv2.imread(str(folder / f"hud/{f:06}.jpg"))
                for key, tile in zip("qerf", np.hsplit(strip, 4)):
                    x, y = map(round, PHONE.to_video(PHONE.taps[key]))
                    image[y-48:y+48, x-64:x+64] = tile
                x, y = map(round, PHONE.to_video(PHONE.taps["space"]))
                image[y-64:y+64, x-84:x+60] = cv2.imread(str(folder / f"sword/{f:06}.png"))
                obs = vision.observe(Frame(f, source.at, image, source.generation), PHONE)
                now = obs.at + .11
                decision = engine.step(obs)
                receipts = dispatch.apply(obs, decision)
                engine.feedback(obs, receipts)
                if f in {3292, 3295, 3297, 3300, 3323}:
                    assert not decision.accepted and obs.ui.state == "unknown"
                    assert obs.minimap == source.minimap and not obs.signals
                for receipt in receipts:
                    if receipt.action in {"cast_q", AA, "cast_e"}:
                        assert receipt.outcome == "sent" and "move" in actions(decision)
                        events.append((f, receipt.action))
        assert events == [(3319, "cast_q"), (3326, AA), (3333, "cast_e")]
    finally:
        dispatch.stop()


def test_approaching_enemy_in_reach_strafes_toward_ally_and_rechecks_walls():
    engine = start()
    bars = (D("ally", 1244, 624, hp=35), D("enemy", 1450, 406, hp=50))
    for n, side in ((3, 1), (4, -1)):
        if n == 4:
            engine.context.field.hazards = [SimpleNamespace(point=(124, 248), radius=3)]
        d = engine.step(duel(n, bars=bars, hidden=True))
        assert actions(d) == {"move", AA}
        assert [i.point for i in d.proposed if i.action == "move"] == [(0, side)]
    # With a second opponent, do not keep strafing in place of a retreat.
    d = engine.step(duel(5, bars=(*bars, D("enemy", 1200, 480, hp=90)), hidden=True))
    assert d.world["navigation"] == "camera_retreat" and AA not in actions(d)


@pytest.mark.parametrize("view", ["map", "camera", "switch"])
def test_moving_combo_and_shared_attack_timer(monkeypatch, view):
    log, dispatch = writer()
    monkeypatch.setattr("wzry_ai.control.dispatch.monotonic", lambda: now)
    monkeypatch.setattr("wzry_ai.control.permissions.monotonic", lambda: now)
    engine = Engine(nav=board(), practice=True)
    commands = {}
    try:
        for n in range(1, 13):
            obs = (
                phone(n)
                if n < 3
                else duel(
                    n,
                    hidden=view == "camera" or view == "switch" and n % 2 == 0,
                    q="ready" if n == 3 else "cooldown",
                    e="ready" if n <= 9 else "cooldown",
                    attack="ready" if n <= 7 or n >= 10 else "unknown",
                )
            )
            now = obs.at
            decision = engine.step(obs)
            receipts = dispatch.apply(obs, decision)
            engine.feedback(obs, receipts)
            if n >= 3:
                assert "move" in actions(decision)
                assert all(r.outcome == "sent" for r in receipts)
                commands[n] = actions(decision) - {"move"}
        assert {n: v for n, v in commands.items() if v} == {
            3: {"cast_q"},
            5: {AA},
            7: {"cast_e"},
            10: {AA},
        }
        assert log.calls.count(AA) == 2 and "up" not in log.calls
    finally:
        dispatch.stop()


def test_scrcpy_sword_tap_keeps_joystick_down(monkeypatch):
    calls = []

    def receive(packet):
        kind, action, pointer, x, y, width, height, *_ = unpack(">BBQiiHHHII", packet)
        assert kind == 2 and (width, height) == PHONE.video
        calls.append((x, y, action, pointer))

    client = SimpleNamespace(
        resolution=PHONE.video,
        device=SimpleNamespace(serial="usb"),
        _wzry_use_local_scrcpy_server=True,
        control=object(),
        control_socket=SimpleNamespace(sendall=receive),
    )
    transport = SessionTransport("usb", PHONE, "scrcpy", client=client)
    _, dispatch = writer(transport=transport)
    dispatch.layout = PHONE
    engine = Engine(nav=board(), practice=True)
    monkeypatch.setattr("wzry_ai.control.dispatch.monotonic", lambda: now)
    monkeypatch.setattr("wzry_ai.control.permissions.monotonic", lambda: now)
    try:
        for obs in (phone(1), phone(2), duel(3)):
            obs = replace(obs, layout=PHONE.fingerprint)
            now = obs.at
            decision = engine.step(obs)
            receipts = dispatch.apply(obs, decision)
            engine.feedback(obs, receipts)
        assert actions(decision) == {"move", AA}
        assert [r.outcome for r in receipts] == ["sent", "sent"]
        dispatch.tick(transport.button_due)
        assert calls[-2][:2] == tuple(map(round, PHONE.to_video(PHONE.taps["space"])))
        assert calls[-2][2] == 0 and calls[-1][2] == 1
        assert calls[0][3] != calls[-1][3] == calls[-2][3]
        assert not any(c[2] == 1 and c[3] == calls[0][3] for c in calls)
    finally:
        dispatch.stop()
    assert calls[-1][2:] == (1, calls[0][3])


def test_rejected_tap_does_not_consume_interval_or_starve_e():
    engine = start()
    for n in range(3, 8):
        obs = duel(n, e="ready")
        decision = engine.step(obs)
        assert actions(decision) == {"move", AA if n < 7 else "cast_e"}
        engine.feedback(
            obs,
            tuple(
                Receipt(
                    decision.request_id(j), i.action, "rejected", "expired", i.target
                )
                for j, i in enumerate(decision.accepted)
            ),
        )


def test_repeat_taps_use_configured_delay_and_never_infer_hits_from_dark_button(
    monkeypatch,
):
    engine = start()
    monkeypatch.setitem(engine.context.policy.config["basic_attack"], "interval", 0.75)
    taps = []
    feedback = []
    for n in range(3, 26):
        obs = duel(n, hidden=n % 2 == 0, attack="unknown" if 5 <= n <= 8 else "ready")
        decision = engine.step(obs)
        if AA in actions(decision):
            taps.append(n)
        feedback.extend(
            f["feedback"] for f in decision.world["feedback"] if f["action"] == AA
        )
        sent(engine, decision, obs)
    assert taps == [3, 11, 19]
    assert feedback == ["unconfirmed", "unconfirmed"]


def test_no_tap_during_liftoff_or_immediately_after_second_skill():
    for changes, skill in (
        ({"r": "ready"}, "attach_teammate"),
        ({"e": "ready"}, "cast_e"),
    ):
        engine = start()
        obs = duel(3, attack="unknown", **changes)
        decision = engine.step(obs)
        assert skill in actions(decision)
        sent(engine, decision, obs)
        assert AA not in actions(engine.step(duel(4)))


def test_single_pointer_does_not_replace_steering_with_attack():
    engine = Engine(nav=board(), practice=True, concurrent=False)
    engine.step(phone(1))
    engine.step(phone(2))
    for n in (3, 4):
        decision = engine.step(duel(n, hidden=n == 4))
        assert actions(decision) == {"move"} and AA not in {
            i.action for i in decision.proposed
        }


@pytest.mark.parametrize("hidden", [True, False])
@pytest.mark.parametrize(
    "changes",
    [
        {"attack": "unknown"},
        {"attack": "cooldown"},
        {"form": "deer"},
        {"form": "attached"},
        {"form": "unknown"},
        {"hp": 23},
        {"recall": "casting"},
        {"bars": (ALLY,)},
        {"bars": (replace(ENEMY, x=1600), ALLY)},
        {"bars": (replace(ENEMY, hp=None), ALLY)},
        {"bars": (replace(ENEMY, hp=0), ALLY)},
        {"bars": (replace(ENEMY, confidence=0.85), ALLY)},
        {"bars": (replace(ENEMY, box=(1120, 378, 1262, 401)), ALLY)},
    ],
)
def test_no_attack_without_current_safe_target(hidden, changes):
    decision = start().step(duel(3, hidden=hidden, **changes))
    assert AA not in {i.action for i in decision.proposed}


def test_windup_does_not_delay_e_if_sword_goes_dark_or_enemy_leaves_attack_range():
    for changes in ({"attack": "unknown"}, {"bars": (replace(ENEMY, x=1550), ALLY)}):
        engine = start()
        obs = duel(3, e="ready")
        decision = engine.step(obs)
        assert AA in actions(decision)
        sent(engine, decision, obs)
        assert "cast_e" in actions(engine.step(duel(4, e="ready", **changes)))


def test_minions_allow_transit_but_not_attacks_under_tower():
    engine = start()
    obs = replace(
        duel(3),
        arena_map=engine.nav.version,
        cues=(
            MapCue("tower", "enemy", 125, 241, radius=20),
            MapCue("minion", "ally", 123, 241),
        ),
    )
    decision = engine.step(obs)
    assert decision.world["in_enemy_tower"] and not decision.world["tower_danger"]
    assert AA not in actions(decision)
    assert AA not in actions(engine.step(duel(4, hidden=True)))


def test_protection_and_retreat_win_over_attack():
    decision = start().step(duel(3, r="ready", bars=(ENEMY, replace(ALLY, hp=38))))
    assert "attach_teammate" in actions(decision) and AA not in actions(decision)
    decision = start().step(crowd(3, attack="ready", e="ready", q="cooldown"))
    assert decision.world["navigation"] == "camera_retreat"
    assert "cast_e" in actions(decision) and AA not in actions(decision)


def test_recheck_at_writer_rejects_retargeting_or_stale_evidence():
    obs = duel(3)
    decision = start().step(obs)
    tap = next(i for i in decision.accepted if i.action == AA)
    assert verified(tap, obs, decision, PHONE, "scrcpy")
    for o in (
        replace(obs, bars=(obs.bars[0], ALLY)),
        replace(obs, age_ms={"icons": 350}),
        replace(obs, status={"health": "error"}),
        duel(3, attack="unknown"),
        duel(3, bars=(replace(ENEMY, x=1192), ALLY)),
    ):
        assert not verified(tap, o, decision, PHONE, "scrcpy")
    assert not verified(replace(tap, target="wrong"), obs, decision, PHONE, "scrcpy")
    for update in (
        {"navigation": "retreat_detour"},
        {"navigation": None},
        {"tower_danger": True},
        {"entities": [{"team": "enemy", "id": tap.target, "screen": [[], []]}]},
    ):
        altered = replace(decision, world={**decision.world, **update})
        assert not verified(tap, obs, altered, PHONE, "scrcpy")
