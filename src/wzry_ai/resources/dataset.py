"""Reproducible YOLO synthesis. Partition sources before making any variants."""

from __future__ import annotations

from collections import Counter
from hashlib import sha256
import io
from pathlib import Path
import random

from PIL import Image, ImageDraw, ImageEnhance, ImageOps

from .catalog import Assets, SUFFIXES, TEAMS, catalog, dump_json


def decode(raw: bytes) -> Image.Image:
    with Image.open(io.BytesIO(raw)) as img:
        if img.width * img.height > 16_000_000:
            raise ValueError("源图过大")
        return img.convert("RGBA")


def _group(items, parts, rng):
    items = sorted(items)
    rng.shuffle(items)
    if len(parts) == 1:
        return {parts[0]: items}
    one = max(1, len(items) // 10)
    return {"train": items[2 * one :], "val": items[:one], "test": items[one : 2 * one]}


def generate(assets: Assets, output, *, count=60, seed=2026, size=384) -> dict:
    if not (count > 0 and 128 <= size <= 2048):
        raise ValueError("指定正数样本量和 128–2048 的图片边长")
    if not assets.portraits or not assets.backgrounds:
        raise ValueError("生成数据需要可用英雄头像和小地图背景")
    root = Path(output)
    root.mkdir(parents=True, exist_ok=False)
    rng = random.Random(seed)
    portraits = {sha: (key, raw) for key, group in assets.portraits.items() for sha, raw in group}
    # Avoid reporting validation on transforms of one background.
    parts = (
        ["train", "val", "test"]
        if min(len(portraits), len(assets.backgrounds), count) >= 3
        else ["train"]
    )
    portrait_split = _group(portraits, parts, rng)
    bg_split = _group(assets.backgrounds, parts, rng)
    indices = _group(range(count), parts, rng)
    rings = {k: decode(v) for k, v in assets.rings.items()}
    records, stats = [], Counter()
    for part in parts:
        img_dir, label_dir = root / "images" / part, root / "labels" / part
        for d in (img_dir, label_dir, root / "preview" / part):
            d.mkdir(parents=True, exist_ok=True)
        # Visit every available (hero, team) pair before drawing another random
        # example. Only use portraits belonging to the assigned source split.
        by_key = {}
        for digest in portrait_split[part]:
            by_key.setdefault(portraits[digest][0], []).append(digest)
        coverage = [(key, team) for key in sorted(by_key) for team in TEAMS[:2]]
        selves = sorted(by_key)
        rng.shuffle(coverage)
        rng.shuffle(selves)
        for pos, i in enumerate(indices[part]):
            sample_seed = seed * 1_000_000 + i
            sample = random.Random(sample_seed)
            background = sample.choice(bg_split[part])
            canvas = ImageOps.fit(decode(assets.backgrounds[background]), (size, size))
            recipe = ("normal", "crowded", "edge", "partial", "empty")[pos % 5]
            objects = []
            center = (
                sample.randrange(size // 4, 3 * size // 4),
                sample.randrange(size // 4, 3 * size // 4),
            )
            for k in range(0 if recipe == "empty" else sample.randint(3, 9)):
                if k == 0:
                    key = selves[-1] if selves else sample.choice(sorted(by_key))
                    team = "self"
                    sha = sample.choice(by_key[key])
                elif coverage:
                    key, team = coverage[-1]
                    sha = sample.choice(by_key[key])
                else:
                    sha = sample.choice(portrait_split[part])
                    key, team = portraits[sha][0], sample.choice(TEAMS[:2])
                raw = portraits[sha][1]
                ring = SUFFIXES[TEAMS.index(team)]
                diameter = sample.randint(round(size * 0.055), round(size * 0.105))
                dim = (diameter, diameter)
                icon = ImageOps.fit(decode(raw), dim)
                mask = Image.new("L", dim, 0)
                ImageDraw.Draw(mask).ellipse((0, 0, diameter - 1, diameter - 1), fill=255)
                icon.putalpha(mask)
                if ring in rings:
                    icon.alpha_composite(rings[ring].resize(dim))
                else:
                    ImageDraw.Draw(icon).ellipse(
                        (0, 0, diameter - 1, diameter - 1), outline=ring, width=2
                    )
                x, y = sample.randrange(size - diameter), sample.randrange(size - diameter)
                if recipe == "edge" and k == 0:
                    x = -diameter // 3
                if recipe == "crowded" and k < 3:
                    x, y = center[0] + int((k - 1) * diameter * 0.74), center[1]
                if recipe == "partial" and k == 0:
                    icon = icon.crop((0, 0, diameter, int(diameter * 0.74)))
                x1, y1, x2, y2 = (
                    max(0, x),
                    max(0, y),
                    min(size, x + icon.width),
                    min(size, y + icon.height),
                )

                def covers_prior(box):
                    a, b, c, d = box
                    overlap = max(0, min(x2, c) - max(x1, a)) * max(0, min(y2, d) - max(y1, b))
                    return overlap > 0.5 * min((x2 - x1) * (y2 - y1), (c - a) * (d - b))

                if any(covers_prior(obj["box"]) for obj in objects):
                    continue
                canvas.alpha_composite(icon, (x, y))
                cls = catalog()[key].class_id(team)
                if k == 0 and selves:
                    selves.pop()
                elif k and coverage:
                    coverage.pop()
                stats[cls] += 1
                objects.append({"portrait": sha, "class_id": cls, "box": [x1, y1, x2, y2]})
            canvas = ImageEnhance.Color(canvas.convert("RGB")).enhance(sample.uniform(0.72, 1.18))
            canvas = ImageEnhance.Brightness(canvas).enhance(sample.uniform(0.75, 1.2))
            base = f"{i:06d}"
            canvas.save(img_dir / (base + ".jpg"), quality=sample.randint(62, 96))
            labels = []
            draw = ImageDraw.Draw(canvas)
            for obj in objects:
                a, b, c, d = obj["box"]
                fields = [(a + c) / 2 / size, (b + d) / 2 / size, (c - a) / size, (d - b) / size]
                labels.append(str(obj["class_id"]) + " " + " ".join(f"{v:.7f}" for v in fields))
                draw.rectangle(obj["box"], outline="yellow", width=1)
                draw.text(
                    (a, b), str(obj["class_id"]), fill="yellow", stroke_width=1, stroke_fill="black"
                )
            if pos < 8:
                canvas.save(root / "preview" / part / (base + ".png"))
            (label_dir / (base + ".txt")).write_text(
                "".join(line + "\n" for line in labels), encoding="utf-8"
            )
            records.append(
                {
                    "sample": base,
                    "split": part,
                    "seed": sample_seed,
                    "recipe": recipe,
                    "background": background,
                    "objects": objects,
                    "image_sha256": sha256((img_dir / (base + ".jpg")).read_bytes()).hexdigest(),
                }
            )
    names = [h.key + "_" + color for color in SUFFIXES for h in catalog().values()]
    yaml = ["path: ."] + [f"{p}: images/{p}" for p in parts] + ["nc: 387", "names:"]
    yaml += [f"  {n}: {name}" for n, name in enumerate(names)]
    (root / "dataset.yaml").write_text("\n".join(yaml) + "\n", encoding="utf-8")
    report = {
        "version": 2,
        "synthetic": True,
        "release_evidence": False,
        "seed": seed,
        "size": size,
        "partitions": parts,
        "counts": dict(stats),
        "missing_classes": sorted(set(range(387)) - stats.keys()),
        "records": records,
    }
    dump_json(root / "manifest.json", report)
    dump_json(root / "audit.json", assets.report)
    return report
