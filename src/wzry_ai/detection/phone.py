"""Additional witnesses for the calibrated 2400x1080 solo training HUD."""

from dataclasses import replace
from hashlib import sha256
from math import dist
from pathlib import Path

import cv2
import numpy as np

from wzry_ai.config.keys import ACTION_KEYS
from wzry_ai.resources.catalog import catalog, resolve
from wzry_ai.runtime.contracts import Detection
from .portraits import circles

_ANGLES = np.arange(48) * np.pi / 24
_RADIUS = np.arange(16, 23)[:, None]
_DX = np.rint(_RADIUS * np.cos(_ANGLES)).astype(int)
_DY = np.rint(_RADIUS * np.sin(_ANGLES)).astype(int)


def _arc(mask, x, y):
    if not (22 <= x < 338 and 22 <= y < 358):
        return 0
    return (mask[y + _DY, x + _DX] > 0).any(axis=0).mean()


def _antlers(mask, x, y):
    if not 33 <= x <= 327 or y < 31:
        return False
    left, right = (
        mask[y - 31 : y - 10, x + i : x + i + 16].mean() / 255 for i in (-33, 17)
    )
    return min(left, right) >= 0.21 and left + right >= 0.58


def _match(image, ref):
    _, score, _, (x, y) = cv2.minMaxLoc(
        cv2.matchTemplate(image, ref, cv2.TM_CCOEFF_NORMED)
    )
    return score, (x + 10, y + 10)


def _offer(frame):
    # Fixed first quick-buy slot only. Require the gold counter, circular
    # border, coloured item and price, including the pulsing gold upgrade.
    tile = frame[106:216, 1624:1716]
    hsv = cv2.cvtColor(tile, cv2.COLOR_BGR2HSV)
    wallet = cv2.cvtColor(frame[6:52, 1738:1782], cv2.COLOR_BGR2HSV)
    if cv2.countNonZero(cv2.inRange(wallet, (10, 32, 175), (38, 255, 255))) < 210:
        return None
    dy = np.rint(np.sin(_ANGLES) * np.arange(34, 43)[:, None] * 1.25).astype(int)
    dx = np.rint(np.cos(_ANGLES) * np.arange(34, 43)[:, None]).astype(int)
    ring = hsv[54 + dy, 46 + dx, 2]
    price = hsv[79:104, 19:73, 2]
    gold = cv2.inRange(hsv, (8, 85, 185), (34, 255, 255))
    highlighted = (
        (gold[54 + dy, 46 + dx] > 0).any(axis=0).mean() >= 0.40
        and ((price > 207) & (hsv[79:104, 19:73, 1] < 95)).sum() >= 50
        and price.std() >= 24
    )
    face = hsv[27:74, 23:69]
    if (
        (ring.max(axis=0) > 155).mean() >= 0.58
        and (face[:, :, 1] > 75).mean() >= 0.26
        and face[:, :, 2].std() >= 24
        and (price > 175).sum() >= 40
        and ((price < 125).mean() > 0.28 or highlighted)
    ):
        return cv2.resize(tile[27:74, 23:69], (16, 16), interpolation=cv2.INTER_AREA)
    return None


def recall_bar(frame):
    """Blue fill, central white text and dark border of the training cast bar."""
    if frame.shape[:2] != (1080, 1920):
        return False
    fill = frame[795:808, 727:737]
    # The bar starts at x=722. Only the first few pixels are filled early on.
    b, g, r = fill.mean(axis=(0, 1))
    if b < 140 or b - g < 30 or g - r < 20:
        return False
    label = frame[792:811, 922:976]
    white = (label.min(axis=2) > 128) & (np.ptp(label, axis=2) < 65)
    edge = frame[812:815, 735:1165]
    return 60 <= white.sum() <= 510 and (edge.max(axis=2) < 90).mean() > .9


