"""Short-lived position evidence when either of two overlapping portraits disappears."""

from dataclasses import dataclass
from math import dist

# The calibrated training camera takes up to ~2.5s to catch a sprinting
# teammate. This is a read-only window, never a position or skill witness.
PHONE_CAMERA_WAIT = 3.0
# A camera sweep across overlapping allies took 1.28 s before the
# centred health bar reappeared. Only the episode can wait across it.
CENTER_WAIT = 1.5
# Includes the half-second disabled HUD immediately after losing the shield.
LANDING_WINDOW = 6.0
# Used only to wait for the end of a positively identified, uninterrupted
# ride. Never an extension of a skill or movement window.
MAX_RIDE_WAIT = 75.0


def landing_recent(at, ride, disabled, passive=None):
    """A passive transformation may span the deadline. Never restart the clock."""
    return ride is not None and 0 < at - ride <= LANDING_WINDOW + 4 and (
        at - ride <= LANDING_WINDOW
        or at - ride <= LANDING_WINDOW + 2
        and disabled is not None and ride < disabled <= at and at - disabled <= .65
        or passive is not None and ride < passive <= at and at - passive <= 4
    )


def parse_rider_marker(value):
    """Decode only a hero key and two integer minimap coordinates."""
    if not isinstance(value, str) or len(value) > 64:
        return None
    fields = value.split(",")
    if len(fields) != 3:
        return None
    key, x, y = fields
    if not key or not all(s.isascii() and s.isdecimal() and len(s) <= 3 for s in (x, y)):
        return None
    point = int(x), int(y)
    if 20 <= point[0] < 338 and 20 <= point[1] < 340:
        return key, point
    return None


@dataclass(frozen=True)
class Overlap:
    missing: str
    position: tuple
    anchor: tuple
    host: str = ""


