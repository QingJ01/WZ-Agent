"""Last-mile verification with counted device calls, including failed releases."""

from dataclasses import replace
from time import monotonic
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from wzry_ai.control.dispatch import Dispatcher, SessionTransport
from wzry_ai.control.permissions import Gate, RunOptions, permitted
from wzry_ai.control.arbiter import arbitrate
from wzry_ai.runtime.contracts import Observation, Interface, Intent, Decision, Detection
from wzry_ai.runtime.layout import Layout

layout = Layout((1280, 720), (2400, 1080))
move = Intent("move", "follow", 40, point=(1.0, 0.0))
skill = Intent("cast_q", "attack", 50)
buy = Intent("buy_item", "visible", 10, scope="maintenance")


def make(*intents, frame=1, age=0.01, practice=True):
    obs = Observation(
        frame,
        monotonic() - age,
        layout=layout.fingerprint,
        ui=Interface("in_game", 1.0),
        minimap=(Detection("self", 180, 100, "yao"),),
        signals={"buy_item": "ready"} if buy in intents else {},
    )
    d = Decision(
        frame, 1, 1, "瑶", "in_game", {"hero_key": "yao", "practice": practice}, intents, intents
    )
    return obs, d


class Log:
    def __init__(self):
        self.serial = "usb"
        self.calls = []
        self.lost = False
        self.hold = False

    def send(self, i):
        assert permitted(i.scope, self.serial)
        self.calls.append(i.action)
        self.hold |= i.action == "move"
        return True

    def release(self, scope):
        if self.hold and scope == "battle":
            assert permitted(scope, self.serial, release=True)
            assert not permitted(scope, self.serial)
            self.calls.append("up")
            self.hold = False
            return not self.lost
        return True


def writer(mode="execute", scopes=("battle",), transport=None):
    log = transport or Log()
    gate = Gate(RunOptions(mode, "usb", frozenset(scopes if mode == "execute" else ())))
    return log, Dispatcher(gate, log, layout, 1)


@pytest.mark.parametrize("mode", ["observe", "demo", "replay"])
def test_zero_writes(mode):
    log, w = writer(mode)
    assert all(r.outcome == "rejected" for r in w.apply(*make(skill, move)))
    w.stop()
    assert log.calls == []


def test_release_exactly_once_on_expiry_or_stop():
    log, w = writer()
    assert w.apply(*make(move))[0].outcome == "sent"
    assert w.apply(*make(move, frame=2, age=2))[0].reason == "expired"
    assert log.calls == ["move", "up"]
    w.stop()
    assert w.apply(*make(move, frame=3))[0].outcome == "rejected"
    assert log.calls == ["move", "up"]


def test_wrong_device_generation_and_duplicates():
    log, w = writer()
    o, d = make(skill)
    assert w.apply(o, d)[0].outcome == "sent"
    assert w.apply(o, d)[0].reason == "out_of_order"
    assert w.apply(*make(skill, frame=2))[0].reason == "revoked"
    assert log.calls == ["cast_q"]
    log, w = writer()
    assert w.apply(replace(o, generation=2), d)[0].reason == "stale_generation"
    log, w = writer()
    log.serial = "unknown"
    assert w.apply(o, d)[0].reason == "wrong_device" and not log.calls


@pytest.mark.parametrize("status", ["missing", "stale", "gone"])
def test_buy_needs_current_visible_offer(status):
    log, w = writer(scopes={"maintenance"})
    obs, d = make(buy)
    obs = replace(obs, age_ms={"icons": 400}) if status == "stale" else replace(
        obs, signals={"buy_item": status}
    )
    assert w.apply(obs, d)[0].reason == "invalid_action" and not log.calls


def test_scope_practice_and_visible_ui():
    log, w = writer()
    assert w.apply(*make(buy))[0].outcome == "rejected"
    assert w.apply(*make(move, frame=2, practice=False))[0].reason == "practice_unconfirmed"
    assert not log.calls
    log, w = writer(scopes={"ui"})
    i = Intent("tap", "hall", 100, "ui", "battle", (120, 220))
    o, d = make(i)
    o = replace(o, ui=Interface("hall", 0.95, {"battle": (120, 220)}))
    d = replace(d, stage="hall", hero="")
    assert w.apply(o, d)[0].outcome == "sent"
    assert (
        w.apply(replace(o, frame=2, ui=Interface("hall", 1.0)), replace(d, frame=2))[0].reason
        == "stale_ui"
    )
    assert log.calls == ["tap"]


def test_failed_release_not_confirmed():
    log, w = writer()
    w.apply(*make(move))
    log.lost = True
    r = w.stop()
    assert r and r.outcome == "unconfirmed"
    assert w.gate.revoked and len(log.calls) == 2


def test_arbiter_allows_two_pointers_never_two_skills():
    invalid = replace(buy, source="policy")
    good, bad = arbitrate(
        [move, buy, skill, invalid, skill], allowed={"move", "cast_q", "buy_item"}, stage="in_game"
    )
    assert good == (skill, move) and len(bad) == 3
    good, bad = arbitrate([move, skill], allowed={"move", "cast_q"}, stage="in_game", concurrent=False)
    assert good == (skill,) and bad == (("move", "conflict"),)


def test_scrcpy_device_rotation_and_touch_release(monkeypatch):
    calls = []

    def touch(x, y, action, touch_id):
        calls.append((x, y, action, touch_id))

    client = SimpleNamespace(
        resolution=layout.video,
        device=SimpleNamespace(serial="usb"),
        control=SimpleNamespace(touch=touch),
    )
    transport = SessionTransport("usb", layout, "scrcpy", client=client)
    log, w = writer(transport=transport)
    assert [r.outcome for r in w.apply(*make(skill, move))] == ["sent", "sent"]
    assert [a[2] for a in calls] == [0, 2, 0]
    # The scheduled button UP keeps the independent motion pointer held.
    w.tick(transport.button_due)
    assert [a[2] for a in calls] == [0, 2, 0, 1]
    w.stop()
    assert [a[2] for a in calls] == [0, 2, 0, 1, 1]
    assert calls[0][3] == calls[1][3] == calls[-1][3] != calls[2][3]
    assert calls[2][3] == calls[3][3]
    assert calls[2][:2] == tuple(map(round, layout.to_video(layout.taps["q"])))
    assert max(c[0] for c in calls) < 1280


def test_adb_coordinates_and_up_without_extra_grant(monkeypatch):
    calls = []
    layout2 = Layout((1080, 1920), (1080, 1920), rotation=90)
    log, w = writer(transport=SessionTransport("usb", layout2, "adb", runner=calls.append))
    w.layout = layout2
    o, d = make(move)
    w.apply(replace(o, layout=layout2.fingerprint), d)
    w.stop()
    assert len(calls) == 3
    assert all(c[1:3] == ["-s", "usb"] for c in calls)
    assert calls[-1][6] == "UP" and int(calls[1][-1]) < int(calls[0][-1])


def test_failed_press_and_serial_disagreement():
    client = SimpleNamespace(
        resolution=layout.video, device=SimpleNamespace(serial="other"), control=Mock()
    )
    log, w = writer(transport=SessionTransport("usb", layout, "scrcpy", client=client))
    assert w.apply(*make(skill))[0].outcome == "failed"
    assert not client.control.touch.called and w.gate.revoked