def cooldown_digit(tile):
    """The blue phone icons stay saturated behind a white countdown."""
    if tile.shape[:2] != (50, 50):
        return False
    hsv = cv2.cvtColor(tile, cv2.COLOR_BGR2HSV)
    if not 35 < hsv[:, :, 2].mean() < 124:
        return False
    glyphs = cv2.inRange(hsv, (0, 0, 165), (180, 75, 255))
    stats = cv2.connectedComponentsWithStats(glyphs)[2]
    digits = [x + w * .5 for x, _, w, h, area in stats[1:]
              if 10 <= w <= 29 and h >= 34 and 100 <= area <= 540]
    # A two-digit cooldown (10–12) has no component on the centre line.
    return any(abs(x - 25) <= 6 for x in digits) or (
        len(digits) == 2 and abs(sum(digits) - 50) <= 5 and 19 <= abs(digits[0] - digits[1]) <= 30
    )


def respawn_overlay(frame):
    """Require the red countdown banner, white digits and both spectator controls."""
    if frame.shape[:2] != (1080, 1920):
        return False
    for x in (865, 995):
        b, g, r = frame[16:47, x:x+57].mean(axis=(0, 1))
        if not (48 <= r <= 116 and r - max(g, b) >= 19):
            return False
    digits = frame[24:48, 941:979]
    white = (digits.min(axis=2) > 172) & (np.ptp(digits, axis=2) < 72)
    if not 70 <= white.sum() <= 620:
        return False
    for tile in (frame[721:770, 729:754], frame[732:765, 631:655]):
        b, g, r = tile.mean(axis=(0, 1))
        if not (95 <= b <= 205 and b - g >= 14 and g - r >= 25):
            return False
    return True


def shielded_bar(frame):
    """Measure a short blue fill followed by gold at the calibrated host bar."""
    if frame.shape[:2] != (1080, 1920):
        return None
    hsv = cv2.cvtColor(frame[568:604, 896:1040], cv2.COLOR_BGR2HSV)
    # Dark upper border, health/mana separator and bottom border. Reject
    # effects crossing the region, or a lone blue mana bar.
    if any(hsv[y:y+5, :, 2].mean(axis=1).min() > 88 for y in (0, 20, 30)):
        return None
    band = hsv[8:18]
    blue = cv2.inRange(band, (95, 100, 135), (123, 255, 255)).mean(axis=0) > 150
    gold = cv2.inRange(band, (17, 120, 135), (39, 255, 255)).mean(axis=0) > 150
    starts = np.flatnonzero(gold)
    if not len(starts):
        return None
    end = int(starts[0])
    if not (
        12 <= end <= 86 and blue[:8].sum() >= 6
        and blue[:end].mean() >= .78 and not blue[end:].any()
        and gold[end:end+14].sum() >= 11
    ):
        return None
    return Detection("ally", 968, 586, hp=round(100 * end / len(blue)),
                     confidence=.92, box=(891, 570, 1045, 602))


def attack_icon(frame, taps):
    """Look for the lit sword on the calibrated training HUD, not a skill disc."""
    x, y = taps[ACTION_KEYS["basic_attack"]]
    tile = frame[y - 65:y + 50, x - 75:x + 45]
    if tile.shape[:2] != (115, 120):
        return "unknown"
    # Sample the blade, hilt and both dark flanks in the 1920x1080 plane.
    # An unlit sword during a spell is not evidence that a hit landed.
    blade = tile[15:31, 22:38].mean(axis=(0, 1))
    middle = tile[36:50, 44:58].mean(axis=(0, 1))
    hilt = tile[72:86, 71:85].mean(axis=(0, 1))
    background = max(tile[12:34, 69:89, 0].mean(), tile[60:80, 14:32, 0].mean())
    if (
        min(blade[0], middle[0]) >= 125 and hilt[0] >= 85
        and min(blade[0], middle[0]) - background >= 55
        and all(b - g >= 14 and g - r >= 23 for b, g, r in (blade, middle, hilt))
    ):
        return "ready"
    return "unknown"


def disabled_buttons(frame, taps):
    """Dark Q/E and diagonal disable strokes across E and the summoner button."""
    offsets = np.arange(-23, 24)
    for name in ("q", "e", "f"):
        x, y = taps[name]
        tile = frame[y - 25:y + 25, x - 25:x + 25]
        if tile.shape[:2] != (50, 50) or not 16 <= tile.mean() <= 56:
            return False
        if name != "q":
            stroke = frame[y + offsets, x + offsets].mean()
            if any(
                stroke < frame[y + offsets, x + offsets + shift].mean() + 20
                for shift in (-10, 10)
            ):
                return False
    return True