class RiderTrack:
    """The decision and transport each keep an independent, frame-local witness."""

    def __init__(self, scale):
        self.scale = scale
        self.clear()

    def clear(self):
        self.last_ride = None
        self.disabled_at = None
        self.passive_at = None
        self._clear_center()
        self._clear_map()

    def _clear_center(self):
        self.flight_at = self.last_form_at = self.center_at = None
        self.pending_pair = self.pair_center = None
        self.marked_pan = None
        self.center_mark = None
        self.takeoff_target = self.takeoff_track = None
        self.takeoff_verified_at = None
        self.confirmed_host = ""
        self.center = self.last_anchor = None

    def camera_recent(self, at):
        return self.last_anchor is not None and 0 <= at - self.last_anchor <= CENTER_WAIT

    def _takeoff_limit(self, at):
        # A pair on the requested host is insufficient to cast. If the
        # portraits stack immediately afterwards, allow one more bounded
        # recheck while the live mount icon and centre bar stay visible.
        if (
            self.pending_pair is not None and self.request and not self.reacquiring
            and self.flight_at == self.request[2] and not self.confirmed_host
            and 0 < at - self.pending_pair <= 6 and self.pair_center is not None
            and 0 <= at - self.pair_center <= .35
        ):
            return 12
        return 8

    def _clear_map(self):
        self.seen = None
        self.request = None
        self.candidate = None
        self.takeoff_at = None
        self.recheck = None
        self.reacquiring = False
        self.takeoff_window = 1.2

    def transitioning(self, at):
        # Never authorizes input. Only a fresh, positive form reading can
        # keep a pending takeoff alive past the initial animation.
        if self.camera_recent(at) or self.last_ride is not None and 0 <= at - self.last_ride <= .65:
            return True
        if self.request and self.takeoff_at is not None:
            # Two early glimpses followed by camera shake should not
            # shorten the original receipt window. A new gap still resets
            # the consecutive observations needed to confirm a host.
            if (
                self.takeoff_window == PHONE_CAMERA_WAIT and not self.reacquiring
                and 0 < at - self.request[2] <= self.takeoff_window
            ):
                return True
            return (
                0 < at - self.takeoff_at <= 0.5
                and 0 < at - self.request[2] <= self._takeoff_limit(at)
            )
        prior = self.seen or self.request or self.candidate
        limit = 1.2
        if self.seen:
            limit = max(1.5, self.takeoff_window)
        elif self.request:
            limit = self.takeoff_window
        return bool(prior and 0 < at - prior[2] <= limit)

    def bridging(self, obs):
        # Only holds the episode during a short gap. Never an action witness.
        return (
            (
                self.camera_recent(obs.at) or self.last_ride == obs.at
                # A long ride can outlive MAX_RIDE_WAIT while the camera
                # pans. Hold identity briefly on a continuous blue HUD,
                # without renewing the cast centre or landing timestamp.
                or self.confirmed_host and self.last_form_at == obs.at
                and self.last_anchor is not None and 0 < obs.at - self.last_anchor <= 10
                or self.marked_pan is not None and self.last_form_at == obs.at
                and 0 <= obs.at - self.marked_pan <= 4
                or self.seen is not None
                and 0 < obs.at - self.seen[2] <= max(1.5, self.takeoff_window)
                or self.request is not None
                and (self.takeoff_at == obs.at or 0 < obs.at - self.request[2] <= self.takeoff_window)
            )
            and obs.fresh("icons")
            and obs.signals.get("form") == "attached"
        )

    def _approach(self, obs, me, allies):
        # Observational replays have no R receipt. Remember an unambiguous
        # teammate only when both views independently agree before takeoff.
        if me.confidence < 0.9 or obs.signals.get("r") != "ready":
            return None
        own = [
            b
            for b in obs.bars
            if b.team == "self" and b.confidence >= 0.9 and b.hp not in (0, None)
        ]
        bars = [
            b
            for b in obs.bars
            if b.team == "ally" and b.confidence >= 0.9 and b.hp not in (0, None)
        ]
        near = [a for a in allies if dist(me.point, a.point) <= 32]
        if len(own) != 1 or len(bars) != 1 or len(near) != 1:
            return None
        peer = near[0]
        if (
            not peer.key
            or peer.confidence < 0.9
            or bars[0].key
            and bars[0].key != peer.key
        ):
            return None
        expected = tuple(
            p + (v - u) * s
            for p, u, v, s in zip(own[0].point, me.point, peer.point, self.scale)
        )
        if dist(expected, bars[0].point) <= 135:
            return peer.key, peer.point, obs.at
        return None

    def sent(self, obs, decision, target):
        # An actual R receipt can bridge the first hidden frame, never confirm a hit.
        for e in decision.world.get("entities", ()):
            if e["id"] == target and e["team"] == "ally" and e["key"] and e["map"]:
                self.clear()
                self.request = (e["key"], e["map"], obs.at)
                # A long flight to the edge of the camera took 1.47 s on
                # the phone. The extra wait is actionless, never a hit.
                if obs.signals.get("roster") == "verified":
                    self.takeoff_window = PHONE_CAMERA_WAIT
                    self.flight_at = obs.at
                    self.takeoff_target = self.request[:2]
                return

    def _track_takeoff(self, obs, near, prior):
        """Track a short ride for landing only. Neither observation identifies a host."""
        if self.confirmed_host or not self.takeoff_target or obs.at - self.flight_at > PHONE_CAMERA_WAIT:
            return
        name, point = self.takeoff_target
        peers = [m for m in obs.minimap if m.team == "ally" and m.key == name]
        if obs.signals.get("rider_host", name) != name or obs.signals.get("rider_marker"):
            return
        if len(near) == 1 and near[0].hp and near[0].confidence >= .92:
            source = "bar"
        elif (
            not near and len(peers) == 1 and peers[0].confidence >= .9
            and dist(point, peers[0].point) <= 24 and obs.signals.get("r") == "ready"
        ):
            source = "portrait"
        else:
            return
        count = 1
        if prior and prior[0] == source and 0 < obs.at - prior[1] <= .25:
            count += prior[2]
        self.takeoff_track = source, obs.at, count
        if count >= 3:
            self.takeoff_verified_at = obs.at

    def _observe_landing(self, obs):
        own_bars = [b for b in obs.bars if b.team == "self"]
        if (
            not self.confirmed_host and self.flight_at is not None
            and self.takeoff_verified_at is not None
            and 0 < obs.at - self.takeoff_verified_at <= .25
            and 1 < obs.at - self.flight_at <= PHONE_CAMERA_WAIT
            and obs.signals.get("camera") in {"disabled", "escape"}
            and obs.signals.get("form") in {"normal", "unknown"}
            and obs.signals.get("roster") == "verified"
            and obs.ui.state == "in_game" and not obs.ui.blocked
            and all(obs.fresh(k) for k in ("ui", "icons", "health", "minimap"))
            and not any(m.team == "self" for m in obs.minimap)
            and len(own_bars) == 1 and own_bars[0].hp and own_bars[0].confidence >= .92
            and dist(own_bars[0].point, (969, 406)) <= 38
        ):
            # The shield can break before the face is identified. The
            # R, blue form, repeated bar or nearby requested portrait and
            # immediate green landing are evidence for escape only.
            self.last_ride = self.takeoff_verified_at
        if (
            obs.signals.get("camera") == "disabled" and obs.signals.get("roster") == "verified"
            and obs.ui.state == "in_game" and not obs.ui.blocked
            and all(obs.fresh(k) for k in ("ui", "icons", "health", "minimap"))
            and not any(m.team == "self" for m in obs.minimap)
            and landing_recent(obs.at, self.last_ride, self.disabled_at, self.passive_at)
        ):
            self.disabled_at = obs.at
            if obs.signals.get("passive") == "deer" and not any(b.team == "self" for b in obs.bars):
                self.passive_at = obs.at

    def observe(self, obs):
        self._observe_landing(obs)
        self._observe_center(obs)
        overlap = self._observe_map(obs)
        marker = parse_rider_marker(obs.signals.get("rider_marker"))
        if self.flight_at is not None and overlap and overlap.host:
            self.confirmed_host = overlap.host
        # A confirmed ride can outlast the map/host tracking window. Keep
        # waiting without input only while the actual attached HUD persists.
        # This time cannot renew the host anchor or authorize casts.
        if (
            self.confirmed_host and self.last_form_at == obs.at
            and (
                obs.at - self.flight_at <= MAX_RIDE_WAIT
                or self.last_anchor == obs.at
                or overlap and overlap.host == self.confirmed_host
            )
            and obs.signals.get("rider_host", self.confirmed_host) == self.confirmed_host
        ):
            self.last_ride = obs.at
        elif (
            obs.ui.blocked or obs.ui.state not in {"unknown", "in_game"}
            or (
                any(m.team == "self" and (obs.ui.state == "in_game" or m.confidence >= .9)
                    for m in obs.minimap) and not self._passive_overlap(obs)
            )
            or any(b.team == "self" and b.hp == 0 for b in obs.bars)
            or obs.signals.get("form") == "deer"
            or obs.signals.get("form") == "attached" and not (
                # A few obscured frames just before shield break must not
                # erase a verified landing. Keep, but never advance, its time.
                self.confirmed_host and self.last_form_at == obs.at
                and self.last_ride is not None and 0 < obs.at - self.last_ride <= .45
                and self.camera_recent(obs.at)
                and obs.signals.get("rider_host", self.confirmed_host) == self.confirmed_host
                and (not obs.signals.get("rider_marker") or (
                    marker is not None and marker[0] == self.confirmed_host
                ))
            )
        ):
            self.last_ride = None
        return overlap

    def _passive_overlap(self, obs):
        """Abstain without erasing or advancing a previously verified landing."""
        return (
            obs.ui.state == "unknown" and obs.ui.source == "passive_overlap"
            and self.passive_at is not None and 0 < obs.at - self.passive_at <= .45
            and landing_recent(obs.at, self.last_ride, self.disabled_at, self.passive_at)
            and all(obs.fresh(k) for k in ("ui", "minimap", "health"))
            and sum(m.team == "self" for m in obs.minimap) == 1
            and not any(b.team == "self" for b in obs.bars)
            and sum(b.team == "enemy" and b.confidence >= .9 and bool(b.hp) for b in obs.bars) >= 2
        )

    def _observe_center(self, obs):
        """An actual takeoff and continuous blue HUD can anchor local spells only."""
        self.center = None
        prior_mark, self.center_mark = self.center_mark, None
        prior_track, self.takeoff_track = self.takeoff_track, None
        verified, self.takeoff_verified_at = self.takeoff_verified_at, None
        if self.flight_at is None:
            return
        if (
            obs.ui.blocked or obs.ui.state not in {"in_game", "unknown"}
            or obs.ui.state == "in_game" and any(
                m.team == "self" and m.key != "yao" for m in obs.minimap
            )
            or self.last_form_at is None and obs.at - self.flight_at > PHONE_CAMERA_WAIT
            or self.last_form_at is not None and obs.at - self.last_form_at > CENTER_WAIT
            or any(b.team == "self" and b.hp == 0 for b in obs.bars)
            or obs.fresh("icons") and (
                obs.signals.get("form") == "deer"
                or self.last_form_at is not None and obs.signals.get("form") == "normal"
            )
        ):
            self._clear_center()
            return
        if not (
            obs.ui.state == "in_game" and obs.ui.confidence >= .9
            and obs.signals.get("roster") == "verified"
            and obs.signals.get("form") == "attached"
            and all(obs.fresh(k) for k in ("ui", "icons", "minimap", "health"))
            and not any(m.team == "self" for m in obs.minimap)
            and not any(b.team == "self" for b in obs.bars)
        ):
            self.center_at = None
            return
        self.last_form_at = obs.at
        # On a long ride, the camera pans before the host crosses back
        # through centre. A matching marker with an off-centre bar can
        # keep us waiting, never supply a cast anchor or landing time.
        if (
            self.confirmed_host and obs.signals.get("rider_host") == self.confirmed_host
            and sum(m.team == "ally" and m.key == self.confirmed_host
                    and m.confidence >= .9 for m in obs.minimap) == 1
            and sum(b.team == "ally" and b.confidence >= .92 and bool(b.hp)
                    and dist(b.point, (969, 586)) <= 105 for b in obs.bars) == 1
        ):
            self.marked_pan = obs.at
        near = [b for b in obs.bars if b.team == "ally" and dist(b.point, (969, 586)) <= 48]
        self._track_takeoff(obs, near, prior_track)
        if len(near) != 1 or not near[0].hp or near[0].confidence < .92:
            # Allow a final weak bar to bridge a short shield-break animation.
            # It cannot establish, extend or supply a skill anchor.
            if len(near) == 1 and near[0].hp and near[0].confidence >= .9:
                self.takeoff_verified_at = verified
            self.center_at = None
            return
        if (self.confirmed_host and self.center_at is not None
                and 0 < obs.at - self.center_at <= .25
                and any(m.confidence >= .9 for m in obs.minimap)
                and (not near[0].key or near[0].key == self.confirmed_host)):
            marked = obs.signals.get("rider_host")
            marker = obs.signals.get("rider_marker")
            if not marked and not marker:
                self.last_anchor = obs.at
                self.center = near[0].point
            elif self.camera_recent(obs.at) and not (marked and marker):
                # The map track can expire mid-ride. A positive marker for
                # the same host should not disable previously verified local
                # spells. Require three consistent fresh portraits after a
                # recent centre anchor. Never resurrect an expired pan.
                name = self.confirmed_host
                peers = [m for m in obs.minimap if m.team == "ally" and m.key == name]
                partial = parse_rider_marker(marker)
                point = None
                if marked == name and len(peers) == 1 and peers[0].confidence >= .9:
                    point = peers[0].point
                elif partial and partial[0] == name and all(
                    dist(peer.point, partial[1]) <= 9 for peer in peers
                ):
                    point = partial[1]
                if point:
                    count = 1
                    if prior_mark and prior_mark[0] == name and dist(prior_mark[1], point) <= 12:
                        count += prior_mark[2]
                    self.center_mark = name, point, count
                    if count >= 3:
                        self.center = near[0].point
                        self.last_anchor = obs.at
        self.center_at = obs.at
        if self.pending_pair is not None and obs.at - self.pair_center <= .35:
            self.pair_center = obs.at

    def _observe_map(self, obs):
        # A brief, unclassified takeoff animation can separate the two
        # forms. No action is justified on a gap, nor does it renew any timer.
        if (
            obs.ui.state == "unknown"
            and not obs.ui.blocked
            and (
                obs.fresh("ui")
                or obs.status.get("ui") == "skipped"
                and obs.age_ms.get("ui", 999) <= 300
            )
        ):
            self.recheck = None
            return None
        if (
            obs.ui.state != "in_game"
            or obs.ui.blocked
            or obs.ui.confidence < 0.8
            or not all(obs.fresh(k) for k in ("icons", "ui", "health", "minimap"))
        ):
            self.clear()
            return None
        own = [m for m in obs.minimap if m.team == "self"]
        if own and (len(own) != 1 or own[0].key != "yao" or own[0].confidence < 0.8):
            self.clear()
            return None
        allies = [m for m in obs.minimap if m.team == "ally" and m.confidence >= 0.8]
        form = obs.signals.get("form")
        if form != "attached":
            self.seen = None
            self.takeoff_at = self.recheck = None
            if self.reacquiring or self.request and obs.at - self.request[2] > self.takeoff_window:
                self._clear_map()
            if form == "normal":
                self.candidate = self._approach(obs, own[0], allies) if own else None
            elif form != "unknown":
                self.clear()
            return None
        previous = self.seen or self.request or self.candidate
        pending = self.seen is None
        request, recheck = self.request, self.recheck
        reacquiring = self.reacquiring
        camera_at = self.takeoff_at
        window = self.takeoff_window
        can_wait = self.transitioning(obs.at)
        self._clear_map()
        marked = obs.signals.get("rider_host")
        # A moving camera can shift the current host bar downwards by
        # 70-90 px. Track its live position only for a known, marked host.
        tracking = (
            not own and can_wait and (reacquiring or not pending and marked == previous[0])
            and obs.signals.get("roster") == "verified"
            and window == PHONE_CAMERA_WAIT
        )
        bars = [
            b
            for b in obs.bars
            if b.team == "ally"
            and b.confidence >= 0.9
            and b.hp not in (0, None)
            and (
                dist(b.point, (960, 475)) <= 140
                or tracking and dist(b.point, (969, 586)) <= 105
            )
        ]
        if any(
            b.team == "self" and b.confidence >= 0.9 and b.hp == 0 for b in obs.bars
        ):
            return None
        # The green portrait can linger briefly before the camera settles
        # over the host. A gap must never refresh the initial receipt.
        if not bars:
            if (
                tracking and marked == previous[0]
                and not any(b.team == "self" for b in obs.bars)
                and (reacquiring or obs.at - previous[2] >= 1)
            ):
                # A long camera pan can take the host completely off screen.
                # Same marked face + live form can only keep the bounded
                # recheck alive. Never use the old anchor to cast.
                self.takeoff_window = window
                self.request, self.takeoff_at, self.reacquiring = previous, obs.at, True
            elif request and can_wait:
                self.takeoff_window = window
                self.request, self.takeoff_at, self.reacquiring = request, camera_at, reacquiring
            elif not pending and can_wait:
                self.takeoff_window = window
                self.seen = previous
            return None
        centered = [b for b in bars if dist(b.point, (969, 586)) <= 47]
        # The camera remains on the host even when enemy portraits cover
        # the minimap. Reserve its existing identity, never its coordinates
        # for actions. Reuse the bounded takeoff recheck on the same hero.
        if (
            not pending and can_wait and not own and obs.at - previous[2] >= 1
            and obs.signals.get("roster") == "verified" and len(centered) == 1
            and not any(b.team == "self" and b.confidence >= .9 for b in obs.bars)
        ):
            request, reacquiring = previous, True
        if marked:
            if len(centered) == 1:
                bars = centered
        if (
            not own
            and can_wait
            and not any(b.team == "self" and b.confidence >= 0.9 for b in obs.bars)
        ):
            # Keep the original name, position and timestamp unchanged. The
            # HUD can persist while the map portraits are stacked. A receipt
            # alone, or a guess made without sending R, cannot extend the gap.
            if request:
                self.takeoff_window = window
                if reacquiring and obs.signals.get("roster") != "verified":
                    return None
                if reacquiring and len(centered) != 1:
                    # While the camera catches up, keep waiting, never
                    # act on the outer bar or change the saved position.
                    self.request, self.takeoff_at, self.reacquiring = request, camera_at, True
                    if tracking and sum(dist(b.point, (969, 586)) <= 105 for b in bars) == 1:
                        self.takeoff_at = obs.at
                    return None
                self.request, self.takeoff_at, self.reacquiring = request, obs.at, reacquiring
            elif not pending:
                self.takeoff_window = window
                self.seen = previous
                if obs.at - previous[2] >= 1 and window == PHONE_CAMERA_WAIT:
                    return None
        if len(bars) != 1:
            return None
        bar = bars[0]
        if own:
            point = own[0].point
            if request and 0 < obs.at - request[2] <= window:
                self.takeoff_window = window
                self.request = request
            near = [m for m in allies if dist(m.point, point) <= 13]
            if near:
                if (
                    len(near) == 1
                    and near[0].key
                    and near[0].confidence >= 0.9
                    and dist(near[0].point, point) <= 4
                    and (not bar.key or bar.key == near[0].key)
                ):
                    self.seen = (near[0].key, point, obs.at)
                return None
        if not previous:
            return None
        key, prior, at = previous
        if reacquiring and (marked != key or own):
            return None
        if marked and marked != key:
            # A different actual host needs new visual corroboration. Never
            # silently treat the requested recipient as a successful hit.
            if not request or not pending or not self.request:
                return None
            key = marked
        dt = obs.at - at
        delayed = self.request is not None and dt > 1.2
        if delayed and window == PHONE_CAMERA_WAIT:
            if not marked or len(centered) != 1 or obs.signals.get("roster") != "verified":
                return None
        limit = self._takeoff_limit(obs.at) if delayed else 1.2 if pending else 0.6 if own else 1.5
        if not 0 < dt <= limit or bar.key and bar.key != key:
            self._clear_map()
            return None
        peers = [m for m in allies if m.key == key]
        marker = parse_rider_marker(obs.signals.get("rider_marker"))
        if (
            marker and not marked and not own and not pending and not reacquiring
            and window == PHONE_CAMERA_WAIT and obs.signals.get("roster") == "verified"
            and len(centered) == 1 and not any(b.team == "self" for b in obs.bars)
            and 0 < dt <= .6
        ):
            name, point = marker
            if (
                name == key and dist(point, prior) <= min(16, 6 + 24 * dt)
                and all(dist(peer.point, point) <= 9 for peer in peers)
            ):
                # This is a position, not confirmation of the recipient.
                self.seen = key, point, obs.at
                self.takeoff_window = window
                return Overlap("self", point, bar.point)
            return None
        if not own:
            if any(b.team == "self" and b.confidence >= 0.9 for b in obs.bars):
                return None
            if len(peers) != 1 or peers[0].confidence < 0.9:
                return None
            point = peers[0].point
            if any(m is not peers[0] and dist(m.point, point) < 13 for m in allies):
                return None
        elif peers or any(b.team == "self" and b.confidence >= 0.9 for b in obs.bars):
            return None
        # Sprinting from the fountain can move the named recipient over
        # 60 map pixels during takeoff or a camera gap. Only the same
        # marked ally gets this speed bound, never a substitute.
        travel = min(24, 8 + 32 * dt)
        if (
            delayed and window == PHONE_CAMERA_WAIT
            and marked == previous[0] and not own
        ):
            # An already witnessed host moved 76 pixels while the
            # antlers were hidden. Keep the smaller initial cast bound.
            travel = max(travel, min(90 if reacquiring else 72, 8 + 18 * dt))
        if not (
            0 <= point[0] < 360
            and 0 <= point[1] < 380
            and dist(point, prior) <= travel
        ):
            return None
        if delayed or reacquiring or (marked and marked != previous[0]):
            # Reacquire on three close, consecutive observations of the same
            # peer. Each of them must also pass the original distance bound.
            count = 1
            if (
                recheck
                and recheck[3] == key
                and 0 < obs.at - recheck[1] <= 0.25
                and dist(point, recheck[0]) <= 8
            ):
                count += recheck[2]
            if count < 3:
                if (
                    count == 2 and delayed and dt <= 8 and self.pending_pair is None
                    and self.flight_at == at and self.center_at == obs.at
                    and not reacquiring and marked == previous[0] and not own
                    and window == PHONE_CAMERA_WAIT
                ):
                    self.pending_pair = self.pair_center = obs.at
                self.recheck = point, obs.at, count, key
                return None
        self._clear_map()
        self.seen = (key, point, obs.at)
        if (
            obs.signals.get("roster") == "verified"
            and (marked == key or not own and window == PHONE_CAMERA_WAIT and key == previous[0])
        ):
            self.takeoff_window = PHONE_CAMERA_WAIT
        return Overlap(
            "ally" if own else "self", point, bar.point, key if marked == key else ""
        )
