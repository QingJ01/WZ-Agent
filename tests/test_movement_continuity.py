"""Movement in calibrated solo practice with intact and occluded portraits."""

from dataclasses import replace
from math import dist
from types import SimpleNamespace

import numpy as np
import pytest

from tests.test_action_writer import layout, writer
from tests.test_camera_support import crowd, phone, ride, start
from tests.test_episode_engine import D, Engine, actions, battle, board, sent
from wzry_ai.detection.phone import disabled_buttons, shielded_bar
from wzry_ai.movement.field import Field, segment_distance
from wzry_ai.movement.navigation import Navigator, Steering
from wzry_ai.replay.redact import redact
from wzry_ai.runtime.contracts import Interface


def motion(d):
    return next(i for i in d.accepted if i.action == "move")


def camera_mode(obs, name):
    return replace(obs, signals={**obs.signals, "camera": name})


def test_escape_between_flanking_enemies_is_stable_when_order_changes():
    engine = start()
    left, right = D("enemy", 765, 406, hp=55), D("enemy", 1173, 406, hp=90)
    vectors = []
    for n in range(3, 13):
        bars = (left, right) if n % 2 else (replace(right, x=1171), left)
        d = engine.step(crowd(n, bars=bars, r="cooldown"))
        assert d.world["navigation"] == "camera_retreat"
        vectors.append(motion(d).point)
    assert all(abs(x) < 0.3 and y * vectors[0][1] > 0.9 for x, y in vectors)
    # A real new threat on that side must immediately override inertia.
    enemy = D("enemy", 969, 406 + 105 * vectors[-1][1], hp=90)
    assert motion(engine.step(crowd(13, bars=(enemy,)))).point[1] * vectors[-1][1] < 0


def test_short_enemy_occlusion_extends_only_motion():
    engine = start()
    a = motion(engine.step(crowd(3))).point
    for n in (4, 5):
        d = engine.step(phone(n, hidden=True))
        assert actions(d) == {"move"} and motion(d).point == a
    assert not engine.step(phone(6, hidden=True)).accepted


def test_ally_flicker_does_not_reverse_a_short_exit_from_a_far_enemy():
    engine = start()
    enemy = D("enemy", 1750, 406, hp=85)
    ally = D("ally", 1290, 406, hp=91)
    first = motion(engine.step(phone(3, hidden=True, bars=(enemy,))))
    assert first.point[0] < 0
    for n in (4, 5, 6):
        d = engine.step(phone(n, hidden=True, bars=(enemy, ally)))
        if n < 6:
            assert motion(d).point == first.point
        else:
            assert d.world["navigation"] == "camera_cover" and motion(d).point[0] > 0


def test_cover_at_destination_moves_across_the_front():
    engine = start()
    bars = (D("ally", 819, 406, hp=41), D("enemy", 1319, 406, hp=50))
    d = engine.step(phone(3, hidden=True, bars=bars))
    assert d.world["navigation"] == "camera_cover" and abs(motion(d).point[0]) < 0.01


def test_guard_does_not_walk_toward_a_known_tower():
    engine = start()
    engine.context.field.hazards = [SimpleNamespace(point=(117, 241), radius=4)]
    d = engine.step(phone(3, hidden=True, bars=(D("enemy", 1179, 406, hp=76),)))
    assert "move" not in actions(d)


def test_verified_escape_is_move_only_and_cannot_refresh_identity(monkeypatch):
    log, transport = writer()
    monkeypatch.setattr("wzry_ai.control.dispatch.monotonic", lambda: now)
    monkeypatch.setattr("wzry_ai.control.permissions.monotonic", lambda: now)
    engine = Engine(nav=board(), practice=True)
    try:
        for obs in (
            phone(1),
            phone(2),
            camera_mode(crowd(47), "escape"),
            camera_mode(crowd(48, hp=19, form="unknown"), "escape"),
        ):
            now = obs.at
            d = engine.step(obs)
            receipts = transport.apply(obs, d)
            if obs.frame > 2:
                assert actions(d) == {"move"} and receipts[0].outcome == "sent"
                assert redact(obs, 3, 1, 0.3).signals["camera"] == "escape"
        assert log.calls == ["move", "move"]
        assert not engine.step(camera_mode(crowd(83), "escape")).accepted
        assert (
            not start().step(camera_mode(crowd(50, form="unknown"), "escape")).accepted
        )
    finally:
        transport.stop()


@pytest.mark.parametrize(
    "problem", ["dead", "wrong", "recall", "stale", "menu", "unlocked"]
)
def test_escape_fails_closed(problem):
    engine = start()
    obs = camera_mode(crowd(51), "escape")
    if problem == "dead":
        obs = replace(obs, bars=(replace(obs.bars[0], hp=0), *obs.bars[1:]))
    elif problem == "wrong":
        obs = replace(obs, minimap=(D("self", 124, 241, "houyi"),))
    elif problem == "recall":
        obs.signals["recall"] = "casting"
    elif problem == "stale":
        obs = replace(obs, age_ms={"icons": 300})
    elif problem == "menu":
        obs = replace(obs, ui=Interface("hall", 0.99))
    else:
        engine = Engine(nav=board(), practice=True)
    assert not engine.step(obs).accepted


def test_confirmed_host_landing_after_a_long_ride_is_movement_only():
    def landing(n, mode, form="normal"):
        return replace(camera_mode(crowd(n, hp=21, form=form), mode), layout="")

    engine = Engine(nav=board(), practice=True)
    engine.step(battle(1))
    obs = battle(2, ally_hp=32, signals={"roster": "verified"})
    sent(engine, engine.step(obs), obs)
    assert engine.step(ride(3, host=True)).world["rider_host"] == "houyi"
    for n in range(4, 820):
        assert "move" not in actions(engine.step(ride(n)))
    assert not engine.step(landing(820, "disabled", "unknown")).accepted
    assert actions(engine.step(landing(821, "escape"))) == {"move"}
    assert not engine.step(landing(881, "escape")).accepted


