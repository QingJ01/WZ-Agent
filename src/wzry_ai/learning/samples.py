"""Read-only ingestion of v1/v2 rows and v3 observations with reviewed labels.

Observation timestamps and input timestamps share the source clock. File position
is never used to justify associating a gesture with a later observation.
"""

from __future__ import annotations

from bisect import bisect_right
from collections import Counter
from dataclasses import dataclass, replace
from hashlib import sha256
import json
from math import isfinite
from pathlib import Path

from wzry_ai.replay.trace import encode, read_trace, rows
from wzry_ai.resources.catalog import dump_json
from wzry_ai.runtime.contracts import Intent
from .metrics import ranking_locked
from .human_policy import ACTION_NAMES, RUNTIME_EXECUTABLE_ACTION_NAMES as EXECUTABLE, extract_features


def fingerprint(value):
    return sha256(encode(value).encode()).hexdigest()


@dataclass(frozen=True)
class Sample:
    id: str
    episode: str
    hero: str
    frame: int
    at: float
    action_at: float
    state: dict
    source: str
    action: str
    baseline: str
    legal: tuple[str, ...]
    legacy: bool = False
    synthetic: bool = False
    corrected: bool = False
    # Observation identity is independent of the action label, device and file path.
    content: str = ""
    protected: bool = False


@dataclass
class Audit:
    samples: list[Sample]
    report: dict


def correct(path, sample, action, reason):
    if action is not None and action not in ACTION_NAMES:
        raise ValueError("不支持的纠错动作")
    if not reason.strip():
        raise ValueError("请填写复核原因")
    dest = Path(path)
    if dest.suffix.lower() != ".json":
        raise ValueError("复核结果需要单独保存为 JSON")
    data = (
        json.loads(dest.read_text(encoding="utf-8")) if dest.exists() else {"version": 1, "reviews": {}}
    )
    if (
        dest.is_symlink()
        or not isinstance(data, dict)
        or set(data) != {"version", "reviews"}
        or data.get("version") != 1
        or not isinstance(data.get("reviews"), dict)
    ):
        raise ValueError("复核文件格式不兼容")
    data["reviews"][sample.id] = {"action": action, "reason": reason, "content": sample.content}
    dump_json(dest, data)


