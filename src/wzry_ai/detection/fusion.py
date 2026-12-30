"""A session-local tracker. History assists association, never supplies current HP."""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, replace
from math import dist, hypot

from wzry_ai.config.base import MINIMAP_SCALE_X, MINIMAP_SCALE_Y
from wzry_ai.runtime.contracts import Observation
from wzry_ai.runtime.layout import MINIMAP, SCREEN


@dataclass(frozen=True)
class Entity:
    id: str
    key: str
    team: str
    map: tuple[float, float] | None
    screen: tuple[float, float] | None
    hp: float | None
    confidence: float
    source: str
    association: float | None = None


def _valid(objects, plane, threshold):
    return [
        d for d in objects if d.confidence >= threshold and 0 <= d.x < plane[0] and 0 <= d.y < plane[1]
    ]


def _distinct(objects, radius, *, bars=False):
    """Suppress repeated detections only within a team and identity.

    An overlapping pair of different portraits remains ambiguous. If two nearly
    identical bars disagree about health, keep a single unknown measurement.
    Self candidates are left for the strict identity check.
    """
    result = []
    for d in sorted(objects, key=lambda obj: -obj.confidence):
        duplicate = next(
            (
                i
                for i, item in enumerate(result)
                if d.team != "self"
                and item.team == d.team
                and item.key == d.key
                and dist(d.point, item.point) <= radius
            ),
            None,
        )
        if duplicate is None:
            result.append(d)
        elif bars:
            best = result[duplicate]
            if best.hp is None or d.hp is None or abs(d.hp - best.hp) > 5:
                result[duplicate] = replace(best, hp=None)
    return result


def _unique_self(objects):
    options = [d for d in objects if d.team == "self"]
    return options[0] if len(options) == 1 else None


def _assign(costs, gap):
    """Accept only mutually unambiguous pairs, including ties on the second axis."""
    rows, columns = defaultdict(list), defaultdict(list)
    for score, i, j in sorted(costs):
        rows[i].append((score, j))
        columns[j].append((score, i))

    def clear(row):
        return len(row) == 1 or row[1][0] - row[0][0] >= gap

    return {
        i: (j, score)
        for i, choices in rows.items()
        for score, j in choices[:1]
        if clear(choices) and clear(columns[j]) and columns[j][0][1] == i
    }


def project_from_host(entities, host, scale):
    """Associate opponents in the current frame from an independently located host."""
    costs = []
    for i, icon in enumerate(entities):
        if (
            icon.team != "enemy"
            or not icon.map
            or icon.screen
            or not icon.key
            or icon.confidence < 0.9
        ):
            continue
        expected = tuple(
            p + (q - r) * s for p, q, r, s in zip(host.screen, icon.map, host.map, scale)
        )
        for j, bar in enumerate(entities):
            if bar.team != "enemy" or bar.map or not bar.screen or bar.confidence < 0.9:
                continue
            if bar.key and bar.key != icon.key:
                continue
            error = dist(expected, bar.screen)
            if error <= 75:
                costs.append((error, i, j))
    # A second candidate on either axis can veto a match. Never use past HP
    # or a predicted position by itself to grant a target.
    paired = _assign(costs, 36.0)
    used = set()
    result = list(entities)
    for i, (j, error) in paired.items():
        icon, bar = entities[i], entities[j]
        result[i] = replace(
            icon,
            screen=bar.screen,
            hp=bar.hp,
            source="both",
            confidence=min(icon.confidence, bar.confidence),
            association=round(1 - error / 150, 3),
        )
        used.add(j)
    return [e for j, e in enumerate(result) if j not in used]


