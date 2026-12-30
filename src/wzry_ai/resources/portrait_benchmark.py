"""Compare two readers on identical synthetic matches with preselected lineups.

A source identity only belongs to one partition. No label or box from an
evaluated frame is supplied to either detector. The roster comes from the
match setup, including players who are not visible in the current frame.
"""

from __future__ import annotations

import random
from collections import Counter, defaultdict
from hashlib import sha256

import cv2
import numpy as np

from wzry_ai.config.model_manifest import load_detector, verify_model
from wzry_ai.detection.portraits import Gallery, supplement

from .benchmark import score, summary
from .catalog import SUFFIXES, TEAMS, catalog

SCENES = ("visible", "crowd", "partial", "edge", "variant", "unknown", "empty")


def evaluate(assets, *, games=20, seed=3969, baseline=True, weights=None):
    from PIL import Image, ImageDraw, ImageEnhance, ImageOps

    from .dataset import decode

    if len(assets.portraits) < 22 or not assets.backgrounds or not 2 <= games <= 1000:
        raise ValueError("对照需要至少 22 个有名称的头像、背景和 2–1000 局")
    rng = random.Random(seed)
    keys = sorted(assets.portraits)
    rng.shuffle(keys)
    rings = {k: decode(v) for k, v in assets.rings.items()}
    items = {k: [decode(raw) for _, raw in assets.portraits[k]] for k in keys}
    bgs = [ImageOps.fit(decode(v), (360, 380)) for _, v in sorted(assets.backgrounds.items())]
    model = None
    if baseline:
        from wzry_ai.detection.vision import _extract, read_labels

        labels = read_labels()
        model = load_detector("minimap", weights)
    totals = defaultdict(lambda: defaultdict(Counter))
    records = []
    digest = sha256()
    for g in range(games):
        part = ("validation", "test")[g % 2]
        roster_keys = rng.sample(keys[g % 2 :: 2], 11)
        roster = {"self": roster_keys[:1], "ally": roster_keys[1:5], "enemy": roster_keys[5:10]}
        teams = ["self"] + ["ally"] * 4 + ["enemy"] * 5
        gallery = Gallery(
            {k: [np.asarray(items[k][0].convert("RGB"))[:, :, ::-1]] for k in roster_keys[:10]}
        )
        records.append({"game": g, "partition": part, "roster": roster})
        for scene in SCENES:
            canvas = bgs[g % len(bgs)].copy()
            truth = []
            locations = rng.sample(
                [(x, y) for x in range(40, 335, 70) for y in range(45, 340, 72)], 10
            )
            if scene == "crowd":
                locations[:3] = [(142, 176), (164, 175), (186, 176)]
            for j in range(
                0 if scene == "empty" else 1 if scene == "unknown" else rng.randint(6, 10)
            ):
                key = roster_keys[j] if scene != "unknown" else roster_keys[-1]
                team = teams[j]
                size = rng.randint(22, 38)
                dim = (size, size)
                artwork = items[key]
                if scene == "variant" and len(artwork) == 1:
                    continue
                icon = ImageOps.fit(artwork[-1 if scene == "variant" else 0], dim)
                mask = Image.new("L", dim)
                ImageDraw.Draw(mask).ellipse((0, 0, size - 1, size - 1), fill=255)
                icon.putalpha(mask)
                ring = SUFFIXES[TEAMS.index(team)]
                if ring in rings:
                    icon.alpha_composite(rings[ring].resize(dim))
                else:
                    ImageDraw.Draw(icon).ellipse((0, 0, size - 1, size - 1), outline=ring, width=2)
                x, y = locations[j]
                x, y = x - size // 2 + rng.randint(-6, 6), y - size // 2 + rng.randint(-6, 6)
                if scene == "edge" and j < 3:
                    x = -size // 3
                    y = 70 + j * 90
                if scene == "partial" and j < 3:
                    icon = icon.crop((0, 0, size, int(size * 0.69)))
                canvas.alpha_composite(icon, (x, y))
                # An outsider is a rejection test, not a valid match participant.
                if scene != "unknown":
                    truth.append(
                        {
                            "box": [max(0, x), y, x + icon.width, y + icon.height],
                            "class_id": catalog()[key].class_id(team),
                        }
                    )
            canvas = ImageEnhance.Color(canvas.convert("RGB")).enhance(rng.uniform(0.8, 1.14))
            canvas = ImageEnhance.Brightness(canvas).enhance(rng.uniform(0.8, 1.16))
            encoded = cv2.imencode(
                ".jpg", np.asarray(canvas)[:, :, ::-1], [cv2.IMWRITE_JPEG_QUALITY, 90]
            )[1]
            digest.update(encoded.tobytes())
            image = cv2.imdecode(encoded, cv2.IMREAD_COLOR)
            detections = gallery.detect(image, roster)
            predictions = {
                "roster": [
                    (catalog()[d.key].class_id(d.team), d.confidence, d.box)
                    for d in detections
                    if d.confidence >= 0.8
                ]
            }
            if model is not None:
                raw = tuple(_extract("minimap", model, image, labels))
                for name, group in (("baseline", raw), ("supplement", supplement(raw, detections))):
                    predictions[name] = [
                        (catalog()[d.key].class_id(d.team), d.confidence, d.box) for d in group
                    ]
            for kind, preds in predictions.items():
                result = score(truth, preds)
                result["images"] = 1
                for scope in ("total", scene):
                    totals[(part, scope)][kind].update(result)
    return {
        "synthetic": True,
        "release_evidence": False,
        "games": games,
        "seed": seed,
        "image_digest": digest.hexdigest(),
        "baseline": verify_model("minimap", weights) if model is not None else None,
        "matches": records,
        "background_count": len(bgs),
        "artwork": "visible scenes reuse a template; variant uses a different file",
        "unknown": "out-of-roster input, predictions counted as extra, including baseline identities",
        "scores": {
            p: {s: {k: summary(v) for k, v in totals[p, s].items()} for s in ("total", *SCENES)}
            for p in ("validation", "test")
        },
    }
