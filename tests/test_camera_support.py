"""Regressions for the calibrated solo match, including occluded portraits."""

from dataclasses import replace
from types import SimpleNamespace

import cv2
import numpy as np
import pytest

from tests.test_action_writer import writer, layout
from tests.test_episode_engine import D, Engine, actions, battle, board, sent
from wzry_ai.control.aim import verified
from wzry_ai.detection.fusion import Entity
from wzry_ai.detection.phone import cooldown_digit
from wzry_ai.detection.vision import read_icons
from wzry_ai.movement.field import Field
from wzry_ai.movement.navigation import Targets
from wzry_ai.replay.redact import redact
from wzry_ai.runtime.contracts import Intent
from wzry_ai.runtime.layout import Layout

HUD = {"roster": "verified", "r": "cooldown"}


def phone(n, *, hidden=False, hp=94, bars=(), mini=(), **signals):
    obs = battle(n, signals={**HUD, **signals})
    if hidden:
        obs.signals["camera"] = "centered"
    else:
        mini = (D("self", 124, 241, "yao"), *mini)
    return replace(
        obs, layout=layout.fingerprint, minimap=mini, bars=(D("self", 969, 406, hp=hp), *bars)
    )


def start():
    engine = Engine(nav=board(), practice=True)
    engine.step(phone(1))
    engine.step(phone(2))
    return engine


def crowd(n, **kw):
    options = dict(
        hidden=True,
        r="ready",
        mini=(D("ally", 120, 238, "gongbenwuzang"),),
        bars=(
            D("ally", 855, 352, hp=94),
            D("enemy", 1300, 255, hp=76),
            D("enemy", 1400, 277, hp=65),
        ),
    )
    return phone(n, **{**options, **kw})


def test_camera_retreat_then_shield_one_verified_recipient(monkeypatch):
    log, transport = writer()
    monkeypatch.setattr("wzry_ai.control.dispatch.monotonic", lambda: now)
    monkeypatch.setattr("wzry_ai.control.permissions.monotonic", lambda: now)
    engine = Engine(nav=board(), practice=True)
    try:
        for obs in (phone(1), phone(2), crowd(3), crowd(4)):
            now = obs.at
            d = engine.step(obs)
            receipts = transport.apply(obs, d)
            engine.feedback(obs, receipts)
            if obs.frame == 3:
                assert actions(d) == {"cast_q", "move"}
                assert d.world["navigation"] == "camera_retreat"
                assert next(i for i in d.accepted if i.action == "move").point[0] < 0
        assert d.world["protect"] == "camera_gongbenwuzang"
        assert actions(d) == {"attach_teammate", "move"}
        assert all(r.outcome == "sent" for r in receipts)
        assert log.calls.count("attach_teammate") == 1
        assert transport.rider.request[0] == "gongbenwuzang"
        assert not engine.step(crowd(5)).accepted
    finally:
        transport.stop()


@pytest.mark.parametrize(
    "changes",
    [
        {"mini": ()},
        {"mini": (D("ally", 120, 238, "", confidence=0.99),)},
        {"mini": (D("ally", 120, 238, "gongbenwuzang"), D("ally", 122, 240, "houyi"))},
        {"mini": (D("ally", 150, 238, "gongbenwuzang"),)},
        {"mini": (D("ally", 120, 238, "houyi"),)},
        {
            "bars": (
                D("ally", 855, 352, hp=94),
                D("ally", 999, 385, hp=70),
                D("enemy", 1300, 255, hp=76),
            )
        },
        {"r": "cooldown"},
        {"form": "unknown"},
        {"recall": "casting"},
    ],
)
def test_camera_does_not_guess_recipient(changes):
    engine = start()
    engine.step(crowd(3))
    assert "attach_teammate" not in actions(engine.step(crowd(4, **changes)))


def test_writer_rejects_substituted_camera_skill(monkeypatch):
    log, transport = writer()
    monkeypatch.setattr("wzry_ai.control.dispatch.monotonic", lambda: now)
    monkeypatch.setattr("wzry_ai.control.permissions.monotonic", lambda: now)
    engine = Engine(nav=board(), practice=True)
    try:
        for obs in (phone(1), phone(2), crowd(3)):
            now = obs.at
            d = engine.step(obs)
            if obs.frame == 3:
                fake = Intent("attach_teammate", "camera_shield", 94, target="bar1")
                d = replace(d, proposed=(fake,), accepted=(fake,))
            receipts = transport.apply(obs, d)
        assert receipts[0].reason == "invalid_action"
        assert not log.calls
    finally:
        transport.stop()


