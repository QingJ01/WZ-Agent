"""Current-frame witnesses for the opt-in phone layout and measured map corrections."""

from pathlib import Path
import os
import subprocess
import sys
from dataclasses import replace

import cv2
import numpy as np
import pytest
from wzry_ai.detection.phone import TrainingHUD
from wzry_ai.detection.fusion import Entity
from wzry_ai.detection.model2_detector import green_health_bar
from wzry_ai.movement.field import Field
from wzry_ai.movement.navigation import Navigator
from wzry_ai.resources.maps import NavigationMap
from wzry_ai.runtime.contracts import Detection, Observation
from wzry_ai.runtime.layout import Layout

ROOT = Path(__file__).resolve().parents[1]
ALLIES = ("kai", "xiahoudun", "wangzhaojun", "ailin")


def test_opt_in_layout():
    hud = TrainingHUD(ALLIES)
    assert not hud.calibrated(
        Layout.load(ROOT / "data/layouts/phone-2400x1080-scrcpy.json")
    )
    assert hud.calibrated(
        Layout.load(ROOT / "data/layouts/phone-2400x1080-scrcpy-v2.json")
    )
    with pytest.raises(ValueError):
        TrainingHUD((*ALLIES[:3], "yao"))
    with pytest.raises(ValueError):
        TrainingHUD((*ALLIES[:3], "kai"))


def test_phone_green_and_mana():
    hsv = np.zeros((32, 154, 3), np.uint8)
    read = green_health_bar.calculate_health_percentage
    hsv[21:29, :] = [112, 230, 210]
    assert read(hsv, 154, missing=None) is None
    hsv[2:18, 1:151] = [60, 210, 215]
    hsv[2:18, 31:33] = 0
    assert read(hsv, 154, missing=None) == 100
    hsv[2:18, 43:] = 0
    assert 25 <= read(hsv, 154, missing=None) < 30


def test_actual_dismount_margin_and_retreat(tmp_path):
    dest = tmp_path / "map"
    subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts/build_phone_map.py"),
            str(dest),
            "--revision",
            "2",
        ],
        check=True,
    )
    m = NavigationMap.load(dest)
    f = Field(m, (19, 19))
    n = Navigator(m, (19, 19), {"follow_distance": 0})
    for point in [(67.5, 227.5), m.pixel((34, 127)), m.pixel((33, 128))]:
        me = Entity("s", "yao", "self", point, (969, 406), 91, 0.95, "both")
        s = n.rendezvous(me, (150, 197), 1, f, ())
        assert s.reason == "clear_margin" and s.path[-1][0] < point[0]
        assert (
            f.retreat(replace(me, hp=22), [(point[0] + 12, point[1])], []).reason
            == "retreat_margin"
        )
    assert m.layers.binary_grid[127, 35] and m.layers.binary_grid[175, 57]
    assert not list(f.margin_exits(m.pixel((35, 127)), (35, 127)))


@pytest.fixture
def pictures():
    folder = os.environ.get("WZRY_PHONE_CAPTURE_202743")
    if not folder:
        pytest.skip("Requires the local third training capture")
    return Path(folder)


def mini(folder, n):
    return cv2.resize(cv2.imread(str(folder / f"mapframes/{n:06}.jpg")), (360, 380))


def test_phone_session_green_ring(pictures):
    import json

    hud = TrainingHUD(ALLIES)
    rows = []
    for line in (pictures / "match.jsonl").open():
        if '"observation"' not in line:
            continue
        o = Observation.from_dict(json.loads(line)["observation"])
        if o.frame > 4300:
            break
        if o.frame < 4109 or not (pictures / f"mapframes/{o.frame:06}.jpg").exists():
            continue
        rows.append(hud.locate(mini(pictures, o.frame), o.minimap, o.bars, o.at))
    mine = [d for d in rows[-1] if d.team == "self"]
    assert len(mine) == 1 and mine[0].point == (114, 304) and mine[0].key == "yao"
    assert not any(
        d.team == "self" for d in hud.locate(mini(pictures, 4300), (), (), o.at + 0.1)
    )
    hud.reset()
    assert hud.green is None


@pytest.mark.parametrize("number,key", [(6179, "wangzhaojun"), (10801, "ailin")])
def test_phone_antlers(pictures, number, key):
    hud = TrainingHUD(ALLIES)
    im = mini(pictures, number)
    false = Detection("ally", 147, 190, "duoliya", confidence=0.99)
    for t in (0, 0.1):
        results = hud.locate(im, (false,), (), t)
        assert not any(m.key == "duoliya" for m in results)
    assert hud.host == key
    assert any(m.key == key and m.team == "ally" for m in results)
    hud.locate(mini(pictures, 4300), (), (), 0.2)
    assert not hud.host


