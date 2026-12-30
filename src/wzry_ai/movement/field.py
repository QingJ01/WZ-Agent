"""Tactical map state. Coordinates are always in the calibrated minimap plane."""

from __future__ import annotations

import itertools
from collections import deque
from dataclasses import asdict
from heapq import heappop, heappush
from math import cos, dist, hypot, pi, sin


def segment_distance(p, a, b):
    dx, dy = b[0] - a[0], b[1] - a[1]
    t = max(
        0.0, min(1.0, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / max(1e-12, dx * dx + dy * dy))
    )
    return dist(p, (a[0] + t * dx, a[1] + t * dy))


def near(point, circle):
    return dist(point, circle.point) <= circle.radius


class Field:
    """Only positive evidence grants cover. Unobserved hostile towers remain hazardous."""

    def __init__(self, nav, scale, *, opening=False):
        self.nav = nav
        self.scale = scale
        self.opening = opening
        self.started = None
        self.elapsed = 0.0
        self.home = None
        self.home_source = "unknown"
        self.spawn = []
        self.towers = {}
        self.last_alive = {}
        self.gone = {}
        self.destroyed = set()
        self.friendly = []
        self.mobs = []
        self.objectives = []
        self.recalls = []
        self.hazards = []
        self.exposed = False
        self.hit = False
        self.at = 0.0
        self._cache = None
        self.crossings = set()
        self._watch = {}
        self.trail = deque(maxlen=48)

    def interrupt(self):
        self.spawn.clear()
        self.gone.clear()
        self._watch.clear()
        self.crossings.clear()

    def _crossings(self, obs, seen, allies):
        # A temporarily passable footprint is NOT a confirmed destruction.
        # Keep the tower on the map. Drop the exception on any missing evidence.
        self.crossings.clear()
        old, self._watch = self._watch, {}
        if (
            self.hit
            or not all(obs.fresh(k) for k in ("arena", "health", "minimap"))
            or any(e.name == "tower_attack" for e in obs.events)
        ):
            return
        for key, tower in self.towers.items():
            if (
                key not in seen
                or tower.team != "enemy"
                or tower.state != "unknown"
                or key not in self.last_alive
                or any(near(m.point, tower) for m in self.mobs if m.team == "ally")
            ):
                continue
            for a in allies:
                if (
                    a.team != "ally"
                    or not a.key
                    or not a.map
                    or a.source != "both"
                    or (a.association or 0) < 0.7
                    or a.confidence < 0.9
                    or (a.hp or 0) < 50
                    or dist(tower.point, a.map) > 0.75 * tower.radius
                ):
                    continue
                track = (key, a.id)
                since, last, hp = old.get(track, (obs.at, obs.at, a.hp))
                if not 0 < obs.at - last <= 0.45 or a.hp < hp - 2:
                    since, hp = obs.at, a.hp
                self._watch[track] = (since, obs.at, max(hp, a.hp))
                if obs.at - since >= 3:
                    self.crossings.add(tower.point)

    def update(self, obs, me, hit, allies=()):
        self.at = obs.at
        if self.started is None:
            self.started = obs.at
        self.elapsed = round(obs.at - self.started, 3)
        self.hit = hit
        self.mobs = []
        self.objectives = []
        self.recalls = []
        seen = set()
        for c in obs.cues if obs.fresh("arena", 500) else ():
            if c.confidence < 0.9 or not self.nav or self.nav.cell(c.point) is None:
                continue
            if c.kind == "tower":
                key = (c.team, *c.point)
                if key in seen or key in self.destroyed:
                    continue
                seen.add(key)
                self.towers[key] = c
                if c.state == "gone":
                    self.gone[key] = self.gone.get(key, 0) + 1
                    self.last_alive.pop(key, None)
                    if self.gone[key] >= 2:
                        self.destroyed.add(key)
                        self.towers.pop(key, None)
                else:
                    self.gone[key] = 0
                    if c.state == "visible":
                        self.last_alive[key] = obs.at
            elif c.kind == "base" and c.team == "ally" and c.state == "visible":
                self.home = c.point
                self.home_source = "profile"
            elif c.kind == "minion" and c.state == "visible":
                self.mobs.append(c)
            elif c.kind == "recall" and c.team == "ally" and c.state == "visible":
                self.recalls.append(c)
            elif c.kind in {"tyrant", "overlord", "camp", "bush"}:
                self.objectives.append(c)
        for key in self.gone.keys() - seen:
            self.gone[key] = 0
        # A mid-match connection must never be interpreted as the spawn point.
        if self.opening and not self.home and self.elapsed <= 3 and self.nav:
            x, y, u, v = self.nav.anchors.rect
            if min(dist(me.map, (x, v)), dist(me.map, (u, y))) < 70:
                if self.spawn and dist(me.map, self.spawn[0]) > 8:
                    self.spawn.clear()
                self.spawn.append(me.map)
                if len(self.spawn) >= 3:
                    self.home = self.spawn[0]
                    self.home_source = "spawn"
            else:
                self.spawn.clear()
        self.friendly = [
            t
            for k, t in self.towers.items()
            if t.team == "ally" and obs.at - self.last_alive.get(k, -100) < 1.0
        ]
        self._crossings(obs, seen, allies)
        self.hazards = [
            t
            for t in self.towers.values()
            if t.team == "enemy"
            and t.point not in self.crossings
            and (hit or not any(m.team == "ally" and near(m.point, t) for m in self.mobs))
        ]
        self.exposed = hit or any(near(me.map, t) for t in self.hazards)
        if not self.exposed and (not self.trail or dist(me.map, self.trail[-1][1]) >= 2):
            self.trail.append((obs.at, me.map))

    def snapshot(self):
        return {
            "elapsed_s": self.elapsed,
            "clock_source": "opening" if self.opening else "since_observation",
            "home": self.home,
            "home_source": self.home_source,
            "towers": [asdict(c) for c in self.towers.values()],
            "minions": [asdict(c) for c in self.mobs],
            "objectives": [asdict(c) for c in self.objectives],
            "tower_danger": self.exposed,
            "tower_attack_self": self.hit,
            "temporary_crossings": sorted(self.crossings),
            "unsafe_towers": [t.point for t in self.hazards],
        }

    def unsafe(self, p):
        return any(near(p, c) for c in self.hazards)

    def in_enemy_tower(self, p):
        """Minion cover can allow passage, but attacking a hero may draw tower fire."""
        return any(t.team == "enemy" and near(p, t) for t in self.towers.values())

    def clear(self, a, b):
        return all(segment_distance(t.point, a, b) > t.radius for t in self.hazards)

    def safe_route(self, start, goal):
        """Use the existing planner first, then search a local overlay without changing its caches."""
        nav = self.nav
        if not nav or self.unsafe(start) or self.unsafe(goal):
            return ()
        a, b = nav.cell(start), nav.cell(goal)
        if not a or not b or a == b:
            return ()
        signature = tuple((t.point, t.radius) for t in self.hazards)
        if self._cache:
            previous, points = self._cache
            if (
                signature == previous
                and dist(goal, points[-1]) <= 6
                and dist(start, points[0]) <= 20
            ):
                # Join the farthest visible waypoint. Validate the actual endpoints,
                # including a moving goal. Never inherit stale obstacle shortcuts.
                for i in range(len(points) - 1, 0, -1):
                    suffix = (start, *points[i:-1], goal)
                    if nav.cell(suffix[1]) == a:
                        continue
                    if all(
                        nav.finder._line_of_sight(nav.cell(p), nav.cell(q)) and self.clear(p, q)
                        for p, q in itertools.pairwise(suffix)
                    ):
                        self._cache = (signature, suffix)
                        return suffix
            self._cache = None
        raw = nav.finder.find_path(a, b)
        if not raw:
            return ()
        route = (start, *(nav.pixel(p) for p in raw[1:-1]), goal)
        if all(self.clear(p, q) for p, q in itertools.pairwise(route)):
            self._cache = (signature, route)
            return route
        # Four neighbours: no diagonal corner cutting. Exact disk checks for
        # each edge including both continuous, sub-cell endpoints.
        todo = [(dist(a, b), 0, a)]
        parent = {a: None}
        costs = {a: 0}

        def pixel(cell):
            return start if cell == a else goal if cell == b else nav.pixel(cell)

        route = ()
        while todo and len(costs) < 30000:
            _, n, u = heappop(todo)
            if n != costs[u]:
                continue
            if u == b:
                cells = []
                while u is not None:
                    cells.append(u)
                    u = parent[u]
                cells.reverse()
                points = [start]
                i = 0
                while i < len(cells) - 1:
                    j = len(cells) - 1
                    while j > i + 1 and not (
                        nav.finder._line_of_sight(cells[i], cells[j])
                        and self.clear(pixel(cells[i]), pixel(cells[j]))
                    ):
                        j -= 1
                    points.append(pixel(cells[j]))
                    i = j
                route = tuple(points)
                break
            for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                v = u[0] + dx, u[1] + dy
                if costs.get(v, 10**9) <= n + 1 or not (
                    0 <= v[0] < nav.shape[1] and 0 <= v[1] < nav.shape[0]
                ):
                    continue
                if not nav.layers.is_walkable(*v) or not self.clear(pixel(u), pixel(v)):
                    continue
                costs[v] = n + 1
                parent[v] = u
                heappush(todo, (n + 1 + abs(v[0] - b[0]) + abs(v[1] - b[1]), n + 1, v))
        self._cache = (signature, route) if route else None
        return route

    def path_intent(self, route, reason, *, goal="", priority=40):
        from .navigation import Steering, steer

        if len(route) < 2:
            return Steering("unsafe_route")
        (x, y), (u, v) = route[:2]
        return steer(
            ((u - x) * self.scale[0], (v - y) * self.scale[1]),
            reason,
            goal,
            route,
            priority=priority,
        )

    def guard(self, me, decision):
        from .navigation import Steering

        if not self.hazards or not decision.intent:
            return decision
        points = decision.path
        if len(points) < 2:
            return Steering("tower_blocked")
        points = (me.map, *points[1:])
        if all(self.clear(p, q) for p, q in itertools.pairwise(points)):
            return decision
        path = self.safe_route(me.map, points[-1])
        if path:
            return self.path_intent(path, "avoid_tower", goal=decision.intent.target)
        return Steering("tower_blocked")

    def cover_points(self, start, site, radius):
        """Select real walkable points near a structure, without snapping a route endpoint through walls."""
        nav = self.nav
        if not nav:
            return []
        src = nav.cell(start)
        if src is None:
            return []
        options = {}
        # First ring is intentionally outside a typical blocked central cell.
        for radius_step in (0.0, 0.3, 0.55, 0.85):
            for n in range(16 if radius_step else 1):
                p = (
                    site[0] + radius_step * radius * cos(n * pi / 8),
                    site[1] + radius_step * radius * sin(n * pi / 8),
                )
                cell = nav.cell(p)
                if (
                    not cell
                    or not nav.layers.is_walkable(*cell)
                    or self.unsafe(p)
                    or nav.finder.components[cell[1], cell[0]]
                    != nav.finder.components[src[1], src[0]]
                ):
                    continue
                behind = dist(site, self.home) - dist(p, self.home) if self.home else 0.0
                score = behind - 0.32 * dist(p, site) - 0.18 * dist(p, start)
                if cell not in options or options[cell][0] < score:
                    options[cell] = (score, p)
        return [p for _, p in sorted(options.values(), reverse=True)]

    def regroup(self, me):
        from .navigation import Steering

        for t in sorted(self.friendly, key=lambda t: dist(t.point, me.map)):
            if near(me.map, t):
                return Steering("holding")
            for p in self.cover_points(me.map, t.point, t.radius)[:5]:
                route = self.safe_route(me.map, p)
                if route:
                    return self.path_intent(route, "regroup")
        return Steering("no_target")

    def margin_exits(self, start, cell, dest=None, *, sweep=False):
        """Short, straight steps out of the safety margin, never through raw obstacles."""
        nav = self.nav
        x, y = cell
        if nav.layers.binary_grid[y, x] or nav.layers.is_walkable(x, y) or self.exposed:
            return
        layers = nav.layers
        for dx, dy in ((0, -1), (1, 0), (0, 1), (-1, 0)):
            clearance = layers.clearance_map[y, x]
            for step in range(1, 4):
                u, v = x + dx * step, y + dy * step
                if not (0 <= u < nav.shape[1] and 0 <= v < nav.shape[0]):
                    break
                if layers.binary_grid[v, u] or layers.clearance_map[v, u] <= clearance:
                    break
                clearance = layers.clearance_map[v, u]
                if not layers.is_walkable(u, v):
                    continue
                if dest is not None and nav.finder.components[v, u] != nav.finder.components[dest[1], dest[0]]:
                    break
                # The centre of the exit cell can be just over six pixels
                # away or point towards a pursuer. Its near edge stays in
                # the same verified row or column, without cutting a corner.
                offsets = ((0, 0), (.4, 0), (.4, -.4), (.4, .4)) if sweep else ((0, 0),)
                for back, side in offsets:
                    p = nav.pixel((u - back * dx - side * dy, v - back * dy + side * dx))
                    if dist(start, p) <= 6 and nav.cell(p) == (u, v) and self.clear(start, p):
                        yield p
                break

    def retreat(self, me, threats, allies):
        """Choose a reachable step towards cover, avoiding further tower exposure."""
        from .navigation import Steering

        if not self.nav:
            return Steering("map_unavailable")
        start = me.map
        start_cell = self.nav.cell(start)
        if not start_cell:
            return Steering("no_location")
        refuges = [c.point for c in self.friendly]
        support = [a.map for a in allies if a.map and a.hp != 0 and not self.unsafe(a.map)]
        inside = [c for c in self.hazards if near(start, c)]
        if not (self.home or refuges or threats or inside):
            # A verified incoming hit without a mapped turret: retrace a recently
            # traversed route, or seek visible support. Never guess a tower heading.
            if self.hit:
                prior = [
                    p
                    for at, p in reversed(self.trail)
                    if 0.25 <= self.at - at <= 5 and dist(p, start) >= 6
                ]
                for endpoint in prior[:3] + sorted(support, key=lambda p: dist(start, p)):
                    route = self.safe_route(start, endpoint)
                    if route:
                        return self.path_intent(route, "tower_fallback", priority=100)
            return Steering("no_threat_location")
        if not self.nav.layers.is_walkable(*start_cell) and me.screen and me.hp:
            exits = [
                p for p in self.margin_exits(start, start_cell)
                if all(segment_distance(t, start, p) >= dist(start,t) - .1 for t in threats)
            ]
            if exits:
                def safety(p):
                    return (min((dist(t,p) for t in threats), default=0),
                            -dist(self.home,p) if self.home else 0)
                return self.path_intent((start,max(exits,key=safety)), "retreat_margin", priority=100)
        # On the outside of a wall, maximizing the immediate distance gain
        # towards home flips between opposite tangents. Prefer the first leg
        # of a real path around the wall while it keeps a safe buffer.
        blocked_corner = False
        if (
            self.home and not inside and me.screen and me.hp
            and dist(start, self.home) > 25 and self.nav.layers.is_walkable(*start_cell)
        ):
            home_cell = self.nav.cell(self.home)
            if home_cell and not self.nav.finder._line_of_sight(start_cell, home_cell):
                route = self.safe_route(start, self.home)
                if len(route) > 2 and dist(start, route[1]) > 2:
                    blocked_corner = True
                    # Re-evaluate after a short step, just like a direct
                    # retreat. A pursuer beyond the corner can move too.
                    k = min(1., 10 / dist(start, route[1]))
                    dx, dy = (k * (b - a) for a, b in zip(start, route[1]))
                    for angle in (0, pi / 8, -pi / 8, pi / 4, -pi / 4):
                        step = (
                            start[0] + dx * cos(angle) - dy * sin(angle),
                            start[1] + dy * cos(angle) + dx * sin(angle),
                        )
                        cell = self.nav.cell(step)
                        if (
                            cell and cell != start_cell
                            and self.nav.finder._line_of_sight(start_cell, cell)
                            and self.clear(start, step)
                            and all(segment_distance(t, start, step) >= min(35, dist(t, start) - .1)
                                    for t in threats)
                        ):
                            return self.path_intent((start, step), "retreat_detour", priority=100)
        directions = []
        for p in ([self.home] if self.home else []) + refuges:
            directions.append((p[0] - start[0], p[1] - start[1]))
        for p in [t.point for t in inside] + list(threats):
            directions.append((start[0] - p[0], start[1] - p[1]))
        directions.extend((cos(i * pi / 8), sin(i * pi / 8)) for i in range(16))

        def gain(points, p):
            return min((dist(start, a) for a in points), default=0) - min(
                (dist(p, a) for a in points), default=0
            )

        best = escape = None
        for dx, dy in directions:
            n = hypot(dx, dy)
            if n < 1e-6:
                continue
            p = (start[0] + dx * 10 / n, start[1] + dy * 10 / n)
            cell = self.nav.cell(p)
            if (
                not cell
                or cell == start_cell
                or not self.nav.finder._line_of_sight(start_cell, cell)
            ):
                continue
            if any(
                segment_distance(t.point, start, p) <= t.radius
                for t in self.hazards
                if t not in inside
            ):
                continue
            if any(
                dist(p, t.point) <= dist(start, t.point)
                or segment_distance(t.point, start, p) + 0.01 < dist(start, t.point)
                for t in inside
            ):
                continue
            home = gain([self.home], p) if self.home else 0
            score = (
                3 * home + gain(refuges, p) * 1.4 - gain(threats, p) * 1.7 + gain(support, p) * 0.35
            )
            if inside:
                score -= gain([t.point for t in inside], p) * 5
            # Retain a legal escape if every homeward segment is blocked.
            # Never cut across a wall, a hostile tower or a closer pursuer.
            if threats and not inside:
                clearance = -gain(threats, p)
                if clearance > 0 and all(
                    segment_distance(t, start, p) >= min(6, dist(t, start) - 0.1) for t in threats
                ):
                    value = (clearance, home)
                    if escape is None or value > escape[0]:
                        escape = value, p
            if self.home and home < 0 and not inside:
                continue
            # A move towards home must not run straight through a nearby pursuer.
            if any(segment_distance(t, start, p) < min(6, dist(t, start) - 0.1) for t in threats):
                score -= 55
            if best is None or score > best[0]:
                best = score, p
        if blocked_corner and escape and best and any(
            segment_distance(t, start, best[1]) < min(35, dist(t, start) - .1)
            for t in threats
        ):
            # The greedy fallback must not immediately turn back towards
            # the pursuer that blocked the route around the wall.
            return self.path_intent((start, escape[1]), "retreat_escape", priority=100)
        if best and (best[0] >= 0 or inside):
            return self.path_intent((start, best[1]), "retreat", priority=100)
        for endpoint in ([self.home] if self.home else []) + refuges:
            for p in self.cover_points(start, endpoint, 18)[:5]:
                route = self.safe_route(start, p)
                if route and all(
                    segment_distance(t, start, route[1]) >= min(6, dist(t, start) - 0.1)
                    for t in threats
                ):
                    return self.path_intent(route, "retreat_detour", priority=100)
        if escape:
            return self.path_intent((start, escape[1]), "retreat_escape", priority=100)
        return Steering("retreat_blocked")

    def interpose(self, me, allies, enemies):
        """Approach the line of fire from the friendly side. Never chase past an ally."""
        from .navigation import Steering

        if not self.nav or self.exposed or not me.map or not me.screen or not enemies:
            return None

        def locate(unit):
            if not unit.screen:
                return unit.map
            return tuple(
                p + (v - u) / s
                for p, u, v, s in zip(me.map, me.screen, unit.screen, self.scale)
            )

        # Use the visible bar even if the portrait is covered. This only
        # guides movement, never selects a recipient for an aimed skill.
        options = []
        for ally in allies:
            if ally.confidence < .8 or ally.hp == 0 or not (ally.screen or ally.map):
                continue
            target = locate(ally)
            if dist(me.map, target) > 43 or self.unsafe(target):
                continue
            nearby = [p for p in enemies if dist(p, target) < 45]
            if not nearby or len(nearby) > 2:
                continue
            enemy = min(nearby, key=lambda p: dist(target, p))
            separation = dist(enemy, target)
            if separation < 4 or dist(me.map, enemy) < 5:
                continue
            options.append(((ally.hp or 100) + dist(me.map, target), target, enemy, separation))
        if not options:
            return None
        _, target, enemy, separation = min(options)
        offset = min(10, separation * .4)
        goal = tuple(a + (b - a) * offset / separation for a, b in zip(target, enemy))
        if dist(me.map, goal) <= 3:
            return Steering("cover_hold")
        path = self.safe_route(me.map, goal)
        if path and sum(dist(a, b) for a, b in itertools.pairwise(path)) <= dist(me.map, goal) + 6:
            return self.path_intent(path, "interpose")
        return None

    def position(self, me, ally, enemies, config):
        """Stay behind the protected ally, away from the nearest hostile cluster."""
        from .navigation import Steering

        if not ally or not ally.map or not enemies:
            return self.regroup(me) if not ally else Steering("holding")
        target = ally.map
        nearest = min(enemies, key=lambda p: dist(p, target))
        dx, dy = target[0] - nearest[0], target[1] - nearest[1]
        if hypot(dx, dy) < 1:
            dx, dy = me.map[0] - target[0], me.map[1] - target[1]
        if hypot(dx, dy) < 0.5:
            return Steering("holding")
        n = hypot(dx, dy)
        offset = (
            config["follow_distance"] + config["safe_distance"] * config["avoid_weight"] * 0.7
        ) / min(self.scale)
        for angle in (0, 0.6, -0.6, 1.0, -1.0):
            x, y = (dx * cos(angle) - dy * sin(angle)) / n, (dx * sin(angle) + dy * cos(angle)) / n
            goal = (target[0] + offset * x, target[1] + offset * y)
            if dist(me.map, goal) <= 3.2:
                return Steering("holding")
            path = self.safe_route(me.map, goal)
            if path:
                return self.path_intent(path, "position", goal=ally.id)
        return Steering("holding")