class TrainingHUD:
    """One explicit friendly roster per training session. No positional extrapolation."""

    def __init__(self, allies):
        if len(set(allies)) != 4 or len(allies) != 4 or "yao" in allies:
            raise ValueError("请填写本局瑶之外的四位不同队友")
        self.refs = {}
        self.hashes = {}
        library = Path(__file__).resolve().parents[3] / "assets" / "heroes"
        variants = {key: [] for key in allies}
        for path in sorted(library.iterdir()):
            if path.suffix.lower() not in {".jpg", ".png"}:
                continue
            key = resolve(path.stem)
            if key in variants:
                variants[key].append(path)
        for key, paths in variants.items():
            if key not in catalog() or not paths:
                raise ValueError(f"无法识别队友 {key}")
            self.refs[key] = []
            self.hashes[key] = []
            for path in paths:
                data = path.read_bytes()
                thumb = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
                if thumb is None:
                    raise ValueError(f"队友头像损坏 {key}")
                self.hashes[key].append(sha256(data).hexdigest())
                self.refs[key].append(
                    cv2.resize(thumb, (42, 44), interpolation=cv2.INTER_AREA)[
                        12:32, 11:31
                    ]
                )
        self.reset()

    def reset(self):
        self.seed = self.last = self.green = self.candidate = None
        self.offer = self.offer_at = self.offer_since = None
        self.offer_id = 0
        self.absent = 0
        self.host = ""
        self.antler_track = None
        self.since = {}
        self.learned = {}
        self.samples = {}

    @staticmethod
    def calibrated(layout):
        return (
            layout.video == (1920, 864)
            and layout.touch == (2400, 1080)
            and not layout.rotation
            and not layout.crop
            and layout.minimap == (77, 0, 325, 405)
            and (ACTION_KEYS["buy_item"], 1670, 160) in layout.buttons
        )

    @staticmethod
    def contested(image, candidate, *, include_allies=False, passive=False):
        """Red and green arcs sharing a portrait cannot establish a new identity."""
        x, y = map(round, candidate.point)
        hsv = cv2.cvtColor(image, cv2.COLOR_BGR2HSV)
        red = cv2.inRange(hsv, (0, 110, 110), (9, 255, 255)) | cv2.inRange(
            hsv, (172, 105, 105), (180, 255, 255)
        )
        green = cv2.inRange(hsv, (41, 70, 85), (81, 255, 255))
        if passive:
            # A largely red portrait covering a sliver of green during
            # the passive is not a reliable new player. Wait only.
            return .10 <= _arc(green, x, y) <= .7 and _arc(red, x, y) >= .5
        if not .15 <= _arc(green, x, y) <= .7:
            return False
        if include_allies:
            blue = cv2.inRange(hsv, (85, 60, 100), (128, 255, 255))
            return _arc(blue | red, x, y) >= .25
        return _arc(red, x, y) >= .2

    @staticmethod
    def green_ping(image, candidate):
        """A filled green map signal has a bright centre and no portrait rim."""
        if not TrainingHUD.unringed(image, candidate):
            return False
        x, y = map(round, candidate.point)
        tile = cv2.cvtColor(image[y-10:y+10, x-10:x+10], cv2.COLOR_BGR2HSV)
        return cv2.countNonZero(cv2.inRange(tile, (41, 70, 85), (81, 255, 255))) >= 120

    @staticmethod
    def unringed(image, candidate):
        """A detector box without a green rim is only a reason to abstain."""
        x, y = map(round, candidate.point)
        if not (22 <= x < 338 and 22 <= y < 358):
            return False
        green = cv2.inRange(cv2.cvtColor(image, cv2.COLOR_BGR2HSV), (41, 70, 85), (81, 255, 255))
        return _arc(green, x, y) < .4

    def stacked_portrait(self, image, candidate, detections):
        """A weak self box between two blue rings is not a new identity."""
        if candidate.confidence >= .9 or candidate.key == "yao":
            return False
        peers = {
            m.key for m in detections
            if m.team == "ally" and m.key in self.refs and m.confidence >= .9
            and dist(m.point, candidate.point) <= 26
        }
        return len(peers) >= 2 and self.unringed(image, candidate)

    def _self(self, image, baseline, alive, at):
        own = [d for d in baseline if d.team == "self"]
        if not alive:
            self.last = self.candidate = self.seed = None
            return baseline
        credible = len(own) == 1 and own[0].key == "yao" and own[0].confidence >= 0.9
        if credible:
            self.last = own[0].point, at
            self.candidate = None
            if self.green is not None:
                return baseline
        rings = [
            (round(x), round(y))
            for q, t, x, y, r in circles(image)
            if t == "self" and q > 0.83 and 17 <= r <= 25
        ]
        if len(rings) != 1:
            self.candidate = self.seed = None
            return baseline
        x, y = p = rings[0]
        face = image[y - 10 : y + 10, x - 10 : x + 10]
        if credible and dist(p, own[0].point) <= 5 and face.std() > 28:
            if (
                self.seed
                and 0 < at - self.seed[1] <= 0.9
                and _match(image[y - 13 : y + 13, x - 13 : x + 13], self.seed[0])[0]
                >= 0.85
            ):
                self.green = face.copy()
            self.seed = face.copy(), at
            return baseline
        if self.green is None or not self.last or any(d.key != "yao" for d in own):
            return baseline
        dt = at - self.last[1]
        score, _ = _match(image[y - 13 : y + 13, x - 13 : x + 13], self.green)
        if not (
            score >= 0.90
            and 0 < dt <= 1.5
            and dist(p, self.last[0]) < min(22, 8 + dt * 32)
        ):
            self.candidate = None
            return baseline
        prior, self.candidate = self.candidate, (p, at)
        if prior and 0 < at - prior[1] <= 0.85 and dist(prior[0], p) <= 9:
            self.last = p, at
            return (
                *[d for d in baseline if d.team != "self"],
                Detection(
                    "self",
                    x,
                    y,
                    "yao",
                    confidence=min(0.97, score),
                    box=(x - 20, y - 20, x + 20, y + 20),
                ),
            )
        return baseline

    def locate(self, image, baseline, bars, at):
        # The first team-status icon intrudes at x=351 outside the map border.
        baseline = tuple(m for m in baseline if m.x < 338 and m.y < 340)
        own = [b for b in bars if b.team == "self" and b.confidence >= 0.9]
        alive = len(own) == 1 and own[0].hp not in (None, 0)
        baseline = self._self(image, baseline, alive, at)
        self.host = ""
        hsv = cv2.cvtColor(image, cv2.COLOR_BGR2HSV)
        blue = cv2.inRange(hsv, (85, 60, 100), (128, 255, 255))
        cyan = cv2.inRange(hsv, (83, 50, 140), (104, 245, 255))
        gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
        found = {}
        prior, self.since = self.since, {}
        samples, self.samples = self.samples, {}
        hosts = []
        for key, variants in self.refs.items():
            # Some skins use a different portrait. Learn its central patch
            # only from repeated, isolated, high-confidence blue detections.
            named = [m for m in baseline if m.team == "ally" and m.key == key]
            if (
                key not in self.learned
                and len(named) == 1
                and named[0].confidence >= 0.96
            ):
                peer = named[0]
                u, v = map(round, peer.point)
                if _arc(blue, u, v) >= 0.78 and not any(
                    m is not peer and dist(m.point, peer.point) < 28 for m in baseline
                ):
                    patch = image[v - 10 : v + 10, u - 10 : u + 10]
                    if patch.std() > 30:
                        self.samples[key] = (patch.copy(), at)
                        if (
                            key in samples
                            and 0 < at - samples[key][1] <= 0.3
                            and _match(
                                image[v - 13 : v + 13, u - 13 : u + 13], samples[key][0]
                            )[0]
                            >= 0.92
                        ):
                            self.learned[key] = patch.copy()
            choices = ([self.learned[key]] if key in self.learned else []) + variants
            for ref in choices:
                score, (x, y) = _match(gray, cv2.cvtColor(ref, cv2.COLOR_BGR2GRAY))
                if score < 0.70 or _arc(blue, x, y) < 0.62:
                    continue
                score, _ = _match(image[y - 11 : y + 11, x - 11 : x + 11], ref)
                if score >= (0.90 if ref is self.learned.get(key) else 0.79):
                    break
            else:
                continue
            self.since[key] = ((x, y), at)
            if (
                key not in prior
                or not 0 < at - prior[key][1] <= 0.35
                or dist((x, y), prior[key][0]) > 12
            ):
                continue
            if _antlers(cyan, x, y):
                hosts.append(key)
            found[key] = Detection(
                "ally", x, y, key, confidence=0.92, box=(x - 20, y - 20, x + 20, y + 20)
            )
        ambiguous = {
            k
            for k, m in found.items()
            if any(k != j and dist(m.point, n.point) < 10 for j, n in found.items())
        }
        for key in ambiguous:
            del found[key]
        result = list(found.values())
        for d in baseline:
            if d.team != "ally":
                result.append(d)
            elif not any(dist(d.point, m.point) < 12 for m in found.values()):
                # Retain anonymous competitors to veto an ambiguous targeted tap.
                known = (
                    d.key in self.refs and d.key not in found and d.confidence >= 0.93
                )
                result.append(d if known else replace(d, key=""))
                if known:
                    x, y = map(round, d.point)
                    if _arc(blue, x, y) >= .62 and _antlers(cyan, x, y):
                        hosts.append(d.key)
        # A skin may match the portrait detector but not the reference
        # bitmap. Require the same blue rim and both live antlers.
        if len(hosts) == 1 and sum(
            d.team == "ally" and d.key == hosts[0] for d in result
        ) == 1:
            self.host = hosts[0]
        return tuple(result)

    def rider_marker(self, image, detections, at):
        """Follow the actual cyan glyph when another portrait hides the face.

        Learn only from the current ride. A single visible side must match
        the shape learned from a pair and stay continuous for three reads.
        """
        prior, self.antler_track = self.antler_track, None
        cyan = cv2.inRange(cv2.cvtColor(image, cv2.COLOR_BGR2HSV), (83,50,140), (104,245,255))
        if self.host:
            peer = next((m for m in detections if m.team == "ally" and m.key == self.host), None)
            if not peer:
                return ""
            x, y = map(round, peer.point)
            if not 35 <= x <= 325 or y < 34:
                return ""
            tiles = tuple(cyan[y-34:y-9, x+i:x+i+21].copy() for i in (-35, 14))
            if all(90 <= cv2.countNonZero(tile) <= 320 for tile in tiles):
                self.antler_track = self.host, (x,y), at, tiles, 0
            return ""
        if not prior or not 0 < at - prior[2] <= .35:
            return ""
        key, point, _, tiles, count = prior
        matches = []
        for i, tile in zip((-35,14), tiles):
            scores = cv2.matchTemplate(cyan, tile, cv2.TM_CCOEFF_NORMED)
            _, score, _, (u,v) = cv2.minMaxLoc(scores)
            if score >= .80:
                matches.append((score, (u-i, v+34)))
        if not matches:
            return ""
        p = max(matches)[1]
        if (
            dist(point, p) > 8 or any(dist(other,p)>5 for _,other in matches)
            or not 20 <= p[0] < 338 or not 20 <= p[1] < 340
            or any(m.team == "ally" and m.key == key and dist(m.point,p) > 9 for m in detections)
        ):
            return ""
        self.antler_track = key, p, at, tiles, count+1
        return f"{key},{p[0]},{p[1]}" if count >= 2 else ""

    def shop(self, frame, at, signals):
        tile = _offer(frame)
        if tile is None:
            self.absent += 1
            if self.absent >= 3:
                signals["buy_item"] = "gone"
                self.offer = None
            self.offer_since = None
            return
        self.absent = 0
        if (
            self.offer is None
            or cv2.matchTemplate(tile, self.offer, cv2.TM_CCOEFF_NORMED)[0, 0] < 0.76
        ):
            self.offer_id += 1
            self.offer = tile
            self.offer_since = at
        if (
            self.offer_since is None
            or self.offer_at is None
            or not 0 < at - self.offer_at <= 0.3
        ):
            self.offer_since = at
        self.offer_at = at
        if at - self.offer_since >= 0.18:
            signals.update(buy_item="ready", offer_id=str(self.offer_id))
