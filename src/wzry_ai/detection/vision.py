"""Three role-specific predictors and HUD observations from one immutable frame."""

from __future__ import annotations

from collections import Counter
from dataclasses import replace
from hashlib import sha256
import logging
from math import dist
from time import perf_counter

import cv2
import numpy as np

from wzry_ai.config.base import YOLO_IOU
from wzry_ai.config.hero_profiles import PROFILES
from wzry_ai.config.heroes.state_configs import HERO_STATE_CONFIGS
from wzry_ai.config.keys import ACTION_KEYS
from wzry_ai.config.model_manifest import MODELS, load_detector, read_labels, verify_model
from wzry_ai.game_manager.interface import InterfaceReader
from wzry_ai.resources.catalog import TEAMS
from wzry_ai.runtime.contracts import Detection, Event, Interface, Observation
from wzry_ai.runtime.frame_hub import Frame
from wzry_ai.runtime.layout import Layout

logger = logging.getLogger(__name__)
CONDITIONS = {key: p.condition for key, p in PROFILES.items()}
SKILL_SIGNALS = {
    "q": "cast_q",
    "e": "cast_e",
    "r": "cast_r",
    "f": "cast_f",
    "active_item": "cast_active_item",
    "recover": "recover",
    "attack": "basic_attack",
    "recall": "recall",
}


def _icon(tile):
    if tile.size == 0 or tile.std() < 3:
        return "unknown"
    hsv = cv2.cvtColor(tile, cv2.COLOR_BGR2HSV)
    s, v = hsv[:, :, 1], hsv[:, :, 2]
    if np.mean((s > 80) & (v > 145)) > 0.38 and v.std() > 15:
        return "ready"
    if np.mean((s < 60) & (v < 125)) > 0.68 and 35 < v.mean() and v.std() > 14:
        return "cooldown"
    return "unknown"


def _upgrade(tile):
    if not tile.size:
        return "unknown"
    # A coloured plus is required, not just enough time since the last level.
    mask = cv2.inRange(cv2.cvtColor(tile, cv2.COLOR_BGR2HSV), (10, 65, 165), (40, 255, 255))
    y, x = mask.shape[0] // 2, mask.shape[1] // 2
    if mask[y - 2 : y + 2, :].mean() > 120 and mask[:, x - 2 : x + 2].mean() > 120 and mask.mean() < 120:
        return "ready"
    # A valid textured HUD patch is necessary before claiming a button disappeared.
    if mask.mean() < 2 and tile.std(axis=(0, 1)).max() > 25:
        return "gone"
    return "unknown"


def tether_target(frame, bars, *, dy=104):
    """A narrow, continuous line must lead to exactly one visible ally.

    Only used after observing the ally-link icon. Sample a family of parallel
    segments to reject uniform colour, floor markings and crossing effects.
    """
    me = [b for b in bars if b.team == "self" and b.confidence >= 0.9]
    if len(me) != 1:
        return None
    start = np.array(me[0].point) + (0, dy)
    options = []
    for bar in bars:
        if bar.team != "ally" or bar.confidence < 0.9 or bar.hp in (0, None):
            continue
        vec = np.array(bar.point) + (0, dy) - start
        length = float(np.linalg.norm(vec))
        if not 130 <= length <= 850:
            continue
        normal = np.array([-vec[1], vec[0]]) / length
        points = start + np.linspace(0.18, 0.82, 36)[:, None] * vec
        offsets = np.array([-18, -14, -5, -3, -1, 0, 1, 3, 5, 14, 18])
        sample = np.rint(points[:, None, :] + offsets[None, :, None] * normal).astype(int)
        if not ((sample >= 0).all() and (sample < frame.shape[1::-1]).all()):
            continue
        pixels = frame[sample[:, :, 1], sample[:, :, 0]]
        hsv = cv2.cvtColor(pixels, cv2.COLOR_BGR2HSV)
        h, s, v = hsv.transpose(2, 0, 1)
        strong = (s >= 115) & (v >= 160)
        center = strong[:, 2:-2]
        if center.any(axis=1).mean() < 0.85 or strong[:, [0, 1, -2, -1]].mean() > 0.32:
            continue
        # Require a stable hue, including wraparound at red.
        hue = h[:, 2:-2][center].astype(float)
        if abs(np.exp(2j * np.pi * hue / 180).mean()) < 0.92:
            continue
        options.append(bar)
    if len(options) == 1:
        bar = options[0]
        return f"{round(bar.x)},{round(bar.y)}"
    return None


