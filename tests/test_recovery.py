"""Session-level recovery tests. Only an in-memory transport can receive commands."""

from dataclasses import replace
from time import monotonic
from unittest.mock import patch

import pytest

from tests.test_action_writer import Log, layout, make, move, writer
from tests.test_episode_engine import D, Engine, battle, board
from tests.test_live_session import MockVision, image
from tests.test_live_session import make as session_fixture


def run_frames(faults, n=10, *, force_selected=False):
    e = Engine(nav=board(), practice=True)
    if force_selected:
        e.flow.selected = "yao"
    transport, dispatch = writer()
    result = []
    now = 0.0
    with (
        patch("wzry_ai.control.dispatch.monotonic", lambda: now),
        patch("wzry_ai.control.permissions.monotonic", lambda: now),
    ):
        for k in range(1, n + 1):
            event = faults.get(k)
            hero = {"wrong": "daji", "different": "caiwenji"}.get(event, "yao")
            x = 80 + abs(k % 40 - 20)
            o = replace(
                battle(k, at=k / 7.5, x=x, ally_x=x + 13, hero=hero, signals={"r": "cooldown"}),
                layout=layout.fingerprint,
            )
            if event == "double":
                o = replace(o, minimap=(*o.minimap, D("self", x + 5, 130, "daji")))
            if event == "missing":
                o = replace(o, minimap=o.minimap[1:])
            if event == "bad_layout":
                o = replace(o, layout="new")
            if event == "manual":
                dispatch.stop()
            if event == "lost":
                transport.lost = True
            if event in {"ui", "health", "minimap", "events", "lost"}:
                o = replace(o, status={event if event != "lost" else "health": "error"})
            now = o.at + (0.235 if event == "slow" else 0.01)
            d = e.step(o)
            rs = dispatch.apply(o, d)
            e.feedback(o, rs)
            result.append(
                (any(r.outcome == "sent" for r in rs), dispatch.gate.revoked, transport.hold)
            )
    dispatch.stop()
    return result


@pytest.mark.parametrize(
    "event", ["wrong", "double", "different", "slow", "health", "minimap", "ui"]
)
def test_one_fault_requires_three_fresh_matching_frames(event):
    frames = run_frames({4: event})
    assert frames[2] == (True, False, True)
    assert frames[3:6] == [(False, False, False)] * 3
    assert all(r == (True, False, True) for r in frames[6:])


def test_selection_prior_and_second_error_restart_confirmation():
    assert run_frames({4: "different"}, force_selected=True)[6][0]
    frames = run_frames({4: "wrong", 6: "slow"})
    assert not any(row[0] for row in frames[3:8])
    assert frames[8][0]


@pytest.mark.parametrize("event", ["manual", "bad_layout", "lost"])
def test_hard_stop_never_recovers(event):
    rows = run_frames({4: event})
    assert all(revoked and not sent for sent, revoked, _ in rows[3:])


@pytest.mark.parametrize("event", ["ui", "minimap", "health", "wrong", "different", "double"])
def test_repeated_visual_fault_must_reconfirm_before_restoring_authority(event):
    rows = run_frames({4: event, 5: event, 6: event})
    assert all(not sent and not held and not revoked for sent, revoked, held in rows[3:8])
    assert rows[8:] == [(True, False, True)] * 2


def test_critical_error_in_live_source_can_recover(tmp_path):
    class Glitch(MockVision):
        def observe(self, f, layout):
            obs = super().observe(f, layout)
            return replace(obs, status={"health": "error"}) if obs.frame == 4 else obs

    svc, log, s, _ = session_fixture(tmp_path, vision=Glitch())
    frames = []

    def preview(p):
        frames.append((svc.gate.revoked, log.hold))
        svc.hub.publish(image, 1)

    report = s.run(max_frames=9, preview=preview, duration=3)
    assert frames[3:6] == [(False, False)] * 3 and frames[6:] == [(False, True)] * 3
    assert report["recoveries"] == 1 and report["suspensions"] == 1
    assert log.calls.count("up") == 2


def test_deadline_order_preserves_receipt_id():
    now = monotonic()

    class Spends40ms(Log):
        def send(self, i):
            nonlocal now
            ok = super().send(i)
            if i.action != "move":
                now += 0.04
            return ok

    log, w = writer(transport=Spends40ms())
    e = Engine(nav=board(), practice=True)
    e.step(replace(battle(1, enemy=True, at=now - 0.32), layout=layout.fingerprint))
    o = replace(
        battle(2, enemy=True, at=now - 0.191, signals={"r": "cooldown"}), layout=layout.fingerprint
    )
    d = e.step(o)
    with (
        patch("wzry_ai.control.dispatch.monotonic", lambda: now),
        patch("wzry_ai.control.permissions.monotonic", lambda: now),
    ):
        receipts = w.apply(o, d)
        w.tick(now)
    assert log.calls[:2] == ["move", "cast_q"]
    assert all(
        r.outcome == "sent" and r.request_id == d.request_id(i) and r.action == d.accepted[i].action
        for i, r in enumerate(receipts)
    )
    assert not w.gate.revoked and not log.hold


def test_repeat_during_recovery_is_permanent():
    log, w = writer()
    w.apply(*make(move))
    w.apply(*make(move, frame=2, age=0.5))
    w.apply(*make(move, frame=2))
    assert w.gate.revoked and not log.hold


@pytest.mark.parametrize("event", ["manual", "bad_layout"])
def test_hard_stop_while_reacquiring_cannot_be_cleared(event):
    rows = run_frames({4: "wrong", 5: event})
    assert all(revoked and not sent for sent, revoked, _ in rows[4:])


def test_timeout_and_practice_scope_during_recovery():
    for reason in ("timeout", "practice", "episode", "serial"):
        log, dispatcher = writer()
        assert dispatcher.apply(*make(move))[0].outcome == "sent"
        obs, d = make(move, frame=2)
        dispatcher.apply(replace(obs, status={"health": "error"}), d)
        assert dispatcher.gate.suspended and not log.hold
        obs, d = make(move, frame=3, practice=reason != "practice")
        if reason == "timeout":
            dispatcher.tick(monotonic() + 31)
            assert dispatcher.status()["attention"] and dispatcher.gate.suspended
            for i in range(3, 6):
                receipts = dispatcher.apply(*make(move, frame=i))
                assert (receipts[0].outcome == "sent") == (i == 5)
            assert not dispatcher.status()["attention"] and not dispatcher.gate.revoked
            dispatcher.stop()
            continue
        if reason == "episode":
            d = replace(d, episode=2)
        if reason == "serial":
            log.serial = "other"
        dispatcher.apply(obs, d)
        assert dispatcher.gate.revoked and not dispatcher.gate.suspended
        log.serial = "usb"
        for i in range(4, 11):
            assert dispatcher.apply(*make(move, frame=i))[0].outcome == "rejected"
        assert log.calls == ["move", "up"]


def test_session_battle_online_requires_the_battle_scope(tmp_path):
    from wzry_ai.control.permissions import Gate, RunOptions
    from wzry_ai.replay.match_report import match_report

    svc, log, session, path = session_fixture(tmp_path)
    svc.gate = session.writer.gate = Gate(RunOptions("execute", "usb", frozenset({"ui"})))
    session.run(max_frames=6, preview=lambda _: svc.hub.publish(image, 1))
    assert not log.calls
    report = match_report(path)
    assert report["clock_basis"] == "capture_start"
    assert report["episodes"][0]["control"]["online_rate"] == 0
    assert session.report()["battle_online_rate"] == 0
