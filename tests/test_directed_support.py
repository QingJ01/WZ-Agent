"""Directional support, two-pointer isolation and conservative fallbacks."""

from dataclasses import replace
from math import cos, pi, sin
from time import monotonic
from types import SimpleNamespace

import pytest

from tests.test_episode_engine import D, Engine, actions, battle, board, sent
from wzry_ai.battle.hero_registry import HERO_REGISTRY, create_episode_policy
from wzry_ai.config.hero_profiles import HERO_KEYS, HERO_TARGETS, PROFILES
from wzry_ai.config.heroes.state_configs import HERO_STATE_CONFIGS
from wzry_ai.config.keys import ACTION_KEYS
from wzry_ai.control.arbiter import valid_shape
from wzry_ai.control.dispatch import Dispatcher, SessionTransport
from wzry_ai.control.permissions import Gate, RunOptions
from wzry_ai.detection.vision import CONDITIONS
from wzry_ai.runtime.contracts import Intent
from wzry_ai.runtime.layout import SCREEN, Layout

layout = Layout(SCREEN, SCREEN, aim_radius=90)


def team(n, hero="yao", *, angles=(0, 2, 4), protect=1, at=None, signals=None):
    obs = battle(n, hero, at=at, signals=signals)
    mini = list(obs.minimap[:1])
    bars = list(obs.bars[:1])
    for j, (key, a) in enumerate(zip(("houyi", "liubei", "zhouyu"), angles)):
        x, y = (12 + 3 * j) * cos(a), (12 + 3 * j) * sin(a)
        mini.append(D("ally", 100 + x, 130 + y, key))
        bars.append(D("ally", 920 + x * 19, 500 + y * 19, hp=32 if j == protect else 95))
    return replace(obs, minimap=tuple(mini), bars=tuple(bars), layout=layout.fingerprint)


def decide(hero="yao", aim=True, **kw):
    engine = Engine(nav=board(), practice=True, aim=aim)
    now = monotonic()
    engine.step(team(1, hero, at=now - 0.12, **kw))
    o = team(2, hero, at=now, **kw)
    return engine, o, engine.step(o)


def mock_writer(backend="scrcpy", *, fail_move=False):
    gestures = []

    def touch(x, y, action, touch_id):
        gestures.append((action, touch_id, x, y))
        if fail_move and action == 2 and x > 1200:
            raise OSError("simulated disconnect")

    client = SimpleNamespace(
        resolution=layout.video,
        device=SimpleNamespace(serial="usb"),
        control=SimpleNamespace(touch=touch),
    )
    gate = Gate(RunOptions("execute", "usb", frozenset({"battle", "maintenance"})))
    transport = SessionTransport("usb", layout, backend, client=client)
    return Dispatcher(gate, transport, layout, 1), gestures


@pytest.mark.parametrize(
    "hero,action,button", [("yao", "attach_teammate", "r"), ("mingshiyin", "cast_q", "q")]
)
@pytest.mark.parametrize("protect", [0, 1, 2])
def test_three_recipients_confirmed_by_current_observations(hero, action, button, protect):
    engine, obs, d = decide(hero, protect=protect)
    skill = next(i for i in d.accepted if i.action == action)
    assert skill.target == d.world["protect"]
    assert skill.aim == pytest.approx((cos(protect * 2), sin(protect * 2)))
    writer, events = mock_writer()
    receipts = writer.apply(obs, d)
    assert all(r.outcome == "sent" for r in receipts)
    engine.feedback(obs, receipts)
    origin = layout.taps[button]
    end = tuple(round(c + u * 90) for c, u in zip(origin, skill.aim))
    assert [item[0] for item in events] == [0, 2, 0, 2]
    assert events[0][1] != events[2][1] and events[2][2:] == origin and events[3][2:] == end
    writer.tick(writer.transport.button_due)
    assert events[-1] == (1, events[2][1], *end) and writer.transport._contact
    writer.stop()
    assert events[-1][0:2] == (1, events[0][1])
    maps = list(obs.minimap)
    bars = list(obs.bars)
    if hero == "yao":
        host = protect + 1
        maps[host] = replace(maps[host], x=100, y=130)
        bars[host] = replace(bars[host], x=960, y=475)
        bars.pop(0)
        hud = {"form": "attached"}
    else:
        p = bars[protect + 1].point
        hud = {"link": "ally", "link_point": f"{round(p[0])},{round(p[1])}"}
    result = engine.step(
        replace(obs, frame=3, at=obs.at + 0.14, minimap=tuple(maps), bars=tuple(bars), signals=hud)
    )
    ack = next(a for a in result.world["feedback"] if a["action"] == action)
    assert ack.get("actual_target") == skill.target and ack["feedback"] == "confirmed"