def test_offer_needs_multiple_frames_and_wallet(pictures):
    hud = TrainingHUD(ALLIES)
    image = cv2.resize(cv2.imread(str(pictures / "game-002645.jpg")), (1920, 1080))
    signals = {}
    hud.shop(image, 0, signals)
    assert not signals
    hud.shop(image, 0.2, signals)
    assert signals["buy_item"] == "ready"
    image[0:55, 1730:1790] = 0
    for t in (0.3, 0.4, 0.5):
        signals = {}
        hud.shop(image, t, signals)
        assert signals.get("buy_item") != "ready"
    assert signals["buy_item"] == "gone"


def test_lane_wall_with_live_calibration(tmp_path):
    from wzry_ai.detection.arena import ArenaReader

    dest = tmp_path / "map"
    subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts/build_phone_map.py"),
            str(dest),
            "--revision",
            "3",
        ],
        check=True,
    )
    m = NavigationMap.load(dest)
    arena = ArenaReader(ROOT / "data/layouts/phone-2400x1080-arena-v3.json", m)
    assert arena.summary()["enemy_towers"] == 9
    field = Field(m, (19, 19))
    nav = Navigator(m, (19, 19), {"follow_distance": 0})
    for p in ((172, 301), (172.5, 301.5), (176.5, 301.5)):
        me = Entity("s", "yao", "self", p, (969, 407), 94, 0.95, "both")
        result = nav.rendezvous(me, (150, 197), 1, field, ())
        assert result.reason == "clear_margin"
        assert result.path[-1][1] >= p[1] or result.path[-1][0] > p[0]
        assert m.layers.is_walkable(*m.cell(result.path[-1]))
    assert m.layers.binary_grid[175, 99] and m.layers.binary_grid[166, 96]


def test_roster_local_teammate_survives_brief_occlusion():
    from wzry_ai.movement.navigation import Targets

    selector = Targets({"priority_heroes": ["孙尚香"]}, (19, 19))
    me = Entity("s", "yao", "self", (190, 320), (969, 407), 94, 0.95, "both")
    carry = Entity(
        "a1", "sunshangxiang", "ally", (217, 315), None, None, 0.95, "minimap"
    )
    mage = Entity("a2", "xishi", "ally", (145, 196), None, None, 0.95, "minimap")

    def select(t, *team):
        return selector.choose(me, team, t, {}, roster=True)[0]

    assert select(1, carry, mage) == carry
    assert select(1.7, mage) is None
    assert select(1.9, replace(carry, id="a3"), mage).key == carry.key
    assert select(3.5, mage) == mage


@pytest.fixture
def fourth():
    folder = os.environ.get("WZRY_PHONE_CAPTURE_210938")
    if not folder:
        pytest.skip("Requires the local fourth training capture")
    return Path(folder)


def test_level_four_five_gold_ultimate(fourth):
    from wzry_ai.detection.vision import read_icons

    layout = Layout.load(ROOT / "data/layouts/phone-2400x1080-scrcpy-v2.json")
    for n in [6072, 8351, 6590]:
        image = cv2.resize(cv2.imread(str(fourth / f"game-{n:06}.jpg")), (1920, 1080))
        assert (read_icons(image, layout, "yao")["level_ult"] == "ready") == (n != 6590)


def test_highlighted_upgrade_vs_empty_slot(fourth):
    from wzry_ai.detection.phone import _offer

    for a, b, expected in (
        (6000, 7200, True),
        (1200, 2500, False),
        (3200, 4200, False),
    ):
        samples = [p for p in (fourth / "shop").glob("*.jpg") if a < int(p.stem) < b]
        assert samples
        for p in samples:
            screen = np.zeros((1080, 1920, 3), np.uint8)
            screen[:243, 1615:1825] = cv2.resize(cv2.imread(str(p)), (210, 243))
            assert (_offer(screen) is not None) == expected


def test_isolated_support_leaves_before_overlapping_icons():
    from tests.test_episode_engine import board, battle
    from wzry_ai.battle.engine import Engine

    e = Engine(nav=board(), practice=True)
    for n in range(1, 5):
        obs = battle(
            n, hp=94 if n < 3 else 83, enemy=True, signals={"roster": "verified"}
        )
        obs = replace(
            obs,
            minimap=(
                obs.minimap[0],
                obs.minimap[2],
                Detection("ally", 170, 255, "houyi"),
            ),
            bars=(obs.bars[0], obs.bars[2]),
        )
        result = e.step(obs)
        if n >= 3:
            assert result.world["battle"] == "retreat"
            assert result.world["navigation"].startswith("retreat")
            assert any(i.action == "move" for i in result.accepted)


def test_phone_cooldown_witness_is_not_a_ready_icon(fourth):
    from wzry_ai.detection.phone import cooldown_digit

    for n, state in [
        (4924, [False, False]),
        (4991, [True, False]),
        (5100, [True, True]),
    ]:
        im = cv2.imread(str(fourth / f"hud/{n:06}.jpg"))
        assert [
            cooldown_digit(cv2.resize(im[28:68, 39 + i * 128 : 89 + i * 128], (50, 50)))
            for i in range(2)
        ] == state


