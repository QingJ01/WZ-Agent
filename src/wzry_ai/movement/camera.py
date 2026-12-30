"""Bounded local reactions when the minimap loses the player during a fight."""

from dataclasses import asdict, replace
from math import cos, dist, hypot, pi, sin

from wzry_ai.config.hero_profiles import PROFILES
from wzry_ai.control.aim import (
    BASIC_ATTACK_RANGE, attached_crowd, in_range, plan, spell_targets, visible_threat,
)
from wzry_ai.detection.attachment import landing_recent
from wzry_ai.detection.fusion import Entity
from wzry_ai.movement.field import segment_distance
from wzry_ai.runtime.contracts import Intent

CAMERA_WINDOW = 4.0
ESCAPE_WINDOW = 8.0
SECTORS = tuple((cos(i * pi / 12), sin(i * pi / 12)) for i in range(24))


def escape_recent(at, portrait, passive):
    """Allow a short retreat after an observed transformation straddles the deadline."""
    return 0 < at - portrait <= ESCAPE_WINDOW or (
        passive is not None and portrait < passive <= at
        and at - passive <= 5 and at - portrait <= 15
    )


def centered_player(bars):
    own = [b for b in bars if b.team == "self"]
    return (
        len(own) == 1
        and own[0].confidence >= 0.92
        and own[0].hp not in (None, 0)
        and dist(own[0].point, (969, 406)) <= 38
    )


