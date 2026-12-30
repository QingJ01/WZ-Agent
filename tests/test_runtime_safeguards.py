"""Failure injection at perception, ranking, authorization and shutdown boundaries."""

from __future__ import annotations

from contextvars import copy_context
from dataclasses import replace
from unittest.mock import Mock
import subprocess
import threading
from time import monotonic

import cv2
import numpy as np
import pytest

from tests.test_action_writer import make, writer, skill, move
from tests.test_episode_engine import battle, board
from tests.test_vision_session import layout, fake_detectors
from wzry_ai.app.gui_launcher import RuntimeProcessController
from wzry_ai.battle.engine import Engine
from wzry_ai.control.permissions import Gate, RunOptions, permitted
from wzry_ai.detection.vision import Vision, tether_target, read_icons
from wzry_ai.runtime.contracts import Detection as D, Intent
from wzry_ai.runtime.frame_hub import Frame
from wzry_ai.runtime.layout import Layout, SCREEN


def test_identity_change_immediately_releases_and_locks_the_writer():
    log, w = writer()
    w.apply(*make(move))
    o, d = make(skill, frame=2)
    r = w.apply(replace(o, minimap=(D("self", 110, 100, "caiwenji"),)), d)
    assert r[0].reason == "identity_changed"
    assert log.calls == ["move", "up"] and w.gate.revoked
    engine = Engine(practice=True)
    engine.step(battle(1))
    engine.step(battle(2))
    assert engine.step(battle(3, "caiwenji")).blocked == "identity_changed"
    view = engine.step(battle(4, "caiwenji"))
    assert view.blocked == "identity_changed" and not view.accepted
    assert engine.locked_hero == "yao" and not view.hero
    assert engine.step(battle(5)).hero == "瑶"


def test_expiry_and_forged_intents():
    for i in [
        replace(skill, ttl_ms=30_000),
        replace(skill, source="external"),
        replace(skill, action="cast_r"),
        replace(skill, action="attach_teammate", source="policy"),
    ]:
        log, w = writer()
        assert w.apply(*make(i))[0].reason == "invalid_action"
        assert not log.calls and w.gate.revoked
    log, w = writer()
    assert not all(r.outcome == "sent" for r in w.apply(*make(skill, skill)))
    assert not log.calls


def test_permission_cannot_migrate_with_context_copy():
    gate = Gate(RunOptions("execute", "usb", {"battle"}))
    got = []
    with gate.authorize("battle"):
        inherited = copy_context()
        t = threading.Thread(target=lambda: got.append(inherited.run(permitted, "battle", "usb")))
        t.start()
        t.join()
    assert got == [False]


def test_unauthorized_adb_address():
    from wzry_ai.utils.keyboard_controller import AndroidTouchController

    run = Mock()
    adb = AndroidTouchController(device_serial="usb", command_runner=run, auto_start=False)
    with Gate(RunOptions("execute", "usb", {"battle"})).authorize("battle"):
        with pytest.raises(PermissionError):
            adb._run_command(["adb", "-s", "wrong", "shell", "input", "tap", "20", "20"])
    run.assert_not_called()


@pytest.mark.parametrize("failure", ["inject", "new_target", "changed_ttl", "malformed", "exception"])
def test_policy_can_never_modify_intent_payload(failure):
    class Broken:
        eligible = True
        threshold = 0.8
        active = {"cast_q", "cast_e"}

        def consider(self, key, state, plans, allowed):
            if failure == "exception":
                raise OSError("ignored")
            if failure == "malformed":
                return {}, ()
            payload = Intent("cast_q", "new", 120, source="policy")
            if failure == "new_target":
                payload = replace(plans[0], source="policy", target="wrong")
            elif failure == "changed_ttl":
                payload = replace(plans[0], source="policy", ttl_ms=10)
            return {"action": payload.action, "confidence": 1.0}, (payload, *plans[1:])

    clean = Engine(nav=board())
    with_bad = Engine(nav=board(), policy=Broken())
    for n in (1, 2, 3):
        o = battle(n, enemy=True, signals={"r": "cooldown"})
        baseline = clean.step(o)
        actual = with_bad.step(o)
        assert actual.signature() == baseline.signature()
    assert actual.candidate["rejected"] == "policy_error"


def test_unique_tether_and_unknown_ally():
    frame = np.zeros((1080, 1920, 3), np.uint8)
    bars = (D("self", 800, 400, hp=95), D("ally", 1100, 400, hp=35), D("ally", 800, 650, hp=30))
    assert not tether_target(frame, bars)
    cv2.line(frame, (800, 504), (1100, 504), (30, 65, 245), 4)
    assert tether_target(frame, bars) == "1100,400"
    assert not tether_target(frame, bars, dy=140)
    assert not tether_target(frame, bars[1:])
    assert not tether_target(frame, (bars[0], replace(bars[1], hp=None)))
    cv2.line(frame, (800, 504), (800, 754), (30, 65, 245), 4)
    assert not tether_target(frame, bars)
    frame[:] = (30, 65, 245)
    assert not tether_target(frame, bars)


