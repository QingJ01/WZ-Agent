"""Named acceptance scenarios. Run all 30 with pytest -m practice.

The collection also includes the existing regression closest to each scenario,
so one change cannot leave a second copy of the acceptance test stale.
"""

from dataclasses import replace
from time import monotonic
from unittest.mock import Mock

import numpy as np
import pytest

from tests.test_action_writer import make, move, skill, writer
from tests.test_episode_engine import actions, started, battle, sent
from tests.test_practice_flow import stepper
from wzry_ai.app.services import GameServices
from wzry_ai.battle.engine import Engine
from wzry_ai.control.permissions import RunOptions
from wzry_ai.replay.example import generate_example
from wzry_ai.replay.trace import compare, read_trace
from wzry_ai.replay.player import run_replay
from wzry_ai.resources.maps import NavigationMap, Anchors
from wzry_ai.runtime.contracts import Detection
from wzry_ai.runtime.layout import Layout


@pytest.mark.practice("S1")
def test_observation_input_counts():
    for mode in ("observe", "demo", "replay"):
        log, w = writer(mode)
        for n in range(1, 11):
            outcomes = w.apply(*make(skill, move, frame=n))
            assert len(outcomes) == 2 and {r.reason for r in outcomes} == {mode}
        w.stop()
        assert not log.calls


@pytest.mark.practice("S2")
def test_selected_device_isolation(monkeypatch):
    from wzry_ai.device import emulator_manager as manager
    from types import SimpleNamespace

    found = Mock()
    found.find_window.return_value = (3, "game", (0, 0, 1920, 1080), "mumu")
    probe = Mock(return_value=SimpleNamespace(returncode=0, stdout=b"device"))
    monkeypatch.setattr(manager, "HAS_WIN32", True)
    monkeypatch.setattr(
        manager, "EmulatorWindowFinder", Mock(return_value=found, BORDER_WIDTH=0, TITLE_HEIGHT=0)
    )
    monkeypatch.setattr(manager.subprocess, "run", probe)
    scan = Mock(side_effect=AssertionError("must not probe a second port"))
    monkeypatch.setattr(manager.EmulatorPortFinder, "find_port", scan)
    selected = "127.0.0.1:7557"
    services = GameServices(options=RunOptions("observe", selected))
    monkeypatch.setattr(services, "_should_use_android_device", lambda: False)
    assert services._init_emulator()
    assert services.emulator_config.serial == selected and services.emulator_config.port == 7557
    assert found.find_window.call_args.kwargs["unique"]
    assert probe.call_count == 1 and probe.call_args.args[0][1:] == ["-s", selected, "get-state"]
    scan.assert_not_called()
    log, w = writer()
    log.serial = "usb-1"
    assert w.apply(*make(skill))[0].reason == "wrong_device"
    assert w.gate.revoked and log.calls == []


@pytest.mark.practice("S4")
def test_force_stop():
    log, w = writer()
    assert w.apply(*make(move))[0].outcome == "sent"
    start = monotonic()
    assert w.stop().outcome == "released"
    assert monotonic() - start < 0.25
    assert w.stop() is None
    assert w.apply(*make(skill, frame=2))[0].reason == "revoked"
    assert log.calls == ["move", "up"]


@pytest.mark.practice("U4")
def test_unknown_dialog():
    flow, step = stepper(True)
    assert step("battle_room", "start_match").intent
    assert step("unknown", "start_match", "confirm").intent is None
    assert step("battle_room", "start_match").blocked == "match_cancelled"
    assert not step("unknown", "battle", blocked="account_permission").intent
    assert not flow.practice


@pytest.mark.practice("U5")
def test_three_games_and_settlement(tmp_path):
    report = generate_example(tmp_path / "tutorial", training=False)
    src = tmp_path / "tutorial" / report["trace"]
    assert report["synthetic"] and report["device_writes"] == 0
    data = list(read_trace(src))
    assert data[0]["resources"]["synthetic"] and len(data) == 168
    decisions = [row["decision"] for row in data[1:]]
    assert {(d["episode"], d["hero"]) for d in decisions if d["hero"]} == {
        (1, "瑶"),
        (2, "蔡文姬"),
        (3, "明世隐"),
    }
    for ep in range(1, 4):
        assert any(d["episode"] == ep and d["stage"] == "game_end" and d["accepted"] for d in decisions)
    assert decisions[-1]["stage"] == "hall"
    for n in range(3):
        result = tmp_path / f"{n}.jsonl"
        summary = run_replay(src, result, require_match=True)
        assert summary["device_writes"] == 0
        assert next(read_trace(result))["resources"]["synthetic"]
        diff = compare(src, result)
        assert diff["changed"] == diff["perception_changed"] == 0


