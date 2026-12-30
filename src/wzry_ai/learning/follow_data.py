"""Build weak labels from demonstrated movement, never from executed or proposed AI actions."""

from __future__ import annotations

import json
import re
from bisect import bisect_right
from collections import Counter
from dataclasses import dataclass
from math import hypot, isfinite
from pathlib import Path

import numpy as np

from wzry_ai.replay.trace import read_trace
from wzry_ai.resources.catalog import dump_json

from .follow import FEATURES, SCHEMA, History, Ranker, fingerprint, scores
from .samples import _coordinates, files, partition_manifest, split


@dataclass(frozen=True)
class Choice:
    id: str
    episode: str
    frame: int
    action_at: float
    features: dict
    action: str
    baseline: str
    content: str
    synthetic: bool
    corrected: bool
    legacy: bool = False

    def summary(self):
        return {
            "id": self.id,
            "episode": self.episode,
            "frame": self.frame,
            "candidates": list(self.features),
            "target": self.action,
            "rule": self.baseline,
            "corrected": self.corrected,
        }


def _direction(item, counts):
    payload = item.get("payload", {})
    if item.get("source") not in {"manual", "windows_keyboard", "adb_touch"}:
        return None
    if not _coordinates(payload, (1920, 1080), counts):
        return None
    dt, arrival = payload.get("clock_error_ms", 0), payload.get("arrival_ms", 0)
    dx, dy = payload.get("dx"), payload.get("dy")
    if not all(
        type(v) in (float, int) and isfinite(v) for v in (item.get("at"), dx, dy, dt, arrival)
    ):
        return None
    if (
        not (0 <= dt <= 100 and -10 <= arrival <= 500 and max(abs(dx), abs(dy)) <= 1)
        or payload.get("clock_verified") is False
        or item["source"] == "adb_touch"
        and payload.get("clock_verified") is not True
    ):
        return None
    length = hypot(dx, dy)
    if length < 0.35:
        return None
    return dx / length, dy / length


def infer(direction, rows, features):
    sims = []
    for c in rows:
        if c["id"] not in features or c["distance"] < 65:
            continue
        sim = sum(x * y for x, y in zip(c["offset"], direction)) / c["distance"]
        sims.append((sim, c["id"]))
    sims.sort(reverse=True)
    if len(sims) < 2 or sims[0][0] < 0.88 or sims[0][0] - sims[1][0] < 0.18:
        return None
    return sims[0][1]


def examples(path, counts, excluded, reviews):
    stream = read_trace(path)
    head = next(stream)
    if head["mode"] != "demo":
        excluded["not_demo"] += 1
        stream.close()
        return
    resources = head["resources"]
    origin = resources.get("origin_session", head["session"])
    synthetic = bool(resources.get("synthetic"))
    times = []
    recent = []
    history = History()
    prev = None
    seen = set()
    for row in stream:
        o, d = row["observation"], row["decision"]
        episode = fingerprint([origin, d["episode"]])
        world = d["world"]
        context = (episode, o["generation"], world.get("hero_key"))
        if context != prev:
            times.clear()
            recent.clear()
            prev = context
        if d["stage"] != "in_game" or d["blocked"] or not d["episode"] or not d["state"]:
            times.clear()
            recent.clear()
            history = History()
            excluded["blocked_inputs"] += sum(
                item.get("action") == "move" for item in row.get("inputs", ())
            )
            continue
        now = o["at"]
        vectors = history.encode(world, now, context)
        times.append(now)
        recent.append((o, d, vectors))
        if len(times) > 96:
            times.pop(0)
            recent.pop(0)
        for index, item in enumerate(row.get("inputs", ())):
            if item.get("action") != "move":
                continue
            counts["moves"] += 1
            direction = _direction(item, counts)
            if not direction:
                excluded["bad_input_or_clock"] += 1
                continue
            at = item["at"]
            pos = bisect_right(times, at) - 1
            if pos < 0 or at - times[pos] > 0.25 or at > now + 0.25:
                excluded["no_prior_frame"] += 1
                continue
            before, decision, features = recent[pos]
            scene = decision["world"]
            if (
                scene.get("battle") not in {"follow", "fight"}
                or scene.get("form") in {"attached", "deer"}
                or scene.get("tower_danger")
                or scene.get("recent_danger")
                or scene.get("navigation") in {"escape", "unstick", "avoid_tower"}
                or not all(
                    before.get("status", {}).get(k, "ok") == "ok"
                    and before.get("age_ms", {}).get(k, 0) <= 250
                    for k in ("minimap", "health", "ui")
                )
            ):
                excluded["unsafe_state"] += 1
                continue
            if len(features) < 2 or scene.get("follow") not in features:
                excluded["no_choice"] += 1
                continue
            token = (context, before["frame"])
            if token in seen:
                excluded["repeat"] += 1
                continue
            label = infer(direction, scene["follow_candidates"], features)
            if not label:
                excluded["ambiguous"] += 1
                continue
            seen.add(token)
            content = fingerprint(sorted(features.values()))
            uid = fingerprint([episode, o["generation"], before["frame"], index, at, content])
            if uid in reviews:
                note = reviews[uid]
                label = note.get("target")
                if label == "exclude":
                    excluded["review"] += 1
                    continue
                if label not in features:
                    raise ValueError("更正的跟随对象不在当帧候选中")
            yield Choice(
                uid,
                episode,
                before["frame"],
                at,
                features,
                label,
                scene["follow"],
                content,
                synthetic,
                uid in reviews,
            )