def test_gold_shield_requires_a_short_blue_health_bar_and_dark_borders():
    frame = np.zeros((1080, 1920, 3), np.uint8)
    blue, gold = (218, 136, 69), (20, 181, 206)
    frame[576:586, 926:956] = gold
    assert shielded_bar(frame) is None
    frame[576:586, 896:926] = blue
    bar = shielded_bar(frame)
    assert bar.team == "ally" and not bar.key and bar.hp == 21
    assert bar.point == (968, 586)
    for row in (568, 588, 598):
        damaged = frame.copy()
        damaged[row : row + 5, 896:1040] = 180
        assert shielded_bar(damaged) is None
    frame[576:586, 957:967] = blue
    assert shielded_bar(frame) is None
    frame[576:586, 926:] = 0
    assert shielded_bar(frame) is None


def test_disabled_buttons_and_missing_health_do_not_replay_movement():
    frame = np.zeros((300, 300, 3), dtype=np.uint8)
    taps = {"q": (48, 120), "e": (130, 120), "f": (210, 120)}
    frame[:] = 30
    assert not disabled_buttons(frame, taps)
    for x, y in (taps["e"], taps["f"]):
        for i in range(-23, 24):
            frame[y + i, x + i - 1 : x + i + 2] = 105
    assert disabled_buttons(frame, taps)
    engine = start()
    assert motion(engine.step(crowd(3)))
    obs = camera_mode(crowd(4), "disabled")
    d = engine.step(replace(obs, bars=obs.bars[1:]))
    assert d.world["navigation"] == "camera_disabled" and not d.accepted
    assert not engine.step(phone(5, hidden=True)).accepted


def nav_setup():
    nav = board()
    field = Field(nav, (19, 19))
    navigator = Navigator(nav, field.scale, {"follow_distance": 240})
    return navigator, field, SimpleNamespace(map=(100, 130))


def test_distant_portrait_flicker_keeps_the_patrol_endpoint_but_not_past_its_deadline():
    nav, field, me = nav_setup()
    idle = Steering("guard_lane")
    field.at = 1
    first = nav.keep_moving(me, field, idle, [])
    nav.sent(field.at, first.intent.point)
    until = nav.step[1]
    for t, enemies in ((1.1, [(100, 220)]), (1.2, [])):
        field.at = t
        d = nav.keep_moving(me, field, idle, enemies)
        assert d.path == first.path and nav.step[1] == until
        nav.sent(t, d.intent.point)
    field.at = 1.3
    blocked = nav.keep_moving(me, field, idle, [first.path[-1]])
    assert blocked.path != first.path
    assert segment_distance(first.path[-1], *blocked.path) >= 9.9


def test_drift_past_patrol_radius_only_allows_a_safe_return_to_the_circle():
    nav, field, me = nav_setup()
    nav.patrol = (74, 130)
    field.at = 1
    d = nav.keep_moving(me, field, Steering("guard_lane"), [])
    assert d.intent and dist(nav.patrol, d.path[-1]) <= 14
    assert dist(*d.path) <= 13
    field.hazards = [SimpleNamespace(point=(94, 130), radius=4)]
    field.at += .1
    assert not nav.keep_moving(me, field, Steering("guard_lane"), []).intent


def test_patrol_replans_sideways_when_last_bearing_and_received_heading_disagree():
    nav, field, me = nav_setup()
    nav.patrol = me.map
    nav.step = ("patrol", 1., (105, 130), False)
    nav.sent(.98, (-1., 0.))
    field.at = 1.1
    step = nav.keep_moving(me, field, Steering("guard_lane"), [])
    assert abs(step.intent.point[0]) < .5
    assert dist(nav.patrol, step.path[-1]) <= 14 and field.clear(*step.path)


@pytest.mark.parametrize(
    "reason",
    ["holding", "guard_lane", "arrived", "no_target", "unreachable", "rally_blocked"],
)
def test_patrol_is_local_and_revalidates_the_whole_segment(reason):
    nav, field, me = nav_setup()
    idle = Steering(reason)
    anchor = me.map
    for i in range(20):
        field.at = i * 0.2
        d = nav.keep_moving(me, field, idle, [])
        assert d.intent and d.reason == "patrol" and dist(anchor, d.path[-1]) <= 14
        assert nav.nav.finder._line_of_sight(*(nav.nav.cell(p) for p in d.path))
        me.map = tuple(a + 2 * b for a, b in zip(me.map, d.intent.point))
        nav.sent(field.at)
    tower = SimpleNamespace(point=d.path[-1], radius=3)
    field.hazards = [tower]
    d = nav.keep_moving(me, field, idle, [])
    assert not d.intent or segment_distance(tower.point, *d.path) > tower.radius


def test_stall_requires_receipts_and_a_clear_lateral_exit():
    nav, field, me = nav_setup()
    route = field.path_intent((me.map, (142, 130)), "map")
    for i in range(20):
        field.at = 0.1 * i
        assert nav.keep_moving(me, field, route, []) == route
    for i in range(20, 33):
        field.at = 0.1 * i
        d = nav.keep_moving(me, field, route, [])
        nav.sent(field.at)
    assert d.reason == "unstick" and abs(d.intent.point[0]) < 0.8
    field.exposed = True
    assert not nav.keep_moving(me, field, Steering("holding"), []).intent
    field.exposed = False
    assert nav.keep_moving(me, field, route, []) == route


def test_retreat_and_exclusive_states_override_patrol():
    nav, field, me = nav_setup()
    assert nav.keep_moving(me, field, Steering("guard_lane"), []).intent
    enemy = (113, 130)
    retreat = nav.keep_moving(
        me, field, Steering("retreat_blocked"), [enemy], retreat=True
    )
    assert retreat.intent.priority == 100 and retreat.intent.point[0] < 0
    for reason in (
        "takeoff",
        "attach_guard",
        "attached",
        "recall",
        "stuck_stop",
        "no_location",
    ):
        assert not nav.keep_moving(me, field, Steering(reason), []).intent