def test_takeoff_camera_gap_and_marked_host_feedback():
    from tests.test_episode_engine import battle, board, sent
    from wzry_ai.battle.engine import Engine

    e = Engine(nav=board(), practice=True)
    e.step(battle(1))
    o = battle(2, ally_hp=35)
    d = e.step(o)
    assert any(a.action == "attach_teammate" for a in d.accepted)
    sent(e, d, o)
    o = battle(3, signals={"form": "attached"})
    e.step(replace(o, bars=()))
    o = battle(4, signals={"form": "attached", "rider_host": "houyi"})
    o = replace(
        o,
        minimap=o.minimap[1:],
        bars=(Detection("ally", 969, 586, hp=75), Detection("enemy", 1140, 545, hp=75)),
    )
    d = e.step(o)
    assert d.world["rider_host"] == "houyi" and d.world["rider_match"]
    assert d.world["host_id"] is None and not d.world["can_detach"]
    assert d.accepted and all(i.action in ("cast_q", "cast_e") for i in d.accepted)
    assert any(row.get("target_feedback") == "correct" for row in d.world["feedback"])


def test_calibration_resolves_legacy_aliases_and_role_variants():
    hud = TrainingHUD(("zhouyv", "chicha", "liushan", "yuanliuzhizi_tank"))
    assert len(hud.refs["yuanliuzhizi_tank"]) == 2
    assert len(hud.refs["liushan"]) == 1


def test_retreat_survives_a_disappearing_enemy_at_camera_edge():
    from tests.test_episode_engine import board, battle
    from wzry_ai.battle.engine import Engine
    from wzry_ai.runtime.contracts import MapCue

    nav = board()
    engine = Engine(nav=nav, practice=True)
    for n in range(1, 7):
        obs = battle(n, hp=94 if n < 3 else 86, enemy=True, signals={"roster": "verified"})
        obs = replace(
            obs, minimap=(obs.minimap[0], Detection("ally", 165, 235, "houyi")),
            bars=(obs.bars[0], Detection("enemy", 900, 1000, hp=90)) if n <= 3 else obs.bars[:1],
            cues=(MapCue("base", "ally", 70, 165),), arena_map=nav.version,
        )
        decision = engine.step(obs)
        if n >= 3:
            assert decision.world["battle"] == "retreat"
            assert decision.world["navigation"].startswith("retreat")
    lost = engine.step(replace(obs, frame=7, at=.7, minimap=obs.minimap[1:]))
    assert not lost.accepted


def test_camera_gap_waits_for_three_new_host_readings():
    from tests.test_episode_engine import battle, board, sent
    from wzry_ai.battle.engine import Engine

    engine = Engine(nav=board(), practice=True)
    engine.step(battle(1))
    o = battle(2, ally_hp=35, signals={"roster": "verified"})
    sent(engine, engine.step(o), o)

    def ride(n, visible):
        signals = {"form": "attached", "roster": "verified"}
        if visible:
            signals["rider_host"] = "houyi"
        current = battle(n, signals=signals)
        return engine.step(replace(current, minimap=current.minimap[1:] if visible else (),
            bars=(Detection("ally",969,586,hp=75), Detection("enemy",1140,545,hp=75))))

    assert ride(3, True).world["overlap"] == "self"
    for n in range(4, 27):
        d = ride(n, n>=25)
        assert not d.accepted and d.blocked == "rider_occluded"
    d = ride(27,True)
    assert d.world["rider_host"] == "houyi" and d.accepted
    assert all(i.action in ("cast_q", "cast_e") for i in d.accepted)


@pytest.fixture(scope="module")
def training_map_v4(tmp_path_factory):
    dest = tmp_path_factory.mktemp("phone-v4") / "map"
    subprocess.run(
        [sys.executable, str(ROOT / "scripts/build_phone_map.py"), str(dest), "--revision", "4"],
        check=True,
    )
    return NavigationMap.load(dest)


@pytest.mark.parametrize("x", [167, 168.5, 170, 171])
def test_bottom_lane_shortcut_checks_both_legs_and_never_cuts_across_padding(training_map_v4, x):
    from math import dist
    from types import SimpleNamespace

    m = training_map_v4
    field = Field(m, (19, 19))
    nav = Navigator(m, field.scale, {"follow_distance": 240})
    me = Entity("s", "yao", "self", (x, 318.5), (969, 406), 94, .95, "both")
    # The first waypoint fell behind the hero as the portrait shifted by one cell.
    bend, onward = m.pixel((92, 178)), m.pixel((104, 179))
    route = field.path_intent((me.map, bend, onward, (252, 323)), "avoid_tower", goal="a1")
    assert not m.finder._line_of_sight(m.cell(me.map), m.cell(onward))
    step = nav.shorten_bend(me, field, route, [])
    assert step.intent.point[0] > .8 and step.intent.target == route.intent.target
    assert step.path[2:] == route.path[2:]
    p = step.path[1]
    assert dist(me.map, p) + dist(p, onward) < dist(me.map, bend) + dist(bend, onward)
    for a, b in ((me.map, p), (p, onward)):
        assert m.finder._line_of_sight(m.cell(a), m.cell(b)) and field.clear(a, b)
    assert nav.shorten_bend(me, field, route, [(225, 320)]) == route
    field.hazards = [SimpleNamespace(point=(181, 320), radius=5)]
    assert nav.shorten_bend(me, field, route, []) == route