@pytest.mark.parametrize("hero,action", [("yao", "attach_teammate"), ("mingshiyin", "cast_q")])
def test_tap_or_overlap_never_picks_a_crowd(hero, action):
    assert action not in actions(decide(hero, aim=False)[2])
    assert action not in actions(decide(hero, angles=(0, 0.15, pi))[2])
    assert action not in actions(decide(hero, angles=(0, 0, 0))[2])


@pytest.mark.parametrize("bad", ["target", "angle", "stale", "adb", "win32", "policy", "new_bar"])
def test_reject_tampered_or_unsupported_aim(bad):
    _, o, d = decide()
    writer, calls = mock_writer(bad if bad in {"adb", "win32"} else "scrcpy")
    i = next(x for x in d.accepted if x.aim)
    if bad == "target":
        i = replace(i, target="other")
    if bad == "angle":
        i = replace(i, aim=(0.0, 1.0))
    if bad == "policy":
        i = replace(i, source="policy")
    if bad == "stale":
        o = replace(o, status={"health": "expired"})
    if bad == "new_bar":
        _, x, y = i.target, *i.aim
        o = replace(o, bars=(*o.bars, D("ally", 920 + x * 180, 500 + y * 180, hp=80)))
    rs = writer.apply(o, replace(d, accepted=(i,), proposed=(i,)))
    assert not calls and rs[0].reason == "invalid_action" and writer.gate.revoked


def test_aim_down_then_error_cleans_both_pointers():
    _, o, d = decide()
    writer, calls = mock_writer(fail_move=True)
    assert any(r.outcome == "failed" for r in writer.apply(o, d))
    assert writer.gate.revoked and len({tid for code, tid, *_ in calls if code == 1}) == 2


def test_shape_and_calibration():
    assert not valid_shape(Intent("cast_q", "x", target="e", aim=(2, 0)))
    assert not valid_shape(Intent("buy_item", "x", scope="maintenance", target="x", aim=(0, 1)))
    with pytest.raises(ValueError):
        replace(layout, buttons=(("r", 1890, 700),))
    with pytest.raises(ValueError):
        replace(layout, aim_radius=-1)
    with pytest.raises(ValueError):
        Engine(aim="yes")


def test_deer_needs_exit_and_attach_then_ready_icon_rearms():
    engine = Engine(nav=board())
    for n in (1, 2):
        o = battle(n, enemy=True, signals={"form": "deer"})
        d = engine.step(
            replace(o, bars=(o.bars[0], o.bars[2]), minimap=(o.minimap[0], o.minimap[2]))
        )
    assert "cast_q" not in actions(d)
    assert "cast_q" not in actions(
        engine.step(battle(3, signals={"form": "deer", "r": "cooldown"}))
    )
    o = battle(4, signals={"form": "deer"})
    d = engine.step(o)
    assert "cast_q" in actions(d)
    sent(engine, d, o)
    o = battle(5)
    d = engine.step(o)
    assert next(i for i in d.accepted if i.action == "attach_teammate").reason == "deer_reattach"
    sent(engine, d, o)
    engine.step(battle(6, signals={"form": "attached"}))
    assert "attach_teammate" not in actions(engine.step(battle(7)))
    assert "attach_teammate" in actions(engine.step(battle(9)))