def test_calibrated_hud_state_and_missing_info():
    frame = np.zeros((1080, 1920, 3), np.uint8)
    layout2 = replace(layout, state_roi=(1200, 600, 25, 25))
    frame[600:625, 1200:1225] = (150, 155, 109)
    assert read_icons(frame, layout2, "yao")["form"] == "attached"
    assert read_icons(frame, layout, "yao")["form"] == "unknown"
    assert read_icons(frame, layout, "yao")["level_1"] == "unknown"
    with pytest.raises(ValueError):
        Layout(SCREEN, SCREEN, tether_dy=9999)


@pytest.mark.practice("M2")
def test_observed_link_association_drives_only_one_teammate():
    from wzry_ai.resources.catalog import catalog
    from tests.test_vision_session import Detector

    models = fake_detectors()
    models["minimap"] = Detector(
        [100, 100, 120, 120, 0.99, catalog()["mingshiyin"].class_id("self")],
        [112, 100, 132, 120, 0.99, catalog()["houyi"].class_id("ally")],
    )
    models["health"] = Detector([300, 300, 360, 308, 0.99, 0], [376, 300, 436, 308, 0.99, 1])

    def icons(*_):
        return {"link": "ally", "r": "ready"}

    view = Vision(detectors=models, icon_reader=icons)
    frame = np.zeros((1080, 1920, 3), np.uint8)
    frame[506:520, 900:1080] = (0, 255, 0)
    frame[506:520, 1128:1180] = (255, 122, 0)
    cv2.line(frame, (990, 617), (1218, 617), (30, 65, 245), 4)
    obs = view.observe(Frame(1, 0.1, frame), layout)
    assert obs.signals.get("link_point") == "1218,513"
    engine = Engine(nav=None)
    engine.step(obs)
    d = engine.step(replace(obs, frame=2, at=0.2))
    assert d.world["linked_id"] == d.world["protect"] and d.world["linked_id"]
    assert any(i.action == "cast_r" for i in d.accepted)
    frame[600:630] = 0
    d = engine.step(view.observe(Frame(3, 0.3, frame), layout))
    assert not d.world["linked_id"] and not any(i.action == "cast_r" for i in d.accepted)


def test_adb_capture_age_includes_encoding(monkeypatch):
    from wzry_ai.app.services import GameServices
    from time import sleep

    service = GameServices("usb")
    before = monotonic()

    def capture():
        sleep(0.06)
        return np.zeros((8, 16, 3), np.uint8)

    monkeypatch.setattr(service, "_capture_adb_screenshot_frame", capture)
    try:
        service._start_adb_screenshot_fallback(service._listener())
        f = service.hub.subscribe().read(1)
        assert f and f.at >= before and monotonic() - f.at >= 0.055
    finally:
        service.cleanup()


@pytest.mark.parametrize("timeouts", [0, 1, 2])
def test_gui_sends_stop_before_escalating(tmp_path, timeouts):
    process = Mock()
    process.poll.return_value = None
    process.wait.side_effect = [subprocess.TimeoutExpired("runtime", 4)] * timeouts + [0]
    ctl = RuntimeProcessController()
    ctl._process = process
    ctl.commands = tmp_path / "session.cmd"
    ctl.stop()
    assert ctl.commands.read_text() == "stop\n"
    assert process.terminate.call_count == int(timeouts >= 1)
    assert process.kill.call_count == int(timeouts >= 2)


@pytest.mark.parametrize("entity,confirmed", [(None, False), ("other", False), ("ally-7", True)])
def test_link_feedback_requires_the_recipient(entity, confirmed):
    from wzry_ai.control.arbiter import Feedback
    from wzry_ai.runtime.contracts import Receipt

    f = Feedback()
    receipt = Receipt("1/1/1/0", "cast_q", "sent", "ok", "ally-7")
    proposal = Intent("cast_q", "link", target="ally-7", expected=("link=ally",))
    f.note(battle(1), receipt, proposal)
    # The same frame and a team-only cue cannot confirm a recipient.
    assert not f.check(battle(1, signals={"link": "ally"}), linked_id=entity)
    result = f.check(battle(3, signals={"link": "ally"}), linked_id=entity)
    if confirmed:
        assert result[0]["feedback"] == "confirmed" and result[0]["actual_target"] == "ally-7"
    else:
        assert not result
        result = f.check(battle(15, signals={"link": "ally"}), linked_id=entity)
        assert result[0]["feedback"] == "unconfirmed" and "actual_target" not in result[0]
