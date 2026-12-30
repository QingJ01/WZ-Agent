"""Both replay levels drive the real policy one observation at a time."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator

from wzry_ai.runtime.contracts import Intent, Observation, Receipt
from wzry_ai.runtime.layout import Layout
from .trace import Step, TraceWriter, read_trace
from .video import frames


@dataclass
class Preview:
    step: Step
    image: Any = None
    layout: Layout | None = None


class Player:
    """One call to advance processes one frame. Paused polls never advance time."""

    def __init__(self, source: Iterator[Preview], *, factory=None):
        self.factory = factory
        self.index = 0
        self.source = source
        self.current: Preview | None = None
        self.paused = True
        self.ended = False

    def advance(self, *, single=False):
        if self.ended or (self.paused and not single):
            return self.current
        try:
            self.current = next(self.source)
            self.index += 1
        except StopIteration:
            self.ended = self.paused = True
        return self.current

    def seek(self, index):
        """Reconstruct state from the start on backwards seeks, never skip cooldowns."""
        if index < 1:
            raise ValueError("帧序号从 1 开始")
        if index < self.index:
            if not self.factory:
                raise ValueError("回看需要可重新打开的输入")
            self.close()
            self.__init__(self.factory(), factory=self.factory)
        self.paused = True
        while self.index < index and not self.ended:
            self.advance(single=True)
        return self.current

    def close(self):
        self.paused = self.ended = True
        close = getattr(self.source, "close", None)
        if close:
            close()


def engine_for(source, layout=None, **overrides):
    from wzry_ai.battle.engine import Engine

    # Import only inert scalar options, never device, file or model paths from a trace.
    options = {}
    if Path(source).suffix.lower() == ".jsonl":
        header = next(read_trace(source))
        resources = header.get("resources", {})
        allowed = {"scale", "levels", "practice", "concurrent", "heroes", "react_to_events", "aim"}
        options = {k: v for k, v in resources.get("config", {}).items() if k in allowed}
        rally = resources.get("config", {}).get("rally")
        if rally is not None and "rally" not in overrides:
            from wzry_ai.resources.maps import NavigationMap

            nav = overrides["nav"] if "nav" in overrides else NavigationMap.load()
            if not nav or nav.version != resources.get("map"):
                raise ValueError("集合点与地图不匹配，请用 --map-dir 指定录制时的地图")
            options.update(nav=nav, rally=rally)
        if "map" in resources and not resources["map"]:
            options["nav"] = None
    elif layout:
        options["aim"] = layout.aim_radius > 0
        options["scale"] = (1920 / layout.view[0], 1080 / layout.view[1])
    options.update(overrides)
    return Engine(**options)


def replay(
    path,
    engine=None,
    *,
    layout: Layout | None = None,
    vision=None,
    events=False,
    max_frames=0,
    require_match=False,
) -> Iterator[Preview]:
    path = Path(path)
    engine = engine or engine_for(path, layout)
    if path.suffix.lower() == ".jsonl":
        data = read_trace(path)
        header = next(data)
        original = header.get("resources", {})
        if require_match and any(original.get(k) != v for k, v in engine.resources.items()):
            raise ValueError("轨迹和本次决策资源不一致")
        for i, row in enumerate(data):
            if max_frames and i >= max_frames:
                break
            obs = Observation.from_dict(row["observation"])
            decision = engine.step(obs)
            # Feedback from a recorded action may update cooldowns, never a speculative action.
            recorded = tuple(Receipt(**item) for item in row.get("receipts", ()))
            historical = row.get("recorded")
            if historical is None:
                historical = row["decision"]["accepted"]
            sent = tuple(Intent(**item) for item in historical)
            episode = row.get("recorded_episode")
            if episode is None:
                episode = row["decision"]["episode"]
            engine.feedback(obs, recorded, recorded=sent, recorded_episode=episode)
            yield Preview(
                Step(
                    obs,
                    decision,
                    recorded,
                    tuple(row.get("inputs", ())),
                    sent,
                    episode,
                    row.get("telemetry"),
                )
            )
        return

    if vision is None:
        from wzry_ai.detection.vision import Vision

        vision = Vision(events=events)
    for i, frame in enumerate(frames(path)):
        if max_frames and i >= max_frames:
            break
        if layout is None:
            layout = Layout(frame.size, frame.size)
        obs = vision.observe(frame, layout)
        decision = engine.step(obs)
        yield Preview(Step(obs, decision), frame.image, layout)


def run_replay(
    source,
    output,
    *,
    events=False,
    layout=None,
    engine=None,
    vision=None,
    max_frames=0,
    require_match=False,
    preview=None,
    progress=None,
    cancelled=None,
):
    from contextlib import ExitStack

    if preview:
        directory = Path(preview)
        if directory.exists() and (not directory.is_dir() or any(directory.iterdir())):
            raise FileExistsError("预览目录已存在内容，请指定新目录")
    if engine is None:
        engine = engine_for(source, layout)
    resources = dict(engine.resources)
    if Path(source).suffix.lower() == ".jsonl":
        header = next(read_trace(source))
        original = header.get("resources", {})
        resources["perception"] = original.get("perception", {})
        for name in ("synthetic", "redacted"):
            if original.get(name):
                resources[name] = True
        if "layout" in original:
            resources["layout"] = original["layout"]
        resources["origin_session"] = original.get("origin_session", header["session"])
        resources["recorded_mode"] = (
            original.get("recorded_mode", header["mode"])
            if header["mode"] == "replay"
            else header["mode"]
        )
        for key in ("frame_source", "clock_basis"):
            if key in original:
                resources[key] = original[key]
    else:
        if vision is None:
            from wzry_ai.detection.vision import Vision

            vision = Vision(events=events)
        resources["perception"] = vision.resources

    count = accepted = blocked = 0
    with ExitStack() as stack:
        stream = replay(
            source,
            engine,
            layout=layout,
            events=events,
            vision=vision,
            max_frames=max_frames,
            require_match=require_match,
        )
        stack.callback(stream.close)
        writer = None
        for frame in stream:
            if cancelled and cancelled():
                raise InterruptedError("回放已停止")
            if writer is None:
                if frame.layout:
                    resources["layout"] = frame.layout.fingerprint
                writer = stack.enter_context(TraceWriter(output, resources, mode="replay"))
            count += 1
            accepted += len(frame.step.decision.accepted)
            blocked += bool(frame.step.decision.blocked)
            writer.append(frame.step)
            if progress:
                progress(frame)
            if preview:
                save_preview(frame, Path(preview) / f"{count:06d}.jpg")
    return {
        "frames": count,
        "proposals_after_checks": accepted,
        "blocked": blocked,
        "device_writes": 0,
        "trace": str(output),
    }


def overlay(frame: Preview):
    """Return a display-only copy. Structured traces get a neutral reference plane."""
    import cv2
    import numpy as np
    from wzry_ai.runtime.layout import SCREEN

    obs, decision = frame.step.observation, frame.step.decision
    cal = frame.layout or Layout(SCREEN, SCREEN)
    display = (
        cal.normalize(frame.image).copy()
        if frame.image is not None
        else np.full((1080, 1920, 3), (39, 34, 29), np.uint8)
    )
    x, y, w, h = cal.minimap
    cv2.rectangle(display, (x, y), (x + w - 1, y + h - 1), (205, 195, 170), 2)

    def caption(point, text, color=(235, 235, 235), scale=0.65):
        x, y = map(int, point)
        point = max(2, min(x, 1690)), max(26, min(y, 1074))
        cv2.putText(display, text, point, cv2.FONT_HERSHEY_SIMPLEX, scale, (15, 15, 15), 4, cv2.LINE_AA)
        cv2.putText(display, text, point, cv2.FONT_HERSHEY_SIMPLEX, scale, color, 2, cv2.LINE_AA)

    colors = {"self": (105, 244, 130), "ally": (255, 183, 92), "enemy": (82, 90, 255)}
    for cue in obs.cues:
        if cue.state == "gone":
            continue
        cx, cy = map(round, cal.map_to_screen(cue.point))
        color = colors.get(cue.team, (90, 210, 225))
        if cue.state == "unknown":
            color = (140, 140, 190)
        if cue.radius:
            axes = (max(1, round(cue.radius * w / 360)), max(1, round(cue.radius * h / 380)))
            cv2.ellipse(display, (cx, cy), axes, 0, 0, 360, color, 1)
        cv2.circle(display, (cx, cy), 3, color, -1)
        if cue.kind != "minion":
            caption(
                (cx + 4, cy + 5), cue.kind + ("?" if cue.state == "unknown" else ""), color, 0.36
            )
    for obj in obs.minimap:
        x, y = map(round, cal.map_to_screen(obj.point))
        color = colors[obj.team]
        cv2.circle(display, (x, y), 11, color, 2)
        caption((x + 6, y - 10), obj.key or "?", color, 0.48)
    for bar in obs.bars:
        if len(bar.box) == 4:
            cv2.rectangle(display, tuple(bar.box[:2]), tuple(bar.box[2:]), colors[bar.team], 2)
        hp = "?" if bar.hp is None else f"{bar.hp:.0f}%"
        caption(bar.point, f"{bar.team} {hp}", colors[bar.team])
    for entity in decision.world.get("entities", []):
        if entity.get("screen"):
            x, y = entity["screen"]
            caption((x, y + 26), f"{entity['id']} {entity['key'] or '?'}", colors[entity["team"]])
    path = [cal.map_to_screen(p) for p in decision.world.get("path", [])]
    if len(path) > 1:
        cv2.polylines(display, [np.array(path, dtype=np.int32)], False, (25, 230, 245), 2)
    for e in obs.events:
        if len(e.box) == 4:
            cv2.rectangle(display, tuple(e.box[:2]), tuple(e.box[2:]), (60, 210, 255), 2)
            caption(e.box[:2], e.name)
    actions = ", ".join(i.action for i in decision.accepted) or "-"
    failures = ", ".join(reason for _, reason in decision.rejected) or decision.blocked
    lines = [
        f"#{obs.frame}   {obs.at:.2f}s   {decision.stage}   {decision.world.get('hero_key', '-')}",
        f"{decision.world.get('battle', '-')}    follow: {decision.world.get('follow') or '-'}    protect: {decision.world.get('protect') or '-'}",
        f"plan: {actions}",
        f"blocked: {failures or '-'}",
    ]
    for n, line in enumerate(lines):
        caption((425, 44 + 34 * n), line[:100], scale=0.76)
    return display


def save_preview(frame, path):
    import cv2

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    ok, data = cv2.imencode(".jpg", overlay(frame))
    if not ok:
        raise ValueError("预览编码失败")
    with path.open("xb") as handle:
        handle.write(data.tobytes())
