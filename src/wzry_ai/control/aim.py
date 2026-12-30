"""Targeted gestures use only relative directions derived from the current scene."""

from __future__ import annotations

from math import cos, dist, hypot, radians

from wzry_ai.config.hero_profiles import PROFILES, SkillType
from wzry_ai.detection.fusion import Entity

# Only these controls have a calibrated drag gesture. Other ally skills
# (e.g. Ming's ultimate) act on an already confirmed link.
GESTURES = {
    ("yao", "attach_teammate"): "r",
    ("mingshiyin", "cast_q"): "q",
    ("yao", "cast_q"): "q",
    ("caiwenji", "cast_e"): "e",
}
MIN_SEPARATION = cos(radians(22))


def in_range(offset, radii):
    dx, dy = offset
    width, up, down = radii
    return (dx / width) ** 2 + (dy / (up if dy < 0 else down)) ** 2 <= 1


def vector(me, other, scale):
    if me.screen and other.screen:
        return tuple(b - a for a, b in zip(me.screen, other.screen))
    if me.map and other.map:
        return tuple((b - a) * s for a, b, s in zip(me.map, other.map, scale))
    return None


def plan(key, action, me, target, entities, scale, enabled, *, attached=False):
    """Return () for an unambiguous tap, unit vector for drag, None for abstain."""
    button = GESTURES.get((key, action))
    if not button or not target or not me or not me.screen or not target.screen:
        return None
    profile = PROFILES[key]
    ally = profile.skills[action] == SkillType.ALLY
    if target.team != ("ally" if ally else "enemy") or target.hp == 0:
        return None
    if ally and (
        not target.key
        or target.hp is None
        or target.source != "both"
        or (target.association or 0) < 0.45
        or target.confidence < 0.8
    ):
        return None
    radii = (profile.attached_ranges if attached and profile.attached_ranges else profile.ranges)[
        button
    ]
    v = vector(me, target, scale)
    if not in_range(v, radii):
        return None
    length = hypot(*v)
    competing = []
    for other in entities:
        if other.team == "self" or other.id == target.id or other.hp == 0:
            continue
        if other.team != target.team and key != "mingshiyin":
            continue
        u = vector(me, other, scale)
        if u and in_range(u, radii):
            competing.append(u)
    if not competing and ally:
        return ()
    if not enabled:
        return None if ally else ()
    if length < 60 or target.confidence < 0.8:
        return None
    for u in competing:
        n = hypot(*u)
        if (
            n < 45
            or dist(v, u) < 70
            or sum(a * b for a, b in zip(u, v)) >= length * n * MIN_SEPARATION
        ):
            return None
    return tuple(x / length for x in v)


def safe_host(obs, host, scale):
    """Require an independently located healthy host and fresh positive shield evidence."""
    if not (
        host
        and host.key
        and host.map
        and host.screen
        and host.team == "ally"
        and host.source == "both"
        and host.hp is not None
        and host.hp >= 80
        and obs.arena_map
        and all(obs.fresh(k) for k in ("arena", "health", "icons", "minimap"))
        and obs.signals.get("form") == "attached"
        and obs.signals.get("shield") == "intact"
    ):
        return False
    own = [m for m in obs.minimap if m.team == "self" and m.confidence >= 0.8]
    if len(own) != 1 or own[0].key != "yao" or dist(own[0].point, host.map) > 4:
        return False
    if not any(
        m.team == "ally"
        and m.key == host.key
        and m.confidence >= 0.9
        and dist(m.point, host.map) < 0.01
        for m in obs.minimap
    ):
        return False
    if not any(
        b.team == "ally"
        and b.hp is not None
        and b.hp >= 80
        and b.confidence >= 0.9
        and dist(b.point, host.screen) < 0.01
        for b in obs.bars
    ):
        return False
    near_bar = any(
        b.team == "enemy"
        and b.hp != 0
        and b.confidence >= 0.8
        and dist(b.point, host.screen) < 1100
        for b in obs.bars
    )
    near_map = any(
        m.team == "enemy"
        and m.hp != 0
        and m.confidence >= 0.8
        and hypot(*((x - y) * s for x, y, s in zip(m.point, host.map, scale))) < 1100
        for m in obs.minimap
    )
    return not near_map and not near_bar


def verified(i, obs, decision, layout, backend):
    """Independently check evidence against the unmodified current observation."""
    key = decision.world.get("hero_key")
    if i.action == "detach":
        if not (
            key == "yao"
            and i.source == "rule"
            and not i.aim
            and i.target
            and decision.world.get("host_id") == i.target
            and decision.world.get("can_detach") is True
        ):
            return False
        try:
            (host,) = [Entity(**row) for row in decision.world["entities"] if row["id"] == i.target]
            return safe_host(obs, host, (1920 / layout.view[0], 1080 / layout.view[1]))
        except (TypeError, KeyError, ValueError):
            return False
    button = GESTURES.get((key, i.action))
    if not button:
        return not i.aim
    ally = PROFILES[key].skills[i.action] == SkillType.ALLY
    if not i.aim and not ally:
        return True
    if (
        not all(obs.fresh(k) for k in ("health", "icons", "minimap"))
        or obs.signals.get(button) != "ready"
    ):
        return False
    if i.source != "rule" or not i.target or ally and decision.world.get("protect") != i.target:
        return False
    if key == "yao" and ally and obs.signals.get("form") != "normal":
        return False
    if key == "mingshiyin" and obs.signals.get("link") not in {"none", "ally", "enemy"}:
        return False
    try:
        entities = [Entity(**row) for row in decision.world["entities"]]
        (me,) = [e for e in entities if e.team == "self"]
        (target,) = [e for e in entities if e.id == i.target]
        if not me.screen or not target.screen:
            return False
        anchor = "ally" if me.source == "host_anchor" else "self"

        def bar(team, point):
            return any(
                b.team == team and b.confidence >= 0.8 and b.hp != 0 and dist(point, b.point) < 0.01
                for b in obs.bars
            )

        if not bar(anchor, me.screen) or not bar(target.team, target.screen):
            return False
        if ally and not any(
            m.team == "ally"
            and m.key == target.key
            and m.confidence >= 0.8
            and dist(m.point, target.map) < 0.01
            for m in obs.minimap
        ):
            return False
        # Reintroduce raw bars/portraits missing from an untrusted proposal.
        for source, items in (("screen", obs.bars), ("map", obs.minimap)):
            for index, b in enumerate(items):
                if b.team == "self" or b.hp == 0 or b.confidence < 0.8:
                    continue
                if any(
                    e.team == b.team
                    and getattr(e, source)
                    and dist(getattr(e, source), b.point) < 1
                    and (not b.key or e.key == b.key)
                    for e in entities
                ):
                    continue
                entities.append(
                    Entity(
                        f"extra{source}{index}",
                        b.key,
                        b.team,
                        b.point if source == "map" else None,
                        b.point if source == "screen" else None,
                        b.hp,
                        b.confidence,
                        source,
                    )
                )
        expected = plan(
            key,
            i.action,
            me,
            target,
            entities,
            (1920 / layout.view[0], 1080 / layout.view[1]),
            backend == "scrcpy" and layout.aim_radius > 0,
            attached=obs.signals.get("form") == "attached",
        )
        return expected == i.aim
    except (KeyError, TypeError, ValueError, AttributeError):
        return False