def test_camera_cannot_resume_suspended_transport(monkeypatch):
    log, transport = writer()
    monkeypatch.setattr("wzry_ai.control.dispatch.monotonic", lambda: now)
    monkeypatch.setattr("wzry_ai.control.permissions.monotonic", lambda: now)
    engine = Engine(nav=board(), practice=True)
    try:
        for obs in (phone(1), phone(2), phone(3, hidden=True), phone(4, hidden=True), crowd(5)):
            now = obs.at
            if obs.frame in (3, 4):
                obs = replace(obs, signals={})
            d = engine.step(obs)
            receipts = transport.apply(obs, d)
        assert d.accepted and transport.pause and not log.calls
        assert all(r.outcome == "rejected" for r in receipts)
    finally:
        transport.stop()


def test_camera_requires_current_visible_enemy_and_never_refreshes_identity():
    engine = start()
    o = crowd(3, hp=25, r="cooldown")
    d = engine.step(o)
    assert actions(d) == {"cast_q", "move"}
    assert verified(d.accepted[0], o, d, layout, "scrcpy")
    sent(engine, d, o)
    assert actions(engine.step(crowd(4, r="cooldown"))) == {"cast_e", "move"}
    assert actions(engine.step(crowd(5, form="unknown"))) == {"move"}
    assert actions(engine.step(crowd(6, bars=(D("enemy", 1850, 406, hp=95),)))) == {"move"}
    assert not engine.step(crowd(44)).accepted
    assert not Engine(nav=board(), practice=True).step(crowd(50)).accepted
    assert redact(o, 3, 1, 0.3).signals["camera"] == "centered"
    assert "camera" not in redact(replace(o, signals={"camera": "centered"}), 3, 1, 0.3).signals


def ride(n, *, host=False, **signals):
    obs = battle(n, signals={"form": "attached", "roster": "verified", **signals})
    if host:
        obs.signals["rider_host"] = "houyi"
    return replace(
        obs,
        minimap=(obs.minimap[1],) if host else (D("enemy", 135, 130, "daji"),),
        bars=(D("ally", 969, 586, hp=75), D("enemy", 1140, 545, hp=75)),
    )


@pytest.mark.parametrize("host", [True, False])
def test_red_buff_cannot_grant_a_cast_or_turn_a_single_hero_into_a_crowd(host):
    engine = Engine(nav=board(), practice=True, aim=True)
    engine.step(battle(1))
    obs = battle(2, ally_hp=32, signals={"roster": "verified"})
    sent(engine, engine.step(obs), obs)
    for n in range(3, 13):
        engine.step(ride(n, host=host or n == 3))
    # Phone frames 10/B/2851 (red buff) and 8/A/7708 (level 7 enemy).
    buff = D("enemy", 1089, 310.5, hp=32, confidence=.923, box=(1018, 299, 1160, 322))
    hero = D("enemy", 1349.5, 472, hp=81, confidence=.935, box=(1272, 456, 1427, 488))
    for n, foes in enumerate(((buff,), (buff, hero)), 13):
        obs = ride(n, host=host)
        obs = replace(obs, bars=(obs.bars[0], *foes))
        d = engine.step(obs)
        assert d.world["navigation"] == ("attached" if host else "camera_attached")
        assert d.world["battle"] == "fight"
        target = next(e for e in d.world["entities"] if e["screen"] == buff.point)
        for name in ("cast_q", "cast_e"):
            forged = Intent(name, "enemy_in_range", 50, target=target["id"])
            assert not verified(forged, obs, d, layout, "scrcpy")
        if n == 13:
            assert not d.accepted
        else:
            assert actions(d) == {"cast_q"}
            assert next(e["screen"] for e in d.world["entities"]
                        if e["id"] == d.accepted[0].target) == hero.point


