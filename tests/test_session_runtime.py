from threading import Event, Thread
import sys

import numpy as np
import pytest

from wzry_ai.app.services import GameServices
from wzry_ai.control.permissions import RunOptions
from wzry_ai.runtime.frame_hub import FrameHub
from wzry_ai.runtime.layout import Layout
from wzry_ai.utils.thread_supervisor import ThreadSupervisor


def test_one_slot_not_one_consumer():
    source = np.ones((10, 20, 3), np.uint8)
    hub = FrameHub("secret")
    vision, preview = hub.subscribe(), hub.subscribe()
    for at in (float("nan"), float("inf"), -1):
        assert not hub.publish(source, 1, at=at)
        assert hub.latest is None
    hub.publish(source, 1, at=1)
    source[:] = 0
    first = vision.read()
    assert first is preview.read() and first.image.min() == 1
    assert first.device != "secret"
    with pytest.raises(ValueError):
        first.image[0] = 0
    assert vision.read() is None
    for n in range(2, 12):
        assert hub.publish(source, 1, at=n)
        assert vision.read().number == n
    assert not hub.publish(source, 1, at=2)
    assert preview.read().number == 11 and preview.skipped == 9
    assert vision.skipped == 0
    assert hub.invalidate() == 2
    assert not hub.publish(source, 1)
    assert hub.publish(source, 2) and preview.read().generation == 2
    hub.close()
    assert not hub.publish(source, 2) and not preview.read()


def test_close_unblocks_waiter():
    hub = FrameHub("a")
    values = []
    t = Thread(target=lambda: values.append(hub.subscribe().read(10)))
    t.start()
    hub.close()
    t.join(1)
    assert values == [None]


def test_workers_heartbeat_and_restart_budget():
    group = ThreadSupervisor()
    worker = group.register("capture", lambda: None, max_restarts=1, cooldown=0)
    group.start_all()
    worker.thread.join(1)
    assert worker.heartbeat > 0
    assert group.check_and_restart() == ["capture"]
    worker.thread.join(1)
    assert not group.check_and_restart()
    assert not group.stop_all() and not group.check_and_restart()
    group.reset()
    slow = Event()
    group.register("worker", slow.wait)
    group.start_all()
    try:
        assert group.stop_all(0.01) == ["worker"]
        with pytest.raises(RuntimeError):
            group.start_all()
    finally:
        slow.set()
        assert not group.stop_all()


@pytest.mark.practice("S5")
def test_fallback_drops_old_callbacks_and_control(monkeypatch):
    services = GameServices(options=RunOptions("execute", "usb", frozenset({"battle"})))
    old = services._listener()
    callbacks = []
    monkeypatch.setattr(services, "_start_adb_screenshot_fallback", callbacks.append)
    monkeypatch.setitem(sys.modules, "scrcpy", None)
    monkeypatch.setenv("WZRY_FRAME_SOURCE", "auto")
    services._init_scrcpy()
    assert services.source == "adb" and services.gate.revoked
    sample = np.zeros((4, 12, 3), np.uint8)
    old(sample)
    assert services.hub.latest is None
    callbacks[-1](sample)
    assert services.hub.latest.generation == 2
    services.reconnect()
    callbacks[0](sample)
    assert services.hub.latest is None
    callbacks[-1](sample)
    assert services.hub.latest.generation > 2
    services.cleanup()


def test_mismatched_device_and_missing_stream(monkeypatch):
    from unittest.mock import Mock
    import wzry_ai.app.services as module

    monkeypatch.setattr(module, "init_emulator", lambda **kwargs: Mock(serial="other"))
    assert not GameServices("127.0.0.1:7555")._init_emulator()
    monkeypatch.setenv("WZRY_FRAME_SOURCE", "scrcpy")
    monkeypatch.setitem(sys.modules, "scrcpy", None)
    with pytest.raises(RuntimeError, match="scrcpy"):
        GameServices("usb")._init_scrcpy()


@pytest.mark.parametrize(
    "size,rotation,crop",
    [
        ((1280, 720), 0, None),
        ((1920, 1080), 0, None),
        ((2400, 1080), 0, (240, 0, 1920, 1080)),
        ((1080, 2400), 90, (0, 240, 1080, 1920)),
        ((720, 1280), 270, None),
        ((1920, 1080), 180, None),
    ],
)
def test_calibration_roundtrip(size, rotation, crop, tmp_path):
    cal = Layout(
        size, (2400, 1080), crop, rotation, raw=(1080, 2400), raw_rotation=90, minimap=(30, 0, 380, 390)
    )
    cal.save(tmp_path / "cal.json")
    assert cal.landscape and Layout.load(tmp_path / "cal.json").fingerprint == cal.fingerprint
    for point in [(0, 0), (1919, 1079), (1000.25, 82.8)]:
        assert cal.from_touch(cal.to_touch(point)) == pytest.approx(point)
        assert cal.to_screen(cal.to_video(point)) == pytest.approx(point)
        assert cal.from_raw(cal.to_raw(point)) == pytest.approx(point)
    assert cal.screen_to_map(cal.map_to_screen((10, 40))) == pytest.approx((10, 40))
    img = np.zeros((*size[::-1], 3), np.uint8)
    plane = cal.normalize(img)
    assert not plane.flags.writeable and plane.shape == (1080, 1920, 3)
    assert cal.crop_minimap(plane).shape == (380, 360, 3)
    with pytest.raises(ValueError):
        cal.normalize(img[1:])
