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
from wzry_ai.config.model_manifest import (
    MODELS,
    load_detector,
    read_labels,
    verify_model,
)
from wzry_ai.game_manager.interface import InterfaceReader
from wzry_ai.resources.catalog import TEAMS
from wzry_ai.runtime.contracts import Detection, Event, Interface, Observation
from wzry_ai.runtime.frame_hub import Frame
from wzry_ai.runtime.layout import Layout
from .attachment import PHONE_CAMERA_WAIT, landing_recent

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
    if (
        mask[y - 2 : y + 2, :].mean() > 120
        and mask[:, x - 2 : x + 2].mean() > 120
        and mask.mean() < 120
    ):
        return "ready"
    # A valid textured HUD patch is necessary before claiming a button disappeared.
    if mask.mean() < 2 and tile.std(axis=(0, 1)).max() > 25:
        return "gone"
    return "unknown"


def _ring_upgrade(tile):
    """The calibrated phone HUD has a blue or recommended gold plus in a gold ring."""
    if tile.shape[:2] != (112, 96):
        return False
    hsv = cv2.cvtColor(tile, cv2.COLOR_BGR2HSV)
    gold = cv2.inRange(hsv, (10, 70, 155), (40, 255, 255))
    if cv2.countNonZero(gold) < 120:
        return False
    for color in (
        cv2.inRange(hsv, (90, 68, 130), (113, 255, 255)),
        cv2.inRange(hsv, (15, 70, 180), (38, 255, 255)),
    ):
        for x in range(42, 55, 3):
            for y in range(50, 63, 3):
                if color[y, x] == 0:
                    continue
                if (
                    color[y - 3 : y + 3, x - 14 : x + 14].mean() > 195
                    and color[y - 17 : y + 17, x - 3 : x + 3].mean() > 195
                    and color[y - 16 : y + 16, x - 14 : x + 14].mean() < 195
                    and (
                        cv2.countNonZero(gold[:, :20]) >= 25
                        and cv2.countNonZero(gold[:, -20:]) >= 25
                        or cv2.countNonZero(gold[:24]) >= 150
                        and cv2.countNonZero(gold[-24:]) >= 150
                    )
                ):
                    return True
    return False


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


def _skill_match(frame, taps, key, reference, *, contrast=30, tolerance=11):
    x, y = taps[key]
    tile = frame[y - 20 : y + 20, x - 20 : x + 20]
    return (
        tile.shape[:2] == (40, 40)
        and tile.std() > contrast
        and dist(tile.mean(axis=(0, 1)), reference) <= tolerance
    )


def _normal_pair(frame, taps, *, wounded=False):
    q = (190, 172, 78) if wounded else (200, 182, 74)
    return _skill_match(frame, taps, "q", q) and _skill_match(frame, taps, "e", (158, 152, 94))


def _ground_spell(frame, taps, signals):
    """One visible ground glyph while the other spell counts down."""
    if signals.get("q") == "cooldown":
        return _skill_match(frame, taps, "e", (158, 152, 94))
    if signals.get("e") == "cooldown":
        return _skill_match(frame, taps, "q", (200, 182, 74))
    return False


def _yao_skill_colors(frame, taps, ult_mean):
    """Extra evidence for the calibrated phone HUD when R alone is unreadable.

    Before level four the dim green R is the same in every normal-form
    frame. During takeoff Q and E change together before R settles. Never
    promote a dark or covered button to ready here.
    """
    def matches(key, reference):
        return _skill_match(frame, taps, key, reference)

    if (
        dist(ult_mean, (57, 58, 30)) <= 8
        or dist(ult_mean, (185, 190, 105)) <= 13
    ) and (
        matches("q", (200, 182, 74)) or matches("e", (158, 152, 94))
    ):
        return "normal"
    if _normal_pair(frame, taps):
        return "normal"
    if matches("q", (214, 168, 91)) and matches("e", (204, 172, 96)):
        return "attached"
    return "unknown"