def test_detach_only_after_positive_shield_and_safe_host():
    def verify(shield, enemy, ally_hp):
        engine = Engine(nav=board(), practice=True)
        for n in range(1, 27):
            o = battle(
                n,
                signals={"form": "attached", "shield": shield},
                ally_x=101,
                ally_hp=ally_hp,
                enemy=enemy,
            )
            d = engine.step(replace(o, arena_map=engine.nav.version))
            if n < 4:
                assert "detach" not in actions(d)
        return d

    assert "detach" in actions(verify("low", False, 95))
    assert "detach" not in actions(verify("intact", False, 95))
    assert "detach" not in actions(verify("unknown", False, 95))
    assert "detach" not in actions(verify("low", True, 95))
    assert "detach" not in actions(verify("low", False, 48))


def test_level_and_purchase_while_moving_or_short_single_pointer_window():
    for concurrent in (True, False):
        e = Engine(nav=board(), concurrent=concurrent)
        visits = []
        for n in range(1, 18):
            o = battle(
                n, "caiwenji", ally_hp=98, signals={"level_ult": "ready", "buy_item": "ready"}
            )
            d = e.step(o)
            if actions(d) & {"level_ult", "buy_item"}:
                visits.append((n, actions(d)))
            sent(e, d, o)
        assert [next(iter(names - {"move"})) for n, names in visits] == ["level_ult", "buy_item"]
        assert all(("move" in names) == concurrent for _, names in visits)
        assert visits[0][0] == 2 if concurrent else 6 <= visits[0][0] <= 8


def test_profiles_derive_ui_vision_and_ability_whitelists():
    assert set(HERO_KEYS) == set(CONDITIONS)
    assert set(HERO_REGISTRY) == set(HERO_STATE_CONFIGS)
    for key, p in PROFILES.items():
        policy = create_episode_policy(key)
        assert p.display == policy.display
        assert policy.special == p.skills.keys() and policy.special <= ACTION_KEYS.keys()
        assert "hero:" + key in HERO_TARGETS and p.condition == CONDITIONS[key]


@pytest.mark.parametrize("hero", ["yao", "mingshiyin"])
def test_removing_drag_from_multi_target_command_never_causes_a_tap(hero):
    _, o, d = decide(hero)
    w, calls = mock_writer()
    original = next(i for i in d.accepted if i.aim)
    tap = replace(original, aim=())
    result = w.apply(o, replace(d, accepted=(tap,), proposed=(tap,)))
    assert result[0].reason == "invalid_action" and not calls and w.gate.revoked


def test_adb_lifts_joystick_before_maintenance_and_can_resume(monkeypatch):
    from tests.test_action_writer import buy, make, move, writer
    from tests.test_action_writer import layout as adb_layout

    calls = []
    monkeypatch.setenv("WZRY_ADB_MOVE_MODE", "motion")
    fake = SessionTransport("usb", adb_layout, "adb", runner=calls.append)
    _, w = writer(transport=fake, scopes={"battle", "maintenance"})
    for n, intent in enumerate((move, buy, move), 1):
        assert w.apply(*make(intent, frame=n))[0].outcome == "sent"
    w.stop()
    assert [cmd[6] if cmd[5] == "motionevent" else cmd[5] for cmd in calls] == [
        "DOWN",
        "MOVE",
        "UP",
        "tap",
        "DOWN",
        "MOVE",
        "UP",
    ]


