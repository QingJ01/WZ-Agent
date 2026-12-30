import threading
from time import sleep
from types import SimpleNamespace
from dataclasses import replace

import numpy as np
import pytest

from wzry_ai.app.session import Session, Commands
from wzry_ai.control.permissions import RunOptions, Gate
from wzry_ai.runtime.frame_hub import FrameHub
from wzry_ai.runtime.layout import Layout
from wzry_ai.utils.thread_supervisor import ThreadSupervisor
from wzry_ai.replay.trace import read_trace, compare
from wzry_ai.replay.player import run_replay
from wzry_ai.battle.engine import Engine
from tests.test_episode_engine import battle, board
from tests.test_action_writer import Log


layout = Layout((16, 8), (1280, 720))
image = np.zeros((8, 16, 3), np.uint8)


class Fake:
    def __init__(self, mode="observe"):
        self.adb_device = "usb"
        self.hub = FrameHub("usb")
        self.gate = Gate(
            RunOptions(mode, "usb", frozenset({"battle"}) if mode == "execute" else frozenset())
        )
        self.thread_supervisor = ThreadSupervisor()
        self.source = "adb"
        self.emulator_config = SimpleNamespace(client_size=layout.touch, window_title="")
        self.restarts = 0

    def reconnect(self):
        self.restarts += 1
        self.gate.revoke()
        self.hub.invalidate()

    def cleanup(self):
        self.hub.close()
        self.thread_supervisor.stop_all()


class MockVision:
    resources = {"injected": True}

    def observe(self, frame, layout):
        return replace(
            battle(frame.number, at=frame.at, bars=False, gen=frame.generation),
            layout=layout.fingerprint,
        )


def make(tmp_path, mode="execute", vision=None, **kwargs):
    svc = Fake(mode)
    svc.hub.publish(image, 1)
    log = Log()
    trace = tmp_path / "capture.jsonl"
    session = Session(
        svc,
        vision or MockVision(),
        layout,
        engine=Engine(nav=board(), practice=True),
        transport=log,
        trace=trace,
        **kwargs,
    )
    return svc, log, session, trace


def test_run_live_and_replay_same_observations(tmp_path):
    svc, log, s, path = make(tmp_path)

    def on_frame(preview):
        svc.hub.publish(image, 1)

    report = s.run(max_frames=6, preview=on_frame)
    assert report["frames"] == 6 and report["sent"] == 5
    assert log.calls == ["move"] * 5 + ["up"]
    assert svc.hub.closed and s.writer.gate.revoked
    assert not any(t["alive"] for t in svc.thread_supervisor.get_status())
    replay = tmp_path / "replay.jsonl"
    run_replay(path, replay, engine=Engine(nav=board(), practice=True), require_match=True)
    assert compare(path, replay)["changed"] == 0
    assert "usb" not in path.read_text()
    assert report["latency_ms"]["p95"] >= 0 and report["unconfirmed_releases"] == 0


def test_takeover_and_pause_discard_pending(tmp_path):
    svc, log, s, path = make(tmp_path)

    def on_frame(preview):
        if preview.step.observation.frame == 2:
            s.command("pause")
            threading.Timer(0.065, lambda: s.command("resume")).start()
        svc.hub.publish(image, 1)

    stop = threading.Event()

    def feed():
        while not stop.wait(0.025):
            svc.hub.publish(image, 1)

    t = threading.Thread(target=feed)
    t.start()
    try:
        report = s.run(max_frames=7, preview=on_frame)
    finally:
        stop.set()
        t.join()
    assert log.calls.count("up") == 1 and log.calls[-1] == "up"
    assert report["sent"] == 1
    assert len(list(read_trace(path))) == 8


def test_stalled_vision_releases_before_worker_stops(tmp_path):
    done = threading.Event()

    class Hanging(MockVision):
        def observe(self, frame, layout):
            if frame.number > 2:
                done.wait(1.5)
            return super().observe(frame, layout)

    svc, log, s, path = make(tmp_path, vision=Hanging())
    release_times = []

    def guard():
        sleep(0.34)
        release_times.append(list(log.calls))
        s.command("stop")
        done.set()

    def step(p):
        if p.step.observation.frame == 2:
            threading.Thread(target=guard).start()
        svc.hub.publish(image, 1)

    s.run(preview=step)
    assert release_times == [["move", "up"]]


@pytest.mark.practice("S3")
def test_stream_reconnect_budget(tmp_path):
    svc, log, s, path = make(tmp_path, stream_timeout=0.08, retries=1)
    with pytest.raises(RuntimeError, match="断流"):
        s.run()
    assert svc.restarts == 1 and svc.hub.closed and not log.calls and svc.gate.revoked


def test_graceful_command_file(tmp_path):
    file = tmp_path / "session.cmd"
    c = Commands(file)
    c.send("pause")
    assert c.poll() == ["pause"]
    assert not c.poll()
    c.send("resume")
    c.send("observe")
    c.send("stop")
    assert c.poll() == ["resume", "observe", "stop"]
    with pytest.raises(ValueError):
        c.send("execute")


def test_preview_switches_in_one_slot_and_never_enables_input(tmp_path, monkeypatch):
    import cv2
    from wzry_ai.app import game_loop
    from wzry_ai.replay.player import Preview
    from wzry_ai.replay.trace import Step

    svc, log, s, _ = make(tmp_path, mode="observe")
    for key in (
        "WZRY_LIVE_PREVIEW",
        "WZRY_DEBUG_WINDOWS",
        "WZRY_SESSION_STATUS",
        "WZRY_GUI_MINIMAP_PREVIEW",
    ):
        monkeypatch.delenv(key, raising=False)
    slot = tmp_path / "frame.jpg"
    frame = battle(1)
    preview = Preview(Step(frame, s.engine.step(frame)), image, layout)
    monkeypatch.setattr(game_loop, "monotonic", iter([1.0, 2.0, 3.0, 4.0]).__next__)
    s.commands.send("preview_raw")
    s._commands()
    game_loop.preview_sink(s)(preview)
    assert not list(tmp_path.iterdir())
    monkeypatch.setenv("WZRY_LIVE_PREVIEW", str(slot))
    sink = game_loop.preview_sink(s)
    sink(preview)
    assert np.array_equal(cv2.imread(str(slot)), image)
    s.commands.send("preview_overlay")
    s._commands()
    sink(preview)
    assert cv2.imread(str(slot)).shape == (540, 960, 3)
    s.commands.send("preview_raw")
    s._commands()
    sink(preview)
    assert np.array_equal(cv2.imread(str(slot)), image)
    assert list(tmp_path.iterdir()) == [slot] and not log.calls
    assert not svc.gate.options.scopes
    svc.cleanup()


def test_operator_stop_distinct_from_settlement(tmp_path):
    svc, log, session, trace = make(tmp_path)
    session.commands.send("stop")
    report = session.run(max_frames=1)
    assert report["finish_reason"] == "操作员停止控制"
    assert not log.calls and session.writer.gate.revoked
