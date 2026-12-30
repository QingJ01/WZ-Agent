"""Reproduce the eight review cases on synthetic observations and counted transports."""

import itertools
import json
import random
from collections import Counter
from dataclasses import replace
from math import dist
from time import perf_counter
from unittest.mock import patch

import numpy as np
import pytest

from tests.test_action_writer import layout, writer
from tests.test_battle_memory import hidden_self
from tests.test_episode_engine import D, Engine, actions, battle, board, sent
from tests.test_field_tactics import C
from tests.test_recovery import run_frames
from wzry_ai.movement.field import segment_distance
from wzry_ai.resources.maps import Anchors, NavigationMap


def overlaps(omit, frames=54):
    e = Engine(nav=board(), practice=True)
    log, w = writer()
    counts = Counter()
    with (
        patch("wzry_ai.control.dispatch.monotonic", lambda: now),
        patch("wzry_ai.control.permissions.monotonic", lambda: now),
    ):
        for i in range(1, frames + 3):
            o = hidden_self(i, near=101)
            now = i / 7.5
            o = replace(
                o, layout=layout.fingerprint, at=now, signals={**o.signals, "r": "cooldown"}
            )
            if i > 2:
                o = replace(o, minimap=tuple(m for m in o.minimap if m.team != omit))
            d = e.step(o)
            rs = w.apply(o, d)
            e.feedback(o, rs)
            if i > 2:
                counts.update(r.action for r in rs if r.outcome == "sent")
                if d.world.get("anchor") == "host":
                    assert d.state["self_health"] is None
                if omit:
                    assert not d.world.get("host_id")
        w.stop()
        assert not log.hold
    return dict(counts)


def recall_window(seed, *, local=False, steady=False, swaps=False):
    """40 s with five enemies 86–146 minimap px away. Only visible interruptions count."""
    rng = random.Random(seed)
    noise = random.Random(seed + 37)
    e = Engine(nav=board(), practice=True)
    names = ["daji", "liubei", "lubanqihao", "mingshiyin", "libai"]
    visible = [True] * 5
    offsets = [rng.randrange(86, 147) for _ in names]
    requested = None
    interrupted = 0
    completed = False
    for k in range(1, 301):
        at = k / 7.5
        maps = []
        for j, name in enumerate(names):
            if not steady and k > 2 and rng.random() < 0.06:
                visible[j] = not visible[j]
            if visible[j]:
                if swaps and noise.random() < 0.01:
                    name = "zhouyu"
                maps.append(D("enemy", 100 + offsets[j], 130 + 12 * (j - 2), name))
        if local and k == 24:
            maps.append(D("enemy", 108, 130, "houyi"))
        o = battle(
            k,
            at=at,
            hp=rng.choice((24, 25, 26)),
            signals={"r": "cooldown", "recall": "ready" if requested is None else "casting"},
        )
        o = replace(o, minimap=(*o.minimap, *maps))
        d = e.step(o)
        if "recall" in actions(d):
            requested = at
        elif requested is not None:
            if "move" in actions(d) or d.world["battle"] != "recall":
                interrupted += 1
                requested = None
            elif at - requested >= 8:
                completed = True
                break
        sent(e, d, o)
    return completed, interrupted


def melee(hero, crowd, aim=True):
    e = Engine(nav=board(), aim=aim, practice=True)
    used = Counter()
    for i in range(1, 41):
        o = battle(i, hero, at=i / 7.5, ally_hp=95, signals={"r": "cooldown"})
        foes = (
            (D("enemy", 710, 500, hp=60), D("enemy", 693, 524, hp=56))
            if crowd
            else (D("enemy", 890, 502, hp=45),)
        )
        o = replace(o, bars=(*o.bars, *foes))
        d = e.step(o)
        sent(e, d, o)
        for intent in d.accepted:
            if intent.action == ("cast_q" if hero == "yao" else "cast_e"):
                used["drag" if intent.aim else "tap"] += 1
    return dict(used)


def tower_follow(mode):
    e = Engine(nav=board(), practice=True)
    t = C("tower", "enemy", 126, 130, radius=16)
    for i in range(1, 50):
        state = (
            "visible"
            if i <= 5 or mode == "visible" or mode == "restored" and i > 46
            else "gone"
            if mode == "gone"
            else "unknown"
        )
        o = battle(
            i,
            ally_x=126,
            ally_hp=96 if mode != "damage" else 96 - i,
            signals={"r": "cooldown"},
            bars=mode != "unseen",
        )
        o = replace(o, arena_map=e.nav.version, cues=(replace(t, state=state),))
        d = e.step(o)
    return {
        "follow": bool(d.world.get("follow")),
        "move": "move" in actions(d),
        "destroyed": bool(e.context.field.destroyed),
        "hazards": len(d.world["unsafe_towers"]),
    }