def read_icons(frame, layout, key):
    taps = layout.taps
    signals = {}
    for name, action in SKILL_SIGNALS.items():
        x, y = taps[ACTION_KEYS[action]]
        signals[name] = _icon(frame[max(0, y - 25) : y + 25, max(0, x - 25) : x + 25])
    for action in ("level_1", "level_2", "level_ult"):
        x, y = taps[ACTION_KEYS[action]]
        signals[action] = _upgrade(frame[max(0, y - 14) : y + 14, max(0, x - 14) : x + 14])
    # A calibrated optional button patch must be matched before proposing a purchase.
    signals["buy_item"] = "unknown"
    if key not in CONDITIONS:
        return signals
    field, labels = CONDITIONS[key]
    cfg = next(iter(HERO_STATE_CONFIGS[PROFILES[key].display]["states"].values()))
    x, y, w, h = layout.state_roi or cfg["region"]
    if not layout.state_roi and any(k == ACTION_KEYS["cast_r"] for k, _, _ in layout.buttons):
        u, v = layout.taps[ACTION_KEYS["cast_r"]]
        x, y = u - w // 2, v - h // 2
    roi = frame[y : y + h, x : x + w]
    signals[field] = "unknown"
    if x < 0 or y < 0 or roi.shape[:2] != (h, w):
        return signals
    mean = roi.mean(axis=(0, 1))
    ranks = sorted((dist(mean, val["bgr"]), state) for state, val in cfg["colors"].items())
    if ranks[0][0] <= cfg["threshold"] and ranks[1][0] - ranks[0][0] > 6:
        signals[field] = labels[ranks[0][1]]
    return signals


def _boxes(detector, role, image, *, confidence=None):
    spec = MODELS[role]
    threshold = spec.threshold if confidence is None else confidence
    if not 0 < threshold <= 1:
        raise ValueError("检测阈值应大于 0 且不超过 1")
    target = image if image.shape[1::-1] == spec.input_size else cv2.resize(image, spec.input_size)
    results = detector.predict(
        source=target,
        conf=threshold,
        iou=YOLO_IOU,
        imgsz=384 if role == "minimap" else 640,
        verbose=False,
    )
    sx = image.shape[1] / target.shape[1]
    sy = image.shape[0] / target.shape[0]
    for result in results:
        if result.boxes is None:
            continue
        raw = result.boxes.data
        if hasattr(raw, "detach"):
            raw = raw.detach().cpu().numpy()
        for x, y, u, v, conf, idx in raw:
            if not np.isfinite([x, y, u, v, conf, idx]).all() or not threshold <= conf <= 1:
                continue
            if int(idx) != idx or not 0 <= idx < spec.count:
                raise ValueError(f"{role} 返回未登记类别")
            box = (
                max(0, round(float(x) * sx)),
                max(0, round(float(y) * sy)),
                min(image.shape[1], round(float(u) * sx)),
                min(image.shape[0], round(float(v) * sy)),
            )
            if box[0] < box[2] and box[1] < box[3]:
                yield int(idx), float(conf), box