def test_wounded_overlay_requires_both_live_icons_without_promoting_form():
    from wzry_ai.detection.phone import TrainingHUD
    from wzry_ai.detection.vision import Vision
    from wzry_ai.runtime.frame_hub import Frame
    from wzry_ai.runtime.layout import Layout

    layout = Layout.load("data/layouts/phone-2400x1080-scrcpy-v2.json")
    training = TrainingHUD(("kai", "houyi", "yingzheng", "sunshangxiang"))
    training.locate = lambda im, boxes, bars, at: boxes
    reader = SimpleNamespace(
        fingerprint="ui", previous="unknown", observe=lambda _: Interface()
    )
    v = Vision(
        detectors={},
        training_hud=training,
        reader=reader,
        ui_hz=30,
        icon_reader=lambda im, ly, key: {"form": "unknown", "q": "ready", "e": "ready"},
    )
    boxes = (D("self", 120, 247, "yao"),)
    bars = (D("self", 969, 406, hp=20), D("enemy", 1200, 452, hp=90))
    v._detect = lambda role, im: boxes if role == "minimap" else bars
    image = np.zeros((864, 1920, 3), np.uint8)
    for name, color in (("q", (190, 172, 78)), ("e", (158, 152, 94))):
        x, y = map(round, layout.to_video(layout.taps[name]))
        image[y - 25 : y + 25, x - 25 : x + 25] = color
        image[y - 25 : y, x - 25 : x + 25] += 20
        image[y : y + 25, x - 25 : x + 25] -= 20
    v.observe(Frame(1, 1.0, image), layout)
    boxes = ()
    obs = v.observe(Frame(2, 5.5, image), layout)
    assert obs.signals["camera"] == "escape" and obs.signals["form"] == "unknown"
    image[y - 25 : y + 25, x - 25 : x + 25] = 0
    assert not v.observe(Frame(3, 5.6, image), layout).signals.get("camera")


def test_training_guard_only_patrols_with_a_live_visible_player():
    engine = start()
    ctx = engine.context
    ctx.field.home = (33, 330)
    ctx.lane_until = 5
    assert engine.step(phone(3)).world["navigation"] == "patrol"
    assert "move" not in actions(engine.step(phone(4, recall="casting")))
    assert "move" not in actions(engine.step(phone(5, hp=0)))


def test_explicit_enemy_death_does_not_continue_a_flee_vector():
    engine = start()
    assert motion(engine.step(crowd(3)))
    assert not engine.step(
        phone(4, hidden=True, bars=(D("enemy", 1300, 255, hp=0),))
    ).accepted


def test_even_fight_keeps_injured_ally_near_the_escape_line():
    enemies = (D("enemy", 730, 406, hp=88), D("enemy", 1208, 406, hp=92))
    high = D("ally", 969, 690, hp=98)
    low = D("ally", 969, 136, hp=25)
    first = start().step(crowd(3, bars=(*enemies, high, low)))
    assert motion(first).point[1] < -0.9
    second = start().step(
        crowd(3, bars=(*enemies, replace(high, hp=25), replace(low, hp=98)))
    )
    assert motion(second).point[1] > 0.9


def test_side_step_reverses_tangent_if_first_direction_is_blocked():
    engine = start()
    ally = D("ally", 969, 190, hp=85)
    first = engine.step(phone(3, hidden=True, bars=(ally,)))
    assert motion(first).point[0] > 0.9
    engine.context.field.hazards = [SimpleNamespace(point=(131, 241), radius=3)]
    other = engine.step(phone(4, hidden=True, bars=(ally,)))
    assert motion(other).point[0] < -0.9
    assert sum(i.action == "move" for i in other.proposed) == 1


def test_early_cooldowns_under_crowd_are_for_escape_only():
    engine = start()
    cut = camera_mode(
        crowd(46, hp=39, form="unknown", q="cooldown", e="cooldown", r="unknown"),
        "escape",
    )
    assert actions(engine.step(cut)) == {"move"}
    assert not engine.step(replace(cut, frame=47, at=4.7, bars=cut.bars[:1])).accepted


def test_retreat_during_fractional_cooldown_cannot_cast_or_relock():
    engine = start()
    for n in (45, 46, 47):
        o = camera_mode(crowd(n, hp=23, q="unknown", e="cooldown"), "escape")
        d = engine.step(o)
        assert d.world["navigation"] == "camera_retreat" and actions(d) == {"move"}
    assert not engine.step(
        camera_mode(crowd(48, hp=23, q="unknown", e="unknown"), "escape")
    ).accepted
    assert not engine.step(
        camera_mode(crowd(49, hp=75, q="unknown", e="cooldown"), "escape")
    ).accepted
    assert not engine.step(
        camera_mode(crowd(84, hp=23, q="unknown", e="cooldown"), "escape")
    ).accepted


def test_ground_recovery_requires_both_countdowns_own_portrait_and_a_live_glyph():
    from wzry_ai.detection.phone import TrainingHUD
    from wzry_ai.detection.vision import Vision
    from wzry_ai.runtime.frame_hub import Frame
    from wzry_ai.runtime.layout import Layout

    layout = Layout.load("data/layouts/phone-2400x1080-scrcpy-v2.json")
    training = TrainingHUD(("kai", "houyi", "yingzheng", "sunshangxiang"))
    training.locate = lambda im, boxes, bars, at: boxes
    reader = SimpleNamespace(
        fingerprint="ui", previous="unknown", observe=lambda _: Interface()
    )
    v = Vision(
        detectors={},
        training_hud=training,
        reader=reader,
        ui_hz=30,
        icon_reader=lambda *_: {
            "form": "unknown",
            "q": "unknown",
            "e": "ready",
            "r": "unknown",
        },
    )
    boxes = (D("self", 120, 247, "yao"),)
    bars = (D("self", 969, 406, hp=29), D("enemy", 1120, 405, hp=80))
    v._detect = lambda role, im: boxes if role == "minimap" else bars
    image = np.zeros((864, 1920, 3), np.uint8)
    x, y = map(round, layout.to_video(layout.taps["e"]))
    image[y - 24 : y + 24, x - 25 : x + 25] = (158, 152, 94)
    image[y - 24 : y + 24, x - 25 : x + 25 : 2] += 32
    image[y - 24 : y + 24, x - 24 : x + 25 : 2] -= 32
    for i, k in enumerate(("q", "r")):
        x, y = map(round, layout.to_video(layout.taps[k]))
        image[y - 24 : y + 24, x - 25 : x + 25] = 48
        image[y - 15 : y + 15, x - 5 : x + 5] = 235
        obs = v.observe(Frame(i + 1, i + 1, image), layout)
        if i == 0:
            assert obs.signals["form"] == "unknown"
    assert (
        obs.signals["form"],
        obs.signals["q"],
        obs.signals["e"],
        obs.signals["r"],
    ) == ("normal", "cooldown", "ready", "cooldown")
    boxes = ()
    assert v.observe(Frame(3, 3, image), layout).signals.get("form") != "normal"
    boxes = (D("self", 120, 247, "yao"),)
    x, y = map(round, layout.to_video(layout.taps["e"]))
    image[y - 24 : y + 24, x - 25 : x + 25] = 0
    assert v.observe(Frame(4, 4, image), layout).signals["form"] == "unknown"


