"""Separate follow/protection scores and short, validated steering proposals."""

from __future__ import annotations

from dataclasses import dataclass
from math import dist, hypot

from wzry_ai.config.heroes.mapping import get_hero_chinese
from wzry_ai.runtime.contracts import Intent


def delta(me, other, scale):
    if me and me.screen and other.screen:
        return other.screen[0] - me.screen[0], other.screen[1] - me.screen[1]
    if me and me.map and other.map:
        return (other.map[0] - me.map[0]) * scale[0], (other.map[1] - me.map[1]) * scale[1]
    return None


def distance(me, other, scale):
    v = delta(me, other, scale)
    return hypot(*v) if v else float("inf")


class Targets:
    """Lock identity across modalities. A reserved ID alone cannot cause movement."""

    def __init__(self, config, scale):
        self.scale = scale
        self.priorities = config["priority_heroes"]
        self.target = None
        self.last_change = self.last_seen = -100.0
        self.switches = 0

    def choose(self, me, allies, at, health_rates):
        scores = {}
        visible = [
            a
            for a in allies
            if a.hp != 0 and a.confidence >= 0.8 and delta(me, a, self.scale) is not None
        ]
        known = [a for a in visible if a.key]
        for a in visible:
            name = get_hero_chinese(a.key)
            rank = self.priorities.index(name) if name in self.priorities else len(self.priorities)
            preference = 1.0 - rank / max(1, len(self.priorities))
            near = 1 / (1 + distance(me, a, self.scale) / 550)
            scores[a.id] = round(0.58 * preference + 0.37 * near + 0.05 * a.confidence, 4)
        candidates = known or (visible if len(visible) == 1 else [])
        best = max(candidates, key=lambda a: scores[a.id], default=None)
        previous = next((a for a in candidates if a.id == self.target), None)
        reason = "acquire"
        if previous:
            if at - self.last_change < 1.3 or scores[previous.id] + 0.14 >= scores[best.id]:
                best = previous
                reason = "held"
        elif self.target and at - self.last_seen < 0.45:
            best = None
            reason = "missing_hold"
        if best:
            if best.id != self.target:
                if self.target:
                    reason = "switch"
                    self.switches += 1
                self.last_change = at
                self.target = best.id
            self.last_seen = at
        elif reason != "missing_hold":
            self.target = None
            reason = "lost"
        protectable = [
            a
            for a in known
            if a.screen
            and a.hp is not None
            and a.source == "both"
            and a.association is not None
            and a.association >= 0.45
            and distance(me, a, self.scale) <= 800
        ]

        def risk(a):
            return 100 - a.hp + min(30, max(0, -health_rates.get(a.id, 0)) * 0.4) + scores[a.id] * 10

        protect = max(protectable, key=risk, default=None)
        return (
            best,
            protect,
            {
                "follow": self.target,
                "protect": protect.id if protect else None,
                "scores": scores,
                "selection": reason,
                "switches": self.switches,
            },
        )


@dataclass(frozen=True)
class Steering:
    reason: str
    path: tuple = ()
    intent: Intent | None = None


def steer(vector, reason, goal="", path=(), priority=40):
    length = hypot(*vector)
    if length < 0.01:
        return Steering("arrived")
    point = tuple(round(c / length, 6) for c in vector)
    return Steering(
        reason, tuple(path), Intent("move", reason, priority, target=goal, point=point, ttl_ms=230)
    )