@pytest.mark.parametrize(
    "failure", ["none", "low_hp", "target", "lost_bar", "no_map", "fresh_threat"]
)
def test_detach_verifies_host_at_send_boundary(failure):
    nav = board()
    e = Engine(nav=nav, practice=True)
    now = monotonic()
    for n in range(1, 27):
        o = battle(
            n,
            at=now + (n - 26) * 0.1,
            signals={"form": "attached", "shield": "low"},
            ally_x=101,
            ally_hp=93,
        )
        o = replace(o, layout=layout.fingerprint, arena_map=nav.version)
        d = e.step(o)
    button = next(i for i in d.accepted if i.action == "detach")
    if failure == "low_hp":
        o = replace(o, bars=(o.bars[0], replace(o.bars[1], hp=59)))
    if failure == "lost_bar":
        o = replace(o, bars=o.bars[:1])
    if failure == "no_map":
        o = replace(o, arena_map="")
    if failure == "target":
        button = replace(button, target="someone_else")
    if failure == "fresh_threat":
        o = replace(o, bars=(*o.bars, D("enemy", 890, 510, hp=80)))
    w, calls = mock_writer()
    rs = w.apply(o, replace(d, accepted=(button,), proposed=(button,)))
    w.stop()
    if failure == "none":
        assert rs[0].outcome == "sent" and [evt[0] for evt in calls] == [0, 1]
    else:
        assert rs[0].reason == "invalid_action" and not calls


def test_directional_q_uses_verified_host_when_own_bar_disappears():
    from tests.test_battle_memory import hidden_self

    e = Engine(nav=board(), aim=True, practice=True)
    now = monotonic()
    for n in (1, 2):
        o = replace(hidden_self(n, near=101), layout=layout.fingerprint, at=now - 0.12 * (2 - n))
        d = e.step(o)
    assert d.world["host_id"] and d.world["anchor"] == "host"
    (q,) = [i for i in d.accepted if i.action == "cast_q"]
    assert q.aim == (-1.0, 0.0)
    assert d.state["self_health"] is None
    assert sum(e["team"] == "enemy" for e in d.world["entities"]) == 1
    w, calls = mock_writer()
    assert w.apply(o, d)[0].outcome == "sent"
    w.stop()
    assert [v[0] for v in calls] == [0, 2, 1]


def test_host_projection_does_not_collapse_ambiguous_opponents():
    from tests.test_battle_memory import hidden_self

    e = Engine(nav=board(), aim=True, practice=True)
    for n in (1, 2):
        o = hidden_self(n, near=101)
        o = replace(o, minimap=(*o.minimap, D("enemy", 87, 131, "libai")))
        d = e.step(o)
    assert any(i.aim and i.action == "cast_q" for i in d.accepted)
    assert not any(t["team"] == "enemy" and t["source"] == "both" for t in d.world["entities"])


@pytest.mark.parametrize("hero,action", [("yao", "cast_q"), ("caiwenji", "cast_e")])
@pytest.mark.parametrize("range_case", ["melee", "crowd", "forged_direction", "forged_tap"])
def test_scrcpy_offense_rechecks_close_tap_and_group_drag(hero, action, range_case):
    e = Engine(nav=board(), practice=True, aim=True)
    now = monotonic()
    close = range_case == "melee"
    enemies = (
        (D("enemy", 860, 500, hp=60),)
        if close
        else (D("enemy", 710, 500, hp=60), D("enemy", 695, 512, hp=50))
    )
    for n in (1, 2):
        o = battle(n, hero, ally_hp=95, signals={"r": "cooldown"}, at=now - (2 - n) * 0.13)
        o = replace(o, layout=layout.fingerprint, bars=(*o.bars, *enemies))
        d = e.step(o)
    button = next(i for i in d.accepted if i.action == action)
    assert bool(button.aim) != close
    if range_case == "forged_tap":
        button = replace(button, aim=())
    if range_case == "forged_direction":
        button = replace(button, aim=(1.0, 0.0))
    w, calls = mock_writer()
    rs = w.apply(o, replace(d, accepted=(button,), proposed=(button,)))
    w.stop()
    if range_case.startswith("forged"):
        assert not calls and rs[0].reason == "invalid_action"
    else:
        assert rs[0].outcome == "sent"
        assert [c[0] for c in calls] == ([0, 1] if close else [0, 2, 1])