def test_overlapping_portrait_during_deer_animation_only_preserves_the_escape_deadline():
    from wzry_ai.detection.phone import TrainingHUD
    from wzry_ai.detection.vision import Vision
    from wzry_ai.runtime.frame_hub import Frame
    from wzry_ai.runtime.layout import Layout

    layout = Layout.load("data/layouts/phone-2400x1080-scrcpy-v2.json")
    training = TrainingHUD(("kai", "houyi", "yingzheng", "sunshangxiang"))
    training.locate = lambda im, boxes, bars, at: boxes
    training.contested = lambda *_: True
    reader = SimpleNamespace(
        fingerprint="ui", previous="unknown", observe=lambda _: Interface()
    )
    v = Vision(
        detectors={},
        training_hud=training,
        reader=reader,
        ui_hz=30,
        icon_reader=lambda *_: {"form": "normal", "q": "ready", "e": "ready"},
    )
    boxes = (D("self", 120, 247, "yao"),)
    own = D("self", 969, 406, hp=29)
    enemy = D("enemy", 1120, 405, hp=80)
    bars = (own, enemy)
    v._detect = lambda role, im: boxes if role == "minimap" else bars
    image = np.zeros((864, 1920, 3), np.uint8)
    v.observe(Frame(1, 1, image), layout)

    def patch(q, e):
        for name, color in (("q", q), ("e", e)):
            x, y = map(round, layout.to_video(layout.taps[name]))
            image[y - 24 : y + 24, x - 25 : x + 25] = color
            image[y - 24 : y + 24, x - 25 : x + 25 : 2] += 34
            image[y - 24 : y + 24, x - 24 : x + 25 : 2] -= 34

    patch((202, 188, 150), (156, 155, 105))
    boxes = (D("self", 122, 248, "duoliya", confidence=0.85),)
    bars = (enemy,)
    masked = v.observe(Frame(2, 4.7, image), layout)
    assert (
        masked.ui.state == "unknown" and masked.minimap == boxes and not masked.signals
    )
    patch((200, 182, 74), (158, 152, 94))
    boxes = ()
    bars = (own, enemy)
    assert v.observe(Frame(3, 5.3, image), layout).signals["camera"] == "escape"
    assert not v.observe(Frame(4, 9.1, image), layout).signals


def test_quiet_rotation_keeps_carry_until_a_real_local_fight():
    from wzry_ai.detection.fusion import Entity
    from wzry_ai.movement.navigation import Targets

    targets = Targets({"priority_heroes": ["李元芳", "阿轲"]}, (19, 19))
    me = Entity("s", "yao", "self", (61, 194), (969, 406), 94, 0.96, "both")
    carry = Entity("a", "liyuanfang", "ally", (254, 326), None, None, 0.95, "minimap")
    jungler = Entity("b", "ake", "ally", (79, 175), (1360, 170), 92, 0.96, "both")

    def pick(t, peers, enemies=()):
        return targets.choose(me, peers, t, {}, roster=True, enemies=enemies)[0]

    assert pick(1, [carry]) == carry
    assert pick(2, [carry, jungler]) == carry
    assert pick(2.5, [jungler]) is None
    assert pick(3, [carry, jungler]) == carry
    foe = replace(jungler, team="enemy", key="kai", id="enemy", map=(82, 174))
    assert pick(4, [jungler, carry], [foe]) == jungler
    assert pick(6, [jungler, replace(carry, hp=0)]) == jungler


def test_margin_step_leads_towards_route_and_rejects_wall_enemy_or_tower():
    from wzry_ai.resources.maps import NavigationMap

    grid = np.zeros((210, 210), np.uint8)
    grid[75:130, :27] = 1
    m = NavigationMap.from_grid(grid)
    field = Field(m, (19, 19))
    walker = Navigator(m, field.scale, {"follow_distance": 250})
    me = SimpleNamespace(map=m.pixel((29, 100)))
    goal = m.pixel((31, 145))
    step = walker.resume_route(me, goal, field, [])
    assert step.reason == "resume_route" and step.intent.point[1] > 0.7
    assert dist(*step.path) <= 10 and m.layers.is_walkable(*m.cell(step.path[-1]))
    assert walker.resume_route(me, goal, field, [(60, 175)]) is None
    field.hazards = [SimpleNamespace(point=me.map, radius=8)]
    assert walker.resume_route(me, goal, field, []) is None
    field.hazards = []
    me.map = m.pixel((26, 100))
    assert walker.resume_route(me, goal, field, []) is None