class Navigator:
    def __init__(self, nav, scale, config):
        self.nav = nav
        self.scale = scale
        self.stop_at = config["follow_distance"]
        self.replans = self.no_route = self.attempts = 0
        self.last_move = -100.0
        self.anchor = self.goal = None
        self.started = 0.0

    def sent(self, at):
        self.last_move = at

    def _progress(self, me, goal, at):
        if self.goal != goal or not self.anchor or dist(me.map, self.anchor) > 3:
            self.goal = goal
            self.anchor = me.map
            self.started = at
            self.attempts = 0
        if at - self.last_move > 0.45:
            self.started = at
        if at - self.started >= 1.4 and self.attempts < 3:
            self.started = at
            self.attempts += 1
            self.replans += 1
            if self.nav:
                self.nav.finder.invalidate_cache()

    def _route(self, me, other):
        start = self.nav.cell(me.map)
        end = self.nav.cell(other.map)
        if start is None or end is None:
            return None
        route = self.nav.finder.find_path(start, end)
        if not route:
            return None
        if self.attempts in (1, 2) and len(route) >= 2:
            # Try a local lateral step only if both of its segments are clear.
            dx, dy = route[1][0] - start[0], route[1][1] - start[1]
            k = (3 if self.attempts == 1 else -3) / max(1, hypot(dx, dy))
            side = (start[0] - round(dy * k), start[1] + round(dx * k))
            los = self.nav.finder._line_of_sight
            if los(start, side) and los(side, route[1]):
                route.insert(1, side)
        return [self.nav.pixel(p) for p in route]

    def follow(self, me, other, at):
        if me is None or other is None:
            return Steering("no_target")
        direct = delta(me, other, self.scale)
        if not direct:
            return Steering("no_location")
        if hypot(*direct) <= self.stop_at:
            self.anchor = None
            return Steering("arrived")
        close = bool(me.screen and other.screen)
        if not self.nav:
            return Steering("map_unavailable")
        if me.map and other.map:
            self._progress(me, other.id, at)
            if self.attempts >= 3:
                return Steering("stuck_stop")
            route = self._route(me, other)
            if not route:
                self.no_route += 1
                return Steering("unreachable")
            if len(route) < 2:
                return Steering("arrived")
            if len(route) > 2 or not close:
                x, y = route[1]
                return steer(
                    ((x - me.map[0]) * self.scale[0], (y - me.map[1]) * self.scale[1]),
                    "detour" if self.attempts else "map",
                    other.id,
                    route,
                )
        if close and me.map:
            projected = (me.map[0] + direct[0] / self.scale[0], me.map[1] + direct[1] / self.scale[1])
            start, end = self.nav.cell(me.map), self.nav.cell(projected)
            if start and end and self.nav.finder._line_of_sight(start, end):
                return steer(direct, "screen", other.id, path=(me.map, projected))
            if other.map and len(route) > 1:
                x, y = route[1]
                return steer(
                    ((x - me.map[0]) * self.scale[0], (y - me.map[1]) * self.scale[1]),
                    "map",
                    other.id,
                    route,
                )
            self.no_route += 1
            return Steering("unreachable")
        return Steering("no_location")

    def retreat(self, me, enemies):
        if not me:
            return Steering("no_location")
        actual = [e for e in enemies if e.hp != 0 and delta(me, e, self.scale) is not None]
        if not actual:
            return Steering("no_threat_location")
        nearest = min(actual, key=lambda e: distance(me, e, self.scale))
        dx, dy = delta(me, nearest, self.scale)
        norm = max(1, hypot(dx, dy))
        if not self.nav:
            return Steering("map_unavailable")
        if me.map:
            start = self.nav.cell(me.map)
            if start is None:
                return Steering("no_location")
            for a, b in ((1, 0), (0.7, 0.7), (0.7, -0.7), (0, 1), (0, -1)):
                # Rotate in the view plane, then convert to minimap coordinates.
                vx, vy = (-a * dx + b * dy) / norm, (-a * dy - b * dx) / norm
                sx, sy = vx / self.scale[0], vy / self.scale[1]
                step = 10 / max(1e-6, hypot(sx, sy))
                x, y = me.map[0] + sx * step, me.map[1] + sy * step
                to = self.nav.cell((x, y))
                if to and start != to and self.nav.finder._line_of_sight(start, to):
                    return steer((vx, vy), "retreat", path=[me.map, (x, y)], priority=100)
            return Steering("retreat_blocked")
        return Steering("no_location")