def review_table(path):
    if not path:
        return {}
    notes = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(notes, dict) or not all(
        re.fullmatch("[0-9a-f]{64}", uid)
        and isinstance(note, dict)
        and set(note) == {"target", "reason"}
        and all(isinstance(s, str) and s.strip() for s in note.values())
        for uid, note in notes.items()
    ):
        raise ValueError("请使用单独的跟随纠错表，每条填写目标和原因")
    return notes


def correct(path, sample, target, reason):
    dest = Path(path)
    if dest.suffix.lower() != ".json" or dest.is_symlink():
        raise ValueError("请将跟随纠错保存在独立的 JSON 文件中")
    if not reason.strip() or target != "exclude" and target not in sample.features:
        raise ValueError("请选当帧候选并填写原因")
    notes = review_table(dest) if dest.exists() else {}
    notes[sample.id] = {"target": target, "reason": reason.strip()}
    dump_json(dest, notes)


def audit(paths, *, seed=42, reviews=None, manifest=None):
    notes = review_table(reviews)
    counts = Counter()
    excluded = Counter()
    seen = {}
    for path in files(paths):
        for sample in examples(path, counts, excluded, notes):
            if sample.id in seen:
                if sample != seen[sample.id]:
                    raise ValueError("同编号示范内容冲突")
                excluded["duplicate"] += 1
                continue
            seen[sample.id] = sample
    samples = list(seen.values())
    parts = split(samples, seed=seed, manifest=manifest)
    partition = partition_manifest(parts)
    if manifest and partition != manifest:
        raise ValueError("留出分区或样本内容已变化")
    report = {
        "schema": SCHEMA,
        "dimension": len(FEATURES),
        "counts": dict(counts),
        "excluded": dict(excluded),
        "episodes": len(partition["episodes"]),
        "partition": partition,
        "samples": len(samples),
        "corrected": sum(s.corrected for s in samples),
        "synthetic": sum(s.synthetic for s in samples),
        "labels": "demonstrated_direction",
        "shadow_only": True,
    }
    return parts, report


def evaluate(samples, weights):
    n = len(samples)
    correct = rule = agreements = covered = high = 0
    reciprocal = 0.0
    for s in samples:
        result = scores(weights, s.features)
        order = sorted(result, key=result.get, reverse=True)
        correct += order[0] == s.action
        rule += s.baseline == s.action
        reciprocal += 1 / (1 + order.index(s.action))
        agreements += order[0] == s.baseline
        if result[order[0]] - result[order[1]] >= 0.08:
            covered += 1
            high += order[0] == s.action
    return {
        "samples": n,
        "top1": round(correct / n, 6) if n else None,
        "rule_top1": round(rule / n, 6) if n else None,
        "mrr": round(reciprocal / n, 6) if n else None,
        "agreement": round(agreements / n, 6) if n else None,
        "covered": covered,
        "covered_top1": round(high / covered, 6) if covered else None,
    }


def train(paths, output, *, seed=42, reviews=None, epochs=60):
    if not 1 <= epochs <= 2000:
        raise ValueError("训练轮数应为 1–2000")
    parts, report = audit(paths, seed=seed, reviews=reviews)
    partition = report["partition"]
    if not all(parts.values()) or partition["cross_partition_duplicates"]:
        raise ValueError("至少需要三局可用示范，且不同分区不能含重复局面")
    if report["synthetic"] not in {0, report["samples"]}:
        raise ValueError("模拟示范不能混入真实训练集")
    # Pairwise logistic ranker. Validation alone determines the stopping point.
    pairs = np.asarray(
        [
            np.subtract(s.features[s.action], v)
            for s in parts["train"]
            for tid, v in s.features.items()
            if tid != s.action
        ]
    )
    w = np.zeros(len(FEATURES))
    best = None
    for i in range(epochs):
        w += 0.55 * (
            pairs.T @ (1 / (1 + np.exp(np.clip(pairs @ w, -50, 50)))) / len(pairs) - 0.012 * w
        )
        metric = evaluate(parts["dev"], w)
        rank = (metric["top1"], metric["mrr"], metric["covered"])
        if best is None or rank > best[0]:
            best = rank, w.copy(), i + 1
    w = best[1]
    data = fingerprint(partition)
    doc = {
        "version": SCHEMA,
        "features": list(FEATURES),
        "weights": w.tolist(),
        "data": data,
        "shadow_only": True,
    }
    doc["digest"] = fingerprint(doc)
    Ranker(doc)
    report.update(
        method="pairwise_logistic",
        best_epoch=best[2],
        seed=seed,
        model=doc["digest"],
        metrics={part: evaluate(s, w) for part, s in parts.items()},
        release_evidence=False,
    )
    dest = Path(output)
    dest.mkdir(parents=True, exist_ok=False)
    dump_json(dest / "model.json", doc)
    dump_json(dest / "split.json", partition)
    dump_json(dest / "report.json", report)
    return report


def evaluate_saved(paths, model, manifest, *, reviews=None):
    frozen = json.loads(Path(manifest).read_text(encoding="utf-8"))
    ranker = Ranker.open(model)
    if fingerprint(frozen) != ranker.data:
        raise ValueError("模型和数据分区摘要不一致")
    parts, report = audit(paths, reviews=reviews, manifest=frozen)
    return {
        "schema": SCHEMA,
        "model": ranker.fingerprint,
        "shadow_only": True,
        "synthetic": report["synthetic"],
        "test": evaluate(parts["test"], ranker.weights),
    }
