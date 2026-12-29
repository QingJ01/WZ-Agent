"""File replay with real decisions, observed action feedback and fixture image predictions."""

from dataclasses import replace
import json
import subprocess
import sys

import cv2
import numpy as np
import pytest

from wzry_ai.battle.engine import Engine
from wzry_ai.replay.player import run_replay, Player, overlay, replay
from wzry_ai.replay.trace import TraceWriter, Step, read_trace, compare
from wzry_ai.runtime.contracts import Receipt
from tests.test_episode_engine import battle


def record(path):
    engine = Engine(practice=True, concurrent=False)
    with TraceWriter(path, engine.resources, mode="execute") as writer:
        for i in range(1, 32):
            o = battle(i, signals={"form": "attached"} if i in range(4, 18) else {}, enemy=i > 16)
            d = engine.step(o)
            r = tuple(
                Receipt(d.request_id(j), a.action, "sent", "ok", a.target)
                for j, a in enumerate(d.accepted)
            )
            writer.append(Step(o, d, r))
            engine.feedback(o, r)


def test_three_replays_feedback_and_resource_parity(tmp_path):
    src = tmp_path / "input.jsonl"
    record(src)
    for i in range(3):
        out = tmp_path / f"out-{i}.jsonl"
        result = run_replay(src, out, require_match=True)
        assert result["frames"] == 31 and result["device_writes"] == 0
        assert compare(src, out)["changed"] == 0
        assert compare(src, out)["perception_changed"] == 0
        assert any(r["decision"]["world"]["feedback"] for r in list(read_trace(out))[1:])
    with pytest.raises(ValueError, match="不一致"):
        run_replay(src, tmp_path / "different.jsonl", engine=Engine(nav=None), require_match=True)
    with pytest.raises(FileExistsError):
        run_replay(src, src)


def test_replay_has_no_device_imports(tmp_path):
    src = tmp_path / "in.jsonl"
    record(src)
    code = """import sys
from wzry_ai.replay.player import run_replay
run_replay(sys.argv[1],sys.argv[2])
for m in sys.modules:
 assert not m.startswith(('wzry_ai.device', 'adbutils','scrcpy','ultralytics','win32','torch','wzry_ai.utils.keyboard_controller')),m
"""
    subprocess.run([sys.executable, "-c", code, str(src), str(tmp_path / "out.jsonl")], check=True)


def test_difference_and_bad_trace(tmp_path):
    src, out = tmp_path / "in.jsonl", tmp_path / "out.jsonl"
    record(src)
    lines = src.read_text().splitlines()
    row = json.loads(lines[2])
    row["observation"]["bars"] = []
    row["decision"]["blocked"] = "different"
    lines[2] = json.dumps(row)
    out.write_text("\n".join(lines))
    report = compare(src, out)
    assert report["changed"] == report["perception_changed"] == 1
    assert report["differences"][0]["frame"] == 2
    out.write_text("\n".join(lines + [lines[1]]))
    with pytest.raises(ValueError, match="帧顺序"):
        list(read_trace(out))


def test_video_and_player(tmp_path):
    src = tmp_path / "test.avi"
    writer = cv2.VideoWriter(str(src), cv2.VideoWriter_fourcc(*"MJPG"), 10.0, (640, 360))
    for i in range(6):
        writer.write(np.full((360, 640, 3), i * 15, np.uint8))
    writer.release()

    class Detector:
        resources = {"vision": "fixture"}

        def observe(self, f, layout):
            return replace(battle(f.number), at=f.at, layout=layout.fingerprint)

    def factory():
        return replay(src, Engine(), vision=Detector())

    player = Player(factory(), factory=factory)
    assert player.advance() is None
    frame = player.advance(single=True)
    assert frame.step.observation.frame == 1
    before = frame.image.copy()
    assert overlay(frame).shape == (1080, 1920, 3)
    assert np.array_equal(before, frame.image)
    assert player.advance() is frame
    assert player.seek(4).step.observation.frame == 4
    assert player.seek(1).step.observation.frame == 1
    player.close()
    result = run_replay(src, tmp_path / "out.jsonl", vision=Detector(), preview=tmp_path / "frames")
    with pytest.raises(FileExistsError, match="预览目录"):
        run_replay(src, tmp_path / "another.jsonl", vision=Detector(), preview=tmp_path / "frames")
    assert not (tmp_path / "another.jsonl").exists()
    assert result["frames"] == 6 and len(list((tmp_path / "frames").glob("*.jpg"))) == 6
    run_replay(tmp_path / "out.jsonl", tmp_path / "again.jsonl")
    assert compare(tmp_path / "out.jsonl", tmp_path / "again.jsonl")["changed"] == 0


@pytest.mark.parametrize(
    "change", ["index", "nan", "overflow", "payload", "state", "action", "header", "ui"]
)
def test_reject_bad_structure_and_numbers_with_an_actionable_error(tmp_path, change):
    source = tmp_path / "x.jsonl"
    record(source)
    header, first, *_ = source.read_text().splitlines()
    r = json.loads(first)
    if change == "index":
        r["decision"]["frame"] += 1
    if change == "payload":
        r["inputs"] = [{"payload": "not_a_mapping"}]
    if change == "state":
        r["decision"]["world"] = []
    if change == "action":
        r["decision"]["accepted"] = [None]
    if change == "header":
        header = header.replace('"execute"', '"invalid"')
    if change == "ui":
        r["observation"]["ui"]["hits"] = {"battle": [2]}
    line = json.dumps(r)
    if change in {"nan", "overflow"}:
        line = line.replace('"at": 0.1', '"at": ' + ("NaN" if change == "nan" else "1e999"))
    source.write_text(header + "\n" + line)
    with pytest.raises(ValueError):
        list(read_trace(source))


def test_repeated_recompute_keeps_original_receipt_binding(tmp_path):
    from wzry_ai.replay.example import generate_example

    generate_example(tmp_path / "initial", training=False)
    src = tmp_path / "initial" / "practice.jsonl"
    one, two = tmp_path / "changed.jsonl", tmp_path / "again.jsonl"
    run_replay(src, one, engine=Engine(nav=None))
    run_replay(one, two, engine=Engine())
    assert compare(src, one)["changed"] > 0
    assert compare(src, two)["changed"] == 0
    for old, new in zip(list(read_trace(src))[1:], list(read_trace(two))[1:]):
        assert old["decision"]["accepted"] == new["recorded"]
        assert old["receipts"] == new["receipts"]


def test_marker_search_and_example(tmp_path):
    from wzry_ai.cli import main
    from wzry_ai.replay.trace import next_marker

    root = tmp_path / "example"
    assert main(["example", "--trace-only", "-o", str(root)]) == 0
    src = root / "practice.jsonl"
    found = next_marker(src, "开局", episode=2)
    assert found > 55
    assert list(read_trace(src))[found]["decision"]["hero"] == "蔡文姬"
    assert next_marker(src, "动作", after=found, episode=2) > found
    assert next_marker(src, "拒绝", after=167) is None
    assert next_marker(src, "事件", episode=3) > 110
    with pytest.raises(ValueError):
        next_marker(src, "missing")