def test_missing_escort_follows_last_safe_position_without_resetting_progress():
    engine = Engine(nav=board(), practice=True, rally=(45, 135))
    for n in range(1, 13):
        obs = battle(n, ally_x=157, signals={"roster": "verified", "r": "cooldown"})
        obs = replace(obs, bars=obs.bars[:1], minimap=obs.minimap if n <= 2 else obs.minimap[:1])
        d = engine.step(obs)
        sent(engine, d, obs)
        if 3 <= n <= 10:
            assert d.world["selection"] == "missing_hold"
            assert d.world["navigation"] == "escort_route"
            assert actions(d) == {"move"} and motion(d).point[0] > .95
            assert engine.context.navigator.goal == "houyi"
            assert engine.context.navigator.started == .2
    assert d.world["navigation"] not in {"escort_route", "rally"}


@pytest.mark.parametrize("stop", ["tower", "enemy", "expired", "unsent", "switch", "jump", "none"])
def test_fork_keeps_a_safe_leg_with_the_same_moving_escort_only(stop):
    nav, field, me = nav_setup()
    goal = (154, 154)
    first = field.path_intent((me.map, (123, 130)), "avoid_tower")
    reverse = field.path_intent((me.map, (74, 130)), "avoid_tower")
    assert nav.escort_step(me, "houyi", goal, first, field, []) is first
    if stop != "unsent":
        nav.sent(0)
    field.at = .1
    if stop == "expired":
        field.at = .8
        nav.sent(.7)
    if stop == "tower":
        field.hazards = [SimpleNamespace(point=(110, 130), radius=4)]
    key = "ake" if stop == "switch" else "houyi"
    enemies = [(151, 130)] if stop == "enemy" else []
    goal = (100, 190) if stop == "jump" else (155, 155)
    d = nav.escort_step(me, key, goal, reverse, field, enemies)
    if stop == "none":
        assert d.reason == "escort_route" and d.intent.point == (1, 0)
        assert nav.leg[-1] == .75
    else:
        assert d == reverse


@pytest.mark.parametrize("continuous", [False, True])
def test_mount_flash_abstains_without_refreshing_either_clock(continuous):
    from wzry_ai.detection.phone import TrainingHUD
    from wzry_ai.detection.vision import Vision
    from wzry_ai.runtime.frame_hub import Frame
    from wzry_ai.runtime.layout import Layout

    layout = Layout.load("data/layouts/phone-2400x1080-scrcpy-v2.json")
    hud = TrainingHUD(("miyue", "ake", "zhenji", "liyuanfang"))
    hud.locate = lambda im, boxes, bars, at: boxes
    v = Vision(
        detectors={}, training_hud=hud, ui_hz=30,
        reader=SimpleNamespace(fingerprint="ui", previous="unknown", observe=lambda _: Interface()),
        icon_reader=lambda im, ly, key: dict(form=form) if key == "yao" else {},
    )
    image = np.zeros((864, 1920, 3), np.uint8)
    peer = D("ally", 73, 225, "liyuanfang")
    mini = (D("self", 100, 229, "yao"), peer)
    bars = (D("self", 969, 406, hp=95),)
    v._detect = lambda role, im: mini if role == "minimap" else bars
    form = "normal"
    v.observe(Frame(1, 1, image), layout)
    mini, bars, form = (peer,), (D("ally", 968, 586, hp=73),), "attached"
    v.observe(Frame(2, 1.2, image), layout)
    saved = v.last_attached, v.last_rider
    assert all(saved)
    flash = D("self", 300, 330, "aguduo", confidence=.812)
    mini = (peer, flash)
    blocked = v.observe(Frame(3, 1.33, image), layout)
    assert blocked.ui.state == "unknown" and not blocked.signals
    assert flash in blocked.minimap and (v.last_attached, v.last_rider) == saved
    mini = (peer,)
    assert v.observe(Frame(4, 1.45, image), layout).signals["form"] == "attached"
    mini = (peer, flash)
    if continuous:
        saved = v.last_attached, v.last_rider
        for n, at in enumerate((1.59, 1.72, 1.86, 2.04), 5):
            blocked = v.observe(Frame(n, at, image), layout)
            assert blocked.ui.state == "unknown" and not blocked.signals
            assert (v.last_attached, v.last_rider) == saved
    v.observe(Frame(9, 2.15 if continuous else 1.8, image), layout)
    assert v.last_attached is v.last_rider is None


def test_three_countdowns_only_permit_retreat_after_confirmed_landing():
    from wzry_ai.detection.phone import TrainingHUD
    from wzry_ai.detection.vision import Vision
    from wzry_ai.runtime.frame_hub import Frame
    from wzry_ai.runtime.layout import Layout

    layout = Layout.load("data/layouts/phone-2400x1080-scrcpy-v2.json")
    hud = TrainingHUD(("miyue", "ake", "zhenji", "liyuanfang"))
    hud.locate = lambda im, boxes, bars, at: boxes
    v = Vision(
        detectors={}, training_hud=hud, ui_hz=30,
        reader=SimpleNamespace(fingerprint="ui", previous="unknown", observe=lambda _: Interface()),
        icon_reader=lambda *_: dict(form="unknown", q="unknown", e="unknown", r="unknown"),
    )
    bars = (D("self", 969, 406, hp=28), D("enemy", 1020, 440, hp=80))
    v._detect = lambda role, im: () if role == "minimap" else bars
    image = np.zeros((864, 1920, 3), np.uint8)
    for key in "qer":
        x, y = map(round, layout.to_video(layout.taps[key]))
        image[y-24:y+24, x-25:x+25] = 48
        image[y-15:y+15, x-5:x+5] = 235
    assert not v.observe(Frame(1, 1, image), layout).signals.get("camera")
    v.last_attached = (layout.fingerprint, 1)
    obs = v.observe(Frame(2, 1.1, image), layout)
    assert obs.signals.get("camera") == "escape"
    assert all(obs.signals[key] == "cooldown" for key in "qer")
    assert obs.signals["form"] == "unknown"


def test_passive_across_landing_deadline_only_preserves_escape():
    from wzry_ai.detection.attachment import landing_recent

    assert not landing_recent(7.3, 1, None)
    assert not landing_recent(7.3, 1, 6.5)
    assert landing_recent(7.3, 1, 6.95)
    assert not landing_recent(9.1, 1, 9)
    assert landing_recent(10, 1, 6.9, 6.9)
    assert not landing_recent(10, 1, 6.9, 5)
    assert not landing_recent(11.1, 1, 8, 8)