def read_icons(frame, layout, key):
    taps = layout.taps
    signals = {}
    for name, action in SKILL_SIGNALS.items():
        x, y = taps[ACTION_KEYS[action]]
        signals[name] = _icon(frame[max(0, y - 25) : y + 25, max(0, x - 25) : x + 25])
    if key == "yao":
        from .phone import TrainingHUD, attack_icon

        if TrainingHUD.calibrated(layout):
            signals["attack"] = attack_icon(frame, taps)
    for action in ("level_1", "level_2", "level_ult"):
        x, y = taps[ACTION_KEYS[action]]
        signals[action] = _upgrade(frame[max(0, y - 14) : y + 14, max(0, x - 14) : x + 14])
        if any(k == ACTION_KEYS[action] for k, _, _ in layout.buttons) and _ring_upgrade(
            frame[max(0, y - 56) : y + 56, max(0, x - 48) : x + 48]
        ):
            signals[action] = "ready"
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
    elif key == "yao" and not layout.state_roi and {"q", "e", "r"} <= {
        name for name, _, _ in layout.buttons
    }:
        signals[field] = _yao_skill_colors(frame, taps, mean)
        # Secondary form evidence must never authorize an ultimate.
        calibrated_r = (
            signals[field] == "normal" and dist(mean, (185, 190, 105)) <= 13
            and roi.std() > 30 and signals["r"] == "ready"
        )
        if signals[field] != "unknown" and not calibrated_r:
            signals["r"] = "unknown"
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
            yield Detection(
                ("self", "ally", "enemy")[idx], *center, hp=hp, confidence=conf, box=box
            )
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
        training_hud=None,
    ):
        if not 0 < event_hz <= 30 or not 0 < ui_hz <= 30:
            raise ValueError("检测频率应大于 0 且不超过 30 Hz")
        self.labels = read_labels()
        self.reader = reader or InterfaceReader()
        self.paths = paths or {}
        self.events = events
        self.sampler = None
        self.arena = arena
        self.training_hud = training_hud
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
        if training_hud:
            self.resources["practice_allies"] = training_hud.hashes
        self.resources["hud_templates"] = {
            name: sha256(str(img.shape).encode() + img.tobytes()).hexdigest()
            for name, img in self.button_templates.items()
        }
        for role in self.resources["thresholds"]:
            try:
                signature = (
                    "injected" if self.injected else verify_model(role, self.paths.get(role))
                )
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
            supervisor,
            lambda image: self._detect("events", image),
            self.periods["events"],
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
            self.last_rider = None
            self.last_camera = None
            self.passive_at = None
            self.last_attached = None
            self.mount_flash = None
            self.disabled_at = None
            self.landing_passive_at = None
            self.last_center = None
            self.shield_bar_at = None
            if self.training_hud:
                self.training_hud.reset()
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
                # Keep critical channels fail-closed, but probe for recovery on a live stream.
                if role == "events" or frame.at - self.last[role] < 1.0:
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
                logger.warning(
                    "%s 观察失败 (%s) 连续 %s 次",
                    role,
                    type(exc).__name__,
                    self.failures[role],
                )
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
        bars = measure("health", lambda: self._detect("health", image), ())
        training = self.training_hud
        if training and (
            not training.calibrated(layout)
            or self.last_ui.blocked or self.last_ui.state not in {"unknown", "in_game"}
            or status["ui"] not in {"ok", "skipped"} or age.get("ui", 0) > 300
            or status["health"] != "ok"
        ):
            training.reset()
            training = None

        def read_map():
            baseline = self._detect("minimap", minimap)
            if self.arena and self.arena.portraits:
                baseline = self.arena.portraits.observe(
                    minimap,
                    image,
                    self.last_ui if status["ui"] == "skipped" else ui,
                    baseline,
                )
            if training:
                return training.locate(minimap, baseline, bars, frame.at)
            return baseline

        mini = measure("minimap", read_map, ())
        selves = [d for d in mini if d.team == "self"]
        key = selves[0].key if len(selves) == 1 else ""
        from wzry_ai.movement.camera import CAMERA_WINDOW, centered_player, escape_recent

        recent_portrait = (
            self.last_camera is not None
            and self.last_camera[0] == layout.fingerprint
            and escape_recent(frame.at, self.last_camera[1], self.passive_at)
        )
        landing = (
            self.last_attached is not None and self.last_attached[0] == layout.fingerprint
            and landing_recent(frame.at, self.last_attached[1], self.disabled_at, self.landing_passive_at)
        )
        local_view = (
            training is not None and (recent_portrait or landing)
            and not selves and status["minimap"] == status["ui"] == "ok"
        )
        camera = local_view and centered_player(bars)
        # The health bar disappears during the passive transformation. Only
        # the two distinct live glyphs can explain a longer gap. Neither a
        # flicker nor this transition can supply a target or a movement.
        deer_pair = (
            (local_view or training and (recent_portrait or landing) and len(selves) == 1 and key != "yao")
            and not any(b.team == "self" for b in bars)
            and _skill_match(image, layout.taps, "q", (202, 188, 150))
            and (
                _skill_match(image, layout.taps, "e", (156, 155, 105))
                or _skill_match(image, layout.taps, "e", (48, 47, 31), contrast=17, tolerance=6)
                and _skill_match(image, layout.taps, "r", (59, 57, 47), contrast=13, tolerance=6)
            )
        )
        transition = (
            local_view and not camera and bool(mini or bars)
            and not any(b.team == "self" and not b.hp for b in bars)
            and (
                self.last_center is not None and 0 < frame.at - self.last_center <= .65
                or deer_pair
            )
        )
        # Keep reading Yao's form patch on a short portrait overlap. Never
        # insert a self detection; the episode and writer validate the rider independently.
        recent_yao = (
            self.last_rider is not None
            and self.last_rider[0] == layout.fingerprint
            and 0 < frame.at - self.last_rider[1] <= (PHONE_CAMERA_WAIT if training else 1.2)
            and status["ui"] in {"ok", "skipped"}
            and not self.last_ui.blocked
            and self.last_ui.state in {"unknown", "in_game"}
            and age.get("ui", 0.0) <= 300
        )
        stacked = (
            recent_yao and training is not None and len(selves) == 1
            and status["minimap"] == "ok"
            and (
                training.stacked_portrait(minimap, selves[0], mini)
                or training.host and selves[0].key != "yao"
                and training.unringed(minimap, selves[0])
                and not any(b.team == "self" for b in bars)
            )
        )
        # A jungle countdown can look like a second self for a single
        # takeoff frame. Retain both boxes and the original deadline.
        # Never choose between them or send an action on this frame.
        conflict = (
            recent_yao and training is not None and len(selves) == 2
            and status["minimap"] == status["health"] == "ok"
            and any(m.key == "yao" and m.confidence >= .9 for m in selves)
            and any(m.key != "yao" and training.unringed(minimap, m) for m in selves)
            and any(b.team == "self" and b.confidence >= .9 and b.hp for b in bars)
        )
        # Map pings, including green ones, can look like a new player.
        # Check the live mount icon and centred host bar independently.
        # This can only suppress a frame, never infer a hero or renew a ride.
        check_flash = (
            recent_yao and training is not None and landing
            and len(selves) == 1 and key != "yao"
            and (
                frame.at - self.last_attached[1] <= .25
                or frame.at - self.last_attached[1] <= .65
                and self.mount_flash is not None
                and 0 < frame.at - self.mount_flash[0] <= .2
                and self.mount_flash[1] == key and dist(self.mount_flash[2], selves[0].point) <= 5
                and selves[0].confidence < .9 and training.unringed(minimap, selves[0])
                and any(b.team == "ally" and b.confidence >= .92 and b.hp
                        and dist(b.point, (969, 586)) <= 12 for b in bars)
            )
            and status["minimap"] == status["health"] == "ok"
            and not any(b.team == "self" for b in bars)
            and (
                sum(b.team == "ally" and dist(b.point, (969, 586)) <= 48 for b in bars) == 1
                and any(b.team == "ally" and b.hp and b.confidence >= .9
                        and dist(b.point, (969, 586)) <= (48 if selves[0].confidence < .9 else 20)
                        for b in bars)
                # A green map ping can coincide with the host bar dropping
                # out. Even then require a visible teammate and the live R
                # patch below. Abstain, leaving both clocks untouched.
                or training.green_ping(minimap, selves[0])
                and any(m.team == "ally" and m.confidence >= .9 and m.key in training.refs
                        for m in mini)
            )
        )
        if (
            recent_yao and training and len(selves) == 1 and key != "yao"
            and selves[0].confidence < .9 and selves[0].x < 20
            and any(
                b.team == "self" and b.hp is None and a.team == "ally" and a.hp
                and a.confidence >= .9 and dist(b.point, a.point) < 5
                for a in bars for b in bars
            )
        ):
            conflict = True
        # A named antler pair can keep the icon reader running on a pan.
        # RiderTrack still requires a current bar and position to use a skill.
        nearby_bar = any(
            b.team == "ally" and b.confidence >= .9 and b.hp not in (None, 0)
            and (
                dist(b.point, (960, 475)) <= 140
                or training is not None and dist(b.point, (969, 586)) <= 105
            )
            for b in bars
        )
        # Low blue health under a gold shield can disappear from the box
        # detector. Never replace a competing box or infer a host name.
        measured = None
        if (
            training and recent_yao and not selves and status["minimap"] == "ok"
            and (training.host or landing) and not any(
                b.team == "self" or dist(b.point, (968, 586)) < 95 for b in bars
            )
        ):
            from .phone import shielded_bar

            measured = shielded_bar(image)
        shield_pair = (
            measured is not None and self.shield_bar_at is not None
            and 0 < frame.at - self.shield_bar_at <= .25
        )
        hint = (
            recent_yao and not selves
            and self.icons
            and status["minimap"] == status["health"] == "ok"
            and (
                any(m.team == "ally" and m.confidence >= 0.9 for m in mini)
                or training is not None and any(
                    b.team == "ally" and b.confidence >= .9 and b.hp not in (None, 0)
                    and dist(b.point, (969, 586)) <= 47 for b in bars
                )
            )
            and not any(b.team == "self" and b.confidence >= 0.9 for b in bars)
            and (
                nearby_bar or shield_pair or training is not None and bool(training.host)
                or training is not None and landing and frame.at - self.last_attached[1] <= .3
            )
        )
        if (
            (
                key
                and (
                    len(mini) >= 2
                    or any(b.team == "self" for b in bars)
                    or key == "yao"
                    and any(b.team == "ally" for b in bars)
                )
            )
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
            read_yao = hint or stacked or camera or transition or check_flash
            signals = dict(self.icon_reader(image, layout, "yao" if read_yao else key))
            if training and (key == "yao" or hint or camera or transition):
                from .phone import cooldown_digit, disabled_buttons, recall_bar

                if (key == "yao" or camera) and signals.get("form") in {"normal","unknown"} and recall_bar(image):
                    signals["recall"] = "casting"
                for button in (("q", "e", "r") if landing and camera else ("q", "e")):
                    x, y = layout.taps[ACTION_KEYS[SKILL_SIGNALS[button]]]
                    if cooldown_digit(image[y - 25:y + 25, x - 25:x + 25]):
                        signals[button] = "cooldown"
                if (
                    key == "yao" and selves[0].confidence >= .9 and centered_player(bars)
                    and not stacked and not transition and signals.get("form") == "unknown"
                    and "ready" in (signals.get("q"), signals.get("e"))
                    and _ground_spell(image, layout.taps, signals)
                ):
                    # After a shield break the R countdown obscures its form
                    # patch. Require both countdowns and the player's own
                    # portrait. Never infer readiness or skip the cast delay.
                    x, y = layout.taps["r"]
                    if cooldown_digit(image[y - 25:y + 25, x - 25:x + 25]):
                        signals.update(form="normal", r="cooldown")
                if transition and signals.get("form") in {"normal", "unknown"} and (
                    _normal_pair(image, layout.taps)
                    or self.last_center is not None and 0 < frame.at - self.last_center <= .3
                    and _normal_pair(image, layout.taps, wounded=True)
                    and (
                        _skill_match(image, layout.taps, "r", (57, 58, 30), contrast=16, tolerance=6)
                        or _skill_match(image, layout.taps, "r", (185, 190, 105))
                    )
                    and any(b.team == "enemy" and b.hp and b.confidence >= .9 for b in bars)
                    or signals.get("q") == signals.get("e") == "cooldown"
                    or disabled_buttons(image, layout.taps)
                    or deer_pair
                ):
                    signals["camera"] = "disabled"
                elif camera and signals.get("form") == "unknown":
                    x, y = layout.taps["r"]
                    if disabled_buttons(image, layout.taps) or (
                        self.last_center is not None and 0 < frame.at - self.last_center <= .25
                        and signals.get("q") == signals.get("e") == "unknown"
                        and _skill_match(image, layout.taps, "e", (158, 152, 94))
                        and cooldown_digit(image[y - 25:y + 25, x - 25:x + 25])
                    ):
                        signals["camera"] = "disabled"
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

        signals = measure(
            "icons", hud, {},
            self.icons and (ui.state == "in_game" or hint or camera or transition or check_flash),
        )
        crossing = (
            training is not None and recent_portrait
            and len(selves) == 1 and key != "yao"
            and (centered_player(bars) or deer_pair and selves[0].confidence < .9)
            and dist(selves[0].point, self.last_camera[2]) <= 14
            and (
                frame.at - self.last_camera[1] <= .45 and selves[0].confidence < .9
                and any(m.team == "ally" and m.key in training.refs and m.confidence >= .9
                        and dist(m.point, selves[0].point) <= 14 for m in mini)
                or training.contested(minimap, selves[0])
                and any(b.team == "enemy" and b.confidence >= .9 and b.hp for b in bars)
                or _normal_pair(image, layout.taps)
                and training.contested(minimap, selves[0], include_allies=True)
            )
        )
        # During an overlap the detector can also label a distant, unreadable
        # bar as self. Ignore it ONLY for deciding to abstain. Never remove
        # that detection or relax centered_player for movement or targeting.
        stray = (
            training and recent_portrait and self.last_center is not None
            and 0 < frame.at - self.last_center <= .45
            and len(selves) == 1 and key != "yao" and selves[0].confidence < .9
            and dist(selves[0].point, self.last_camera[2]) > 80
            and training.unringed(minimap, selves[0])
            and status["minimap"] == status["health"] == "ok"
            and not ui.blocked
            and (
                centered_player(bars) and frame.at - self.last_center <= .24
                and any(b.team == "self" and b.hp is not None and b.hp < 30 for b in bars)
                and any(b.team == "enemy" and b.hp and b.confidence >= .9 for b in bars)
                and _skill_match(image, layout.taps, "r", (185, 190, 105))
                or frame.at - self.last_camera[1] <= .45 and _normal_pair(image, layout.taps)
                and centered_player([
                    b for b in bars if b.team == "self"
                    and (b.hp is not None or dist(b.point, (969, 406)) <= 400)
                ])
            )
        )
        # An enemy covering the green rim can be labelled as the player
        # even at high confidence. Only wait through a witnessed passive,
        # with both live glyphs and opposing bars. Keep the original clocks.
        passive_overlap = (
            training and landing and deer_pair and self.landing_passive_at is not None
            and 0 < frame.at - self.landing_passive_at <= .45
            and len(selves) == 1 and key != "yao" and not ui.blocked
            and status["minimap"] == status["health"] == status["ui"] == "ok"
            and sum(b.team == "enemy" and b.confidence >= .9 and bool(b.hp) for b in bars) >= 2
            and training.contested(minimap, selves[0], passive=True)
        )
        landing_ping = passive_overlap or (
            training and landing and len(selves) == 1 and key != "yao"
            and selves[0].confidence < .9
            and status["minimap"] == status["health"] == "ok"
            and not ui.blocked
            and (
                training.green_ping(minimap, selves[0]) and deer_pair
                or centered_player(bars) and self.last_center is not None
                and 0 < frame.at - self.last_center <= .25 and _normal_pair(image, layout.taps)
                and (
                    training.green_ping(minimap, selves[0])
                    or training.contested(minimap, selves[0])
                    and any(b.team == "enemy" and b.hp and b.confidence >= .9 for b in bars)
                )
            )
        )
        # A teammate can be reported twice, once under their own blue
        # portrait and once as a second self. Preserve the old camera
        # deadline through that overlap, never act on either conflicting box.
        paired = (
            conflict and recent_portrait and len(selves) == 2
            and frame.at - self.last_camera[1] <= .45 and centered_player(bars)
            and any(
                m.key == "yao" and m.confidence >= .9
                and dist(m.point, self.last_camera[2]) <= 12 for m in selves
            )
            and any(
                m.key in training.refs and a.team == "ally" and a.key == m.key
                and a.confidence >= .9 and dist(m.point, a.point) < 5
                and dist(m.point, self.last_camera[2]) <= 18
                for m in selves for a in mini
            )
        )
        if crossing or stray or landing_ping or paired:
            # A crossing or a weak, distant box without a green ring can
            # interrupt an escape. Abstain and keep both original deadlines.
            ui = Interface(source="passive_overlap") if passive_overlap else Interface()
            signals = {}
        elif (
            not training or ui.blocked or signals.get("form") in {"attached", "deer"}
            or selves and key != "yao" or any(b.team == "self" and b.hp == 0 for b in bars)
        ):
            self.last_camera = None
        elif (
            key == "yao" and selves[0].confidence >= .9 and ui.state == "in_game"
            and centered_player(bars) and signals.get("form") in {"normal", "unknown"}
        ):
            self.last_camera = layout.fingerprint, frame.at, selves[0].point
        elif camera and (
            signals.get("form") == "unknown" and signals.get("q") == signals.get("e") == "ready"
            and any(b.team == "self" and b.hp < 30 for b in bars)
            and _normal_pair(image, layout.taps, wounded=True)
        ):
            signals["camera"] = "escape"
        elif (
            camera and signals.get("camera") != "disabled"
            and signals.get("form") in {"normal", "unknown"}
            and any(signals.get(k) in {"ready", "cooldown"} for k in ("q", "e"))
        ):
            if recent_portrait and frame.at - self.last_camera[1] <= CAMERA_WINDOW:
                signals["camera"] = "centered"
            elif (
                landing and signals.get("form") == "unknown"
                and (
                    _ground_spell(image, layout.taps, signals)
                    or all(signals.get(k) == "cooldown" for k in ("q", "e", "r"))
                )
            ):
                # An interrupted combo can leave all three spells counting
                # down. This witness permits escape only, never a cast.
                signals["camera"] = "escape"
            elif (
                recent_portrait and signals.get("form") == "unknown"
                and "cooldown" in (signals.get("q"), signals.get("e"))
                and _skill_match(image, layout.taps, "r", (57, 58, 30), contrast=16, tolerance=6)
                and any(b.team == "enemy" and b.hp and b.confidence >= .9 for b in bars)
            ):
                # Before level four the dark R patch plus a live countdown
                # is a retreat witness only. Neither button is made ready.
                signals["camera"] = "escape"
            elif (
                signals.get("form") == "normal"
                and (
                    _normal_pair(image, layout.taps)
                    or recent_portrait and self.passive_at is not None
                    and 0 < frame.at - self.passive_at <= 5
                    and _skill_match(image, layout.taps, "r", (57, 58, 30), contrast=16, tolerance=6)
                    and (
                        _normal_pair(image, layout.taps, wounded=True)
                        or _skill_match(image, layout.taps, "q", (200, 182, 74))
                        and _skill_match(image, layout.taps, "e", (48, 46, 28), contrast=14, tolerance=6)
                    )
                    or landing and signals.get("r") == "ready"
                    and any(b.team == "self" and b.hp and b.hp < 30 for b in bars)
                    and _normal_pair(image, layout.taps, wounded=True)
                    and _skill_match(image, layout.taps, "r", (185, 190, 105))
                    or signals.get("r") == "ready" and (
                        signals.get("q") == signals.get("e") == "cooldown"
                        or "cooldown" in (signals.get("q"), signals.get("e"))
                        and any(b.team == "self" and b.hp < 30 for b in bars)
                        and any(b.team == "enemy" and b.hp and b.confidence >= .9 for b in bars)
                        and _skill_match(image, layout.taps, "r", (185, 190, 105))
                    )
                )
            ):
                signals["camera"] = "escape"
        if ui.state == "unknown" and not ui.blocked and signals.get("camera") and local_view:
            ui = Interface("in_game", .92, source="modal")
            self.reader.previous = "in_game"
        if not self.last_camera or self.last_camera[1] == frame.at:
            self.passive_at = None
        if local_view and deer_pair and signals.get("camera") == "disabled" and not ui.blocked:
            if recent_portrait:
                self.passive_at = frame.at
            signals["passive"] = "deer"
        if not (self.last_camera or landing):
            self.last_center = None
        elif (self.last_camera and self.last_camera[1] == frame.at) or (
            camera and signals.get("camera") in {"centered", "escape"}
        ):
            self.last_center = frame.at
        # Keep the raw conflicting box in the trace. Never authorize a
        # touch or renew an identity on the takeoff animation itself.
        flash = check_flash and signals.get("form") == "attached"
        self.mount_flash = (frame.at, key, selves[0].point) if flash else None
        if (conflict or flash) and not ui.blocked:
            ui = Interface()
            signals = {}
        elif stacked and ui.state == "in_game" and not ui.blocked:
            if signals.get("form") == "attached":
                ui = Interface()
            else:
                signals = {}
        self.shield_bar_at = (
            frame.at if measured is not None and hint and signals.get("form") == "attached"
            and not ui.blocked else None
        )
        if training and signals and not ui.blocked:
            signals["roster"] = "verified"
            if hint and signals.get("form") == "attached":
                if shield_pair:
                    bars = (*bars, measured)
                marker = training.rider_marker(minimap, mini, frame.at)
                if marker:
                    signals["rider_marker"] = marker
            else:
                training.antler_track = None
            if training.host and signals.get("form") == "attached" and (hint or key == "yao"):
                signals["rider_host"] = training.host
            if (
                key == "yao" and selves[0].confidence >= .9 and ui.state == "in_game"
                and signals.get("form") == "normal" and "buy_item" not in self.button_templates
                and len([b for b in bars if b.team == "self"]) == 1
                and any(b.team == "self" and b.confidence >= .9 and b.hp not in (None,0) for b in bars)
            ):
                training.shop(image, frame.at, signals)
        if hint and signals.get("form") == "attached" and ui.state == "unknown":
            # Require positive HUD evidence on this very frame before
            # classifying a missing-portrait frame as in-game.
            ui = Interface("in_game", 0.9, source="modal")
            self.reader.previous = "in_game"
            status["ui"] = "ok"
            age["ui"] = 0.0
        if not training or ui.blocked or (selves and not (flash or landing_ping)) or signals.get("form") == "deer" or any(
            b.team == "self" and b.hp == 0 for b in bars
        ):
            self.last_attached = None
            self.disabled_at = None
            self.landing_passive_at = None
        elif hint and signals.get("form") == "attached" and ui.state == "in_game":
            self.last_attached = layout.fingerprint, frame.at
            self.disabled_at = None
            self.landing_passive_at = None
        elif landing and signals.get("camera") == "disabled" and ui.state == "in_game":
            self.disabled_at = frame.at
            if signals.get("passive") == "deer":
                self.landing_passive_at = frame.at
        if (
            ui.state == "in_game"
            and not ui.blocked
            and (
                (key == "yao" and selves[0].confidence >= 0.9)
                or (hint and signals.get("form") == "attached")
            )
        ):
            self.last_rider = (layout.fingerprint, frame.at)
        elif (
            not recent_yao or signals.get("form") == "deer"
            or selves and not (
                crossing or conflict or flash or training and key == "yao" and selves[0].confidence >= .8
                or stacked and signals.get("form") == "attached"
            )
        ):
            # During takeoff R can still show the previous normal icon. It
            # neither refreshes the camera deadline nor authorizes a command.
            self.last_rider = None
        if ui.state != "in_game":
            signals = {}
        if (
            training and ui.state == "unknown" and not ui.blocked and not mini and not bars
            and status["minimap"] == "ok"
        ):
            from .phone import respawn_overlay

            # A spectator screen can keep the session waiting, never grant input.
            if respawn_overlay(image):
                ui = Interface(source="respawn")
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
            shields = hits & {"shield_intact", "shield_low"}
            if shields and key == "yao" and signals.get("form") == "attached":
                signals["shield"] = (
                    next(iter(shields)).removeprefix("shield_") if len(shields) == 1 else "unknown"
                )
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
