"""Replayable contract tests for per-episode identity, navigation and hero strategy."""

from dataclasses import replace
import numpy as np
import pytest

from wzry_ai.battle.engine import Engine
from wzry_ai.resources.maps import NavigationMap, Anchors
from wzry_ai.runtime.contracts import Detection as D, Observation, Receipt, Interface


def board():
    grid = np.zeros((80, 80), np.uint8)
    grid[[0, -1], :] = 1
    grid[:, [0, -1]] = 1
    grid[18:40, 40] = 1
    return NavigationMap.from_grid(grid, anchors=Anchors((0, 0, 359, 379)), radius=1)


def battle(
    n,
    hero="yao",
    *,
    x=100,
    hp=95,
    ally_hp=65,
    ally_x=112,
    enemy=False,
    mini=True,
    bars=True,
    signals=None,
    gen=1,
    at=None,
):
    maps = [D("self", x, 130, hero), D("ally", ally_x, 130, "houyi")]
    health = [D("self", 920, 500, hp=hp), D("ally", 920 + 19 * (ally_x - x), 500, hp=ally_hp)]
    if enemy:
        maps.append(D("enemy", x - 13, 130, "daji"))
        health.append(D("enemy", 673, 500, hp=45))
    hud = {"form": "normal", "link": "none", "q": "ready", "e": "ready", "r": "ready", "attack": "ready"}
    hud.update(signals or {})
    return Observation(
        n,
        n * 0.1 if at is None else at,
        gen,
        ui=Interface("in_game", 0.99),
        minimap=tuple(maps) if mini else (),
        bars=tuple(health) if bars else (),
        signals=hud,
    )


def actions(d):
    return {a.action for a in d.accepted}


def started(*args, nav="test", **kwargs):
    engine = Engine(nav=board() if nav == "test" else nav)
    first = engine.step(battle(1, *args, **kwargs))
    assert not first.accepted and first.blocked
    d = engine.step(battle(2, *args, **kwargs))
    return engine, d


def sent(engine, d, o):
    engine.feedback(
        o,
        tuple(
            Receipt(d.request_id(i), a.action, "sent", "ok", a.target) for i, a in enumerate(d.accepted)
        ),
    )


def test_yao_protection_and_receipt_without_attachment():
    engine, d = started(ally_hp=35)
    assert d.hero == "瑶" and "attach_teammate" in actions(d)
    assert d.world["protect"] == next(a for a in d.accepted if a.action == "attach_teammate").target
    sent(engine, d, battle(2, ally_hp=35))
    d = engine.step(battle(3))
    assert "attach_teammate" not in actions(d)
    assert not any(e["feedback"] == "confirmed" for e in d.world["feedback"])
    d = engine.step(battle(13))
    assert any(e["feedback"] == "unconfirmed" for e in d.world["feedback"])


@pytest.mark.practice("Y2")
def test_yao_attached_and_deer():
    engine, d = started(signals={"form": "attached"}, enemy=True)
    assert not {"move", "attach_teammate", "basic_attack"} & actions(d)
    assert "cast_q" in actions(d) or "cast_e" in actions(d)
    d = engine.step(battle(3, signals={"form": "deer"}, enemy=True))
    assert "cast_q" in actions(d) and not actions(d) & {"attach_teammate", "cast_e"}
    d = engine.step(battle(4, signals={"form": "unknown"}))
    assert not actions(d) & {"cast_q", "cast_e", "attach_teammate", "basic_attack"}
    assert d.world["form"] == "unknown"


@pytest.mark.practice("Y1")
def test_feedback_only_on_later_visual_evidence():
    engine, d = started()
    sent(engine, d, battle(2))
    d = engine.step(battle(3, signals={"form": "attached"}))
    feedback = next(e for e in d.world["feedback"] if e["action"] == "attach_teammate")
    assert feedback["feedback"] == "confirmed"
    assert feedback["feedback_frame"] == 3 and not feedback.get("actual_target")
    assert "move" not in actions(d)


@pytest.mark.practice("N1")
def test_navigation_loss_and_maps_only():
    engine, d = started(ally_x=124, bars=False)
    assert actions(d) == {"move"} and d.world["path"] and d.world["navigation"] == "map"
    before = d.world["follow"]
    d = engine.step(battle(3, ally_x=120))
    assert d.world["follow"] == before and d.world["navigation"] == "screen"
    d = engine.step(battle(4, mini=False, bars=False))
    assert not d.accepted
    d = engine.step(battle(30, mini=False, bars=False))
    assert not d.accepted and not d.world.get("follow")
    _, d = started(nav=None, bars=False)
    assert not d.accepted and d.world["navigation"] == "map_unavailable"


def test_wall_forces_route():
    _, d = started(ally_x=237, bars=False)
    assert "move" in actions(d) and len(d.world["path"]) >= 3
    nav = board()
    route = [nav.cell(p) for p in d.world["path"]]
    assert all(nav.finder._line_of_sight(a, b) for a, b in zip(route, route[1:]))


def test_hero_mismatch_and_unsupported_clear_context():
    engine, d = started()
    previous = engine.context
    d = engine.step(battle(3, "mingshiyin"))
    assert engine.context is None and not d.accepted
    d = engine.step(battle(4, "mingshiyin"))
    assert d.hero == "明世隐" and engine.context is not previous
    d = engine.step(battle(5, "houyi"))
    assert not d.accepted and d.blocked == "unsupported_hero" and engine.context is None
    assert not engine.step(battle(6, "houyi")).accepted


