import json
from time import monotonic
import threading

import pytest

from tests.test_episode_engine import battle
from wzry_ai.battle.engine import Engine
from wzry_ai.learning.capture import CalibratedTouches, touch_device
from wzry_ai.learning.samples import audit, correct, split
from wzry_ai.replay.trace import TraceWriter, Step
from wzry_ai.runtime.layout import Layout, SCREEN
from wzry_ai.runtime.contracts import Receipt


def record_demo(path, n=0, *, mode="demo", session=None, extra=False, synthetic=True):
    engine = Engine(nav=None)
    with TraceWriter(
        path, {**engine.resources, "synthetic": synthetic}, mode=mode, session=session or f"session-{n}"
    ) as w:
        for i in range(1, 14):
            o = battle(i, hp=50 + n * 0.1 + i, signals={"r": "cooldown"}, enemy=i % 2 == 0)
            d = engine.step(o)
            inputs = ()
            receipts = ()
            if mode == "demo" and i > 2:
                action = "cast_q" if i % 2 == 1 else "no_op"
                inputs = (
                    {"source": "windows_keyboard", "action": action, "at": o.at - 0.025, "payload": {}},
                )
            if mode == "execute":
                receipts = tuple(
                    Receipt(d.request_id(j), a.action, "sent", "ok", a.target)
                    for j, a in enumerate(d.accepted)
                )
            if extra and i == 12:
                inputs += (
                    {"source": "adb_touch", "action": "cast_e", "at": 0.01, "payload": {}},
                    {
                        "source": "adb_touch",
                        "action": "cast_e",
                        "at": 1.1,
                        "payload": {"x": 2500, "y": 22},
                    },
                    {
                        "source": "adb_touch",
                        "action": "cast_e",
                        "at": 0.78,
                        "payload": {"clock_error_ms": 501},
                    },
                )
            w.append(Step(o, d, receipts, inputs))


def test_latest_observation_before_action_and_quality_report(tmp_path):
    path = tmp_path / "demo.jsonl"
    record_demo(path, extra=True)
    a = audit([path])
    assert len(a.samples) == 11 and all(s.at <= s.action_at and s.frame >= 2 for s in a.samples)
    assert a.samples[0].frame == 2 and a.samples[0].state["self_health"] == 52
    assert a.report["excluded"]["no_prior_observation"] == 1
    assert a.report["data_quality"]["coordinate_out_of_bounds_count"] == 1
    assert a.report["excluded"]["clock"] == 1
    assert a.report["sources"] == {"human": 11}
    assert a.report["frames_without_label"] == 2


def test_observe_replay_rule_and_unlabelled(tmp_path):
    record_demo(tmp_path / "s.jsonl", mode="observe")
    record_demo(tmp_path / "r.jsonl", mode="execute", n=1)
    record_demo(tmp_path / "t.jsonl", mode="replay", n=2)
    a = audit([tmp_path])
    assert a.report["suggestions"] > 0
    assert set(a.report["sources"]) == {"rule"}
    assert all(s.source == "rule" and s.action != "no_op" for s in a.samples)
    assert not audit([tmp_path], sources={"human"}).samples


def test_legacy_ungrouped_training_only(tmp_path):
    old = tmp_path / "old.jsonl"
    state = {"self_health": 35}
    rows = [
        dict(schema_version=1, state=state, executed_action=None),
        dict(
            schema_version=1,
            state=state,
            selected_action={"action": "cast_q"},
            action_source="control_disabled",
        ),
        dict(schema_version=1, state=state, executed_action={"action": "cast_q"}, action_source="rule"),
        dict(schema_version=2, state=state, human_action={"action": "cast_f"}),
    ]
    old.write_text("\n".join(map(json.dumps, rows)))
    for n in range(5):
        record_demo(tmp_path / f"new{n}.jsonl", n)
    a = audit([tmp_path])
    assert a.report["legacy_ungrouped"] == 2 and a.report["excluded"]["unlabelled"] >= 1
    parts = split(a.samples)
    assert all(not s.legacy for k in ("dev", "test") for s in parts[k])
    assert all(s.episode for s in parts["dev"])
    assert sum(s.legacy for s in parts["train"]) == 2


def test_episode_isolation_dedup_and_sidecar(tmp_path):
    for n in range(8):
        record_demo(tmp_path / f"demo{n}.jsonl", n)
    src = tmp_path / "demo0.jsonl"
    original = src.read_bytes()
    (tmp_path / "copy.jsonl").write_bytes(original)
    data = audit([tmp_path])
    assert data.report["duplicates"] == 11
    assert data.report["episodes"] == 8
    parts = split(data.samples)
    groups = {}
    for name, batch in parts.items():
        for s in batch:
            assert groups.setdefault(s.episode, name) == name
    assert {s.id for s in parts["test"]} == {s.id for s in split(data.samples[::-1])["test"]}
    sidecar = tmp_path / "review.json"
    s = data.samples[0]
    correct(sidecar, s, "recover", "review")
    assert src.read_bytes() == original
    fixed = audit([tmp_path], reviews=sidecar)
    assert next(x for x in fixed.samples if x.id == s.id).action == "recover"
    correct(sidecar, s, None, "reject")
    assert len(audit([tmp_path], reviews=sidecar).samples) == len(data.samples) - 1


def test_touch_slots_and_calibration():
    capabilities = "add device 1: /dev/input/event3\n ABS_MT_POSITION_X min 0, max 1919\n ABS_MT_POSITION_Y min 0, max 1079"
    assert touch_device(capabilities) == ("/dev/input/event3", SCREEN)
    with pytest.raises(ValueError):
        touch_device(capabilities + "\n" + capabilities)
    layout = Layout(SCREEN, SCREEN)
    parser = CalibratedTouches(layout, offset=monotonic() - 1, error=0.02)
    lines = []
    for k, (x, y) in enumerate(((370, 880), layout.taps["q"])):
        for label, value in [("SLOT", k), ("TRACKING_ID", k + 8), ("POSITION_X", x), ("POSITION_Y", y)]:
            lines.append(f"[ 1.000000] EV_ABS ABS_MT_{label} {value:08x}")
    lines.append("[ 1.000000] EV_SYN SYN_REPORT 00000000")
    actions = [a for line in lines for a in parser.feed_line(line)]
    assert [a.action for a in actions] == ["move", "cast_q"]
    assert actions[-1].payload["clock_error_ms"] == 20
    assert not parser.feed_line(lines[-1])


def test_window_source_only_focus_and_new_keydowns():
    from types import SimpleNamespace
    from wzry_ai.learning.capture import WindowSource
    from wzry_ai.learning.human_demo import HumanActionMapper

    samples = [
        (1, set()),
        (1, {"q"}),
        (1, {"q", "e"}),
        (1, {"q"}),
        (2, {"r"}),
        (1, {"q"}),
        (1, set()),
        (1, {"e"}),
    ]
    stop = threading.Event()
    source = WindowSource.__new__(WindowSource)
    source.poll_interval = 0
    source.hwnd = 1
    source.mapper = HumanActionMapper()
    source.gui = SimpleNamespace(GetForegroundWindow=lambda: samples[0][0])

    def read():
        assert samples[0][0] == 1
        return samples[0][1]

    def advance(_):
        samples.pop(0)
        if not samples:
            stop.set()

    source.read_pressed_keys = read
    stop.wait = advance
    assert [event.action for event in source.iter_actions(stop)] == ["cast_q", "cast_e", "cast_e"]