def test_margin_exit_keeps_a_recent_heading_only_for_distant_threats(training_map_v4):
    field = Field(training_map_v4, (19, 19))
    nav = Navigator(training_map_v4, field.scale, {"follow_distance": 240})
    me = Entity("s", "yao", "self", (112, 303.5), (969, 406), 94, .95, "both")

    def step(enemy_y, at=1):
        return nav.leave_margin(me, field, [(112, enemy_y)], (150, 197), at)

    default = step(173)
    assert default.intent.point[0] > .8
    nav.sent(.9, (0, -1))
    assert step(173).intent.point[1] < -.9
    assert step(173, 1.3) == step(252) == default
    assert step(263) is None


def test_remembered_enemy_allows_only_a_short_clear_exit(tmp_path):
    from wzry_ai.movement.field import segment_distance

    dest = tmp_path / "map"
    subprocess.run(
        [sys.executable, str(ROOT / "scripts/build_phone_map.py"), str(dest), "--revision", "3"],
        check=True,
    )
    m = NavigationMap.load(dest)
    field = Field(m, (19, 19))
    nav = Navigator(m, (19, 19), {"follow_distance": 0})
    rally = (150, 197)
    for point, threats in (
        ((201, 208.5), [(247, 201.5), (216, 161.5)]),
        ((88, 276), [(181.5, 271), (211, 290)]),
    ):
        me = Entity("s", "yao", "self", point, (969, 407), 100, 0.95, "both")
        decision = nav.leave_margin(me, field, threats, rally, 1)
        assert decision.reason == "clear_margin" and decision.intent.action == "move"
        assert decision.path[0] == point
        assert decision.path[1] in field.margin_exits(point, m.cell(point), m.cell(rally))
        assert all(segment_distance(t, *decision.path) >= 45 for t in threats)
        assert nav.leave_margin(me, field, [point], rally, 1) is None
        for invalid in (replace(me, hp=20), replace(me, screen=None), replace(me, map=rally)):
            assert nav.leave_margin(invalid, field, threats, rally, 1) is None
        field.exposed = True
        assert nav.leave_margin(me, field, threats, rally, 1) is None
        field.exposed = False


@pytest.mark.parametrize("travel,confirmed", [(4, True), (60, True), (92, False)])
def test_phone_takeoff_with_interrupted_camera_and_sprint(monkeypatch, travel, confirmed):
    from tests.test_action_writer import layout, writer
    from tests.test_episode_engine import battle, board
    from wzry_ai.battle.engine import Engine
    from wzry_ai.runtime.contracts import Interface

    # Flight to Anqila had two early markers at +1.48s and +1.55s,
    # then 630ms without a usable camera. Yangjian sprinted 60 pixels.
    engine = Engine(nav=board(), practice=True)
    log, transport = writer()
    monkeypatch.setattr("wzry_ai.control.dispatch.monotonic", lambda: now)
    monkeypatch.setattr("wzry_ai.control.permissions.monotonic", lambda: now)
    try:
        times = [-0.1, 0, 0.5, 1, 1.48, 1.55, 1.75, 2.1]
        if travel > 4:
            times += [2.35, 2.55, 2.8, 3.1, 3.4, 3.7, 4, 4.3, 4.6, 4.9]
        start = 5.02 if travel > 4 else 2.18
        times += [start, start + 0.08, start + 0.16]
        for n, dt in enumerate(times, 1):
            now = 10 + dt
            signals = {"roster": "verified"}
            obs = battle(n, ally_hp=35, at=now, signals=signals)
            if dt in (0.5, 1, 1.75, 2.1):
                obs = replace(obs, ui=Interface(), minimap=(), bars=(), signals={})
            elif dt > 0:
                visible = dt >= start or dt in (1.48, 1.55)
                signals = dict(obs.signals, form="attached")
                if visible:
                    signals["rider_host"] = "houyi"
                peer = replace(obs.minimap[1], x=112 + (travel if dt >= start else 4))
                obs = replace(
                    obs, minimap=(peer,) if visible else (), signals=signals,
                    bars=(Detection("ally", 969, 586, hp=75), Detection("enemy", 1140, 545, hp=75)),
                )
            obs = replace(obs, layout=layout.fingerprint)
            decision = engine.step(obs)
            receipts = transport.apply(obs, decision)
            engine.feedback(obs, receipts)
            if dt == 0:
                assert any(r.action == "attach_teammate" and r.outcome == "sent" for r in receipts)
            if dt > 0 and (n < len(times) or not confirmed):
                assert not decision.accepted and not receipts and not log.hold
        if confirmed:
            assert decision.world.get("rider_host") == "houyi"
            assert receipts and all(
                r.outcome == "sent" and r.action in ("cast_q", "cast_e") for r in receipts
            )
    finally:
        transport.stop()