def test_compact_bar_veto_only_uses_uncropped_anonymous_training_boxes():
    from wzry_ai.control.aim import uncertain_targets

    bar = D("enemy", 1089, 310.5, hp=32, box=(1018, 299, 1160, 322))
    assert not uncertain_targets(replace(battle(1), bars=(bar,)))
    for other in (
        replace(bar, key="kai"), replace(bar, team="ally"), replace(bar, box=()),
        replace(bar, box=(0, 299, 142, 322)), replace(bar, box=(1018, 299, 1173, 322)),
        replace(bar, box=(1018, 299, 1160, 331)),
    ):
        assert not uncertain_targets(replace(ride(3), bars=(other,)))


def test_camera_attached_only_after_sent_r_and_actual_marked_host():
    engine = Engine(nav=board(), practice=True, aim=True)
    engine.step(battle(1))
    obs = battle(2, ally_hp=32, signals={"roster": "verified"})
    sent(engine, engine.step(obs), obs)
    assert not engine.step(ride(3)).accepted
    assert not engine.step(ride(4)).accepted
    assert engine.step(ride(5, host=True)).world["rider_host"] == "houyi"
    for n in range(6, 14):
        d = engine.step(ride(n))
    assert d.world["navigation"] == "camera_attached"
    assert actions(d) == {"cast_q"} and d.accepted[0].aim
    assert verified(d.accepted[0], ride(13), d, replace(layout, aim_radius=80), "scrcpy")
    sent(engine, d, ride(13))
    assert actions(engine.step(ride(14, q="cooldown"))) == {"cast_e"}
    bad = ride(15)
    assert not engine.step(replace(bad, bars=(*bad.bars, D("ally", 972, 588, hp=95)))).accepted
    assert not engine.step(ride(16)).accepted
    assert not engine.step(ride(33)).accepted


def test_low_health_keeps_retreat_and_both_spells_without_basic_attack():
    engine = Engine(nav=board(), practice=True)
    engine.step(battle(1, hp=23, enemy=True, signals=HUD))
    o = battle(2, hp=23, enemy=True, signals=HUD)
    d = engine.step(o)
    assert d.world["battle"] == "retreat" and actions(d) == {"move", "cast_q"}
    sent(engine, d, o)
    d = engine.step(battle(3, hp=23, enemy=True, signals=HUD))
    assert actions(d) == {"move", "cast_e"} and "basic_attack" not in actions(d)


def test_shield_not_wasted_on_healthy_passer_but_protects_wounded_ally():
    engine = Engine(nav=board(), practice=True)
    engine.step(battle(1))
    assert "attach_teammate" not in actions(
        engine.step(battle(2, ally_hp=100, signals={"roster": "verified"}))
    )
    assert "attach_teammate" in actions(
        engine.step(battle(3, ally_hp=25, enemy=True, signals={"roster": "verified"}))
    )


@pytest.mark.parametrize("ally_hp, protect", [(95, False), (74, True)])
def test_past_fight_alone_cannot_trigger_r_on_a_healthy_escort(ally_hp, protect):
    engine = Engine(nav=board(), practice=True)
    for n in range(1, 15):
        d = engine.step(battle(n, ally_hp=ally_hp, signals={"roster": "verified"}))
        assert "attach_teammate" not in actions(d)
    engine.step(battle(15, ally_hp=ally_hp, enemy=True, signals=HUD))
    d = engine.step(battle(16, ally_hp=ally_hp, signals={"roster": "verified"}))
    assert d.world["battle"] == "fight" and d.world["recent_danger"]
    assert ("attach_teammate" in actions(d)) is protect


def test_shield_filters_out_of_range_before_ranking():
    targets = Targets({"priority_heroes": []}, (19, 19))
    me = Entity("s", "yao", "self", (100, 130), (969, 406), 95, 0.95, "both", 1.0)
    far = Entity("a", "houyi", "ally", (100, 110), (969, 26), 15, 0.95, "both", 1.0)
    near = Entity("b", "liubei", "ally", (110, 130), (1159, 406), 52, 0.95, "both", 1.0)
    _, protect, _ = targets.choose(
        me, [far, near], 1, {}, roster=True, protection_range=(599, 316, 496)
    )
    assert protect == near