@pytest.mark.practice("P5")
def test_round_trip_edges():
    layout = Layout(
        (1080, 2400), (2400, 1080), (0, 240, 1080, 1920), 90, raw=(1080, 2400), raw_rotation=90
    )
    for point in ((0, 0), (1919, 1079), (960, 540), *layout.taps.values()):
        assert layout.to_screen(layout.to_video(point)) == pytest.approx(point, abs=0.01)
        assert layout.from_touch(layout.to_touch(point)) == pytest.approx(point, abs=0.01)
        assert layout.from_raw(layout.to_raw(point)) == pytest.approx(point, abs=0.01)


@pytest.mark.practice("N2")
def test_reacquire_health():
    e, d = started(ally_hp=80)
    first = d.world["follow"]
    for n in (3, 4, 5):
        d = e.step(battle(n, bars=False))
        assert d.world["follow"] == first
        assert not actions(d) & {"attach_teammate", "cast_f"}
        assert all(x["hp"] is None for x in d.world["entities"])
    d = e.step(battle(6, ally_hp=30))
    assert d.world["protect"] == d.world["follow"] == first
    assert "attach_teammate" in actions(d)


@pytest.mark.practice("N3")
def test_switch_priority():
    e = Engine(nav=None)
    for n in range(1, 21):
        o = battle(n, bars=False)
        low = replace(o.minimap[1], key="lianpo")
        high = (Detection("ally", 90, 130, "houyi"),) if n >= 3 else ()
        d = e.step(replace(o, minimap=(o.minimap[0], low, *high)))
        if n == 2:
            first = d.world["follow"]
        if 3 <= n < 15:
            assert d.world["follow"] == first and d.world["selection"] == "held"
    assert d.world["switches"] == 1 and d.world["follow"] != first
    assert d.world["follow"] == next(v["id"] for v in d.world["entities"] if v["key"] == "houyi")


@pytest.mark.practice("N4")
def test_stuck_corridor():
    grid = np.ones((80, 80), np.uint8)
    grid[26:29, 14:45] = 0
    nav = NavigationMap.from_grid(grid, radius=1, anchors=Anchors((0, 0, 359, 379)))
    e = Engine(nav=nav)
    sent_count = 0
    for n in range(1, 66):
        o = battle(n, bars=False, ally_x=180)
        d = e.step(o)
        if "move" in actions(d):
            sent_count += 1
            route = [nav.cell(v) for v in d.world["path"]]
            assert len(route) > 1 and all(
                nav.finder._line_of_sight(a, b) for a, b in zip(route, route[1:])
            )
            sent(e, d, o)
    assert sent_count > 0 and d.world["replans"] == 3
    assert not d.accepted and d.world["navigation"] == "stuck_stop"


@pytest.mark.practice("C2")
def test_cai_emergency():
    e, d = started("caiwenji", ally_hp=100, enemy=True, hp=22)
    assert d.world["battle"] == "retreat"
    assert "cast_r" in actions(d) and "cast_e" not in actions(d)
    sent(e, d, battle(2, "caiwenji", ally_hp=100, enemy=True, hp=22))
    assert "cast_r" not in actions(e.step(battle(3, "caiwenji", hp=22)))


@pytest.mark.practice("C3")
def test_cai_forbidden():
    e, d = started("caiwenji", ally_hp=100)
    assert not {"cast_q", "cast_r", "cast_f"} & actions(d)
    d = e.step(battle(3, "caiwenji", ally_x=145, ally_hp=5))
    assert not {"cast_q", "cast_r", "cast_f"} & actions(d)
    o = battle(4, "caiwenji", ally_hp=45, signals={"f": "ready"})
    d = e.step(replace(o, bars=(*o.bars, o.bars[1])))
    assert "cast_f" not in actions(d) and len(d.state["teammates"]) == 1


@pytest.mark.practice("M3")
def test_ming_forbidden():
    e, d = started("mingshiyin")
    actual = d.world["protect"]
    for n, hp, ally_hp, link in [(3, 22, 10, "ally"), (4, 92, 0, "ally"), (5, 95, 20, "unknown")]:
        d = e.step(
            battle(n, "mingshiyin", hp=hp, ally_hp=ally_hp, signals={"link": link, "linked_id": actual})
        )
        assert "cast_r" not in actions(d) and "attach_teammate" not in actions(d)
