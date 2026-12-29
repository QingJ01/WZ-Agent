"""Shared CPU trainer for human demonstrations and executed rule decisions."""

from __future__ import annotations

from collections import Counter
import json
from math import isfinite
import os
from pathlib import Path
import uuid

from wzry_ai.config.model_manifest import digest
from wzry_ai.resources.catalog import dump_json
from .human_policy import (
    ACTION_NAMES,
    ACTION_TO_INDEX,
    FEATURE_VERSION,
    FEATURE_DIM,
    HumanPolicyPrediction,
    RUNTIME_EXECUTABLE_ACTION_NAMES as EXECUTABLE,
    build_human_policy_model,
    extract_features,
    feature_schema,
)
from .metrics import assess, evaluate, metrics, OFFENSIVE
from .samples import audit, partition_manifest, split


def report_path(path):
    return Path(path).with_name(Path(path).stem + "_report.json")


def _fit(features, labels, epochs, lr, seed):
    if not features or len(labels) != len(features) or any(len(f) != FEATURE_DIM for f in features):
        raise RuntimeError("训练样本数量或特征维度错误")
    if not 0 < lr <= 1 or epochs < 1:
        raise ValueError("学习率或训练轮数无效")
    try:
        import torch
    except ImportError as exc:
        raise RuntimeError("需要安装 PyTorch 训练依赖") from exc
    x = torch.tensor(features, dtype=torch.float32)
    if not torch.isfinite(x).all():
        raise ValueError("训练特征包含无效值")
    y = torch.tensor(labels, dtype=torch.long)
    with torch.random.fork_rng(devices=[]):
        torch.random.default_generator.manual_seed(seed)
        model = build_human_policy_model(FEATURE_DIM, len(ACTION_NAMES))
        opt = torch.optim.Adam(model.parameters(), lr=lr)
        loss_fn = torch.nn.CrossEntropyLoss()
        history = []
        model.train()
        for _ in range(epochs):
            total = 0.0
            for ids in torch.randperm(len(x)).split(64):
                opt.zero_grad()
                loss = loss_fn(model(x[ids]), y[ids])
                loss.backward()
                opt.step()
                total += loss.item() * len(ids)
            if not isfinite(total):
                raise RuntimeError("训练损失无效")
            history.append(round(total / len(x), 6))
        model.eval()
        with torch.inference_mode():
            scores = model(x)
            accuracy = (scores.argmax(1) == y).float().mean().item()
            train_loss = loss_fn(scores, y).item()
    return model, {
        "epochs": epochs,
        "lr": lr,
        "loss_history": history,
        "train_sample_count": len(x),
        "train_accuracy": accuracy,
        "train_loss": train_loss,
        "seed": seed,
    }


def _evaluate(model, batch):
    if not batch:
        return {"enabled": False, "sample_count": 0, "reason": "insufficient_independent_episodes"}, []
    import torch

    x = torch.tensor([extract_features(s.state) for s in batch], dtype=torch.float32)
    y = torch.tensor([ACTION_TO_INDEX[s.action] for s in batch])
    with torch.inference_mode():
        scores = model(x)
        p, idx = scores.softmax(dim=1).max(1)
        loss = torch.nn.functional.cross_entropy(scores, y).item()
    predictions = [HumanPolicyPrediction(ACTION_NAMES[n], v) for v, n in zip(p.tolist(), idx.tolist())]
    info = metrics(
        [s.action for s in batch], [p.action for p in predictions], [p.confidence for p in predictions]
    )
    return {"enabled": True, "loss": loss, **info}, predictions


def _save(model, dest, report, report_file, *, metadata=None):
    import torch

    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.resolve() == Path(report_file).resolve():
        raise ValueError("权重与报告不能使用同一个文件")
    tmp = dest.with_name(f".{uuid.uuid4().hex}.tmp")
    try:
        torch.save(
            {
                "model_state": model.state_dict(),
                "input_dim": FEATURE_DIM,
                "actions": ACTION_NAMES,
                "feature_schema": feature_schema(),
                "metadata": {**(metadata or {}), "source": report["source"], "training_report": report},
            },
            tmp,
        )
        os.replace(tmp, dest)
    finally:
        if tmp.exists():
            tmp.unlink()
    external = {**report, "model_sha256": digest(dest)}
    dump_json(report_file, external)
    if Path(report_file).resolve() != report_path(dest).resolve():
        dump_json(report_path(dest), external)
    return dest