def test_body_block_never_crosses_tower_and_does_not_chase_to_base():
    field = Field(board(), (19, 19))
    me = Entity("s", "yao", "self", (100, 130), (969, 406), 95, 0.95, "both")
    ally = Entity("a", "houyi", "ally", (110, 130), (1159, 406), 33, 0.95, "both")
    steer = field.interpose(me, [ally], [(132, 130)])
    assert steer.reason == "interpose" and 110 < steer.path[-1][0] < 132
    field.hazards = [SimpleNamespace(point=(115, 130), radius=9)]
    assert not field.interpose(me, [ally], [(132, 130)])
    field.hazards = []
    field.home = (20, 330)
    targets = Targets({"priority_heroes": []}, (19, 19))
    far = replace(ally, map=(42, 300), screen=None, source="map", hp=None)
    follow, _, choice = targets.choose(me, [far], 1, {}, field=field, roster=True)
    assert follow is None and choice["follow_excluded"] == {"a": "returning_from_base"}


def test_two_digit_cooldown_needs_both_glyphs():
    tile = np.zeros((50, 50, 3), np.uint8)
    tile[:] = (65, 45, 35)
    for x in (-3, 23):
        cv2.putText(tile, "1", (x, 44), cv2.FONT_HERSHEY_SIMPLEX, 1.65, (245, 245, 245), 3)
    assert cooldown_digit(tile)
    tile[:, 25:] = (65, 45, 35)
    assert not cooldown_digit(tile)


def test_normal_form_secondary_evidence_does_not_enable_a_dim_r():
    ly = Layout.load("data/layouts/phone-2400x1080-scrcpy-v2.json")
    frame = np.zeros((1080, 1920, 3), np.uint8)
    for k, col in {"q": (200, 182, 74), "e": (160, 155, 97), "r": (185, 190, 105)}.items():
        x, y = ly.taps[k]
        frame[y - 25 : y + 25, x - 25 : x + 25] = col
        frame[y - 25 : y, x - 25 : x + 25] += np.uint8(21)
        frame[y : y + 25, x - 25 : x + 25] -= np.uint8(21)
    s = read_icons(frame, ly, "yao")
    assert s["form"] == "normal" and s["r"] == "ready"
    x, y = ly.taps["r"]
    frame[y - 25 : y + 25, x - 25 : x + 25] = 0
    s = read_icons(frame, ly, "yao")
    assert s["form"] == "normal" and s["r"] == "unknown"


def test_single_injured_ally_short_follow_requires_clear_forward_step():
    engine = start()
    ally = D("ally", 1500, 406, hp=40)
    d = engine.step(phone(3, hidden=True, bars=(ally,)))
    assert d.world["navigation"] == "camera_follow" and actions(d) == {"move"}
    engine.context.field.hazards = [SimpleNamespace(point=(131, 241), radius=4)]
    assert not engine.step(phone(4, hidden=True, bars=(ally,))).accepted
    engine.context.field.hazards = []
    assert not engine.step(phone(11, hidden=True, bars=(ally,))).accepted


def test_enemy_priority_prefers_a_threat_to_the_carry_or_a_group():
    from wzry_ai.control.aim import visible_threat

    me = Entity("s", "yao", "self", None, (969, 406), 95, 0.95, "screen")
    close = Entity("a", "daji", "enemy", None, (890, 406), 80, 0.99, "screen")
    carry = Entity("t", "houyi", "ally", None, (731, 406), 55, 0.99, "screen")
    enemies = [
        close,
        replace(close, id="b", screen=(1300, 406)),
        replace(close, id="c", screen=(1350, 400)),
    ]
    assert visible_threat(me, enemies, (600, 350, 450)).id == "b"
    assert visible_threat(me, enemies, (600, 350, 450), carry).id == "a"
    assert visible_threat(me, [replace(close, confidence=0.78)], (600, 350, 450)) is None