class CameraTrack:
    """Keep recent identity separate from any inferred ground position."""

    def __init__(self, scale):
        self.scale = scale
        self.clear()

    def clear(self):
        self.at = -100.0
        self.passive = None
        self.origin = self.previous = self.recipient = None
        self.last_fix = None
        self.escape = None

    def observe(self, obs):
        # The passive removes the player's own bar. It may keep a recent
        # portrait eligible for escape, never for targeting or normal motion.
        if (
            obs.ui.state == "in_game" and not obs.ui.blocked
            and obs.signals.get("camera") == "disabled"
            and obs.signals.get("passive") == "deer"
            and obs.signals.get("roster") == "verified"
            and not any(x.team == "self" for x in (*obs.minimap, *obs.bars))
            and all(obs.fresh(k) for k in ("ui", "minimap", "health", "icons"))
            and escape_recent(obs.at, self.at, self.passive)
        ):
            self.passive = obs.at
        previous = self.previous
        self.previous = self.recipient = None
        escape, self.escape = self.escape, None
        if not (
            obs.ui.state == "in_game"
            and not obs.ui.blocked
            and obs.signals.get("roster") == "verified"
            and all(obs.fresh(k) for k in ("ui", "minimap", "health", "icons"))
            and obs.signals.get("form") in {"normal", "unknown"}
            and obs.signals.get("recall") != "casting"
            and centered_player(obs.bars)
        ):
            if (
                obs.ui.blocked
                or obs.ui.state not in {"unknown", "in_game"}
                or (
                    obs.signals.get("form") in {"attached", "deer"}
                    or obs.signals.get("recall") == "casting"
                    or any(b.team == "self" and b.hp == 0 for b in obs.bars)
                )
            ):
                self.clear()
            return
        own = [m for m in obs.minimap if m.team == "self"]
        if own:
            last = self.last_fix
            self.clear()
            if len(own) == 1 and own[0].key == "yao" and own[0].confidence >= 0.8:
                self.at = obs.at
                if own[0].confidence >= 0.9:
                    self.origin = own[0].point
                    self.last_fix = obs.at, self.origin
                elif (
                    last
                    and 0 < obs.at - last[0] <= 0.35
                    and dist(last[1], own[0].point) <= 5
                ):
                    # Retain the previous check for short steps, never for R.
                    self.last_fix = last
            return
        if obs.signals.get("camera") not in {"centered", "escape"}:
            return
        me = next(b for b in obs.bars if b.team == "self")
        nearby = [
            b
            for b in obs.bars
            if b.confidence >= 0.9 and b.hp and dist(b.point, me.point) < 1000
        ]
        enemies = [b.point for b in nearby if b.team == "enemy"]
        allies = [
            b for b in nearby if b.team == "ally" and dist(me.point, b.point) < 800
        ]
        if escape and not 0 < obs.at - escape[0] <= 0.24:
            escape = None
        if enemies and (
            len(enemies) > 1
            or not allies
            or me.hp < 65
            or obs.signals["camera"] == "escape"
            or obs.signals.get("form") != "normal"
        ):
            guard = (
                me.hp >= 65
                and len(allies) >= len(enemies)
                and obs.signals["camera"] == "centered"
                and obs.signals.get("form") == "normal"
            )
            self.escape = obs.at, _exit(me.point, enemies, allies, escape, guard)
        elif (
            escape and obs.signals["camera"] == "centered"
            and not any(b.team == "enemy" and b.hp == 0 for b in obs.bars)
            and all(
                dist(me.point, p) > 700
                and sum((b - a) * v for a, b, v in zip(me.point, p, escape[1])) <= 0
                for p in enemies
            )
        ):
            # A teammate bar can blink at the edge of a fight. Finish
            # the same short step away from a distant threat, never renew it.
            self.escape = escape
        if not (
            self.origin
            and 0 < obs.at - self.at <= 2
            and obs.signals.get("camera") == "centered"
            and obs.signals.get("form") == "normal"
            and obs.signals.get("r") == "ready"
        ):
            return
        # The last player point is only a consistency check. The recipient
        # must be unique in BOTH live views, twice, with a compatible offset.
        bars = [
            b
            for b in obs.bars
            if b.team == "ally"
            and b.confidence >= 0.8
            and dist(me.point, b.point) < 850
        ]
        peers = [
            m
            for m in obs.minimap
            if m.team == "ally"
            and m.confidence >= 0.8
            and dist(self.origin, m.point) <= 55
        ]
        if len(bars) != 1 or len(peers) != 1:
            return
        bar, peer = bars[0], peers[0]
        offset = tuple(b - a for a, b in zip(me.point, bar.point))
        projected = tuple(
            (b - a) * s for a, b, s in zip(self.origin, peer.point, self.scale)
        )
        if not (
            peer.key
            and peer.confidence >= 0.92
            and bar.confidence >= 0.92
            and bar.hp
            and (not bar.key or bar.key == peer.key)
            and dist(offset, projected) <= 135
            and in_range(offset, PROFILES["yao"].ranges["r"])
        ):
            return
        self.previous = obs.at, peer, bar
        if previous and (
            0 < obs.at - previous[0] <= 0.25
            and previous[1].key == peer.key
            and dist(previous[1].point, peer.point) <= 8
            and dist(previous[2].point, bar.point) < 115
        ):
            self.recipient = peer, bar

    def permits(self, action, field):
        """Don't initiate a forward step or fly to a teammate inside a known tower."""
        if action.action == "basic_attack":
            return (
                not field.exposed and self.last_fix is not None
                and not field.in_enemy_tower(self.last_fix[1])
            )
        if action.action == "attach_teammate":
            return self.recipient is not None and not field.unsafe(
                self.recipient[0].point
            )
        if action.action != "move":
            return True
        if not self.last_fix:
            return action.reason == "camera_retreat"
        origin = self.last_fix[1]
        ahead = tuple(p + 8 * v for p, v in zip(origin, action.point))
        if action.reason == "camera_retreat":
            return all(
                segment_distance(t.point, origin, ahead) >= dist(origin, t.point) - 0.01
                and dist(ahead, t.point) > dist(origin, t.point)
                if dist(origin, t.point) <= t.radius
                else segment_distance(t.point, origin, ahead) > t.radius
                for t in field.hazards
            )
        nav = field.nav
        if field.exposed or not nav or not field.clear(origin, ahead):
            return False
        start, end = nav.cell(origin), nav.cell(ahead)
        return bool(start and end and nav.finder._line_of_sight(start, end))


def _exit(me, enemies, allies, previous, guard):
    """Prefer space from the closest pursuer, then support and a steady heading."""
    # Among safe exits, stay near the injured teammate under pressure. Do
    # not turn a withdrawal into a chase across the enemy front.
    cover = None
    if guard:
        cover = min(
            (
                b
                for b in allies
                if b.hp < 65
                and dist(me, b.point) <= 560
                and any(dist(p, b.point) <= 600 for p in enemies)
            ),
            key=lambda b: (b.hp, dist(me, b.point)),
            default=None,
        )
    nearest = min(dist(me, p) for p in enemies)

    def score(direction):
        x, y = direction
        end = me[0] + 175 * x, me[1] + 175 * y
        gaps = [dist(end, p) for p in enemies]
        support = min((dist(end, b.point) for b in allies), default=0)
        if cover and min(gaps) >= nearest:
            support += 3 * (dist(end, cover.point) - dist(me, cover.point))
        alignment = x * previous[1][0] + y * previous[1][1] if previous else 0
        cut = max(min(120, dist(me, p)) - segment_distance(p, me, end) for p in enemies)
        return (
            min(gaps)
            + 0.15 * sum(gaps) / len(gaps)
            - 0.14 * support
            + 32 * alignment
            - 2 * max(0, cut)
        )

    return max(SECTORS, key=score)


