"""No device or model dependencies. Force slow work to overlap a transition."""

from dataclasses import replace
from threading import Event as Signal
from types import SimpleNamespace

import numpy as np
import pytest

from tests.test_vision_session import fake_detectors, layout
from wzry_ai.detection.event_sampler import EventSampler
from wzry_ai.detection.fusion import EventTimeline
from wzry_ai.detection.vision import Vision
from wzry_ai.runtime.contracts import Event, Observation
from wzry_ai.runtime.frame_hub import Frame
from wzry_ai.utils.thread_supervisor import ThreadSupervisor


def wait_for_result(sampler):
    with sampler.condition:
        assert sampler.condition.wait_for(lambda: sampler.completed is not None, timeout=2)
        return sampler.completed


def test_live_does_not_wait_for_event_inference():
    sup = ThreadSupervisor()
    entered, finish = Signal(), Signal()
    detectors = fake_detectors()
    orig = detectors["events"].predict

    def slow(**kwargs):
        entered.set()
        assert finish.wait(2)
        return orig(**kwargs)

    detectors["events"].predict = slow
    vision = Vision(detectors=detectors, events=True)
    sampler = vision.enable_live_events(sup)
    assert Vision(detectors=detectors, events=False).enable_live_events(sup) is None
    with pytest.raises(RuntimeError):
        vision.enable_live_events(sup)
    f = Frame(1, 1.0, np.zeros((1080, 1920, 3), np.uint8))
    sup.start_all()
    try:
        st = vision.observe(f, layout)
        assert st.minimap and not st.events and st.status["events"] == "skipped"
        assert entered.wait(2)
        st = vision.observe(replace(f, number=2, at=1.05), layout)
        assert st.minimap and st.bars and not st.events
        finish.set()
        assert wait_for_result(sampler).status == "ok"
        result = vision.observe(replace(f, number=3, at=1.125), layout)
        assert result.events and result.status["events"] == "ok"
        assert result.age_ms["events"] == 125 and result.timing_ms["events"] >= 0
        # A result is returned at most once.
        assert not vision.observe(replace(f, number=4, at=1.2), layout).events
    finally:
        finish.set()
        assert not sup.stop_all()


@pytest.mark.parametrize("transition", ["reconnect", "hero", "resume"])
def test_late_results_and_queued_images_do_not_cross_context(transition):
    sup = ThreadSupervisor()
    entered, finish = Signal(), Signal()
    calls = []

    def detector(image):
        assert not image.flags.writeable
        idx = int(image[0, 0, 0])
        calls.append(idx)
        if idx == 1:
            entered.set()
            assert finish.wait(2)
        return [Event("test-" + str(idx), 1.0)]

    sampler = EventSampler(sup, detector, 0.1)

    def feed(idx, gen=1, key="yao"):
        return sampler.sample(SimpleNamespace(generation=gen, at=idx / 5), np.full((3, 3, 3), idx), key)

    sup.start_all()
    try:
        feed(1)
        assert entered.wait(2)
        feed(2)
        feed(3)
        gen = 2 if transition == "reconnect" else 1
        key = "caiwenji" if transition == "hero" else "yao"
        if transition == "resume":
            sampler.invalidate(0.75)
            assert feed(3) == (None, "skipped")
        assert feed(4, gen, key) == (None, "skipped")
        finish.set()
        assert wait_for_result(sampler).at == 0.8
        assert calls == [1, 4]
        value, status = feed(5, gen, key)
        assert status == "ok" and value.events[0].name == "test-4"
    finally:
        finish.set()
        assert not sup.stop_all()


def test_sampler_expires_data_and_stops_after_failure_budget():
    sup = ThreadSupervisor()
    calls = []

    def detect(image):
        calls.append(1)
        if len(calls) > 1:
            raise OSError()
        return (Event("tower_attack", 1.0, "self"),)

    sampler = EventSampler(sup, detect, 0.1)

    def feed(when, generation=1):
        return sampler.sample(
            SimpleNamespace(at=when, generation=generation), np.zeros((2, 2, 3)), ("hero",)
        )

    sup.start_all()
    try:
        feed(1)
        wait_for_result(sampler)
        assert feed(2)[1] == "expired"
        for i in range(3):
            wait_for_result(sampler)
            assert feed(2.2 + 0.2 * i)[1] == ("error" if i < 2 else "unavailable")
        assert feed(7) == (None, "unavailable")
        assert len(calls) == 4
        assert feed(8, 2) == (None, "skipped")
        assert wait_for_result(sampler).status == "error"
    finally:
        assert not sup.stop_all()


def test_delayed_event_does_not_extend_tower_threat():
    timeline = EventTimeline()
    indicator = Event("tower_attack", 0.99, "self")
    timeline.update(Observation(7, 2.4, events=(indicator,), age_ms={"events": 400.0}))
    assert timeline.threat and timeline.active[0]["start"] == pytest.approx(2.0)
    timeline.update(Observation(8, 2.6))
    assert not timeline.threat
    assert not timeline.update(Observation(9, 3.9, events=(indicator,), age_ms={"events": 501.0}))
    assert not timeline.threat
