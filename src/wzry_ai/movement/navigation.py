"""Separate follow/protection scores and short, validated steering proposals."""

from __future__ import annotations

from dataclasses import dataclass
from math import cos, dist, hypot, pi, sin

from wzry_ai.config.base import RETREAT_HP_THRESHOLD
from wzry_ai.config.heroes.mapping import get_hero_chinese, get_lane_by_hero
from wzry_ai.control.aim import in_range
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
        self.target_key = ""
        self.last_change = self.last_seen = -100.0
        self.switches = 0
        self.previous = {}
        self.excluded_until = {}
        self.candidates = []

    def choose(self, me, allies, at, health_rates, *, field=None, enemies=(), roster=False,
               protection_range=None):
        scores = {}
        visible = [
            a
            for a in allies
            if a.hp != 0 and a.confidence >= 0.8 and delta(me, a, self.scale) is not None
        ]
        excluded = {}
        rows = {}
        self.excluded_until = {k: t for k, t in self.excluded_until.items() if t > at}
        for a in visible:
            key = a.key or a.id
            prev = self.previous.get(key)
            jump = 0.0
            if a.map and prev and 0 < at - prev[0] < 1.1:
                jump = dist(a.map, prev[1])
                if jump > max(65, 80 * (at - prev[0])):
                    self.excluded_until[key] = at + 3
            if key in self.excluded_until:
                excluded[a.id] = "jump"
            elif field and a.map:
                if field.home and dist(a.map, field.home) < 18 and dist(me.map, field.home) > 25:
                    excluded[a.id] = "base"
                elif (
                    roster and field.home and me.hp and me.hp >= 55 and not a.screen
                    and dist(a.map, field.home) < 100
                    and dist(me.map, field.home) > dist(a.map, field.home) + 65
                ):
                    excluded[a.id] = "returning_from_base"
                elif any(dist(a.map, c.point) < 6 for c in field.recalls):
                    excluded[a.id] = "recalling"
                elif field.unsafe(a.map):
                    excluded[a.id] = "tower"
            if a.id in excluded:
                continue
            name = get_hero_chinese(a.key)
            rank = self.priorities.index(name) if name in self.priorities else len(self.priorities)
            preference = 1.0 - rank / max(1, len(self.priorities))
            near = 1 / (1 + distance(me, a, self.scale) / 550)
            # Movement follows current fights. Protection is independently ranked.
            pressure = min(3, sum(distance(a, e, self.scale) < 800 for e in enemies)) / 3
            hurt = min(1.0, max(0.0, -health_rates.get(a.id, 0) / 35))
            hp = (a.hp if a.hp is not None else 60) / 100
            scores[a.id] = round(
                0.32 * preference
                + 0.39 * near
                + 0.16 * pressure
                + 0.06 * hurt
                + 0.04 * hp
                + 0.03 * a.confidence,
                4,
            )
            v = delta(me, a, self.scale)
            rows[a.id] = {
                "id": a.id,
                "key": a.key,
                "map": a.map,
                "offset": v,
                "hp": a.hp,
                "distance": hypot(*v),
                "preference": preference,
                "pressure": pressure,
                "hurt": hurt,
                "displacement": jump,
                "previous": self.target == a.id,
                "score": scores[a.id],
            }
        # A missing frame is not evidence of a normal arrival at the other end of the map.
        self.previous = {
            key: pair for key, pair in self.previous.items() if 0 <= at - pair[0] < 1.1
        }
        self.previous.update({a.key or a.id: (at, a.map) for a in visible if a.map})
        self.candidates = list(rows.values())
        visible = [a for a in visible if a.id not in excluded]
        known = [a for a in visible if a.key]
        candidates = known or (visible if len(visible) == 1 else [])
        if roster:
            # A local teammate should not lose priority to a distant fight
            # simply because a portrait was hidden under another for a moment.
            local = [a for a in known if distance(me,a,self.scale) <= 1000]
            candidates = local or known
            # Do not abandon the carry just because the jungler crossed
            # our path. Nearby fights and hurt allies still take precedence.
            defending = any(e.screen or distance(me, e, self.scale) < 1100 for e in enemies)
            urgent = any(rows[a.id]["hurt"] or rows[a.id]["pressure"] for a in local)
            if defending and not local and self.target_key and at - self.last_seen < 1.25:
                # A covered lane partner is not a signal to cross the jungle.
                # A newly visible local ally remains eligible immediately.
                candidates = [a for a in known if a.key == self.target_key]
            if not defending and not urgent and me.hp and me.hp >= 60:
                carries = [a for a in known if a.map and a.confidence >= .9
                           and get_lane_by_hero(a.key) == "lane_adc"]
                if carries:
                    candidates = carries
                elif (get_lane_by_hero(self.target_key) == "lane_adc"
                      and at - self.last_seen < 1.25 and self.target not in excluded):
                    candidates = []
                    local = []
        best = max(candidates, key=lambda a: scores[a.id], default=None)
        previous = next((a for a in candidates if a.id == self.target), None)
        if roster and not previous and self.target_key and at - self.last_seen <= 1.5:
            same = [a for a in candidates if a.key == self.target_key]
            if len(same) == 1:
                previous = same[0]
                self.target = previous.id
        reason = "acquire"
        if previous:
            if at - self.last_change < 1.3 or scores[previous.id] + 0.14 >= scores[best.id]:
                best = previous
                reason = "held"
        elif self.target and self.target not in excluded and at - self.last_seen < (
            1.25 if roster and not local else 0.45
        ):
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
            self.target_key = best.key
        elif reason != "missing_hold":
            self.target = None
            self.target_key = ""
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
            and (not protection_range or in_range(rows[a.id]["offset"], protection_range))
        ]

        def risk(a):
            return (
                100 - a.hp + min(30, max(0, -health_rates.get(a.id, 0)) * 0.4) + scores[a.id] * 10
                + (rows[a.id]["pressure"] * 30 if protection_range else 0)
            )

        protect = max(protectable, key=risk, default=None)
        return (
            best,
            protect,
            {
                "follow": self.target,
                "protect": protect.id if protect else None,
                "scores": scores,
                "selection": reason,
                "follow_excluded": excluded,
                "follow_candidates": self.candidates,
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
        reason,
        tuple(path),
        Intent("move", reason, priority, target=goal, point=point, ttl_ms=230),
    )


class Navigator:
    def __init__(self, nav, scale, config):
        self.nav = nav
        self.scale = scale
        self.stop_at = config["follow_distance"]
        self.replans = self.no_route = self.attempts = 0
        self.last_move = -100.0
        self.heading = None
        self.anchor = self.goal = None
        self.started = 0.0
        self.corner = None
        self.leg = None
        self.reset_steps()

    def reset_steps(self):
        self.patrol = self.step = self.stationary = None
        self.side = 1

    def keep_moving(self, me, field, steering, threats, *, escort=None, retreat=False):
        """Short verified steps around a guard point, or off a stalled route."""
        from .field import segment_distance

        start, nav, at = me.map, self.nav, field.at
        cell = nav.cell(start) if nav and start else None
        idle = steering.reason in {
            "guard_lane", "cover_hold", "holding", "arrived", "no_target",
            "unreachable", "rally_blocked", "tower_blocked", "retreat_blocked",
        }
        if not cell or field.exposed or field.unsafe(start) or not (idle or steering.intent):
            self.reset_steps()
            return steering
        if not nav.layers.is_walkable(*cell):
            self.reset_steps()
            if idle and not retreat:
                exits = [
                    p for p in field.margin_exits(start, cell)
                    if all(segment_distance(t, start, p) >= 45 for t in threats)
                ]
                if exits:
                    goal = escort or field.home or start
                    return field.path_intent((start, min(exits, key=lambda p: dist(p, goal))),
                                             "clear_margin")
            if idle and threats:
                # Under pressure a rally would be unsafe. Allow only a
                # short escape that never gets closer to *any* threat.
                nearest = min(dist(start, t) for t in threats)
                escapes = (
                    p for p in field.margin_exits(start, cell, sweep=True)
                    if all(segment_distance(t, start, p) >= dist(start, t) - 1e-6 for t in threats)
                )

                def clearance(p):
                    return min(dist(p, t) for t in threats)

                best = max(escapes, key=clearance, default=None)
                if best and clearance(best) > nearest + .1:
                    return field.path_intent((start, best), "evade", priority=100)
            return steering

        # Proposals alone are not evidence of being stuck. Require a stream
        # of movement receipts while the live position barely changes.
        if (
            not self.stationary or at - self.last_move > .35
            or dist(start, self.stationary[0]) > 3
        ):
            self.stationary = start, at
        stalled = at - self.stationary[1] >= 1.15
        if stalled:
            self.stationary = start, at
            self.side *= -1
            self.step = None
        mode = "evade" if retreat else "sidestep" if threats else "patrol"
        if not idle:
            self.patrol = None
            mode = "unstick"
            if not stalled and not (self.step and self.step[0] == mode):
                self.step = None
                return steering

        def safe(p):
            end = nav.cell(p)
            return (
                end and end != cell and nav.layers.is_walkable(*end)
                and nav.finder._line_of_sight(cell, end) and field.clear(start, p)
                and all(
                    segment_distance(t, start, p) >= min(35, dist(start, t) - .1)
                    for t in threats
                )
            )

        def move(p):
            return field.path_intent((start, p), mode, priority=100 if retreat else 40)

        prior = None
        if self.step:
            reason, until, target, was_retreat = self.step
            self.step = None
            # A distant portrait appearing or disappearing changes the mode
            # label. Finish the same short step if the whole segment is quiet.
            quiet = (
                {reason, mode} == {"patrol", "sidestep"}
                and not escort and self.heading and 0 < at - self.last_move <= .35
                and all(segment_distance(t, start, target) >= 45 for t in threats)
            )
            if (
                (reason == mode or quiet) and was_retreat == retreat and at < until
                and 3 < dist(start, target) <= 13 and safe(target)
            ):
                self.step = mode, until, target, retreat
                return move(target)
            if not idle:
                return steering
            if (
                not retreat and not was_retreat and not stalled and self.heading
                and reason in {"patrol", "sidestep"} and at <= until + .3
                and 0 < at - self.last_move <= .3 and 3 < dist(start, target) <= 13
                and all(dist(t, start) >= 45 for t in threats)
            ):
                # At the end of a patrol step, prefer turning along the
                # perimeter over doubling straight back. Never reuse the
                # expired waypoint or restrict a close-range response.
                prior = tuple((b - a) / dist(start, target) for a, b in zip(start, target))
        if idle and self.patrol is None:
            self.patrol = start

        # Slide along the front, keeping the guard point within reach.
        # On a jam, try a direction distinct from the blocked route.
        nearest = min(threats, key=lambda p: dist(start, p), default=None)
        reference = nearest or escort or field.home
        if not idle:
            dx, dy = steering.intent.point
        elif reference and dist(start, reference) > 1:
            dx, dy = ((a - b) / dist(start, reference) for a, b in zip(reference, start))
        else:
            dx, dy = 1, 0
        best = None
        # If the observed position has drifted outside the patrol circle,
        # also check a longer return step. Its endpoint must still be inside.
        outside = self.patrol and not retreat and dist(start, self.patrol) > 14
        radii = (10, 6, 13) if outside else (10, 6)
        for radius in radii:
            for i in range(16):
                x, y = cos(i * pi / 8), sin(i * pi / 8)
                p = start[0] + radius * x, start[1] + radius * y
                if (
                    self.patrol and not retreat and dist(self.patrol, p) > 14
                    or not idle and abs(dx * x + dy * y) > .8
                    or not safe(p)
                ):
                    continue
                score = radius * .25 + self.side * (dx * y - dy * x)
                if idle and not retreat and not stalled and self.heading and 0 < at - self.last_move <= .3:
                    # Don't turn around just because a portrait blinked.
                    # Rank only already walkable local steps inside the guard radius.
                    score += 2.5 * (x * self.heading[0] + y * self.heading[1])
                if nearest:
                    gain = min(dist(p, t) for t in threats) - dist(start, nearest)
                    if retreat and gain <= 0:
                        continue
                    score += gain * (.7 if retreat else .08)
                if self.patrol:
                    score -= .16 * dist(self.patrol, p)
                if escort and not retreat:
                    score -= .12 * abs(dist(p, escort) - 12)
                smooth = prior is None or (
                    x * prior[0] + y * prior[1] > -.5
                    and x * self.heading[0] + y * self.heading[1] > -.5
                )
                if best is None or (smooth, score) > best[:2]:
                    best = smooth, score, p
        if best:
            self.step = mode, at + .75, best[2], retreat
            return move(best[2])
        return steering

    def sent(self, at, direction=None):
        self.last_move = at
        self.heading = direction

    def escort_step(self, me, key, goal, steering, field, threats):
        """Keep a short safe leg when a moving portrait flips a fork in the route."""
        from .field import segment_distance

        old, self.leg = self.leg, None
        nav, at, start = self.nav, field.at, me.map
        if (
            not key or not goal or not nav or not start or self.attempts
            or field.exposed or field.unsafe(goal) or dist(start, goal) <= 18
            or steering.reason not in {
                "avoid_tower", "map", "approach", "escort_route", "no_target", "unreachable",
            }
        ):
            return steering
        if old:
            name, site, waypoint, until = old
            a, b = nav.cell(start), nav.cell(waypoint)
            if (
                name == key and at <= until and 0 < at - self.last_move <= .35
                and dist(goal, site) <= 18 and dist(start, waypoint) > 4
                and a and b and nav.finder._line_of_sight(a, b)
                and field.clear(start, waypoint)
                and all(segment_distance(t, start, waypoint) >= 45 for t in threats)
            ):
                step = field.path_intent((start, waypoint), "escort_route")
                if not steering.intent or sum(
                    x * y for x, y in zip(steering.intent.point, step.intent.point)
                ) < 0:
                    # Never renew the deadline by reusing this leg.
                    self.leg = old
                    return step
        if steering.intent and len(steering.path) >= 2 and dist(start, steering.path[1]) > 4:
            self.leg = key, goal, steering.path[1], at + .75
        return steering

    def shorten_bend(self, me, field, steering, threats):
        """Replace a backwards first step only if both new legs are safe and shorter."""
        from .field import segment_distance

        nav = self.nav
        if not nav or not me.map or field.exposed or len(steering.path) < 3 or not steering.intent:
            return steering
        start, bend, ahead = steering.path[:3]
        if start != me.map or not 0 < dist(start, bend) <= 10 or dist(start, ahead) <= 10:
            return steering
        if sum((b - a) * (c - a) for a, b, c in zip(start, bend, ahead)) >= 0:
            return steering
        origin, target = nav.cell(start), nav.cell(ahead)
        if not origin or not target:
            return steering

        # A one-cell change in the start can push a straight line into
        # the wall margin. Include shallow bends along narrow corridors.
        def clear(a, b):
            return field.clear(a, b) and all(segment_distance(t, a, b) >= 45 for t in threats)

        original = dist(start, bend) + dist(bend, ahead)
        choices = []
        for dx in range(-4, 5):
            for dy in range(-4, 5):
                if max(abs(dx), abs(dy)) != 4:
                    continue
                cell = origin[0] + dx, origin[1] + dy
                if not nav.finder._line_of_sight(origin, cell) or not nav.finder._line_of_sight(cell, target):
                    continue
                p = nav.pixel(cell)
                length = dist(start, p) + dist(p, ahead)
                if (
                    dist(start, p) <= 10 and dist(p, ahead) < dist(start, ahead)
                    and length < original and clear(start, p) and clear(p, ahead)
                ):
                    choices.append((length - .2 * nav.layers.clearance_map[cell[1], cell[0]], p))
        if not choices:
            return steering
        self.replans += 1
        return field.path_intent(
            (start, min(choices)[1], *steering.path[2:]), "detour",
            goal=steering.intent.target, priority=steering.intent.priority,
        )

    def round_corner(self, me, field, steering, enemies):
        """After two short excursions into padding, take a wider, visible turn."""
        from .field import segment_distance

        nav, at = self.nav, field.at
        if not nav or not me.map or field.exposed or len(steering.path) < 2:
            return steering
        start = nav.cell(me.map)
        if not start or not nav.layers.is_walkable(*start):
            return steering

        def safe(p):
            end = nav.cell(p)
            return (
                end and nav.finder._line_of_sight(start, end) and field.clear(me.map, p)
                and all(segment_distance(e, me.map, p) >= 45 for e in enemies)
            )

        if self.corner:
            until, waypoint = self.corner
            if at <= until and 2 < dist(waypoint, me.map) <= 13 and safe(waypoint):
                return field.path_intent((me.map, waypoint), "detour")
            self.corner = None
        # Count transitions, not frames. A single pass along a wall or a
        # stationary hold must not cause sideways movement.
        entries, padded = 0, False
        for t, point in reversed(field.trail):
            if at - t > 3 or dist(me.map, point) > 10:
                break
            cell = nav.cell(point)
            if not cell or nav.layers.binary_grid[cell[1], cell[0]]:
                break
            margin = not nav.layers.is_walkable(*cell)
            entries += int(margin and not padded)
            padded = margin
        if entries < 2:
            return steering
        x, y = start
        ahead = steering.path[1]
        target = nav.cell(ahead)
        if not target:
            return steering
        choices = []
        for dx, dy in ((5,0),(-5,0),(0,5),(0,-5),(4,4),(4,-4),(-4,4),(-4,-4)):
            cell = x + dx, y + dy
            if not nav.layers.is_walkable(*cell):
                continue
            p = nav.pixel(cell)
            if not safe(p) or not field.clear(p, ahead):
                continue
            if not nav.finder._line_of_sight(cell, target):
                continue
            clearance = nav.layers.clearance_map[cell[1], cell[0]]
            if clearance > nav.layers.clearance_map[y, x]:
                choices.append((clearance - .15 * dist(p, ahead), p))
        if not choices:
            return steering
        waypoint = max(choices)[1]
        self.corner = at + .9, waypoint
        self.replans += 1
        return field.path_intent((me.map, waypoint), "detour")

    def resume_route(self, me, goal, field, enemies):
        """Leave padding in the direction of the route, without retracing into a loop."""
        from .field import segment_distance

        nav = self.nav
        if not nav or not goal or not me.map or field.exposed or field.unsafe(goal):
            return None
        cell = nav.cell(me.map)
        if not cell or nav.layers.is_walkable(*cell) or any(dist(me.map, e) < 45 for e in enemies):
            return None
        x, y = cell
        seen = set()
        fallback = None
        for exit_point in field.margin_exits(me.map, cell, sweep=True):
            source = nav.cell(exit_point)
            if source in seen:
                continue
            seen.add(source)
            target = self._destination(exit_point, goal, field)
            if not target:
                continue
            route = field.safe_route(exit_point, target)
            if len(route) < 2:
                continue
            if fallback is None and all(
                segment_distance(e, me.map, exit_point) >= 45 for e in enemies
            ):
                fallback = field.path_intent((me.map, exit_point), "clear_margin")
            length = dist(exit_point, route[1])
            if length < 2:
                continue
            for lead in (8, 5, 3):
                k = min(1., lead / length)
                p = tuple(a + (b - a) * k for a, b in zip(exit_point, route[1]))
                u, v = nav.cell(p)
                if (not nav.layers.is_walkable(u, v) or dist(me.map, p) > 10
                        or not field.clear(me.map, p)
                        or any(segment_distance(e, me.map, p) < 45 for e in enemies)):
                    continue
                box = nav.layers.binary_grid[min(y,v):max(y,v)+1, min(x,u):max(x,u)+1]
                if not box.any():
                    return field.path_intent((me.map, p), "resume_route")
        return fallback

    def rendezvous(self, me, point, at, field, enemies, *, escort=""):
        """Move to a configured safe meeting point, never to an invented ally."""
        from .field import segment_distance

        if not me.map or not self.nav or dist(me.map, point) < 9:
            return Steering("holding")
        cell = self.nav.cell(me.map)
        self._progress(me, escort or "rally", at)
        if self.attempts >= 3:
            return Steering("stuck_stop")
        if cell and not self.nav.layers.is_walkable(*cell):
            return self._return_to_lane(me, cell, field, enemies, point)
        if escort:
            point = self._destination(me.map, point, field)
            if not point:
                return Steering("rally_blocked")
        route = field.safe_route(me.map, point)
        if not route or any(
            segment_distance(e, a, b) < 35 for e in enemies for a, b in zip(route, route[1:])
        ):
            return Steering("rally_blocked")
        return field.path_intent(route, "rally")

    def _return_to_lane(self, me, cell, field, enemies, goal):
        """Retrace a recent free step or exit the margin along increasing clearance."""
        nav = self.nav
        x, y = cell
        if (
            nav.layers.binary_grid[y, x]
            or field.exposed
            or not me.screen
            or me.hp is None
            or me.hp < RETREAT_HP_THRESHOLD
            or any(dist(e, me.map) < 45 for e in enemies)
        ):
            return Steering("rally_blocked")
        for at, prior in reversed(field.trail):
            if field.at - at > 1.5:
                break
            target = nav.cell(prior)
            if not target or not nav.layers.is_walkable(*target) or dist(prior, me.map) > 8:
                continue
            # Verify the entire tiny return segment against the raw obstacle
            # layer, including corner neighbours. Never cross a wall or tower.
            u, v = target
            box = nav.layers.binary_grid[min(y, v) : max(y, v) + 1, min(x, u) : max(x, u) + 1]
            if not box.any() and field.clear(me.map, prior):
                return field.path_intent((me.map, prior), "return_to_lane")
        # A fresh spawn can start in the clearance margin without a trail.
        # Only step straight away from the obstacle, to the first free cell
        # in the rally component. Never snap across a wall or a blocked corner.
        dest = nav.cell(goal)
        if not dest or not nav.layers.is_walkable(*dest):
            return Steering("rally_blocked")
        options = list(field.margin_exits(me.map, cell, dest))
        if options:
            p = min(options, key=lambda q: dist(me.map, q) + dist(q, goal))
            return field.path_intent((me.map, p), "clear_margin")
        return Steering("rally_blocked")

    def leave_margin(self, me, field, enemies, goal, at):
        """A remembered enemy rules out a rally, but need not pin us to a wall."""
        from .field import segment_distance

        if not self.nav or not me.map or not me.screen or not me.hp or not enemies:
            return None
        cell, dest = self.nav.cell(me.map), self.nav.cell(goal)
        if (
            me.hp < RETREAT_HP_THRESHOLD or not cell or not dest
            or self.nav.layers.is_walkable(*cell) or not self.nav.layers.is_walkable(*dest)
        ):
            return None
        options = [
            p for p in field.margin_exits(me.map, cell, dest)
            if all(segment_distance(e, me.map, p) >= 45 for e in enemies)
        ]
        if not options:
            return None
        self._progress(me, "margin", at)
        if self.attempts >= 3:
            return Steering("stuck_stop")
        # Take just the first walkable step. Never use the remembered
        # position as a target or commit to a route through fog of war.
        if (
            self.heading and 0 < at - self.last_move <= .3
            and all(dist(e, me.map) >= 60 for e in enemies)
        ):
            # A distant threat can make two exits differ by a single pixel.
            # Prefer staying on course, but never relax the 45 px veto above.
            def alignment(p):
                return sum((b - a) * h for a, b, h in zip(me.map, p, self.heading)) / dist(me.map, p)

            target = max(options, key=alignment)
        else:
            target = max(options, key=lambda p: min(dist(e, p) for e in enemies))
        return field.path_intent((me.map, target), "clear_margin")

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

    def _approach(self, me, other, field):
        """Route to free ground near a portrait, never through its blocked centre."""
        return self._destination(me.map, other.map, field if other.key else None)

    def _destination(self, origin, goal, field):
        nav = self.nav
        start, end = nav.cell(origin), nav.cell(goal)
        if not start or not end or not nav.layers.is_walkable(*start):
            return None
        if nav.layers.is_walkable(*end):
            return goal
        if not field or field.unsafe(goal):
            return None
        # Hero icons are about 36–40 minimap pixels across. A portrait on a
        # wall is not evidence that the wall has disappeared. Stop on our
        # side, within the icon radius and in the same connected component.
        sites = field.cover_points(origin, goal, 21)
        return min(
            sites,
            key=lambda p: dist(p, goal) + 0.65 * dist(origin, p),
            default=None,
        )

    def _route(self, me, destination, field):
        start = self.nav.cell(me.map)
        end = self.nav.cell(destination)
        if start is None or end is None:
            return None
        route = self.nav.finder.find_path(start, end)
        if not route:
            return None
        if self.attempts in (1, 2) and len(route) >= 2:
            # A short 100 ms swipe can hit the same collider repeatedly.
            # Prefer a clear lateral exit; on a narrow lane only one side
            # may exist. Check both legs before committing to a detour.
            dx, dy = route[1][0] - start[0], route[1][1] - start[1]
            los = self.nav.finder._line_of_sight
            sign = 1 if self.attempts == 1 else -1
            for size in (6, -6, 4, -4, 2, -2):
                k = sign * size / max(1, hypot(dx, dy))
                side = (start[0] - round(dy * k), start[1] + round(dx * k))
                if not los(start, side) or not los(side, route[1]):
                    continue
                p = self.nav.pixel(side)
                if field and not (
                    field.clear(me.map, p) and field.clear(p, self.nav.pixel(route[1]))
                ):
                    continue
                route.insert(1, side)
                break
        return [self.nav.pixel(p) for p in route]

    def follow(self, me, other, at, *, field=None):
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
            destination = self._approach(me, other, field)
            if destination is None:
                self.no_route += 1
                return Steering("unreachable")
            self._progress(me, other.key or other.id, at)
            if self.attempts >= 3:
                return Steering("stuck_stop")
            nearby = destination != other.map
            if nearby and dist(me.map, destination) <= 3:
                return Steering("arrived")
            if field and field.hazards and not self.attempts and not close:
                route = field.safe_route(me.map, destination)
                if not route:
                    self.no_route += 1
                    return Steering("tower_blocked")
                return field.path_intent(route, "avoid_tower", goal=other.id)
            route = self._route(me, destination, field)
            if not route:
                self.no_route += 1
                return Steering("unreachable")
            if len(route) < 2:
                return Steering("arrived")
            if len(route) > 2 or not close or nearby:
                x, y = route[1]
                return steer(
                    ((x - me.map[0]) * self.scale[0], (y - me.map[1]) * self.scale[1]),
                    "detour" if self.attempts else "approach" if nearby else "map",
                    other.id,
                    route,
                )
        if close and me.map:
            projected = (
                me.map[0] + direct[0] / self.scale[0],
                me.map[1] + direct[1] / self.scale[1],
            )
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