def test_mixed_rims_are_not_new_identity_or_permission_to_act():
    from wzry_ai.detection.phone import TrainingHUD
    from wzry_ai.detection.vision import Vision
    from wzry_ai.runtime.contracts import Interface
    from wzry_ai.runtime.frame_hub import Frame

    ly = Layout.load("data/layouts/phone-2400x1080-scrcpy-v2.json")
    hud = TrainingHUD(("kai", "houyi", "yingzheng", "sunshangxiang"))
    reader = SimpleNamespace(fingerprint="test", previous="unknown", observe=lambda _: Interface())
    v = Vision(
        detectors={},
        training_hud=hud,
        reader=reader,
        ui_hz=30,
        icon_reader=lambda im, ly, key: {"form": "normal", "q": "ready"} if key == "yao" else {},
    )
    image = np.zeros((864, 1920, 3), np.uint8)
    mini = np.zeros((380, 360, 3), np.uint8)
    cv2.ellipse(mini, (87, 156), (19, 19), 0, 10, 170, (0, 200, 0), 3)
    cv2.ellipse(mini, (87, 156), (19, 19), 0, 190, 335, (0, 0, 220), 3)
    image[:324, 77:402] = cv2.resize(mini, (325, 324))
    bars = (D("self", 969, 406, hp=32), D("enemy", 1100, 447, hp=66))
    own = D("self", 87, 156, "yao")
    boxes = (own,)
    v._detect = lambda role, im: boxes if role == "minimap" else bars
    hud.locate = lambda im, boxes, bars, at: boxes
    v.observe(Frame(1, 1, image), ly)
    before = v.last_camera
    boxes = (replace(own, key="sunce", confidence=0.92),)
    bad = v.observe(Frame(2, 1.5, image), ly)
    assert bad.ui.state == "unknown" and not bad.signals and bad.minimap == boxes
    assert v.last_camera == before and before
    boxes = ()
    clean = v.observe(Frame(3, 1.6, image), ly)
    assert clean.signals["camera"] == "centered" and clean.ui.state == "in_game"
    assert not v.observe(Frame(4, 5.2, image), ly).signals.get("camera")


@pytest.mark.parametrize("duplicate", [True, False])
def test_second_self_requires_a_matching_teammate_before_preserving_camera(duplicate):
    from wzry_ai.detection.phone import TrainingHUD
    from wzry_ai.detection.vision import Vision
    from wzry_ai.runtime.contracts import Interface
    from wzry_ai.runtime.frame_hub import Frame

    ly = Layout.load("data/layouts/phone-2400x1080-scrcpy-v2.json")
    hud = TrainingHUD(("kai", "houyi", "yingzheng", "sunshangxiang"))
    hud.locate = lambda im, boxes, bars, at: boxes
    v = Vision(
        detectors={}, training_hud=hud, ui_hz=30,
        reader=SimpleNamespace(fingerprint="test", previous="unknown", observe=lambda _: Interface()),
        icon_reader=lambda *_: {"form": "normal", "q": "ready"},
    )
    image = np.zeros((864, 1920, 3), np.uint8)
    own = D("self", 87, 156, "yao")
    boxes = (own,)
    bars = (D("self", 969, 406, hp=79), D("enemy", 1321, 353, hp=66))
    v._detect = lambda role, im: boxes if role == "minimap" else bars
    v.observe(Frame(1, 1, image), ly)
    before = v.last_camera
    other = D("self", 94, 156, "houyi", confidence=.86)
    boxes = (own, other, replace(other, team="ally", key="houyi" if duplicate else "kai", confidence=.95))
    bad = v.observe(Frame(2, 1.15, image), ly)
    assert not bad.signals and bad.ui.state == "unknown" and bad.minimap == boxes
    assert before and v.last_camera == (before if duplicate else None)
    boxes = ()
    restored = v.observe(Frame(3, 1.22, image), ly)
    assert (restored.signals.get("camera") == "centered") is duplicate
    assert not v.observe(Frame(4, 5.1, image), ly).signals.get("camera")


def test_rider_camera_cannot_be_bootstrapped_from_a_blue_icon():
    engine = start()
    for n in range(3, 20):
        assert not engine.step(ride(n)).accepted


def test_receipt_cooldown_stops_repeat_cast_after_returning_to_map():
    engine = start()
    o = crowd(3, r="cooldown")
    sent(engine, engine.step(o), o)
    d = engine.step(phone(4, bars=(D("enemy", 1100, 410, hp=55),)))
    assert "cast_q" not in actions(d)
    assert "cast_e" in actions(d)