def split(samples, *, seed=42, fraction=0.2, manifest=None):
    """Assign whole, identified episodes. An ungrouped recording is train-only."""
    if not 0 <= fraction < 0.5:
        raise ValueError("每个保留分区的比例应在 [0, 0.5) 内")
    episodes = sorted(
        {s.episode for s in samples if s.episode and not s.legacy}, key=lambda e: fingerprint([seed, e])
    )
    if manifest is None:
        n = (
            min((len(episodes) - 1) // 2, max(1, int(len(episodes) * fraction)))
            if episodes and fraction
            else 0
        )
        owner = {
            e: ("test" if i < n else "dev" if i < 2 * n else "train") for i, e in enumerate(episodes)
        }
    else:
        owner = manifest["episodes"]
        if set(episodes) != set(owner) or not set(owner.values()) <= {"train", "dev", "test"}:
            raise ValueError("对局清单与数据不一致")
    parts = {"train": [], "dev": [], "test": []}
    for s in samples:
        parts[owner[s.episode] if s.episode and not s.legacy else "train"].append(s)
    for batch in parts.values():
        batch.sort(key=lambda s: (s.episode, s.frame, s.action_at, s.id))
    return parts


def partition_manifest(parts):
    owners = {}
    counts = {}
    hashes = {}
    scenes = {}
    overlaps = set()
    for name, samples in parts.items():
        counts[name] = len(samples)
        hashes[name] = fingerprint([(s.id, s.action, s.content) for s in samples])
        for s in samples:
            if s.episode and not s.legacy and owners.setdefault(s.episode, name) != name:
                raise ValueError("同一局进入多个分区")
            if s.content and scenes.setdefault(s.content, name) != name:
                overlaps.add(s.content)
    return {
        "version": 1,
        "episodes": owners,
        "samples": counts,
        "hashes": hashes,
        "cross_partition_duplicates": len(overlaps),
    }


def files(paths):
    for item in paths:
        path = Path(item)
        if path.is_dir():
            yield from sorted(path.rglob("*.jsonl"))
        elif path.is_file():
            yield path
        else:
            raise FileNotFoundError(str(path))


def _coordinates(payload, plane, counts):
    if (
        not isinstance(payload, dict)
        or not isinstance(plane, (tuple, list))
        or len(plane) != 2
        or not all(type(v) in (int, float) and isfinite(v) and v > 0 for v in plane)
    ):
        counts["coordinate_sample_count"] += 1
        counts["coordinate_out_of_bounds_count"] += 1
        return False
    for a, b in [("x", "y"), ("start_x", "start_y"), ("end_x", "end_y")]:
        if a not in payload and b not in payload:
            continue
        counts["coordinate_sample_count"] += 1
        x, y = payload.get(a), payload.get(b)
        if not (
            isinstance(x, (int, float))
            and isinstance(y, (int, float))
            and 0 <= x < plane[0]
            and 0 <= y < plane[1]
        ):
            counts["coordinate_out_of_bounds_count"] += 1
            return False
    return True


def _legacy(path, counts, excluded):
    from wzry_ai.config.model_manifest import digest

    file_id = digest(path)
    for n, row in enumerate(rows(path)):
        v = row.get("schema_version")
        counts["frames"] += 1
        if not isinstance(row.get("state") or {}, dict):
            excluded["no_state"] += 1
            counts["frames_without_label"] += 1
            continue
        counts["frames_without_label"] += 1
        if v == 2:
            human = row.get("human_action") or {}
            if not isinstance(human, dict) or not isinstance(row.get("metadata") or {}, dict):
                excluded["malformed"] += 1
                continue
            name = human.get("action")
            plane = (row.get("metadata") or {}).get("touch_size") or (2400, 1080)
            if isinstance(plane, str):
                try:
                    plane = tuple(map(int, plane.replace(",", "x").split("x")))
                except ValueError:
                    plane = ()
            if not _coordinates(human.get("payload") or {}, plane, counts):
                excluded["coordinates"] += 1
                continue
            source = "human"
        elif v == 1:
            executed = row.get("executed_action") or {}
            if not isinstance(executed, dict) or not isinstance(row.get("action_source", ""), str):
                excluded["malformed"] += 1
                continue
            name = executed.get("action")
            source = row.get("action_source") or "unknown"
            if source in {"control_disabled", "suggestion"}:
                counts["suggestions"] += 1
                excluded["not_executed"] += 1
                continue
            if source == "policy":
                source = "model"
            if source not in {"rule", "model"}:
                source = "unknown"
        else:
            excluded["wrong_schema"] += 1
            continue
        if name == "stop":
            name = "no_op"
        if not name or name not in ACTION_NAMES:
            excluded["unknown_action" if name else "unlabelled"] += 1
            continue
        state = row.get("state") or {}
        if not state:
            excluded["no_state"] += 1
            continue
        counts["frames_without_label"] -= 1
        key = fingerprint([file_id, n])
        if not isinstance(row.get("hero_key", ""), str):
            excluded["malformed"] += 1
            continue
        # No recovered episode ID from session_id alone, even if a file has one.
        yield Sample(
            key,
            "",
            row.get("hero_key") or "yao",
            n,
            0.0,
            0.0,
            state,
            source,
            name,
            "",
            (),
            legacy=True,
            content=fingerprint([n, state, name]),
        )


def _facts(row):
    obs = row["observation"]
    return {k: obs.get(k) for k in ("minimap", "bars", "signals", "events")}


def _trace(path, counts, excluded, window, *, stream=None):
    if stream is None:
        stream = read_trace(path)
    header = next(stream)
    mode = header["mode"]
    resources = header.get("resources", {})
    origin = resources.get("origin_session", header["session"])
    synthetic = bool(resources.get("synthetic"))
    times = []
    history = []
    prev = None
    labelled = set()
    for row in stream:
        o, d = row["observation"], row["decision"]
        if o["frame"] != d["frame"] or o["generation"] != d["generation"]:
            raise ValueError("示范观测和决策编号错位")
        if prev != o["generation"]:
            prev = o["generation"]
            times.clear()
            history.clear()
            labelled.clear()
        counts["frames"] += 1
        counts["frames_without_label"] += 1
        history.append(row)
        times.append(o["at"])
        if len(times) > 512:
            del times[:256]
            del history[:256]
        d_inputs = []
        if mode == "demo":
            for i, item in enumerate(row.get("inputs", [])):
                if item.get("source") not in {"adb_touch", "windows_keyboard", "manual"}:
                    excluded["input_source"] += 1
                    continue
                payload = item.get("payload") or {}
                if not _coordinates(payload, (1920, 1080), counts):
                    excluded["coordinates"] += 1
                    continue
                at = item.get("at")
                error = payload.get("clock_error_ms", 0)
                arrival = payload.get("arrival_ms", 0)
                if (
                    not all(type(t) in (float, int) and isfinite(t) for t in (at, error, arrival))
                    or payload.get("clock_verified") is False
                    or (
                        item.get("source") == "adb_touch"
                        and not synthetic
                        and payload.get("clock_verified") is not True
                    )
                    or not 0 <= error <= 100
                    or not -10 <= arrival <= 500
                ):
                    excluded["clock"] += 1
                    continue
                pos = bisect_right(times, at) - 1
                if pos < 0:
                    excluded["no_prior_observation"] += 1
                    continue
                if at - times[pos] > window or history[pos]["decision"]["episode"] != d["episode"]:
                    excluded["expired"] += 1
                    continue
                d_inputs.append((history[pos], at, item.get("action"), "human", i))
        if mode == "execute":
            actual = {r["request_id"]: r for r in row.get("receipts", []) if r["outcome"] == "sent"}
            for j, intent in enumerate(d.get("accepted", ())):
                rid = f"{o['generation']}/{d['episode']}/{o['frame']}/{j}"
                r = actual.get(rid)
                if not r or intent["action"] != r["action"] or intent["target"] != r.get("target", ""):
                    continue
                source = {"policy": "model", "rule": "rule"}.get(intent["source"], "unknown")
                d_inputs.append((row, o["at"], r["action"], source, j))
        counts["suggestions"] += len(d["accepted"]) - (len(d_inputs) if mode == "execute" else 0)
        for before, at, name, source, index in d_inputs:
            obs = before["observation"]
            prior = before["decision"]
            key = prior["world"].get("hero_key")
            if (
                not prior["state"]
                or prior["blocked"]
                or not isinstance(key, str)
                or not key
                or not prior["episode"]
                or prior["stage"] != "in_game"
                or obs["ui"].get("blocked")
            ):
                excluded["no_valid_state"] += 1
                continue
            if name == "stop":
                name = "no_op"
            if name == "attach_teammate" and key != "yao":
                name = "cast_r"
            if (
                name == "attach_teammate"
                and key == "yao"
                and prior["world"].get("form") == "attached"
            ):
                name = "detach"
            if name not in (*ACTION_NAMES, "cast_r", "detach"):
                excluded["unknown_action" if name else "unlabelled"] += 1
                continue
            if obs["frame"] not in labelled:
                labelled.add(obs["frame"])
                counts["frames_without_label"] -= 1
            group = fingerprint([origin, prior["episode"]])
            token = fingerprint([group, obs["generation"], o["frame"], obs["frame"], at, source, index])
            rules = [p["action"] for p in prior["proposed"] if p["action"] in EXECUTABLE]
            protected = ranking_locked(Intent(**p) for p in prior["proposed"])
            baseline = prior.get("candidate", {}).get("rule") or next(
                (
                    i["action"]
                    for i in prior["accepted"]
                    if i.get("source") == "rule" and i["action"] in EXECUTABLE
                ),
                "stay_attached" if prior["state"].get("yao_state") == "attached" else "no_op",
            )
            legal = list(rules) + ["no_op"]
            if prior["state"].get("yao_state") == "attached":
                legal.append("stay_attached")
            content = fingerprint([_facts(before), key, prior["state"]])
            yield Sample(
                token,
                group,
                key,
                obs["frame"],
                obs["at"],
                at,
                prior["state"],
                source,
                name,
                baseline,
                tuple(sorted(set(legal))),
                synthetic=synthetic,
                content=content,
                protected=protected,
            )


def audit(paths, *, sources=None, hero=None, reviews=None, window=0.25, seed=42):
    if not 0 < window <= 1:
        raise ValueError("无效观察窗口")
    counts, excluded = Counter(), Counter()
    corrections = {}
    if reviews:
        data = json.loads(Path(reviews).read_text(encoding="utf-8"))
        if data.get("version") != 1:
            raise ValueError("未知纠错版本")
        corrections = data["reviews"]
    accepted = []
    seen = set()
    origin = Counter()
    for path in files(paths):
        first = next(rows(path), {})
        counts["files"] += 1
        stream = (
            _trace(path, counts, excluded, window)
            if first.get("kind") == "header"
            else _legacy(path, counts, excluded)
        )
        for sample in stream:
            origin[sample.source] += 1
            if sample.id in seen:
                counts["duplicates"] += 1
                continue
            seen.add(sample.id)
            if sources is not None and sample.source not in sources or hero and sample.hero != hero:
                excluded["filtered"] += 1
                continue
            if sample.id in corrections:
                change = corrections[sample.id]
                if change["content"] != sample.content:
                    raise ValueError("原始记录已更改，不能套用复核")
                if change["action"] is None:
                    excluded["review"] += 1
                    continue
                if change["action"] not in ACTION_NAMES:
                    raise ValueError("未知复核标签")
                sample = replace(sample, action=change["action"], corrected=True)
            try:
                valid = all(isfinite(v) for v in extract_features(sample.state))
            except (KeyError, OverflowError, ValueError, TypeError):
                valid = False
            if not valid:
                excluded["features"] += 1
                continue
            accepted.append(sample)
    parts = split(accepted, seed=seed)
    manifest = partition_manifest(parts)
    quality = {k: counts[k] for k in ("coordinate_sample_count", "coordinate_out_of_bounds_count")}
    quality["clock_exclusions"] = excluded["clock"]
    quality["coordinate_out_of_bounds_ratio"] = quality["coordinate_out_of_bounds_count"] / max(
        1, quality["coordinate_sample_count"]
    )
    report = {
        k: counts[k] for k in ("files", "frames", "duplicates", "frames_without_label", "suggestions")
    }
    report.update(
        version=3,
        window_ms=window * 1000,
        excluded=dict(excluded),
        data_quality=quality,
        sample_count=len(accepted),
        sources=dict(Counter(s.source for s in accepted)),
        observed_sources=dict(origin),
        heroes=dict(Counter(s.hero for s in accepted)),
        action_counts=dict(Counter(s.action for s in accepted)),
        episodes=len(manifest["episodes"]),
        legacy_ungrouped=sum(s.legacy for s in accepted),
        corrected=sum(s.corrected for s in accepted),
        synthetic=sum(s.synthetic for s in accepted),
        partition=manifest,
    )
    return Audit(accepted, report)


def has_trace_example(path, source, *, limit=512):
    """Bound startup inspection. The full audit still runs before training."""
    from itertools import islice

    head = next(read_trace(path))
    if head["mode"] != {"human": "demo", "rule": "execute"}.get(source):
        return False
    stream = read_trace(path)
    return any(
        s.hero == "yao" and s.source == source and s.action in EXECUTABLE
        for s in _trace(path, Counter(), Counter(), 0.25, stream=islice(stream, limit + 1))
    )