def train(
    paths,
    output,
    *,
    source="human",
    epochs=20,
    lr=0.001,
    seed=42,
    hero="yao",
    fraction=0.2,
    reviews=None,
    min_samples=1,
    min_action_samples=20,
    report_file=None,
    max_bad_coordinates=0.05,
    manifest=None,
    threshold=0.8,
    allowed=OFFENSIVE,
    metadata=None,
):
    """Group first, before transforms, batching, shuffling or computing metrics."""
    if source not in {"human", "rule"} or hero != "yao":
        raise ValueError("仅支持瑶的人工示范或已发送规则技能")
    if not set(allowed) <= OFFENSIVE or not 0.5 <= threshold <= 1:
        raise ValueError("候选动作范围或置信度不正确")
    dest = Path(output)
    report_file = Path(report_file or report_path(dest))
    if dest.suffix not in {".pt", ".pth"} or report_file.suffix != ".json":
        raise ValueError("请使用独立的 .pt 权重和 .json 报告")
    path = dest.with_name(dest.stem + "_split.json")
    if path.resolve() == report_file.resolve():
        raise ValueError("分区清单和评估报告不能使用同一路径")
    sources = {Path(p).resolve() for p in (manifest, reviews) if p}
    targets = {dest, report_file, path, report_path(dest)}
    if sources & {p.resolve() for p in targets}:
        raise ValueError("不能覆盖冻结清单或复核记录")
    for target in targets:
        if target.exists() or target.is_symlink():
            raise FileExistsError(f"训练输出已存在。请为此版本使用新名称 {target}")
    if not 0 <= max_bad_coordinates <= 1 or min_samples < 1 or min_action_samples < 1:
        raise ValueError("训练审核参数无效")
    data = audit(paths, sources={source}, hero=hero, reviews=reviews, seed=seed)
    eligible = [s for s in data.samples if s.action in EXECUTABLE]
    excluded = Counter(s.action for s in data.samples if s.action not in EXECUTABLE)
    counts = Counter(s.action for s in eligible)
    saved = json.loads(Path(manifest).read_text(encoding="utf-8")) if manifest else None
    parts = split(eligible, seed=seed, fraction=fraction, manifest=saved)
    spec = partition_manifest(parts)
    if saved and saved != spec:
        raise ValueError("分区样本内容与冻结清单不一致")
    report = {
        **data.report,
        "schema_version": 3,
        "feature_version": FEATURE_VERSION,
        "hero": hero,
        "source": source,
        "evaluation_source": source,
        "partition": spec,
        "sample_count": len(eligible),
        "min_samples": min_samples,
        "action_counts": dict(counts),
        "legal_actions": sorted(EXECUTABLE),
        "runtime_unsupported_actions": dict(excluded),
        "missing_actions": [k for k in ACTION_NAMES if k not in counts],
        "covered_action_count": len(counts),
        "rare_actions": {a: n for a, n in counts.items() if n < min_action_samples},
        "per_action_min_samples": min_action_samples,
        "ready": False,
        "eligible": False,
        "validation": {"enabled": False, "sample_count": 0},
        "test": {"enabled": False, "sample_count": 0},
        "evaluation_data": spec["hashes"]["test"],
        "actions": list(ACTION_NAMES),
        "fit_content": sorted({s.content for group in ("train", "dev") for s in parts[group]}),
    }

    def block(reason, message):
        report["training"] = {"blocked": True, "reason": reason}
        # A failed attempt must not invalidate an already selected checkpoint.
        failure = (
            report_file
            if not dest.exists()
            else report_file.with_name(report_file.stem + "_failed.json")
        )
        dump_json(failure, report)
        raise RuntimeError(message)

    if report["data_quality"]["coordinate_out_of_bounds_ratio"] > max_bad_coordinates:
        block("coordinate_out_of_bounds", "人工示范坐标检查失败，存在越界触摸事件，请核对校准或复核记录")
    if len(eligible) < max(1, min_samples) or not parts["train"]:
        prefix = "not enough self-training rows" if source == "rule" else "no policy training rows found"
        block("insufficient_samples", f"{prefix}: {len(eligible)}/{max(1, min_samples)}")
    if spec["cross_partition_duplicates"]:
        block("duplicate_data", "同一来源观测出现在不同分区，请先排除重复记录")
    training = parts["train"]
    try:
        model, stats = _fit(
            [extract_features(s.state) for s in training],
            [ACTION_TO_INDEX[s.action] for s in training],
            epochs,
            lr,
            seed,
        )
        validation, _ = _evaluate(model, parts["dev"])
        test, predictions = _evaluate(model, parts["test"])
    except (RuntimeError, ValueError) as exc:
        block("training_failed", str(exc))
    report.update(training=stats, validation=validation, test=test, ready=True)
    report["comparison"] = evaluate(parts["test"], predictions, threshold=threshold, allowed=allowed)
    from .human_policy import validate_policy_training_report_for_runtime

    report["exclusions"] = assess(report, allowed)
    if validate_policy_training_report_for_runtime(report):
        report["exclusions"].append("validation_quality")
    report["eligible"] = not report["exclusions"]
    _save(model, dest, report, report_file, metadata=metadata)
    dump_json(path, spec)
    return dest


def train_ungrouped(
    features,
    labels,
    *,
    output,
    epochs=20,
    lr=0.001,
    metadata=None,
    report_path=None,
    random_seed=42,
    validation_fraction=0.2,
    min_action_samples=20,
):
    """Compatibility for explicit arrays with no episode information. Never use them for holdout."""
    model, stats = _fit(features, labels, epochs, lr, random_seed)
    report = {
        "sample_count": len(labels),
        "action_counts": dict(Counter(ACTION_NAMES[i] for i in labels)),
        "source": "ungrouped",
        "legacy_ungrouped": len(labels),
        "training": stats,
        "eligible": False,
        "validation": {"enabled": False, "reason": "missing_episode_ids"},
    }
    return _save(
        model,
        Path(output),
        report,
        report_path or Path(output).with_name(Path(output).stem + "_report.json"),
        metadata=metadata,
    )