@pytest.mark.parametrize("gap, count, keep", [(.25, 2, True), (.46, 2, False), (.25, 1, False)])
def test_mixed_portrait_in_confirmed_passive_preserves_only_landing_time(gap, count, keep):
    import cv2

    from wzry_ai.detection.attachment import RiderTrack
    from wzry_ai.detection.phone import TrainingHUD
    from wzry_ai.detection.vision import Vision
    from wzry_ai.runtime.frame_hub import Frame
    from wzry_ai.runtime.layout import Layout

    ly = Layout.load("data/layouts/phone-2400x1080-scrcpy-v2.json")
    hud = TrainingHUD(("kai", "houyi", "yingzheng", "sunshangxiang"))
    hud.locate = lambda im, boxes, bars, at: boxes
    vision = Vision(
        detectors={}, training_hud=hud, ui_hz=30,
        reader=SimpleNamespace(fingerprint="test", previous="unknown", observe=lambda _: Interface()),
    )
    boxes = ()
    bars = (D("enemy", 1211, 494, hp=80), D("enemy", 1343, 274, hp=73))[:count]
    vision._detect = lambda role, im: boxes if role == "minimap" else bars
    image = np.zeros((864, 1920, 3), np.uint8)
    vision.observe(Frame(1, 1, image), ly)
    vision.last_attached = ly.fingerprint, 1
    vision.landing_passive_at = vision.disabled_at = 7
    for button, color in (("q", (202, 188, 150)), ("e", (156, 155, 105))):
        x, y = map(round, ly.to_video(ly.taps[button]))
        tile = image[y-24:y+24, x-25:x+25]
        tile[:] = color
        tile[:, ::2] += 34
        tile[:, 1::2] -= 34
    mini = np.zeros((380, 360, 3), np.uint8)
    cv2.ellipse(mini, (38, 217), (19, 19), 0, 0, 90, (0, 200, 0), 3)
    cv2.ellipse(mini, (38, 217), (19, 19), 0, 92, 355, (0, 0, 220), 3)
    image[:324, 77:402] = cv2.resize(mini, (325, 324))
    boxes = (D("self", 38, 217, "huangzhong", confidence=.95),)
    obs = vision.observe(Frame(2, 7 + gap, image), ly)
    assert obs.minimap == boxes
    assert (obs.ui.source == "passive_overlap") is keep
    if keep:
        assert obs.ui.state == "unknown" and not obs.signals
        assert vision.last_attached == (ly.fingerprint, 1) and vision.landing_passive_at == 7
    for evidence in (obs, redact(obs, 2, 1, obs.at)):
        tracker = RiderTrack((19, 19))
        tracker.last_ride, tracker.passive_at, tracker.disabled_at = 1, 7, 7
        assert not tracker.observe(evidence) and tracker.center is None
        assert tracker.last_ride == (1 if keep else None)
        if keep:
            assert tracker.passive_at == 7
            assert not tracker.observe(replace(evidence, at=7.5))
            assert tracker.last_ride is None


@pytest.mark.parametrize("pair,gap,confirmed", [(True, False, True), (False, False, False), (True, True, False)])
def test_two_glimpses_only_buy_time_for_a_fresh_triple(pair, gap, confirmed):
    from wzry_ai.detection.attachment import RiderTrack

    track = RiderTrack((19, 19))
    decision = SimpleNamespace(world={"entities": [
        {"id": "a", "team": "ally", "key": "houyi", "map": (112, 130)}
    ]})
    track.sent(battle(1, at=0, signals={"roster": "verified"}), decision, "a")
    for n in range(1, 108):
        marked = n == 57 or (pair and n == 58) or n >= 105
        obs = ride(n, host=marked)
        if gap and 75 <= n <= 79:
            obs = replace(obs, bars=())
        result = track.observe(obs)
        if n < 107 or not confirmed:
            assert result is None and track.center is None
    assert bool(result and result.host == "houyi") == confirmed


def test_attached_multienemy_short_window_prefers_e_then_q_and_rechecks_cooldown():
    engine = Engine(nav=board(), practice=True, aim=True)
    engine.step(battle(1))
    obs = battle(2, ally_hp=32, signals={"roster": "verified"})
    sent(engine, engine.step(obs), obs)
    assert engine.step(ride(3, host=True)).world["rider_host"] == "houyi"
    for n in range(4, 34):
        obs = ride(n, e="cooldown" if 14 <= n < 33 else "ready")
        obs = replace(obs, bars=(*obs.bars, D("enemy", 935, 231, hp=76)))
        d = engine.step(obs)
        if n in (13, 33):
            assert actions(d) == {"cast_e"}
            sent(engine, d, obs)
        if n == 14:
            assert actions(d) == {"cast_q"}
            sent(engine, d, obs)
        if 14 < n < 33:
            assert "cast_e" not in actions(d)


@pytest.mark.parametrize("visible", [True, False])
def test_repeat_e_wins_a_single_frame_after_countdown_in_both_writer_paths(monkeypatch, visible):
    engine = Engine(nav=board(), practice=True)
    log, transport = writer()
    monkeypatch.setattr("wzry_ai.control.dispatch.monotonic", lambda: obs.at)
    monkeypatch.setattr("wzry_ai.control.permissions.monotonic", lambda: obs.at)
    try:
        for n in range(1, 27):
            if n <= 2:
                obs = battle(n, ally_hp=32, signals={"roster": "verified"})
            else:
                obs = ride(
                    n, host=visible or n <= 14,
                    q="cooldown" if 14 <= n < 24 else "ready",
                    e="cooldown" if 15 <= n < 24 else "ready",
                )
                if n not in (13, 14, 24, 26):
                    obs = replace(obs, bars=obs.bars[:1])
            obs = replace(obs, layout=layout.fingerprint)
            d = engine.step(obs)
            engine.feedback(obs, transport.apply(obs, d))
            if n == 24:
                assert d.world["navigation"] == ("attached" if visible else "camera_attached")
                assert actions(d) == {"cast_e"}
            if n == 25:
                assert not d.accepted
        assert [c for c in log.calls if c.startswith("cast_")] == [
            "cast_q", "cast_e", "cast_e", "cast_q",
        ]
    finally:
        transport.stop()