def lane(gap):
    grid = np.ones((80, 80), np.uint8)
    grid[27, :] = 0
    nav = NavigationMap.from_grid(grid, anchors=Anchors((0, 0, 359, 379)), radius=0)
    e = Engine(nav=nav, practice=True)
    for i in (1, 2):
        o = battle(i, hp=18, signals={"r": "cooldown"})
        o = replace(
            o,
            arena_map=nav.version,
            cues=(C("base", "ally", 22, 130),),
            minimap=(*o.minimap, D("enemy", 100 - gap, 130, "daji")),
            bars=(*o.bars, D("enemy", 920 - gap * 19, 500, hp=90)),
        )
        d = e.step(o)
    return d.world["navigation"], d.world["path"]


def ride(shield):
    e = Engine(nav=board(), practice=True)
    used = []
    for i in range(1, 65):
        o = battle(i, signals={"form": "attached", "shield": shield}, ally_x=101, ally_hp=95)
        o = replace(o, arena_map=e.nav.version)
        d = e.step(o)
        if "detach" in actions(d):
            used.append(o.at)
        sent(e, d, o)
    return used


def moving_route(steps=18):
    """A moving start, a stationary teammate and a blocking enemy tower."""
    grid = np.zeros((100, 100), np.uint8)
    grid[[0, -1], :] = 1
    nav = NavigationMap.from_grid(grid, anchors=Anchors((0, 0, 359, 379)), radius=0)
    t = C("tower", "enemy", 173, 130, radius=27)
    e = Engine(nav=nav, practice=True)
    costs = []
    with patch.object(nav.finder, "find_path", wraps=nav.finder.find_path) as find:
        for k in range(1, steps + 2):
            x = 32 + 4 * k
            o = battle(k, x=x, ally_x=298, bars=False, signals={"r": "cooldown"})
            o = replace(o, arena_map=nav.version, cues=(t,))
            start = perf_counter()
            d = e.step(o)
            if k > 1:
                costs.append((perf_counter() - start) * 1000)
                route = d.world["path"]
                assert route and "move" in actions(d)
                for a, b in itertools.pairwise(route):
                    assert segment_distance(t.point, a, b) > t.radius
                    assert nav.finder._line_of_sight(nav.cell(a), nav.cell(b))
    return {
        "frames": steps,
        "searches": find.call_count,
        "p50_p95_ms": np.percentile(costs, [50, 95]).round(3).tolist(),
    }


def builtin_route(steps=100):
    """Measure Field routing on a fixed walk along the bundled map, excluding load time."""
    from wzry_ai.movement.field import Field

    nav = NavigationMap.load()
    field = Field(nav, (19, 19))
    field.hazards = [C("tower", "enemy", 172, 164, radius=24)]
    guide = ((50, 280), nav.pixel((56, 178)), nav.pixel((147, 175)))
    costs = []
    with patch.object(nav.finder, "find_path", wraps=nav.finder.find_path) as search:
        for step in range(steps):
            a, b = guide[:2] if step < 30 else guide[1:]
            t = step / 30 if step < 30 else (step - 30) / 100
            pos = tuple(x + (y - x) * t for x, y in zip(a, b))
            if not nav.layers.is_walkable(*nav.cell(pos)):
                continue
            tick = perf_counter()
            route = field.safe_route(pos, (300, 70))
            costs.append((perf_counter() - tick) * 1000)
            assert route and all(
                field.clear(p, q) and nav.finder._line_of_sight(nav.cell(p), nav.cell(q))
                for p, q in itertools.pairwise(route)
            )
    return {
        "frames": len(costs),
        "cold_ms": round(costs[0], 3),
        "searches": search.call_count,
        "p50_p95_ms": np.percentile(costs, [50, 95]).round(3).tolist(),
    }