def _motion(me, allies, enemies, age, normal, escape, *, in_reach=False):
    """Short relative steering only. Never route using a stale position."""
    lateral = False
    if escape:
        mode = "camera_retreat"
        x, y = escape[1]
    elif not enemies:
        if not normal or me.hp < 65 or not allies:
            return "camera_hold", ()
        closest = min(allies, key=lambda a: dist(me.screen, a.screen))
        ally = min(allies, key=lambda a: (a.hp, dist(me.screen, a.screen)))
        if age > (1.6 if len(allies) > 1 else 0.8):
            if dist(me.screen, closest.screen) > (420 if len(allies) > 1 else 220):
                return "camera_hold", ()
            ally = closest
        x, y = (b - a for a, b in zip(me.screen, ally.screen))
        if hypot(x, y) > 420:
            mode = "camera_follow"
        else:
            if hypot(x, y) >= 150:
                mode = "camera_space"
                lateral = True
                x, y = -y, x
            else:
                mode = "camera_separate"
                x, y = -x, -y
    else:
        if not allies or not normal:
            return "camera_hold", ()
        dx, dy = (b - a for a, b in zip(me.screen, enemies[0].screen))
        ally = min(allies, key=lambda a: a.hp)
        x, y = (b - a for a, b in zip(me.screen, ally.screen))
        x, y = 0.7 * x + 0.3 * dx, 0.7 * y + 0.3 * dy
        # A newly visible ally can pull the joystick straight back into
        # the opponent. Once in sword range, strafe on the ally's side
        # instead. Keep any existing outward movement and all escapes.
        if in_reach and x * dx + y * dy > 0:
            # Near the centre line prefer a fixed side over pixel jitter.
            side = -1 if dx * y - dy * x < -24 * hypot(dx, dy) else 1
            x, y = -side * dy, side * dx
            lateral = True
        elif hypot(x, y) < 90:
            x, y = -dy, dx
        mode = "camera_cover"
    length = hypot(x, y)
    if length <= 0.0001:
        return mode, ()
    move = Intent("move", mode, 40, point=(x / length, y / length), ttl_ms=190)
    # The engine checks each direction against the map. Only sidesteps
    # have a second safe candidate, never reverse a retreat or approach.
    if lateral:
        return mode, (move, replace(move, point=tuple(-v for v in move.point)))
    return mode, (move,)


def _escape_evidence(obs):
    """A wounded overlay may obscure R. It never grants a skill cast."""
    signals = obs.signals
    pair = signals.get("q"), signals.get("e")
    if signals.get("form") == "unknown":
        if "cooldown" in pair:
            # Keep observing without input when a threat disappears. A
            # retreat still needs the independently checked short-lived exit.
            return signals.get("r") != "ready"
        return pair == ("ready", "ready") and any(
            b.team == "self" and b.hp and b.hp < 30 for b in obs.bars
        )
    return signals.get("form") == "normal" and (
        "ready" in pair
        or signals.get("r") == "ready" and (
            pair == ("cooldown", "cooldown")
            or "cooldown" in pair
            and any(b.team == "self" and b.hp and b.hp < 30 for b in obs.bars)
        )
    )