@pytest.mark.parametrize(
    "case", ["unsent", "flash", "late", "gap", "detach", "attach_teammate", "deer", "normal", "far"]
)
def test_repeat_e_needs_a_confirmed_cast_on_the_same_ride_and_a_live_target(case):
    engine = Engine(nav=board(), practice=True, aim=True)
    engine.step(battle(1))
    obs = battle(2, ally_hp=32, signals={"roster": "verified"})
    sent(engine, engine.step(obs), obs)
    first = ride(3, host=True, q="cooldown")
    d = engine.step(first)
    assert actions(d) == {"cast_e"}
    if case != "unsent":
        sent(engine, d, first)
    policy = engine.context.policy
    for n in range(4, 18):
        cd = n == 4 if case == "flash" else n >= 14 if case == "late" else True
        engine.step(ride(n, host=True, e="cooldown" if cd else "ready"))
    if case in {"attach_teammate", "detach"}:
        policy.sent(case, 1.71)
    if case in {"deer", "normal"}:
        policy.adjust(1.71, {"form": case, "roster": "verified"})
    if case == "gap":
        policy.adjust(3.4, {"form": "attached", "roster": "verified"})
        assert policy.ride_e_samples is None
        return
    back = ride(18, host=True)
    if case == "far":
        back = replace(back, bars=(back.bars[0], replace(back.bars[1], x=1740)))
    assert actions(engine.step(back)) == {"cast_q"}


def test_long_ride_pan_only_waits_and_cannot_grant_a_cast_or_landing():
    from wzry_ai.detection.attachment import RiderTrack

    tracker = RiderTrack((19, 19))
    tracker.flight_at = 0
    tracker.last_form_at = 79.9
    tracker.confirmed_host = "houyi"
    for n in range(800, 843):
        obs = ride(n, host=n == 800)
        obs = replace(obs, bars=(replace(obs.bars[0], x=1031, y=522), *obs.bars[1:]))
        assert not tracker.observe(obs)
        assert tracker.center is tracker.last_anchor is tracker.last_ride is None
        assert tracker.bridging(obs) == (n <= 840)


def test_long_ride_pan_after_a_real_anchor_cannot_renew_it():
    from wzry_ai.detection.attachment import RiderTrack

    tracker = RiderTrack((19, 19))
    tracker.flight_at = 0
    tracker.last_form_at = tracker.last_anchor = 80
    tracker.confirmed_host = "houyi"
    for n in range(801, 904):
        obs = ride(n)
        obs = replace(obs, bars=(replace(obs.bars[0], x=1031, y=522), *obs.bars[1:]))
        assert not tracker.observe(obs)
        assert tracker.center is tracker.last_ride is None
        assert tracker.last_anchor == 80
        assert tracker.bridging(obs) == (n <= 900)
        assert not tracker.bridging(replace(obs, signals={**obs.signals, "form": "unknown"}))


def test_defence_does_not_pick_a_remote_replacement_on_a_brief_overlap():
    from wzry_ai.detection.fusion import Entity
    from wzry_ai.movement.navigation import Targets

    targets = Targets({"priority_heroes": ["孙尚香", "小乔"]}, (19, 19))
    me = Entity("s", "yao", "self", (61, 194), (969, 406), 93, .98, "both")
    ally = Entity("a", "sunshangxiang", "ally", (68, 191), None, 80, .93, "minimap")
    mage = replace(ally, id="b", key="xiaoqiao", map=(186, 89))
    foe = replace(ally, id="e", team="enemy", key="kai", map=(91, 207))

    def pick(at, peers):
        return targets.choose(me, peers, at, {}, roster=True, enemies=[foe])[0]

    assert pick(1, [ally, mage]) == ally
    assert pick(1.7, [mage]) is None
    assert pick(1.8, [replace(mage, id="c", key="houyi", map=(75, 194))]).id == "c"


def test_green_map_signal_requires_a_filled_centre_and_no_portrait_ring():
    import cv2
    from wzry_ai.detection.phone import TrainingHUD

    wrong = D("self", 208, 244, "zhuangzhou", confidence=.904)
    image = np.zeros((380, 360, 3), np.uint8)
    assert not TrainingHUD.green_ping(image, wrong)
    cv2.circle(image, (208, 244), 8, (120, 217, 55), -1)
    assert TrainingHUD.green_ping(image, wrong)
    cv2.circle(image, (208, 244), 19, (120, 217, 55), 6)
    assert not TrainingHUD.green_ping(image, wrong)


def test_sidestep_uses_a_recent_sent_heading_only_inside_the_safe_set():
    nav, field, me = nav_setup()
    field.at = 1.1
    nav.sent(1, (-1, 0))
    step = nav.keep_moving(me, field, Steering("holding"), [(100, 100)])
    assert step.intent.point[0] < -.5
    field.hazards = [SimpleNamespace(point=(94, 130), radius=5)]
    field.at = 1.2
    safe = nav.keep_moving(me, field, Steering("holding"), [(100, 100)])
    assert not safe.intent or field.clear(*safe.path)


def test_retreat_follows_one_side_of_a_wall_and_rechecks_the_next_step():
    nav, field, me = nav_setup()
    me.hp, me.screen, field.home = 21, (969, 406), (250, 133)
    for me.map in ((140, 130), (143, 130), (143, 128), (139, 129)):
        step = field.retreat(me, [(90, 130)], [])
        assert step.reason == "retreat_detour" and step.intent.priority == 100
        assert step.intent.point[1] < -.7 and dist(*step.path) <= 10.001
        assert nav.nav.finder._line_of_sight(*(nav.nav.cell(p) for p in step.path))
    field.hazards = [SimpleNamespace(point=step.path[1], radius=4)]
    other = field.retreat(me, [(90, 130)], [])
    assert not other.intent or field.clear(*other.path[:2])
    field.hazards = []
    pursuer = (161, 114)
    escape = field.retreat(me, [pursuer], [])
    assert escape.reason == "retreat_escape"
    assert dist(escape.path[1], pursuer) > dist(me.map, pursuer)