def test_takeoff_never_acts_on_a_weak_conflicting_portrait():
    from types import SimpleNamespace
    from wzry_ai.detection.vision import Vision
    from wzry_ai.runtime.contracts import Interface
    from wzry_ai.runtime.frame_hub import Frame

    layout = Layout.load(ROOT / "data/layouts/phone-2400x1080-scrcpy-v2.json")
    hud = TrainingHUD(("yangjian", "dianwei", "anqila", "yuji"))
    reader = SimpleNamespace(
        fingerprint="test", previous="unknown", observe=lambda _: Interface("in_game", .98)
    )
    vision = Vision(
        detectors={}, training_hud=hud, reader=reader, ui_hz=30,
        icon_reader=lambda im, ly, key: {"form": form} if key == "yao" else {},
    )
    image = np.zeros((864, 1920, 3), np.uint8)
    own = Detection("self", 37, 323, "yao")
    other = Detection("self", 42.5, 311, "yunzhongjun", confidence=.826)
    peers = (Detection("ally", 54, 295, "yangjian"), Detection("ally", 35, 334, "anqila"))
    mini = (own, *peers)
    bars = (Detection("self", 968, 406, hp=94),)
    vision._detect = lambda role, im: mini if role == "minimap" else bars
    form = "normal"
    vision.observe(Frame(1, 1, image), layout)
    prior = vision.last_rider
    assert prior
    mini, form = (other, *peers), "attached"
    blocked = vision.observe(Frame(2, 2, image), layout)
    assert blocked.ui.state == "unknown" and not blocked.signals
    assert other in blocked.minimap and vision.last_rider == prior
    # The moving host is outside the normal camera ellipse. Reading
    # the icon is allowed; no self evidence or target may be invented.
    mini, bars = peers, (Detection("ally", 945, 617, hp=87),)
    again = vision.observe(Frame(3, 3.2, image), layout)
    assert again.signals.get("form") == "attached" and not again.signals.get("rider_host")
    assert not any(m.team == "self" for m in again.minimap)
    mini = (replace(other, confidence=.95), *peers)
    conflict = vision.observe(Frame(4, 3.3, image), layout)
    assert conflict.ui.state == "in_game" and vision.last_rider is None
    assert not conflict.signals.get("form")
    assert not hud.stacked_portrait(image, other, peers[:1])


def test_takeoff_countdown_preserves_both_boxes_without_renewing_identity():
    from types import SimpleNamespace

    from wzry_ai.detection.vision import Vision
    from wzry_ai.runtime.contracts import Interface
    from wzry_ai.runtime.frame_hub import Frame

    layout = Layout.load(ROOT / "data/layouts/phone-2400x1080-scrcpy-v2.json")
    hud = TrainingHUD(ALLIES)
    image = np.zeros((864, 1920, 3), np.uint8)
    reader = SimpleNamespace(
        fingerprint="test", previous="unknown", observe=lambda _: Interface("in_game", .98)
    )
    vision = Vision(
        detectors={}, training_hud=hud, reader=reader, ui_hz=30,
        icon_reader=lambda im, ly, key: {"form": form} if key == "yao" else {},
    )
    own = Detection("self", 130.5, 290.5, "yao", confidence=.95)
    timer = Detection("self", 115.5, 145.5, "zhuangzhou", confidence=.902)
    bars = (Detection("self", 970, 406, hp=99),)
    mini, form = (own,), "normal"
    vision._detect = lambda role, im: mini if role == "minimap" else bars
    vision.observe(Frame(1, 1, image), layout)
    initial = vision.last_rider
    mini = own, timer
    blocked = vision.observe(Frame(2, 1.1, image), layout)
    assert blocked.minimap == mini and blocked.ui.state == "unknown"
    assert not blocked.signals and vision.last_rider == initial
    # Flight resumes after a weak portrait and a missing self.
    mini = (replace(own, confidence=.82),)
    vision.observe(Frame(3, 1.2, image), layout)
    assert vision.last_rider == initial
    mini, form = (Detection("ally", 123, 304, "kai"),), "attached"
    bars = (Detection("ally", 970, 586, hp=88),)
    assert vision.observe(Frame(4, 1.3, image), layout).signals["form"] == "attached"
    # A repeated conflict alone cannot keep the window open.
    mini, bars = (own, timer), (Detection("self", 970, 406, hp=70),)
    for n in range(2, 6):
        vision.observe(Frame(n+4, n, image), layout)
    assert vision.last_rider is None