def _extract(role, model, image, labels):
    if role == "health":
        from .model2_detector import green_health_bar, blue_health_bar, red_health_bar

        colors = (green_health_bar, blue_health_bar, red_health_bar)
    if role == "events":
        from .model3_detector import MODEL3_CLASSES
    for idx, conf, box in _boxes(model, role, image):
        x, y, u, v = box
        center = ((x + u) / 2, (y + v) / 2)
        if role == "minimap":
            key = labels[idx][0].rsplit("_", 1)[0]
            yield Detection(TEAMS[idx // 129], *center, key, confidence=conf, box=box)
        elif role == "health":
            hsv = cv2.cvtColor(image[y:v, x:u], cv2.COLOR_BGR2HSV)
            hp = colors[idx].calculate_health_percentage(hsv, u - x, missing=None)
            yield Detection(("self", "ally", "enemy")[idx], *center, hp=hp, confidence=conf, box=box)
        elif idx in MODEL3_CLASSES:
            # The class identifies the event, not its beneficiary or victim.
            yield Event(MODEL3_CLASSES[idx], conf, box=box)


class _RecallEvidence:
    """Never infer arrival from a disappearing cast bar or an elapsed timer."""

    def __init__(self):
        self.cast = None
        self.pending = None

    def update(self, frame, context, signals, hits):
        previous, self.pending = self.pending, None
        if not context:
            self.cast = None
            return
        if "recall_casting" in hits or signals.get("recall") == "casting":
            self.cast = (context, frame.at)
            signals["recall"] = "casting"
            return
        if self.cast and (self.cast[0] != context or not 0 < frame.at - self.cast[1] <= 10):
            self.cast = None
        results = hits & {"recall_finished", "recall_cancelled"}
        if not results:
            return
        signals["recall"] = "unknown"
        if not self.cast or len(results) != 1:
            return
        outcome = next(iter(results)).removeprefix("recall_")
        if (
            previous
            and previous[0] == outcome
            and frame.number > previous[1]
            and 0 < frame.at - previous[2] <= 0.5
        ):
            signals["recall"] = outcome
            self.cast = None
        else:
            self.pending = (outcome, frame.number, frame.at)


class Vision:
    def __init__(
        self,
        *,
        detectors=None,
        events=False,
        event_hz=3.0,
        ui_hz=4.0,
        icons=True,
        reader=None,
        icon_reader=read_icons,
        paths=None,
        button_templates=None,
        arena=None,
    ):
        if not 0 < event_hz <= 30 or not 0 < ui_hz <= 30:
            raise ValueError("检测频率应大于 0 且不超过 30 Hz")
        self.labels = read_labels()
        self.reader = reader or InterfaceReader()
        self.paths = paths or {}
        self.events = events
        self.sampler = None
        self.arena = arena
        self.recall_evidence = _RecallEvidence()
        self.icons = icons
        self.icon_reader = icon_reader
        self.button_templates = button_templates or {}
        if set(self.button_templates) - {
            "buy_item",
            "attack_stance",
            "defense_stance",
            "recall_casting",
        }:
            raise ValueError("未知 HUD 模板用途")
        self.injected = detectors is not None
        self.detectors = {} if detectors is None else dict(detectors)
        self.periods = {"events": 1 / event_hz, "ui": 1 / ui_hz}
        self.generation = None
        self.resources = {
            "templates": self.reader.fingerprint,
            "models": {},
            "events": events,
            "icons": icons,
            "event_hz": event_hz,
            "ui_hz": ui_hz,
            "thresholds": {k: m.threshold for k, m in MODELS.items() if k != "events" or events},
        }
        if self.arena:
            self.resources["arena"] = self.arena.summary()
        self.resources["hud_templates"] = {
            name: sha256(str(img.shape).encode() + img.tobytes()).hexdigest()
            for name, img in self.button_templates.items()
        }
        for role in self.resources["thresholds"]:
            try:
                signature = "injected" if self.injected else verify_model(role, self.paths.get(role))
            except (OSError, ValueError):
                if role != "events":
                    raise
                signature = "unavailable"
                logger.warning("事件权重无效，继续两路检测")
            self.resources["models"][role] = signature

    def enable_live_events(self, supervisor):
        """File replays keep synchronous detection on the virtual clock."""
        if not self.events or self.resources["models"].get("events") == "unavailable":
            return None
        if self.sampler is not None:
            raise RuntimeError("每个视觉实例仅能绑定一次实时会话")
        from .event_sampler import EventSampler

        self.sampler = EventSampler(
            supervisor, lambda image: self._detect("events", image), self.periods["events"]
        )
        self.resources["event_schedule"] = "latest_only"
        return self.sampler

    def _detect(self, role, image):
        if role not in self.detectors:
            if self.injected:
                raise ValueError(f"缺少注入的 {role} 检测器")
            self.detectors[role] = load_detector(role, self.paths.get(role))
        return tuple(_extract(role, self.detectors[role], image, self.labels))

    def observe(self, frame: Frame, layout: Layout):
        if self.generation != frame.generation:
            self.generation = frame.generation
            self.last = {}
            self.failures = Counter()
            self.reader.previous = "unknown"
            self.last_full = -1.0
            if self.arena and self.arena.portraits:
                self.arena.portraits.reset()
        if not layout.landscape:
            raise ValueError("请先校准画面方向")
        image = layout.normalize(frame.image)
        status, timing, age = {}, {}, {}

        def measure(role, fn, empty, enabled=True):
            if not enabled:
                status[role] = "disabled"
                return empty
            if self.failures[role] >= 3:
                status[role] = "unavailable"
                return empty
            if role in self.last and frame.at - self.last[role] < self.periods.get(role, 0) - 1e-7:
                status[role] = "skipped"
                age[role] = max(0.0, (frame.at - self.last[role]) * 1000)
                return empty
            start = perf_counter()
            self.last[role] = frame.at
            try:
                result = fn()
                self.failures[role] = 0
                status[role] = "ok"
                return result
            except Exception as exc:
                self.failures[role] += 1
                status[role] = "error"
                logger.warning("%s 观察失败 (%s) %s/3", role, type(exc).__name__, self.failures[role])
                if not self.injected:
                    self.detectors.pop(role, None)
                return empty
            finally:
                timing[role] = round((perf_counter() - start) * 1000, 3)

        def read_ui():
            # Keep blocker and settlement scans at the configured safety cadence.
            # Full lobby, matchmaking and selection scans are unnecessary in combat.
            if (
                isinstance(self.reader, InterfaceReader)
                and self.reader.previous == "in_game"
                and frame.at - self.last_full < 1.0
            ):
                return self.reader.observe(image, battle_only=True)
            self.last_full = frame.at
            return self.reader.observe(image)

        ui = measure("ui", read_ui, Interface())
        if status["ui"] != "skipped":
            self.last_ui = ui
        minimap = layout.crop_minimap(image)

        def read_map():
            baseline = self._detect("minimap", minimap)
            if self.arena and self.arena.portraits:
                return self.arena.portraits.observe(
                    minimap, image, self.last_ui if status["ui"] == "skipped" else ui, baseline
                )
            return baseline

        mini = measure("minimap", read_map, ())
        bars = measure("health", lambda: self._detect("health", image), ())
        selves = [d for d in mini if d.team == "self"]
        key = selves[0].key if len(selves) == 1 else ""
        if (
            key
            and (len(mini) >= 2 or any(b.team == "self" for b in bars))
            and status["ui"] in {"ok", "skipped"}
            and self.last_ui.state == "unknown"
            and not self.last_ui.blocked
            and age.get("ui", 0.0) <= 300
        ):
            ui = Interface("in_game", selves[0].confidence, source="modal")
            self.reader.previous = "in_game"
            status["ui"] = "ok"
            age["ui"] = 0.0
        elif status["ui"] == "skipped" and self.last_ui.blocked:
            ui = Interface(blocked=self.last_ui.blocked)

        def hud():
            signals = dict(self.icon_reader(image, layout, key))
            if key == "mingshiyin" and signals.get("link") == "ally":
                recipient = tether_target(image, bars, dy=layout.tether_dy)
                if recipient:
                    signals["link_point"] = recipient
            stances = []
            for name, template in self.button_templates.items():
                action = {
                    "attack_stance": "cast_e",
                    "defense_stance": "cast_e",
                    "recall_casting": "recall",
                }.get(name, name)
                x, y = layout.taps[ACTION_KEYS[action]]
                h, w = template.shape[:2]
                tile = image[max(0, y - h) : y + h, max(0, x - w) : x + w]
                if tile.shape[:2] != (h * 2, w * 2):
                    continue
                score = cv2.minMaxLoc(cv2.matchTemplate(tile, template, cv2.TM_CCOEFF_NORMED))[1]
                if name == "buy_item":
                    if score >= 0.95:
                        signals[action] = "ready"
                    elif score < 0.3 and tile.std(axis=(0, 1)).max() > 25:
                        signals[action] = "gone"
                elif score >= 0.95:
                    if name == "recall_casting":
                        signals["recall"] = "casting"
                    elif key == "mingshiyin":
                        stances.append(name.split("_")[0])
            if len(stances) == 1:
                signals["stance"] = stances[0]
            return signals

        signals = measure("icons", hud, {}, self.icons and ui.state == "in_game")
        if self.sampler is None:
            events = measure(
                "events",
                lambda: self._detect("events", image),
                (),
                self.events and self.resources["models"].get("events") != "unavailable",
            )
        else:
            context = (
                layout.fingerprint,
                ui.state if status["ui"] != "skipped" else self.last_ui.state,
                ui.blocked,
                key,
            )
            sample, status["events"] = self.sampler.sample(frame, image, context)
            events = ()
            if sample is not None:
                age["events"] = max(0.0, (frame.at - sample.at) * 1000.0)
                timing["events"] = sample.duration_ms
                if status["events"] == "ok":
                    events = sample.events
        cues = ()
        if self.arena:
            cues, hits = measure(
                "arena",
                lambda: self.arena.observe(minimap, image),
                ((), set()),
                ui.state == "in_game",
            )
            if "tower_self" in hits and status["events"] == "ok" and age.get("events", 0) <= 150:
                events = tuple(
                    replace(e, owner="self")
                    if e.name == "tower_attack" and e.confidence >= 0.95 and e.owner == "unknown"
                    else e
                    for e in events
                )
            if "shield_intact" in hits and key == "yao" and signals.get("form") == "attached":
                signals["shield"] = "intact"
            context = None
            if (
                key
                and selves[0].confidence >= 0.9
                and not ui.blocked
                and ui.confidence >= 0.8
                and all(
                    status[role] == "ok" for role in ("arena", "icons", "minimap", "health", "ui")
                )
            ):
                context = (frame.generation, layout.fingerprint, key)
            self.recall_evidence.update(frame, context, signals, hits)
        return Observation(
            frame.number,
            frame.at,
            frame.generation,
            layout.fingerprint,
            ui,
            mini,
            bars,
            events,
            signals,
            status,
            age,
            timing,
            cues,
            self.arena.map if self.arena else "",
        )