def summarize(games=40):
    def trials(**opts):
        rows = [recall_window(6200 + i, **opts) for i in range(games)]
        return {
            "uninterrupted_8s": sum(x[0] for x in rows),
            "interruptions": sum(x[1] for x in rows),
        }

    return {
        "synthetic": True,
        "device_writes": 0,
        "games": games,
        "1_recovered_lengths": {
            f: [n for n in range(1, 11) if run_frames({k: f for k in range(4, 4 + n)}, n=25)[-1][0]]
            for f in ("wrong", "double", "slow", "different", "health")
        },
        "2_overlap": {str(k): overlaps(k) for k in (None, "self", "ally")},
        "3_far": trials(),
        "3_swaps": trials(steady=True, swaps=True),
        "3_visible": trials(steady=True),
        "3_close": trials(local=True),
        "4_casts": {
            f"{hero}-{kind}-{aim}": melee(hero, kind == "crowd", aim)
            for hero in ("yao", "caiwenji")
            for kind in ("crowd", "close")
            for aim in (True, False)
        },
        "5_tower": {
            m: tower_follow(m)
            for m in ("unknown", "gone", "visible", "damage", "unseen", "restored")
        },
        "6_lane": {str(gap): lane(gap) for gap in (4, 8, 12, 20)},
        "7_dismount": {s: ride(s) for s in ("intact", "unknown", "low")},
        "8_route": moving_route(),
        "8_builtin": builtin_route(),
    }


@pytest.mark.parametrize(
    "fault", ["wrong", "different", "slow", "double", "health", "minimap", "ui"]
)
def test_bursts_never_grant_or_permanently_retire_the_original_session(fault):
    for length in range(1, 11):
        rows = run_frames(dict.fromkeys(range(4, 4 + length), fault), n=23)
        assert all(not sent and not held for sent, _, held in rows[3 : 5 + length])
        assert all(not revoked for _, revoked, _ in rows)
        assert rows[-1] == (True, False, True)
    rows = run_frames({4: fault, **dict.fromkeys(range(5, 40), "missing")}, n=50)
    assert not any(row[0] for row in rows[3:40]) and rows[-1][0]


@pytest.mark.parametrize("omit", ["self", "ally"])
def test_one_overlapping_icon_observable_skills_only(omit):
    result = overlaps(omit)
    assert set(result) == {"cast_q", "cast_e"}
    assert min(result.values()) >= 7


def test_only_nearby_enemies_interrupt_casts():
    for seed in range(6200, 6205):
        assert recall_window(seed) == (True, 0)
        assert recall_window(seed, steady=True, swaps=True) == (True, 0)
        assert recall_window(seed, local=True)[1] > 0


@pytest.mark.parametrize("hero", ["yao", "caiwenji"])
def test_melee_does_not_silence_area_controls(hero):
    assert melee(hero, True) == {"drag": 7}
    assert melee(hero, False) == {"tap": 7}


def test_unknown_tower_can_offer_a_temporary_crossing_not_a_kill():
    tmp = tower_follow("unknown")
    assert tmp["move"] and tmp["follow"] and not tmp["destroyed"]
    for mode in ("damage", "visible", "unseen", "restored"):
        assert tower_follow(mode)["hazards"] == 1
    assert tower_follow("gone")["destroyed"]


def test_trapped_in_lane_escape_instead_of_crossing_through_the_enemy():
    for gap in (4, 8, 12):
        _, route = lane(gap)
        assert route and dist(route[1], (100 - gap, 130)) > gap
    assert lane(20)[1][1][0] < 100


def test_no_dismount_loop_on_intact_shield():
    assert not ride("intact") and not ride("unknown")
    assert len(ride("low")) == 1


def test_moving_start_does_not_restart_global_search():
    result = moving_route()
    assert result["searches"] < result["frames"] // 2


