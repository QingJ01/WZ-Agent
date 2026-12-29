from dataclasses import replace

import pytest

from wzry_ai.runtime.contracts import Detection as D, Observation, Event
from wzry_ai.detection.fusion import Tracker, EventTimeline, association_report


def obs(n, x=110, y=120, *, self_visible=True, bars_visible=True):
    return Observation(
        n,
        n / 10,
        minimap=(
            D("self", 100, 100, "yao"),
            D("ally", x, 100, "houyi"),
            D("ally", y, 100, "liubei"),
            D("enemy", 110, 100, "daji"),
        ),
        bars=(
            ((D("self", 960, 460, hp=90),) if self_visible else ())
            + (
                (
                    D("ally", 960 + 19 * (x - 100), 460, hp=30),
                    D("ally", 960 + 19 * (y - 100), 460, hp=90),
                    D("enemy", 1150, 460, hp=40),
                )
                if bars_visible
                else ()
            )
        ),
    )


def by_key(result):
    return {e.key: e for e in result if e.key}


@pytest.mark.practice("P1")
def test_crossing_and_ambiguous():
    t = Tracker()
    first = by_key(t.update(obs(1)))
    assert first["houyi"].hp == 30 and first["daji"].hp == 40
    mid = t.update(obs(2, 115, 115))
    assert by_key(mid)["houyi"].hp is None
    assert all(e.key == "" for e in mid if e.screen and e.team == "ally")
    last = by_key(t.update(obs(3, 120, 110)))
    assert last["houyi"].id == first["houyi"].id and last["houyi"].hp == 30
    assert last["liubei"].id != last["houyi"].id
    assert t.metrics["ambiguous"] >= 1


@pytest.mark.practice("P2")
def test_occlusion_invalid_measurement_and_order():
    t = Tracker()
    before = by_key(t.update(obs(1)))
    away = by_key(t.update(obs(2, bars_visible=False)))
    assert away["liubei"].screen is None and away["liubei"].hp is None
    assert away["liubei"].id == before["liubei"].id
    bars = t.update(obs(3, self_visible=False))
    assert not by_key(bars)["houyi"].screen
    assert any(not e.key and e.screen for e in bars)
    with pytest.raises(ValueError):
        t.update(obs(2))
    assert t.update(replace(obs(4), age_ms={"minimap": 800, "health": 900})) == ()
    assert t.update(replace(obs(5), status={"minimap": "error", "health": "skipped"})) == ()
    renewed = by_key(t.update(obs(40)))
    assert before["houyi"].id != renewed["houyi"].id


def test_camera_jump_does_not_reuse_old_identity():
    t = Tracker()
    t.update(obs(1))
    o = obs(2)
    bars = (replace(o.bars[0], x=230), *o.bars[1:])
    result = t.update(replace(o, bars=bars))
    assert all(e.screen is None for e in result if e.key in ("houyi", "liubei", "daji"))
    assert any(e.screen and not e.key for e in result)


def test_new_bar_only_track_and_anonymous_survives():
    t = Tracker()
    x = t.update(Observation(1, 0.1, bars=(D("ally", 100, 120, hp=50),)))[0]
    y = t.update(Observation(2, 0.2, bars=(D("ally", 105, 110, hp=55),)))[0]
    assert x.id == y.id and y.key == "" and y.hp == 55
    assert x.id != t.update(Observation(1, 0.1, 2, bars=(D("enemy", 100, 120, hp=50),)))[0].id


def test_identity_metrics_with_ground_truth():
    result = association_report(
        [("a", "t1", "yao", "yao"), ("a", "t2", "", "yao"), ("b", "t3", "yao", "houyi")]
    )
    assert result["unknown_rate"] == pytest.approx(1 / 3)
    assert result["error_rate"] == 0.5 and result["switches"] == 1


@pytest.mark.practice("P4")
def test_event_edges_and_ownership():
    t = EventTimeline()
    events = (Event("tower_attack", 0.96), Event("kill_hero", 0.97, "self"))
    emitted = [e for i in range(10) for e in t.update(Observation(i, i / 5, events=events))]
    assert len(emitted) == 2 and not t.threat
    assert t.update(Observation(11, 2.1, events=events, status={"events": "skipped"})) == []
    assert len(t.update(Observation(12, 4, events=events))) == 2
    assert not t.threat
    t.update(Observation(13, 4.1, events=(Event("tower_attack", 0.99, "self"),)))
    assert t.threat
    t.update(Observation(18, 6))
    assert not t.threat


def test_bar_and_portrait_duplicates_do_not_inflate_healing():
    o = obs(1)
    t = Tracker()
    d = t.update(
        replace(
            o,
            minimap=o.minimap + (replace(o.minimap[1], x=111),),
            bars=o.bars + (replace(o.bars[1], x=1152, hp=90),),
        )
    )
    assert t.metrics["duplicates"] == 2
    assert len([e for e in d if e.team == "ally"]) == 2
    assert by_key(d)["houyi"].hp is None


def test_event_last_observed_duration_and_end():
    t = EventTimeline()
    for i in range(10):
        t.update(Observation(i, 0.1 * i, events=(Event("kill_hero", 1),)))
    assert t.active == [
        dict(name="kill_hero", owner="unknown", start=0.0, last=0.9, duration=0.9, end=None)
    ]
    t.update(Observation(10, 1.2))
    assert not t.ended and t.active
    t.update(Observation(11, 2.1))
    assert not t.active and t.ended[0]["end"] == 0.9 and t.ended[0]["duration"] == 0.9
    t.update(Observation(1, 0.0, 2))
    assert not t.ended and not t.active