def test_partial_antler_requires_pair_then_three_continuous_readings():
    hud = TrainingHUD(ALLIES)
    peer = Detection("ally", 180, 200, "kai")
    scene = np.zeros((380, 360, 3), np.uint8)
    cv2.line(scene, (147, 168), (160, 186), (255, 213, 95), 5)
    cv2.line(scene, (155, 174), (164, 179), (255, 213, 95), 4)
    scene[:, 194:215] = scene[:, 145:166][:, ::-1]
    single = scene.copy()
    single[:, 180:] = 0
    assert not hud.rider_marker(single, (), 0)
    hud.host = "kai"
    assert not hud.rider_marker(scene, (peer,), .1)
    hud.host = ""
    assert not hud.rider_marker(single, (), .2)
    assert not hud.rider_marker(single, (), .3)
    assert hud.rider_marker(single, (), .4) == "kai,180,200"
    assert not hud.rider_marker(single, (replace(peer, x=220),), .5)
    assert not hud.rider_marker(single, (), .6)
    hud.reset()
    assert not hud.rider_marker(single, (), .7)


def test_partial_marker_only_continues_an_existing_ride_and_obeys_cooldown(monkeypatch):
    from tests.test_action_writer import layout, writer
    from tests.test_episode_engine import battle, board
    from wzry_ai.battle.engine import Engine

    engine = Engine(nav=board(), practice=True)
    log, transport = writer()
    monkeypatch.setattr("wzry_ai.control.dispatch.monotonic", lambda: now)
    monkeypatch.setattr("wzry_ai.control.permissions.monotonic", lambda: now)
    try:
        skills = []
        for n in range(1, 109):
            now = 12 + n / 10
            obs = battle(n, ally_hp=35, at=now, signals={"roster": "verified"})
            if n > 2:
                signals = dict(obs.signals, form="attached", rider_marker="houyi,112,130")
                if n == 4:
                    signals["rider_host"] = "houyi"
                if n >= 6:
                    signals["q"] = "cooldown"
                if n >= 7:
                    signals["e"] = "cooldown"
                if n == 8:
                    signals.update(q="ready", e="ready", rider_marker="houyi,199,130")
                if n == 9:
                    signals.update(q="ready", e="ready", rider_marker="liubei,112,130")
                if n == 105:
                    signals["q"] = "ready"
                if n == 106:
                    signals["e"] = "ready"
                bars = (Detection("ally", 969, 586, hp=70),)
                if n != 4:
                    bars += (Detection("enemy", 1150, 563, hp=80),)
                obs = replace(obs, signals=signals, bars=bars,
                              minimap=obs.minimap[1:] if n == 4 else ())
            obs = replace(obs, layout=layout.fingerprint)
            d = engine.step(obs)
            rs = transport.apply(obs, d)
            engine.feedback(obs, rs)
            if n > 2:
                assert not log.hold
                skills += [(n, r.action) for r in rs if r.outcome == "sent"]
                if n in (3, 8, 9):
                    assert not d.world.get("overlap") and not rs
        assert skills == [(5, "cast_q"), (6, "cast_e"), (105, "cast_q"), (106, "cast_e")]
    finally:
        transport.stop()


@pytest.mark.parametrize("elapsed,confirmed", [(5.8, True), (8.8, False)])
def test_pan_requires_three_new_readings_and_expires(elapsed, confirmed):
    from tests.test_episode_engine import battle, board, sent
    from wzry_ai.battle.engine import Engine

    engine = Engine(nav=board(), practice=True)
    engine.step(battle(1))
    obs = battle(2, ally_hp=35, signals={"roster": "verified"})
    sent(engine, engine.step(obs), obs)
    for n in range(3, int(elapsed * 10) + 4):
        obs = battle(n, signals={"form": "attached", "roster": "verified", "rider_host": "houyi"})
        visible = n == 3 or n / 10 > elapsed
        bars = (Detection("ally", 969, 586, hp=80), Detection("enemy", 1110, 582, hp=70))
        if n == 32:
            bars += (Detection("ally", 966, 578, hp=80),)
        elif not visible:
            bars = ()
        peer = replace(obs.minimap[1], x=112 if n == 3 else 180)
        d = engine.step(replace(obs, minimap=(peer,), bars=bars))
        if n > 3 and n < int(elapsed * 10) + 3:
            assert not d.accepted and not d.world.get("overlap")
    assert bool(d.world.get("overlap")) is confirmed
    assert bool(d.accepted) is confirmed