def test_realistic_takeoff_through_vision_writer_and_receipt():
    from tests.test_action_writer import Log
    from wzry_ai.control.dispatch import Dispatcher
    from wzry_ai.control.permissions import Gate, RunOptions
    from wzry_ai.detection.vision import Vision
    from wzry_ai.runtime.frame_hub import Frame
    from wzry_ai.runtime.layout import SCREEN, Layout

    # The observed takeoff hid both the green bar and portrait for several
    # frames before the new R icon was legible. No touch may cross the gap.
    ly = Layout(SCREEN, SCREEN)
    img = np.zeros((1080, 1920, 3), np.uint8)
    e = Engine(nav=board(), practice=True)
    log = Log()
    w = Dispatcher(Gate(RunOptions("execute", "usb", frozenset({"battle"}))), log, ly, 1)
    v = Vision(
        detectors={}, icon_reader=lambda _im, _ly, key: dict(raw.signals) if key == "yao" else {}
    )
    v._detect = lambda k, im: raw.minimap if k == "minimap" else raw.bars
    with (
        patch("wzry_ai.control.dispatch.monotonic", lambda: now),
        patch("wzry_ai.control.permissions.monotonic", lambda: now),
    ):
        for n, now in enumerate((0, 0.15, 0.36, 0.5, 0.64, 0.94), 1):
            raw = battle(n, ally_x=115, ally_hp=30)
            if n > 2:
                raw = replace(
                    raw,
                    minimap=raw.minimap[1:],
                    bars=(D("ally", 969, 586, hp=65), D("enemy", 602, 510, hp=32)),
                    signals={
                        **raw.signals,
                        "form": "unknown" if n < 6 else "attached",
                        "r": "cooldown",
                    },
                )
            o = v.observe(Frame(n, now, img), ly)
            d = e.step(o)
            rs = w.apply(o, d)
            e.feedback(o, rs)
            if n == 2:
                assert any(r.action == "attach_teammate" and r.outcome == "sent" for r in rs)
            if 2 < n < 6:
                assert o.ui.state == "unknown" and not rs and not log.hold
        assert o.ui.state == "in_game" and not any(m.team == "self" for m in o.minimap)
        assert d.world.get("overlap") == "self" and d.state["self_health"] is None
        assert any(r.action == "cast_q" and r.outcome == "sent" for r in rs)
        w.stop()


@pytest.mark.parametrize(
    "case", ["missing", "wrong", "jump", "second", "dead", "stale", "bar", "unknown", "long_gap"]
)
def test_untrusted_rider_evidence_abstains(case):
    e = Engine(nav=board(), practice=True)
    for n in (1, 2):
        e.step(hidden_self(n, near=101))
    o = hidden_self(3, near=101)
    ally = o.minimap[1]
    o = replace(o, minimap=(ally,))
    if case == "missing":
        o = replace(o, minimap=())
    elif case == "wrong":
        o = replace(o, minimap=(replace(ally, key="liubei"),))
    elif case == "jump":
        o = replace(o, minimap=(replace(ally, x=190),))
    elif case == "second":
        o = replace(o, minimap=(ally, replace(ally, key="liubei", x=103)))
    elif case == "dead":
        o = replace(o, bars=(*o.bars, D("self", 950, 500, hp=0)))
    elif case == "stale":
        o = replace(o, status={"icons": "skipped"})
    elif case == "bar":
        o = replace(o, bars=(replace(o.bars[0], key="liubei"), *o.bars[1:]))
    elif case == "unknown":
        o = replace(o, signals={"form": "unknown"})
    elif case == "long_gap":
        o = replace(o, at=4)
    d = e.step(o)
    assert not d.accepted and not d.world.get("overlap")


def test_pause_cannot_be_lifted_with_partial_portraits():
    e = Engine(nav=board(), practice=True)
    log, w = writer()
    with (
        patch("wzry_ai.control.dispatch.monotonic", lambda: now),
        patch("wzry_ai.control.permissions.monotonic", lambda: now),
    ):
        for n in range(1, 10):
            o = replace(hidden_self(n, near=101), layout=layout.fingerprint)
            now = o.at
            if n == 3:
                o = replace(o, status={"health": "error"})
            if n == 6:
                o = replace(o, minimap=o.minimap[1:])
            d = e.step(o)
            rs = w.apply(o, d)
            if 3 <= n < 9:
                assert w.gate.suspended and not log.hold and all(r.outcome != "sent" for r in rs)
            if n == 6:
                assert d.world.get("overlap") and w.pause.good == 0
        assert w.recoveries == 1 and not w.gate.revoked
        w.stop()


def test_attached_tower_is_a_risk_but_not_a_forced_retreat():
    e = Engine(nav=board(), practice=True)
    t = C("tower", "enemy", 103, 130, radius=21)
    for n in range(1, 7):
        o = battle(n, ally_x=101, ally_hp=94, signals={"form": "attached", "shield": "low"})
        d = e.step(replace(o, cues=(t,), arena_map=e.nav.version))
    assert d.world["tower_danger"] and d.world["battle"] != "retreat"
    assert not (actions(d) & {"move", "detach"})