class Tracker:
    def __init__(self, *, ttl=1.0, scale=(MINIMAP_SCALE_X, MINIMAP_SCALE_Y)):
        self.scale = scale
        self.ttl = ttl
        self.last = None
        self.serial = 0
        self.previous: dict[str, tuple[float, Entity]] = {}
        self.metrics = Counter()

    def _id(self, team):
        self.serial += 1
        return f"{team[0]}{self.serial}"

    def update(self, obs: Observation) -> tuple[Entity, ...]:
        if self.last:
            g, n, t = self.last
            if obs.generation < g or (obs.generation == g and (obs.frame <= n or obs.at < t)):
                raise ValueError("跟踪观测乱序")
            if obs.generation != g:
                self.previous.clear()
        self.last = (obs.generation, obs.frame, obs.at)
        self.previous = {
            tid: (at, e) for tid, (at, e) in self.previous.items() if obs.at - at <= self.ttl
        }
        maps = _valid(obs.minimap, MINIMAP, 0.8) if obs.fresh("minimap") else []
        bars = _valid(obs.bars, SCREEN, 0.9) if obs.fresh("health") else []
        count = len(maps) + len(bars)
        maps = _distinct(maps, 3.0)
        bars = _distinct(bars, 6.0, bars=True)
        self.metrics["duplicates"] += count - len(maps) - len(bars)
        center, anchor = _unique_self(maps), _unique_self(bars)
        # Multiple detections of oneself are an ambiguity, not distinct allies.
        maps = [m for m in maps if m.team != "self" or m is center]
        bars = [b for b in bars if b.team != "self" or b is anchor]

        # Stable named tracks survive occlusions. Conflicting names never inherit an ID.
        costs = []
        for i, m in enumerate(maps):
            for tid, (at, e) in self.previous.items():
                if not e.map or m.team != e.team or m.key != e.key:
                    continue
                delta = dist(m.point, e.map)
                if m.key or delta < 8 + 50 * (obs.at - at):
                    costs.append((delta, i, tid))
        mapping = _assign(costs, 3.0)
        tracks = []
        for i, m in enumerate(maps):
            tid = mapping[i][0] if i in mapping else self._id(m.team)
            tracks.append(Entity(tid, m.key, m.team, m.point, None, None, m.confidence, "minimap"))

        # Project offsets only with simultaneous self anchors in both planes.
        costs = []
        if center and anchor:
            for i, m in enumerate(maps):
                dx = (m.x - center.x) * self.scale[0]
                dy = (m.y - center.y) * self.scale[1]
                projected = (anchor.x + dx, anchor.y + dy)
                if not (-60 < projected[0] < SCREEN[0] + 60 and -90 < projected[1] < SCREEN[1] + 90):
                    continue
                for j, b in enumerate(bars):
                    if b.team != m.team or (b.key and m.key and b.key != m.key):
                        continue
                    residual = dist(b.point, projected)
                    if residual > 155:
                        continue
                    bx, by = b.x - anchor.x, b.y - anchor.y
                    size = hypot(dx, dy) * hypot(bx, by)
                    direction = 1 - (bx * dx + by * dy) / size if size > 40**2 else 0.0
                    if direction > 0.55:
                        continue
                    previous = self.previous.get(tracks[i].id)
                    # History cannot rescue a view change or resolve an overlap alone.
                    history = 0.0
                    if previous and previous[1].screen and obs.at - previous[0] < 0.35:
                        history = min(10.0, dist(previous[1].screen, b.point) * 0.04)
                    costs.append((residual + 65 * direction + history, i, j))
        matched = _assign(costs, 28.0)
        used = set()
        for i, (j, score) in matched.items():
            b = bars[j]
            tracks[i] = replace(
                tracks[i],
                screen=b.point,
                hp=b.hp,
                source="both",
                confidence=min(tracks[i].confidence, b.confidence),
                association=round(max(0.0, 1 - score / 205), 3),
            )
            used.add(j)
        self.metrics["ambiguous"] += len({i for _, i, _ in costs} - set(matched))
        # No identity inference for a lone bar. Preserve its own continuity.
        others = [b for j, b in enumerate(bars) if j not in used]
        costs = []
        for j, b in enumerate(others):
            for tid, (at, e) in self.previous.items():
                if e.team == b.team and e.screen and e.source == "health" and obs.at - at < 0.45:
                    delta = dist(e.screen, b.point)
                    if delta < 125:
                        costs.append((delta, j, tid))
        anonymous = _assign(costs, 20.0)
        for j, b in enumerate(others):
            tid = anonymous[j][0] if j in anonymous else self._id(b.team)
            tracks.append(Entity(tid, "", b.team, None, b.point, b.hp, b.confidence, "health"))
        for track in tracks:
            self.previous[track.id] = (obs.at, track)
        self.metrics.update(total_bars=len(bars), unmatched=len(others), matched=len(matched))
        return tuple(tracks)


def association_report(labels):
    """Rows are ground truth track ID, predicted track ID, predicted and expected names."""
    last = {}
    total = unknown = wrong = switches = 0
    for actual, pred, key, expected in labels:
        total += 1
        if actual in last and last[actual] != pred:
            switches += 1
        last[actual] = pred
        unknown += not key
        wrong += bool(key and key != expected)
    return {
        "total": total,
        "unknown": unknown,
        "wrong": wrong,
        "switches": switches,
        "unknown_rate": unknown / total if total else None,
        "error_rate": wrong / (total - unknown) if total > unknown else None,
    }


class EventTimeline:
    """Latch onsets while the indicator remains visible. Unknown ownership remains unknown."""

    def __init__(self, gap=1.0):
        self.gap = gap
        self.seen = {}
        self.started = {}
        self.active = []
        self.ended = []
        self.threat = False
        self.until = -1.0
        self.generation = None

    def update(self, obs: Observation):
        if obs.generation != self.generation:
            self.seen.clear()
            self.started.clear()
            self.until = -1.0
            self.generation = obs.generation

        def description(key, finished):
            start, last = self.started[key], self.seen[key]
            return {
                "name": key[0],
                "owner": key[1],
                "start": start,
                "last": last,
                "end": last if finished else None,
                "duration": round(last - start, 6),
            }

        # Missing or throttled frames do not extend a visible duration.
        self.ended = []
        for key, last in list(self.seen.items()):
            if obs.at - last > self.gap:
                self.ended.append(description(key, True))
                del self.seen[key], self.started[key]
        emitted = []
        # Late inference must not extend the lifetime of a threat.
        measured = max(0.0, obs.at - obs.age_ms.get("events", 0.0) / 1000.0)
        for event in obs.events if obs.fresh("events", 500) else ():
            if event.confidence < 0.75:
                continue
            key = event.name, event.owner
            if key not in self.seen:
                self.started[key] = measured
                emitted.append(asdict(event))
            self.seen[key] = max(self.seen.get(key, measured), measured)
            if key == ("tower_attack", "self") and event.confidence >= 0.95:
                self.until = max(self.until, measured + 0.5)
        self.active = [description(key, False) for key in self.seen]
        self.threat = obs.at <= self.until
        return emitted
