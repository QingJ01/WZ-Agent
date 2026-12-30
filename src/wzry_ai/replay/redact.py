"""Portable debugging clips from a strict allowlist and a fresh rule engine."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
import re

from wzry_ai.config.hero_profiles import HERO_KEYS
from wzry_ai.control.arbiter import UI_TARGETS
from wzry_ai.detection.attachment import parse_rider_marker
from wzry_ai.game_manager.practice_flow import ALL_STATES
from wzry_ai.resources.catalog import catalog
from wzry_ai.runtime.contracts import Interface, Observation
from .trace import read_trace, TraceWriter, Step

_ROLES = {"ui", "icons", "minimap", "health", "events", "arena"}
_STATUS = {"ok", "error", "skipped", "disabled", "unavailable", "expired"}
_SIGNAL = {
    "form",
    "q",
    "e",
    "r",
    "f",
    "active_item",
    "attack",
    "recover",
    "recall",
    "level_ult",
    "level_1",
    "level_2",
    "buy_item",
    "link",
    "stance",
    "shield",
}
_VALUE = {
    "ready",
    "cooldown",
    "casting",
    "attached",
    "deer",
    "normal",
    "ally",
    "enemy",
    "none",
    "gone",
    "unknown",
    "attack",
    "defense",
    "intact",
    "low",
    "cancelled",
    "finished",
}
_EVENTS = {"kill_hero", "kill_hero_assist", "kill_unit", "kill_unit_assist", "tower_attack"}


def _point(p):
    return len(p) == 2 and all(type(v) is int for v in p) and 0 <= p[0] < 1920 and 0 <= p[1] < 1080


def _box(box):
    return box if len(box) == 4 and _point(box[:2]) and _point(box[2:]) else ()


def redact(obs, number, generation, elapsed):
    def detection(d):
        return replace(d, key=d.key if d.key in catalog() else "", box=_box(d.box))

    ui = obs.ui
    clean = Interface(
        ui.state if ui.state in ALL_STATES else "unknown",
        ui.confidence,
        {k: p for k, p in ui.hits.items() if k in UI_TARGETS and _point(p)},
        ui.selected if ui.selected in HERO_KEYS else "",
        "manual_intervention" if ui.blocked else "",
        "passive_overlap" if ui.state == "unknown" and ui.source == "passive_overlap" else "redacted",
    )
    signals = {k: v for k, v in obs.signals.items() if k in _SIGNAL and v in _VALUE}
    if obs.signals.get("roster") == "verified":
        signals["roster"] = "verified"
        if obs.signals.get("camera") in ("centered", "escape", "disabled"):
            signals["camera"] = obs.signals["camera"]
            if signals["camera"] == "disabled" and obs.signals.get("passive") == "deer":
                signals["passive"] = "deer"
    if obs.signals.get("rider_host") in catalog():
        signals["rider_host"] = obs.signals["rider_host"]
    marker = parse_rider_marker(obs.signals.get("rider_marker"))
    if marker and marker[0] in catalog() and signals.get("roster") == "verified":
        name, (x, y) = marker
        signals["rider_marker"] = f"{name},{x},{y}"
    offer = obs.signals.get("offer_id")
    if isinstance(offer, str) and re.fullmatch("[0-9]{1,4}", offer):
        signals["offer_id"] = offer
    link = obs.signals.get("link_point")
    if (
        isinstance(link, str)
        and re.fullmatch(r"[0-9]{1,4},[0-9]{1,4}", link)
        and _point(tuple(map(int, link.split(","))))
    ):
        signals["link_point"] = link
    return Observation(
        number,
        elapsed,
        generation,
        "redacted",
        clean,
        tuple(detection(d) for d in obs.minimap if 0 <= d.x < 360 and 0 <= d.y < 380),
        tuple(detection(d) for d in obs.bars if 0 <= d.x < 1920 and 0 <= d.y < 1080),
        tuple(
            replace(
                e,
                box=_box(e.box),
                owner=e.owner if e.owner in {"self", "ally", "enemy"} else "unknown",
            )
            for e in obs.events
            if e.name in _EVENTS
        ),
        signals,
        {k: v if v in _STATUS else "error" for k, v in obs.status.items() if k in _ROLES},
        {k: min(v, 60000.0) for k, v in obs.age_ms.items() if k in _ROLES},
        cues=obs.cues,
        arena_map=obs.arena_map if re.fullmatch(r"[a-f0-9]{64}", obs.arena_map) else "",
    )


def export_clip(source, output, *, first=1, last=None):
    """1-based inclusive record numbers, no original clocks, metadata, text, actions or images."""
    from contextlib import ExitStack
    from wzry_ai.battle.engine import Engine

    if first < 1 or (last is not None and last < first) or Path(output).suffix.lower() != ".jsonl":
        raise ValueError("请指定从 1 开始的有效片段和新 JSONL 文件")
    stream = read_trace(source)
    header = next(stream)
    engine = Engine()
    resources = {
        **engine.resources,
        "redacted": True,
        "synthetic": bool(header["resources"].get("synthetic")),
    }
    count = gen = 0
    prev = None
    with ExitStack() as stack:
        stack.callback(stream.close)
        for i, row in enumerate(stream, 1):
            if i < first:
                continue
            if last is not None and i > last:
                break
            if not count:
                writer = stack.enter_context(TraceWriter(output, resources, mode="replay"))
            original = Observation.from_dict(row["observation"])
            if original.generation != prev:
                prev = original.generation
                gen += 1
                start = original.at
            count += 1
            obs = redact(original, count, gen, round(original.at - start, 6))
            writer.append(Step(obs, engine.step(obs)))
    if not count:
        raise ValueError("所选片段没有观测")
    return {"frames": count, "mode": "replay", "redacted": True, "device_writes": 0}
