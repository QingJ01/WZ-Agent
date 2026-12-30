from dataclasses import replace

import pytest

from tests.test_episode_engine import D, Engine, actions, battle, board, sent, started


def hidden_self(i, *, signal="attached", extra=False, near=112, q="ready"):
    o = battle(i, ally_x=near, signals={"form": signal, "q": q}, enemy=True)
    o = replace(o, bars=o.bars[1:])
    if extra:
        o = replace(
            o,
            minimap=(*o.minimap, D("ally", 98, 130, "liubei")),
            bars=(*o.bars, D("ally", 882, 500, hp=30)),
        )
    return o


@pytest.mark.parametrize("q,expected", [("ready", "cast_q"), ("cooldown", "cast_e")])
def test_yao_anchor_is_not_a_health_measurement(q, expected):
    e = Engine(nav=board())
    for i in (1, 2):
        d = e.step(hidden_self(i, q=q))
    assert expected in actions(d) and not (actions(d) & {"move", "basic_attack", "recall"})
    assert d.state["self_health"] is None and d.world["anchor"] == "host"
    assert not d.world.get("host_id")  # heading estimate alone is not a confirmed recipient
    assert next(a for a in d.world["entities"] if a["team"] == "self")["hp"] is None


def test_conflicts_no_screen_skills_no_invented_host():
    for case in ({"extra": True}, {"signal": "unknown"}, {"signal": "normal"}, {"near": 132}):
        e = Engine(nav=board())
        for i in (1, 2):
            d = e.step(hidden_self(i, **case))
        assert not actions(d) & {"cast_q", "cast_e", "attach_teammate", "basic_attack"}
        assert not d.world.get("host_id")


def test_only_observed_host_is_credited():
    e, d = started(ally_hp=20, ally_x=102)
    sent(e, d, battle(2, ally_hp=20, ally_x=102))
    view = e.step(hidden_self(3, near=102))
    assert view.world["host_id"] == d.world["protect"]
    ack = next(r for r in view.world["feedback"] if r["action"] == "attach_teammate")
    assert ack["actual_target"] == d.world["protect"]


def test_jitter_no_motion_and_burst_is_not_smoothed_away():
    e, d = started(hp=25, signals={"r": "cooldown", "recall": "ready"})
    assert actions(d) == {"recall"}
    sent(e, d, battle(2, hp=25))
    for i in range(3, 48):
        d = e.step(
            battle(
                i,
                at=i * 0.132,
                hp=[25, 26, 24][i % 3],
                signals={"recall": "unknown", "r": "cooldown"},
            )
        )
        assert not d.accepted and d.world["battle"] == "recall"
    d = e.step(battle(48, at=48 * 0.132, hp=16, signals={"r": "cooldown"}))
    assert d.world["battle"] == "retreat" and d.world["hurt"]


def test_one_low_sample_then_normal_does_not_start_recall():
    e = Engine(nav=board())
    for i, hp in enumerate([80, 20, 80, 25, 25, 25, 25, 25, 25, 25, 25, 25], 1):
        d = e.step(battle(i, hp=hp, signals={"r": "cooldown", "recall": "ready"}))
        if i in (2, 3, 4):
            assert "recall" not in actions(d)
    assert "recall" in actions(d)


def test_enemy_disappears_recall_has_memory_but_no_invisible_attacks():
    e, d = started(enemy=True, hp=25, signals={"r": "cooldown"})
    for i in range(3, 53):
        d = e.step(battle(i, hp=25, signals={"r": "cooldown", "recall": "ready"}))
        assert not actions(d) & {"recall", "cast_q", "cast_e", "basic_attack"}
        assert d.world["recent_danger"]
    for i in range(53, 88):
        d = e.step(battle(i, hp=25, signals={"r": "cooldown", "recall": "ready"}))
    assert not d.world["recent_danger"] and "recall" in actions(d)


@pytest.mark.parametrize("initial", ["enemy", "recall"])
def test_occlusion_cannot_erase_recent_danger_or_a_pending_recall(initial):
    e = Engine(nav=board(), practice=True)
    for i in range(1, 21):
        o = battle(
            i,
            hp=24,
            enemy=initial == "enemy" and i <= 2,
            signals={
                "r": "cooldown",
                "recall": "ready" if i <= 2 or initial == "enemy" else "unknown",
            },
        )
        if 2 < i <= 13:
            o = replace(o, minimap=())
        d = e.step(o)
        if initial == "recall" and i == 2:
            assert actions(d) == {"recall"}
            sent(e, d, o)
        if i >= 15:
            if initial == "enemy":
                assert d.world["recent_danger"] and "recall" not in actions(d)
            else:
                assert d.world["battle"] == "recall" and not d.accepted


def test_low_health_confirmation_breaks_on_a_missing_reading():
    e = Engine(nav=board())
    for i in range(1, 6):
        o = battle(i, hp=24 if i >= 2 else 26, signals={"recall": "ready", "r": "cooldown"})
        if i in (2, 4):
            o = replace(o, status={"health": "error"})
        d = e.step(o)
        assert "recall" not in actions(d)
    assert d.world["low_frames"] == 1
    d = e.step(battle(6, hp=24, signals={"recall": "ready", "r": "cooldown"}))
    assert "recall" in actions(d)


def test_form_confirmation_can_be_followed_by_late_target_evidence():
    e, d = started(ally_hp=20, ally_x=102)
    sent(e, d, battle(2, ally_hp=20, ally_x=102))
    first = e.step(hidden_self(3, near=112))
    event = next(r for r in first.world["feedback"] if r["action"] == "attach_teammate")
    assert event["feedback"] == "confirmed" and event["target_feedback"] == "unknown"
    later = e.step(hidden_self(4, near=102))
    (update,) = [r for r in later.world["feedback"] if r["request_id"] == event["request_id"]]
    assert update["target_update"] and update["target_feedback"] == "correct"
    assert update["actual_target"] == d.world["protect"]
    assert not e.step(hidden_self(5, near=102)).world["feedback"]


@pytest.mark.parametrize("interrupted", ["deadline", "normal", "new_request", "stale"])
def test_target_update_never_crosses_deadline_form_change_or_next_request(interrupted):
    from wzry_ai.control.arbiter import Feedback
    from wzry_ai.runtime.contracts import Intent, Receipt

    log = Feedback()

    def record(n):
        log.note(
            battle(n),
            Receipt(str(n), "attach_teammate", "sent", "ok", "hero"),
            Intent("attach_teammate", "test", target="hero"),
        )

    record(1)
    assert log.check(hidden_self(2))[0]["target_feedback"] == "unknown"
    if interrupted == "normal":
        log.check(battle(3))
    if interrupted == "new_request":
        record(3)
    o = hidden_self(14 if interrupted == "deadline" else 4)
    if interrupted == "stale":
        o = replace(o, status={"icons": "expired"})
    result = log.check(o, host_id="hero")
    assert all(r["request_id"] != "1" for r in result)