def test_replan_on_new_hazard_or_goal_and_no_shortcut():
    from wzry_ai.movement.field import Field

    nav = board()
    field = Field(nav, (19, 19))
    a, b = (100, 130), (205, 130)
    field.hazards = [C("tower", "enemy", 150, 130, radius=16)]
    with patch.object(nav.finder, "find_path", wraps=nav.finder.find_path) as search:
        assert field.safe_route(a, b)
        n = search.call_count
        for x in (103, 105, 108):
            route = field.safe_route((x, 130), (207, 130))
            assert route[-1] == (207, 130)
            assert all(
                field.clear(p, q) and nav.finder._line_of_sight(nav.cell(p), nav.cell(q))
                for p, q in itertools.pairwise(route)
            )
        assert search.call_count == n
        field.hazards = [C("tower", "enemy", 150, 120, radius=25)]
        route = field.safe_route(a, b)
        assert (
            search.call_count > n
            and route
            and all(field.clear(p, q) for p, q in itertools.pairwise(route))
        )
        assert not field.safe_route(a, (150, 120))
        n = search.call_count
        assert field.safe_route(a, (110, 210)) and search.call_count > n


def test_gap_does_not_refresh_hidden_host_or_enable_other_actions():
    from tests.test_action_writer import move

    e = Engine(nav=board(), practice=True)
    log, w = writer()
    with (
        patch("wzry_ai.control.dispatch.monotonic", lambda: now),
        patch("wzry_ai.control.permissions.monotonic", lambda: now),
    ):
        for n in range(1, 58):
            o = replace(hidden_self(n, near=101), layout=layout.fingerprint)
            now = o.at
            if n >= 3:
                o = replace(o, minimap=o.minimap[1:])
            if 40 <= n <= 47:
                o = replace(o, minimap=(replace(o.minimap[0], key="liubei"),))
            d = e.step(o)
            if n == 57:
                d = replace(d, accepted=(move,), proposed=(move,))
            rs = w.apply(o, d)
            if 40 <= n <= 47:
                assert d.blocked == "rider_occluded" and not rs
            if 48 <= n < 57:
                assert d.world.get("overlap") and not w.gate.suspended
        assert w.gate.revoked and rs[0].reason == "invalid_action"
        assert "move" not in log.calls and not log.hold


def test_low_shield_dismount_requires_continuous_evidence_and_exit():
    e = Engine(nav=board(), practice=True)
    used = []
    for n in range(1, 55):
        o = battle(n, ally_x=101, ally_hp=95, signals={"form": "attached", "shield": "low"})
        if n in {3, 5}:
            o = replace(o, status={"health": "error"})
        if 15 < n < 40:
            o = replace(o, minimap=())
        o = replace(o, arena_map=e.nav.version)
        d = e.step(o)
        if "detach" in actions(d):
            used.append(n)
        sent(e, d, o)
    assert used == [8]


def test_retry_critical_model_after_cooldown():
    from wzry_ai.detection.vision import Vision
    from wzry_ai.runtime.frame_hub import Frame
    from wzry_ai.runtime.layout import SCREEN, Layout

    o = battle(1)
    v = Vision(detectors={})
    failures = []

    def detect(k, img):
        if k == "health" and len(failures) < 3:
            failures.append(k)
            raise RuntimeError("intermittent")
        return o.bars if k == "health" else o.minimap

    v._detect = detect
    img = np.zeros((1080, 1920, 3), np.uint8)
    statuses = [
        v.observe(Frame(i, t, img), Layout(SCREEN, SCREEN)).status["health"]
        for i, t in enumerate((0, 0.2, 0.4, 0.8, 1.5, 1.7), 1)
    ]
    assert statuses == ["error"] * 3 + ["unavailable", "ok", "ok"]


def test_perception_outage_before_identity_and_during_unknown_ui():
    from wzry_ai.runtime.contracts import Interface

    log, w = writer()
    e = Engine(nav=board(), practice=True)
    with (
        patch("wzry_ai.control.dispatch.monotonic", lambda: now),
        patch("wzry_ai.control.permissions.monotonic", lambda: now),
    ):
        for n in range(1, 20):
            o = replace(battle(n, signals={"r": "cooldown"}), layout=layout.fingerprint)
            now = o.at
            if n <= 4:
                o = replace(o, ui=Interface(), status={"ui": "error"})
            if 9 <= n <= 15:
                o = replace(o, minimap=(), ui=Interface())
            d = e.step(o)
            rs = w.apply(o, d)
            e.feedback(o, rs)
            assert not w.gate.revoked
            if n <= 4 or 9 <= n <= 17:
                assert not log.hold and not any(r.outcome == "sent" for r in rs)
            if 10 <= n <= 17:
                assert w.gate.suspended
            if n in {7, 18, 19}:
                assert log.hold
        assert w.recoveries == 1
        w.stop()


if __name__ == "__main__":
    print(json.dumps(summarize(), indent=2, ensure_ascii=False))
