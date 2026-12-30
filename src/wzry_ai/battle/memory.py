"""Evidence scoped to one match. No implicit targets from old measurements."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, replace
from math import dist, hypot
from statistics import median

from wzry_ai.config.base import RETREAT_HP_THRESHOLD, SAFE_DISTANCE_FOR_RECALL
from wzry_ai.detection.fusion import project_from_host
from wzry_ai.movement.navigation import delta


class HealthHistory:
    """Smoothed display values, short-window trends, rapid response to large hits."""

    window = 0.72

    def __init__(self):
        self.rows = {}
        self.filtered = {}
        self.low_count = 0
        self.prior = None
        self.hurt = False

    def prime(self, obs):
        # Even while the identity is being confirmed we can count a low reading.
        if obs is None or not obs.fresh("health"):
            return
        own = [d for d in obs.bars if d.team == "self" and d.confidence >= 0.9 and d.hp is not None]
        if len(own) == 1 and 0 < own[0].hp < RETREAT_HP_THRESHOLD:
            self.prior = obs.at

    def update(self, entities, now):
        rates = {}
        out = []
        live = set()
        self.hurt = False
        previous_low = self.low_count
        self.low_count = 0
        for e in entities:
            if e.hp is None or e.hp == 0:
                if e.team == "self":
                    self.prior = None
                out.append(e)
                continue
            live.add(e.id)
            rows = self.rows.setdefault(e.id, deque(maxlen=64))
            while rows and now - rows[0][0] > self.window:
                rows.popleft()
            if rows and rows[-1][0] >= now:
                rows.clear()
            hp = e.hp
            if e.team == "self":
                previous = (
                    previous_low
                    if rows
                    else int(self.prior is not None and 0 < now - self.prior <= 0.65)
                )
                self.low_count = previous + 1 if hp < RETREAT_HP_THRESHOLD else 0
                self.prior = None
            raw = hp
            if rows:
                dt = now - rows[0][0]
                base = median([v for t, v in list(rows)[:3] if t < now - 0.25] or [rows[0][1]])
                drop = base - raw
                rate = (raw - base) / max(dt, 0.02)
                # An isolated 1–2 point wobble is not damage, even at high FPS.
                burst = rows[-1][1] - raw >= 6
                sustained = drop >= 3 and (rate <= -5 or drop >= 5)
                if e.team == "self":
                    self.hurt = burst or sustained
                if abs(drop) >= 3:
                    rates[e.id] = round(rate, 4)
                # Keep major changes and bursts immediately visible to lifesaving rules.
                before = self.filtered[e.id]
                if abs(raw - before) < 6 and not (
                    e.team == "self" and raw < RETREAT_HP_THRESHOLD <= before
                ):
                    hp = round(0.45 * raw + 0.55 * before, 3)
            self.filtered[e.id] = hp
            rows.append((now, raw))
            out.append(replace(e, hp=hp))
        for key in set(self.rows) - live:
            self.rows.pop(key, None)
            self.filtered.pop(key, None)
        return out, rates


@dataclass(frozen=True)
class Sighting:
    position: tuple[float, float]
    at: float


class ThreatMemory:
    """Recent enemy uncertainty can veto a recall, never authorize a skill."""

    lifetime = 6.0
    # Rounded median displacement of visible enemies in practice clips.
    # This is an uncertainty estimate, not a bound on hero movement.
    speed = 9.0  # pixels per second in the 360 x 380 minimap

    def __init__(self, scale):
        self.scale = scale
        self.history = {}
        self.candidates = {}
        self.missing = []

    def update(self, me, enemies, now):
        observed = set()
        candidates = {}
        for enemy in enemies:
            name = enemy.key or enemy.id
            if enemy.hp == 0:
                self.history.pop(name, None)
                continue
            p = enemy.map
            if p is None and me.map and me.screen and enemy.screen:
                dx, dy = delta(me, enemy, self.scale)
                p = (me.map[0] + dx / self.scale[0], me.map[1] + dy / self.scale[1])
            if p:
                track = Sighting(p, now)
                prior = self.candidates.get(name)
                candidates[name] = track
                # Close contact immediately vetoes recall. A distant one-frame
                # identity swap cannot invent a second moving threat.
                if dist(me.map, p) <= SAFE_DISTANCE_FOR_RECALL / min(self.scale) or (
                    prior and 0 < now - prior.at <= 0.5 and dist(p, prior.position) <= 16
                ):
                    self.history[name] = track
                    observed.add(name)
        self.candidates = candidates
        self.missing = []
        for key, item in list(self.history.items()):
            elapsed = now - item.at
            if elapsed >= self.lifetime or elapsed < 0:
                del self.history[key]
            elif key not in observed:
                radius = elapsed * self.speed
                distance = dist(me.map, item.position)
                self.missing.append(
                    {
                        "key": key,
                        "map": item.position,
                        "age": round(elapsed, 3),
                        "uncertainty": round(radius, 2),
                        "danger": distance <= radius + SAFE_DISTANCE_FOR_RECALL / min(self.scale),
                    }
                )
        return any(x["danger"] for x in self.missing)


def attachment_anchor(me, entities, scale, attached):
    """Position-only fallback. Never copy the host's health onto the player.

    A lone near-centre bar and an unambiguous nearby allied portrait are
    required. A broad match is enough for local area effects. Only tight
    colocation in both planes can identify the recipient.
    """
    origin = "self" if me.screen else "unknown"
    if not attached:
        return me, entities, origin, None
    portraits = [
        a
        for a in entities
        if a.team == "ally"
        and a.key
        and a.map
        and a.hp != 0
        and a.confidence >= 0.9
        and dist(a.map, me.map) <= 13
    ]
    if len(portraits) > 1:
        portraits.sort(key=lambda p: dist(me.map, p.map))
        # A second unit elsewhere on screen is not an overlapping portrait.
        # Credit only a tight, isolated coincidence, plus the separate bar test below.
        if dist(me.map, portraits[0].map) > 2 or dist(me.map, portraits[1].map) < 10:
            return me, entities, origin, None
        portraits = portraits[:1]
    if len(portraits) != 1:
        return me, entities, origin, None
    candidate = portraits[0]
    if me.screen:
        matched = (
            candidate.screen
            and dist(me.screen, candidate.screen) < 115
            and candidate.source == "both"
        )
        actual = candidate.id if matched and dist(me.map, candidate.map) <= 4 else None
        return me, entities, origin, actual
    bars = [
        a
        for a in entities
        if a.team == "ally"
        and a.screen
        and a.confidence >= 0.9
        and a.hp != 0
        and hypot((a.screen[0] - 960) / 220, (a.screen[1] - 475) / 160) <= 1
    ]
    if len(bars) > 1 and dist(candidate.map, me.map) <= 2:
        bars.sort(key=lambda e: dist((960, 475), e.screen))
        if dist((960, 475), bars[0].screen) <= 55 and dist((960, 475), bars[1].screen) > 140:
            bars = bars[:1]
    if len(bars) != 1:
        return me, entities, "unknown", None
    anchor = bars[0]
    if anchor.key and anchor.key != candidate.key:
        return me, entities, "unknown", None
    # Both independent offsets should agree with an approximately centred camera.
    ux = (candidate.map[0] - me.map[0]) * scale[0]
    uy = (candidate.map[1] - me.map[1]) * scale[1]
    if dist((960 + ux, 475 + uy), anchor.screen) > 160:
        return me, entities, "unknown", None
    tight = dist(candidate.map, me.map) <= 4 and dist((960, 475), anchor.screen) <= 115
    reference = replace(me, screen=anchor.screen, hp=None, source="host_anchor")
    updated = []
    for e in entities:
        if e.id == me.id:
            updated.append(reference)
        elif tight and e.id == candidate.id:
            updated.append(
                replace(
                    candidate,
                    screen=anchor.screen,
                    hp=anchor.hp,
                    source="both",
                    confidence=min(candidate.confidence, anchor.confidence),
                    association=0.8,
                )
            )
        elif not (tight and e.id == anchor.id):
            updated.append(e)
    if tight:
        host = next(e for e in updated if e.id == candidate.id)
        updated = project_from_host(updated, host, scale)
    return reference, updated, "host", candidate.id if tight else None