def camera_actions(obs, track, aim, *, rider=None):
    """Recomputed at both boundaries. Never supply a map position or renew identity."""
    if not (
        obs.ui.state == "in_game"
        and not obs.ui.blocked
        and obs.ui.confidence >= 0.9
        and obs.signals.get("roster") == "verified"
        and obs.signals.get("recall") != "casting"
        and all(obs.fresh(k) for k in ("health", "icons", "ui", "minimap"))
        and not any(m.team == "self" for m in obs.minimap)
    ):
        return None
    attached = rider is not None and rider.center is not None
    form = obs.signals.get("form")
    mode = obs.signals.get("camera")
    escape_only = False
    if attached:
        if rider.center_at != obs.at or form != "attached":
            return None
    else:
        if form not in {"normal", "unknown"}:
            return None
        if mode == "centered":
            if not 0 < obs.at - track.at <= CAMERA_WINDOW:
                return None
        elif not (
            escape_recent(obs.at, track.at, track.passive)
            or rider is not None
            and landing_recent(obs.at, rider.last_ride, rider.disabled_at, rider.passive_at)
        ):
            return None
        elif mode == "disabled":
            if any(b.team == "self" and not b.hp for b in obs.bars):
                return None
            return dict(
                hero_key="yao",
                camera=True,
                navigation="camera_disabled",
                battle="wait",
                form=form,
                entities=[],
                protect=None,
            ), []
        elif mode == "escape" and _escape_evidence(obs):
            escape_only = True
        else:
            return None
        if not centered_player(obs.bars):
            return None
    entities = [
        Entity(f"bar{i}", b.key, b.team, None, b.point, b.hp, b.confidence, "screen")
        for i, b in enumerate(obs.bars)
        if b.confidence >= 0.9 and b.hp not in (None, 0)
    ]
    if attached:
        me = Entity(
            "rider", "yao", "self", None, rider.center, None, 0.92, "host_anchor"
        )
        entities.append(me)
    else:
        me = next(e for e in entities if e.team == "self")
    enemies = sorted(
        (e for e in entities if e.team == "enemy" and dist(e.screen, me.screen) < 1000),
        key=lambda e: dist(e.screen, me.screen),
    )
    allies = [
        a for a in entities if a.team == "ally" and dist(a.screen, me.screen) < 800
    ]
    actions = []
    protect = recipient = None
    if not attached and not escape_only and track.recipient and enemies:
        peer, bar = track.recipient
        ally = next(a for a in allies if a.screen == bar.point)
        if any(
            dist(e.screen, ally.screen) < 800 or dist(e.screen, me.screen) < 800
            for e in enemies
        ):
            recipient = replace(
                ally,
                id="camera_" + peer.key,
                key=peer.key,
                map=peer.point,
                source="both",
                association=min(peer.confidence, bar.confidence),
            )
            entities[entities.index(ally)] = recipient
            gesture = plan(
                "yao", "attach_teammate", me, recipient, entities, track.scale, aim
            )
            if gesture is not None:
                protect = recipient.id
                actions.append(
                    Intent(
                        "attach_teammate",
                        "camera_shield",
                        94,
                        target=protect,
                        expected=("form=attached",),
                        aim=gesture,
                        ttl_ms=190,
                    )
                )
    targets = spell_targets(obs, enemies)
    sword = None
    if (
        not attached and not escape_only and not track.escape
        and len(enemies) == 1 and obs.signals.get("attack") == "ready"
    ):
        sword = visible_threat(me, targets, BASIC_ATTACK_RANGE, recipient)
    mode = "camera_attached"
    if not attached:
        mode, moves = _motion(
            me,
            allies,
            enemies,
            obs.at - track.at,
            obs.signals.get("form") == "normal" and not escape_only,
            track.escape,
            in_reach=sword is not None,
        )
        actions.extend(moves)
    if enemies and not escape_only:
        if mode == "camera_cover" and sword:
            actions.append(Intent("basic_attack", "camera_enemy", 20, target=sword.id, ttl_ms=190))
        for button in ("q", "e"):
            action = "cast_" + button
            if (
                obs.signals.get(button) != "ready"
                or not attached
                and obs.signals.get("form") != "normal"
            ):
                continue
            ranges = (
                PROFILES["yao"].attached_ranges if attached else PROFILES["yao"].ranges
            )
            target = visible_threat(me, targets, ranges[button], recipient)
            if not target:
                continue
            direction = (
                plan(
                    "yao", action, me, target, entities, (1, 1), aim, attached=attached
                )
                if button == "q"
                else ()
            )
            if direction is not None:
                actions.append(
                    Intent(
                        action,
                        "camera_enemy",
                        55 if button == "q" else 60 if attached and attached_crowd(me, targets) else 50,
                        target=target.id,
                        aim=direction,
                        ttl_ms=190,
                    )
                )
    return dict(
        hero_key="yao",
        camera=True,
        navigation=mode,
        hp_raw=me.hp,
        battle="retreat"
        if mode == "camera_retreat"
        else "fight"
        if enemies
        else "follow",
        form=obs.signals.get("form"),
        protect=protect,
        entities=[asdict(e) for e in entities],
    ), actions