@pytest.mark.parametrize("enemy_x, mode", [(55, "sidestep"), (56, "retreat")])
def test_missing_escort_at_medium_distance_still_checks_the_nearest_threat(enemy_x, mode):
    engine = Engine(nav=board(), practice=True, scale=(16, 16))
    for n in range(1, 5):
        obs = battle(n, enemy=True, ally_x=161, signals={"roster": "verified"})
        own, ally, foe = obs.minimap
        mini = (own, replace(foe, x=enemy_x)) + ((ally,) if n < 4 else ())
        obs = replace(obs, minimap=mini, bars=obs.bars[:1])
        d = engine.step(obs)
        sent(engine, d, obs)
    assert d.world["selection"] == "missing_hold"
    assert d.world["navigation"] == mode


def test_blinking_lane_partner_keeps_a_healthy_support_local_until_danger():
    engine = Engine(nav=board(), practice=True)
    for n in range(1, 9):
        obs = battle(n, enemy=True, ally_x=126, hp=95 if n < 8 else 23,
                     signals={"roster": "verified", "r": "cooldown"})
        mini = obs.minimap if n < 4 else (obs.minimap[0], obs.minimap[2])
        obs = replace(obs, bars=obs.bars[:1], minimap=mini)
        d = engine.step(obs)
        sent(engine, d, obs)
        if 4 <= n < 8:
            assert d.world["selection"] == "missing_hold"
            assert d.world["navigation"] == "sidestep" and dist(*d.world["path"]) <= 10.01
        if n == 8:
            assert d.world["battle"] == "retreat" and motion(d).priority == 100


@pytest.mark.parametrize("deer", [True, False])
def test_only_verified_passive_extends_escape_and_never_enables_spells(deer):
    engine = start()
    wait = camera_mode(crowd(75), "disabled")
    wait = replace(wait, bars=wait.bars[1:])
    if deer:
        wait.signals["passive"] = "deer"
    assert not engine.step(wait).accepted
    assert ("passive" in redact(wait, 75, 1, 7.5).signals) == deer
    landing = engine.step(camera_mode(crowd(89, hp=18), "escape"))
    assert actions(landing) == ({"move"} if deer else set())
    assert not engine.step(camera_mode(crowd(127, hp=18), "escape")).accepted


@pytest.mark.parametrize("witness", ["full", "partial", "conflict", "jump", "unconfirmed"])
def test_live_markers_must_match_the_confirmed_host_across_three_frames(witness):
    from wzry_ai.detection.attachment import RiderTrack

    track = RiderTrack((19, 19))
    track.flight_at, track.last_form_at = 0, 80.0
    if witness != "unconfirmed":
        track.confirmed_host = "houyi"
    track.observe(ride(801))
    track.observe(ride(802))
    for n in range(803, 806):
        if witness == "full":
            obs = ride(n, host=True)
        else:
            marker = "houyi,112,130"
            if n == 804:
                if witness == "conflict":
                    marker = "kai,112,130"
                if witness == "jump":
                    marker = "houyi,186,130"
            obs = ride(n, rider_marker=marker)
        assert not track.observe(obs)
        assert bool(track.center) == (n == 805 and witness in {"partial", "full"})
    if track.center:
        assert track.last_ride == 80.5
        unclear = ride(806, rider_marker="houyi,112,130")
        track.observe(replace(unclear, bars=()))
        assert track.center is None and track.last_ride == 80.5


@pytest.mark.parametrize("count,gap,eligible", [(3, .2, True), (2, .2, False), (3, .4, False)])
def test_early_shield_break_can_only_grant_a_fresh_landing(count, gap, eligible):
    from wzry_ai.detection.attachment import RiderTrack
    from wzry_ai.movement.camera import CameraTrack, camera_actions

    rider = RiderTrack((19, 19))
    rider.sent(battle(1, at=0, signals={"roster": "verified"}), SimpleNamespace(
        world={"entities": [{"id": "a", "team": "ally", "key": "houyi", "map": (112, 130)}]}
    ), "a")
    for n in range(16 - count, 16):
        assert not rider.observe(ride(n)) and not rider.center
    weak = ride(16)
    rider.observe(replace(weak, bars=(replace(weak.bars[0], confidence=.91),)))
    landing = replace(camera_mode(crowd(20, hp=19), "escape"), at=1.5 + gap)
    assert not rider.observe(landing) and not rider.confirmed_host
    track = CameraTrack((19, 19))
    track.observe(landing)
    result = camera_actions(landing, track, False, rider=rider)
    assert bool(result) == eligible
    if result:
        assert [i.action for i in result[1]] == ["move"]


@pytest.mark.parametrize("offset,eligible", [(8, True), (70, False)])
def test_landing_after_camera_pan_needs_the_requested_face_and_live_mount_icon(offset, eligible):
    from wzry_ai.detection.attachment import RiderTrack

    rider = RiderTrack((19, 19))
    rider.sent(battle(1, at=0, signals={"roster": "verified"}), SimpleNamespace(
        world={"entities": [{"id": "a", "team": "ally", "key": "houyi", "map": (112, 130)}]}
    ), "a")
    for n in range(14, 17):
        obs = ride(n)
        obs = replace(obs, bars=(), minimap=(D("ally", 112 + offset, 130, "houyi"),))
        assert not rider.observe(obs) and not rider.center and not rider.last_ride
    landing = camera_mode(crowd(17, hp=32, form="unknown"), "disabled")
    assert not rider.observe(landing) and not rider.confirmed_host
    assert (rider.last_ride is not None) == eligible