def test_settlement_next_game_reconnect_and_mismatch():
    engine, d = started()
    for n in (3, 4):
        engine.step(Observation(n, n * 0.1, ui=Interface("game_end", 0.99)))
    assert engine.context is None
    for n in (5, 6):
        engine.step(Observation(n, n * 0.1, ui=Interface("hall", 0.99)))
    for n in (7, 8):
        d2 = engine.step(battle(n, "caiwenji"))
    assert d2.episode > d.episode and d2.hero == "蔡文姬"
    d3 = engine.step(battle(1, gen=2))
    assert not d3.accepted and engine.context is None
    assert not engine.step(battle(9)).accepted
    assert not engine.step(battle(1, gen=2)).accepted


@pytest.mark.parametrize("hero", ["yao", "mingshiyin", "caiwenji"])
def test_maintenance_requires_visible_ready(hero):
    engine, d = started(hero, ally_x=101, ally_hp=100, signals={"r": "unknown", "q": "unknown"})
    assert not actions(d) & {"level_ult", "buy_item"}
    sample = battle(
        3,
        hero,
        ally_x=101,
        ally_hp=100,
        signals={"r": "unknown", "q": "unknown", "level_ult": "ready", "buy_item": "ready"},
    )
    d = engine.step(sample)
    assert actions(d) == {"level_ult"} and d.accepted[0].scope == "maintenance"
    sent(engine, d, sample)
    d = engine.step(replace(sample, frame=4, at=0.4))
    assert "level_ult" not in actions(d)
    assert not engine.step(Observation(5, 0.5, ui=Interface("unknown"), signals=sample.signals)).accepted


@pytest.mark.practice("C1")
def test_cai_healing_and_control():
    _, d = started("caiwenji", ally_hp=20)
    assert actions(d) & {"cast_q", "cast_r"}
    _, d = started("caiwenji", ally_hp=100, hp=100)
    assert not actions(d) & {"cast_q", "cast_r"}
    _, d = started("caiwenji", ally_x=145, ally_hp=20, hp=100)
    assert not actions(d) & {"cast_q", "cast_r"}
    _, d = started("caiwenji", enemy=True, ally_hp=100, hp=100)
    assert "cast_e" in actions(d)
    _, d = started("caiwenji", enemy=True, hp=22)
    assert d.world["battle"] == "retreat" and "cast_e" not in actions(d)


@pytest.mark.practice("M1")
def test_ming_link_selection_damage_and_disconnection():
    engine, d = started("mingshiyin", ally_hp=25)
    assert "cast_q" in actions(d)
    target = d.world["protect"]
    sent(engine, d, battle(2, "mingshiyin", ally_hp=25))
    signals = {"link": "ally", "linked_id": target}
    d = engine.step(battle(3, "mingshiyin", ally_hp=25, signals=signals))
    assert "cast_r" in actions(d)
    d = engine.step(battle(4, "mingshiyin", hp=25, ally_hp=20, signals=signals))
    assert "cast_r" not in actions(d)
    d = engine.step(battle(5, "mingshiyin", signals={"link": "unknown"}))
    assert not actions(d) & {"cast_q", "cast_r"}
    d = engine.step(battle(6, "mingshiyin", signals={"link": "none"}))
    assert "cast_q" not in actions(d)
    assert not engine.step(battle(40, "mingshiyin", signals={"link": "none"})).accepted
    d = engine.step(battle(41, "mingshiyin", signals={"link": "none"}))
    assert "cast_q" in actions(d)


@pytest.mark.practice("Y3")
def test_priority_hysteresis_and_separate_protection():
    engine, d = started(ally_hp=100)
    o = battle(3, ally_hp=100)
    more = replace(
        o,
        minimap=o.minimap + (D("ally", 92, 130, "liubei"),),
        bars=o.bars + (D("ally", 768, 500, hp=20),),
    )
    d2 = engine.step(more)
    assert d.world["follow"] == d2.world["follow"] != d2.world["protect"]
    assert "attach_teammate" not in actions(d2)  # two possible recipients
    assert len(d2.state["teammates"]) == 2


@pytest.mark.practice("N5")
def test_retreat_and_safe_recall_interrupted():
    _, d = started(enemy=True, hp=18)
    move = next(a for a in d.accepted if a.action == "move")
    assert d.world["battle"] == "retreat" and move.point[0] > 0
    engine, d = started(hp=15, signals={"recall": "ready", "r": "cooldown"})
    assert actions(d) == {"recall"}
    sent(engine, d, battle(2, hp=15))
    d = engine.step(battle(3, hp=15, signals={"recall": "casting"}))
    assert not d.accepted and d.world["battle"] == "recall"
    d = engine.step(battle(4, enemy=True, hp=12))
    assert d.world["battle"] == "retreat" and "recall" not in actions(d)


def test_stuck_guard_counts_only_sent_moves():
    engine, d = started(bars=False)
    for n in range(2, 72):
        o = battle(n, bars=False)
        if n > 2:
            d = engine.step(o)
        sent(engine, d, o)
    assert d.world["replans"] >= 1 and "move" not in actions(d)
    assert d.world["navigation"] == "stuck_stop"


def test_no_blind_retreat_or_duplicate_group_healing():
    _, d = started(nav=None, enemy=True, hp=15)
    assert d.world["navigation"] == "map_unavailable" and "move" not in actions(d)
    e, _ = started("caiwenji")
    o = battle(3, "caiwenji", ally_hp=42, signals={"f": "ready", "r": "unknown"})
    d = e.step(replace(o, bars=(*o.bars, replace(o.bars[1], x=o.bars[1].x - 1))))
    assert "cast_f" not in actions(d)
    assert len(d.state["teammates"]) == 1