@pytest.mark.parametrize(
    "bar,readings,break_cast",
    [
        ("casting", [24, 24, 24], True),
        ("casting", [24, 26, 24], False),
        ("casting", [25, 25, 25], False),
        ("ready", [24, 24, 24], False),
    ],
)
def test_recall_damage_across_portrait_gap(bar, readings, break_cast):
    from tests.test_episode_engine import battle, board, sent
    from wzry_ai.battle.engine import Engine
    from wzry_ai.runtime.contracts import Interface

    engine = Engine(nav=board(), practice=True)
    signals = {"roster": "verified", "r": "cooldown", "recall": "ready"}
    engine.step(battle(1, hp=27, signals=signals))
    start = battle(2, hp=27, signals=signals)
    d = engine.step(start)
    assert [a.action for a in d.accepted] == ["recall"]
    sent(engine, d, start)
    d = engine.step(battle(3, hp=27, at=.9, signals=dict(signals, recall=bar)))
    assert d.world["battle"] == "recall"
    gap = replace(battle(4, hp=27, at=1.1), ui=Interface(), minimap=(), signals={})
    assert not engine.step(gap).accepted
    for i, hp in enumerate(readings):
        # The first post-gap sample is outside HealthHistory's 720 ms window.
        d = engine.step(battle(i + 5, hp=hp, at=1.7 + i * .07, signals=signals))
        if i < 2 or not break_cast:
            assert not d.accepted and d.world["battle"] == "recall"
    assert d.world["hurt"] is break_cast
    assert (d.world["battle"] == "retreat") is break_cast


def test_training_recall_requires_blue_fill_text_and_border():
    from wzry_ai.detection.phone import recall_bar

    frame = np.zeros((1080, 1920, 3), np.uint8)
    frame[795:808, 727:737] = (184, 115, 53)
    assert not recall_bar(frame)
    frame[795:808, 935:950] = 180
    assert recall_bar(frame)
    frame[812:815, 735:1165] = 110
    assert not recall_bar(frame)


def test_phone_corner_needs_repeated_margin_entries_and_clear_exit(tmp_path):
    from wzry_ai.movement.navigation import Steering

    dest = tmp_path / "map"
    subprocess.run(
        [sys.executable, str(ROOT / "scripts/build_phone_map.py"), str(dest), "--revision", "3"],
        check=True,
    )
    m = NavigationMap.load(dest)
    field = Field(m, (19, 19))
    nav = Navigator(m, (19, 19), {"follow_distance": 0})
    field.at = 3.
    me = Entity("s", "yao", "self", (82, 260), (969, 406), 100, .95, "both")
    original = Steering("avoid_tower", (me.map, (81.73, 254.11)))
    # Two recorded loops on the north side of the middle high ground.
    trail = [
        (79, 256), (78, 258), (80, 259), (83, 261.5), (81, 260),
        (79, 258.5), (78, 256), (79, 258.5), (81, 260),
    ]
    field.trail.extend((1.0 + i*.22, point) for i, point in enumerate(trail))
    step = nav.round_corner(me, field, original, [])
    assert step.reason == "detour" and step.intent.action == "move"
    assert m.finder._line_of_sight(m.cell(me.map), m.cell(step.path[1]))
    assert step.path[1][0] > 89 and field.clear(me.map, step.path[1])
    assert nav.round_corner(me, field, original, [step.path[1]]) == original
    field.trail.clear()
    field.trail.append((2.9, (78, 256)))
    assert nav.round_corner(me, field, original, []) == original


def test_training_marker_redaction_whitelists_known_hero_and_map_coordinates():
    from wzry_ai.replay.redact import redact

    for raw in ("kai,172,281", "unlisted,172,281", "kai,172,999", "kai,172,281,extra", "kai,1,2"):
        obs = Observation(1, .1, signals={"roster": "verified", "rider_marker": raw})
        clean = redact(obs, 1, 1, 0)
        assert ("rider_marker" in clean.signals) == (raw == "kai,172,281")


def test_fountain_border_has_a_narrow_path_back_to_the_base(tmp_path):
    from wzry_ai.detection.arena import ArenaReader

    dest = tmp_path / "map"
    subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts/build_phone_map.py"),
            str(dest),
            "--revision",
            "4",
        ],
        check=True,
    )
    nav = NavigationMap.load(dest)
    assert (
        ArenaReader(ROOT / "data/layouts/phone-2400x1080-arena-v4.json", nav).map
        == nav.version
    )
    home = (33, 325)
    field = Field(nav, (19, 19))
    field.home = home
    for point in [(32, 332.5), (33, 333), (32, 334)]:
        assert field.safe_route(point, home)
        assert nav.layers.is_walkable(*nav.cell(point))
    assert np.flatnonzero(
        [nav.layers.is_walkable(i, 186) for i in range(30)]
    ).tolist() == [12, 13]
    assert nav.layers.binary_grid[191, 12] and nav.layers.binary_grid[175, 57]

    # The high-ground tower landing was just beyond the six-pixel limit
    # when measuring to the cell centre. Its near edge still clears the wall.
    from wzry_ai.movement.field import segment_distance
    from wzry_ai.movement.navigation import Steering

    walker = Navigator(nav, field.scale, {"follow_distance": 150})
    threats = [(130.5, 273.5), (138, 281), (147, 270.5)]
    me = Entity("s", "yao", "self", (90.5, 278), (969, 406), 65, 0.95, "both")
    assert not list(field.margin_exits(me.map, nav.cell(me.map)))
    for retreat in (True, False):
        step = walker.keep_moving(
            me, field, Steering("holding"), threats, retreat=retreat
        )
        assert step.reason == "evade" and step.intent.priority == 100
        assert np.linalg.norm(np.subtract(*step.path)) <= 6
        assert nav.layers.is_walkable(*nav.cell(step.path[-1]))
        for point in threats:
            assert (
                segment_distance(point, *step.path)
                >= np.linalg.norm(np.subtract(point, me.map)) - 1e-6
            )
    assert not walker.keep_moving(
        me, field, Steering("holding"), [*threats, (90, 266)]
    ).intent
    assert not walker.keep_moving(me, field, Steering("attached"), threats).intent
    inside = replace(me, map=nav.pixel((47, 156)))
    assert not walker.keep_moving(inside, field, Steering("holding"), threats).intent


def test_countdown_requires_banner_digits_and_spectator_controls():
    from wzry_ai.detection.phone import respawn_overlay

    im = np.zeros((1080, 1920, 3), np.uint8)
    im[16:47, 865:1055] = (32, 30, 61)
    im[24:48, 949:957] = 225
    im[721:770, 729:754] = (166, 123, 53)
    im[732:765, 631:655] = (116, 89, 47)
    assert respawn_overlay(im)
    for y, x in [(16, 865), (24, 949), (721, 729), (732, 631)]:
        bad = im.copy()
        bad[y : y + 50, x : x + 60] = 0
        assert not respawn_overlay(bad)


def test_respawn_wait_keeps_input_blocked_and_preserves_stop_guards():
    from wzry_ai.device.practice_guard import PracticeGuard
    from wzry_ai.control.permissions import Gate, RunOptions
    from wzry_ai.runtime.contracts import Interface, Decision

    def guard():
        g = PracticeGuard("", Gate(RunOptions()))
        g.in_match = True
        return g

    d = Decision(1, 1, 1, "", "in_game", blocked="unknown_ui")
    blank = Observation(1, 1)
    death = replace(blank, ui=Interface(source="respawn"))
    g = guard()
    assert not g.finish_reason(blank, d, ())
    for t in (2, 5, 13, 30):
        assert not g.finish_reason(replace(death, at=t), d, ())
    assert not g.finish_reason(replace(blank, at=31), d, ())
    assert g.finish_reason(replace(blank, at=34), d, ())
    g = guard()
    assert not g.finish_reason(death, d, ())
    assert not g.finish_reason(replace(death, at=66), d, ())
    assert g.finish_reason(replace(death, at=69), d, ())
    for ui in (Interface("game_end"), Interface("hall"), Interface(blocked="menu")):
        g = guard()
        assert not g.finish_reason(death, d, ())
        assert g.finish_reason(replace(death, at=2, ui=ui), d, ())


def test_gold_bar_needs_consecutive_attached_frames_and_cannot_replace_a_box(
    monkeypatch,
):
    from types import SimpleNamespace
    from wzry_ai.detection.vision import Vision
    from wzry_ai.runtime.contracts import Interface
    from wzry_ai.runtime.frame_hub import Frame

    layout = Layout.load(ROOT / "data/layouts/phone-2400x1080-scrcpy-v2.json")
    hud = TrainingHUD(ALLIES)
    reader = SimpleNamespace(
        fingerprint="ui", previous="unknown", observe=lambda _: Interface()
    )
    v = Vision(
        detectors={},
        training_hud=hud,
        reader=reader,
        ui_hz=30,
        icon_reader=lambda *_: {"form": form, "q": "ready", "e": "ready"},
    )
    bars = (Detection("self", 969, 406, hp=75),)
    mini = (Detection("self", 120, 240, "yao"),)
    hud.locate = lambda im, boxes, bars, at: boxes
    v._detect = lambda role, im: mini if role == "minimap" else bars
    sample = Detection("ally", 968, 586, hp=21)
    monkeypatch.setattr("wzry_ai.detection.phone.shielded_bar", lambda _: sample)
    image = np.zeros((864, 1920, 3), np.uint8)
    form = "normal"
    v.observe(Frame(1, 1, image), layout)
    form = "attached"
    mini, bars = (Detection("ally", 128, 245, "kai"),), ()
    hud.host = "kai"
    assert not v.observe(Frame(2, 1.1, image), layout).bars
    assert not v.observe(Frame(3, 1.5, image), layout).bars
    assert v.observe(Frame(4, 1.6, image), layout).bars == (sample,)
    bars = (Detection("ally", 975, 586, hp=65),)
    assert v.observe(Frame(5, 1.7, image), layout).bars == bars
    bars = ()
    assert not v.observe(Frame(6, 1.8, image), layout).bars
    form = "normal"
    assert not v.observe(Frame(7, 1.9, image), layout).bars
