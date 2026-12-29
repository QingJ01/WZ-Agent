"""Comparison-only by default, immutable local selections, explicit rollback."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import replace
import json
import os
from pathlib import Path
import re
import shutil
import uuid

from wzry_ai.config.model_manifest import digest
from wzry_ai.resources.catalog import dump_json
from .human_policy import (
    ACTION_NAMES,
    FEATURE_VERSION,
    RUNTIME_EXECUTABLE_ACTION_NAMES as EXECUTABLE,
    load_human_policy,
    validate_policy_training_report_for_runtime,
)
from .metrics import assess, evaluate, metrics, rank_reason, ranking_locked, score_matrix
from .samples import audit, split, partition_manifest
from .trainer import report_path


def _verify_score(score, n):
    cm = score["confusion_matrix"]
    if not set(cm) <= EXECUTABLE or any(
        not row
        or not set(row) <= set(ACTION_NAMES)
        or any(type(v) is not int or v <= 0 for v in row.values())
        for row in cm.values()
    ):
        raise ValueError
    expected = score_matrix(cm)
    if expected["sample_count"] != n or any(
        expected[k] != score[k] for k in expected if k != "mean_confidence"
    ):
        raise ValueError
    return {action: sum(row.values()) for action, row in cm.items()}


def _verify_counts(report, comparison, n):
    for key, part in (("validation", "dev"), ("test", "test")):
        score = report[key]
        if score["enabled"] is not bool(n[part]):
            raise ValueError
        if n[part]:
            _verify_score(score, n[part])
    support = _verify_score(comparison["raw"], n["test"])
    if any(_verify_score(comparison[k], n["test"]) != support for k in ("rule", "effective")):
        raise ValueError
    if n["test"] and report["test"]["confusion_matrix"] != comparison["raw"]["confusion_matrix"]:
        raise ValueError
    counts = comparison["independent"]
    groups = comparison["episodes_by_action"]
    if set(counts) != set(support) or set(groups) != set(support):
        raise ValueError
    for key, size in support.items():
        if not (
            type(counts[key]) is int
            and type(groups[key]) is int
            and 0 < groups[key] <= counts[key] <= size
            and groups[key] <= comparison["episodes"]
        ):
            raise ValueError
    quality = report["data_quality"]
    observed = (
        report["synthetic"],
        report["legacy_ungrouped"],
        quality["clock_exclusions"],
        quality["coordinate_out_of_bounds_count"],
        quality["coordinate_sample_count"],
    )
    if not all(type(v) is int and v >= 0 for v in observed) or n["train"] <= 0:
        raise ValueError
    if not set(report["action_counts"]) <= EXECUTABLE or any(
        type(v) is not int or v <= 0 for v in report["action_counts"].values()
    ):
        raise ValueError
    if not all(re.fullmatch("[a-f0-9]{64}", v) for v in report["partition"]["hashes"].values()):
        raise ValueError


def _verify_report(report):
    """A complete, internally consistent v3 report is required even for registry display."""
    try:
        parts = report["partition"]
        n = parts["samples"]
        comparison = report["comparison"]
        if (
            report["schema_version"] != 3
            or report["feature_version"] != FEATURE_VERSION
            or tuple(report["actions"]) != ACTION_NAMES
            or report["ready"] is not True
            or not isinstance(report["synthetic"], int)
            or not isinstance(report["legacy_ungrouped"], int)
            or not isinstance(report["fit_content"], list)
            or not report["fit_content"]
            or not all(
                isinstance(v, str) and re.fullmatch("[a-f0-9]{64}", v) for v in report["fit_content"]
            )
            or set(n) != {"train", "dev", "test"}
            or set(parts["hashes"]) != set(n)
            or not all(type(v) is int and v >= 0 for v in n.values())
            or not set(parts["episodes"].values()) <= set(n)
            or report["sample_count"] != sum(n.values())
            or sum(report["action_counts"].values()) != report["sample_count"]
            or report["training"]["train_sample_count"] != n["train"]
            or report["validation"]["sample_count"] != n["dev"]
            or report["test"]["sample_count"] != n["test"]
            or not 0.5 <= comparison["threshold"] <= 1.0
            or report["evaluation_data"] != parts["hashes"]["test"]
            or report["evaluation_source"] != report["source"]
            or any(comparison[k]["sample_count"] != n["test"] for k in ("rule", "raw", "effective"))
            or comparison["episodes"] != sum(split == "test" for split in parts["episodes"].values())
        ):
            raise ValueError
        _verify_counts(report, comparison, n)
        exclusions = assess(report, comparison["allowed"])
        if validate_policy_training_report_for_runtime(report):
            exclusions.append("validation_quality")
        if report["exclusions"] != exclusions or report["eligible"] is not (not exclusions):
            raise ValueError
    except (AttributeError, KeyError, TypeError, ValueError) as exc:
        raise RuntimeError("候选报告的类别、分区、样本数或评估结论不一致") from exc


def verify_artifacts(path, report, signature, embedded):
    external_path = report_path(path)
    if not embedded or not report or not external_path.is_file():
        raise RuntimeError("候选缺少内嵌或外部训练报告")
    side = json.loads(external_path.read_text(encoding="utf-8"))
    if (
        not isinstance(side, dict)
        or not isinstance(report, dict)
        or side.pop("model_sha256", None) != signature
        or side != report
    ):
        raise RuntimeError("权重指纹或报告与检查点不一致")
    if report.get("hero") != "yao" or report.get("source") not in {"human", "rule"}:
        raise RuntimeError("候选的英雄或训练来源错误")
    _verify_report(report)


class Candidate:
    def __init__(self, runtime, report, *, active=(), threshold=0.8, signature=None):
        self.runtime = runtime
        self.report = report
        self.fingerprint = signature
        self.active = frozenset(active)
        self.threshold = threshold
        self.eligible = False

    @classmethod
    def open(cls, path, *, active=(), threshold=None):
        path = Path(path)
        signature = digest(path)
        runtime = load_human_policy(path, offline=True)
        if runtime.feature_version != FEATURE_VERSION:
            raise RuntimeError("候选特征版本错误")
        report = runtime.report
        verify_artifacts(path, report, signature, runtime.embedded_report)
        reviewed = report["comparison"]["threshold"]
        threshold = reviewed if threshold is None else float(threshold)
        if not 0.5 <= threshold <= 1:
            raise ValueError("候选置信度应在 0.5–1.0")
        candidate = cls(runtime, report, active=active, threshold=threshold, signature=signature)
        candidate.eligible = bool(
            active
            and signature
            and not assess(report, active)
            and not validate_policy_training_report_for_runtime(report)
            and threshold == reviewed
            and report.get("eligible") is True
        )
        return candidate

    def consider(self, key, state, proposals, learned):
        ranked = sorted((p for p in proposals if p.action in EXECUTABLE), key=lambda p: -p.priority)
        rule = (
            ranked[0].action
            if ranked
            else ("stay_attached" if getattr(state, "yao_state", None) == "attached" else "no_op")
        )
        info = {"rule": rule, "mode": "active" if self.eligible else "shadow"}
        if self.report and (key != "yao" or self.report.get("hero") != key):
            return {**info, "rejected": "wrong_hero"}, None
        pred = self.runtime.predict(state)
        if not pred or pred.action not in learned:
            return {**info, "rejected": "forbidden"}, None
        info.update(action=pred.action, confidence=pred.confidence)
        reason = rank_reason(
            rule, pred.action, pred.confidence, self.threshold, {p.action for p in ranked}
        )
        if not self.report:
            reason = "missing_report"
        elif ranking_locked(proposals):
            reason = "protected"
        elif not reason and (pred.action not in self.active or not self.eligible):
            reason = "shadow"
        if reason:
            return {**info, "rejected": reason}, None
        if rule == pred.action:
            return {**info, "agreement": True}, None
        match = next(p for p in ranked if p.action == pred.action)
        # Keep all targets, action lifetimes and interlocks. The model cannot add an action.
        chosen = replace(match, source="policy", priority=ranked[0].priority + 1)
        return info, (chosen, *(p for p in proposals if p is not match))


def compare_candidates(paths, models, *, reviews=None, manifest=None, seed=42, threshold=0.8):
    data = audit(paths, sources={"human"}, hero="yao", reviews=reviews, seed=seed)
    samples = [s for s in data.samples if s.action in EXECUTABLE]
    frozen = json.loads(Path(manifest).read_text(encoding="utf-8")) if manifest else None
    parts = split(samples, seed=seed, manifest=frozen)
    spec = partition_manifest(parts)
    if frozen and spec != frozen or spec["cross_partition_duplicates"]:
        raise ValueError("对局清单或跨分区去重不通过")
    test = parts["test"]
    if not test:
        raise ValueError("需要有独立对局编号的人工保留集")
    result = {
        "partition": spec,
        "hero": "yao",
        "rule": metrics([s.action for s in test], [s.baseline for s in test]),
        "models": [],
        "synthetic": any(s.synthetic for s in test),
    }
    grouped = defaultdict(list)
    for idx, s in enumerate(test):
        grouped[s.episode].append(idx)
    for path in models:
        candidate = Candidate.open(path)
        owners = candidate.report["partition"]["episodes"]
        if any(owners.get(s.episode) in {"dev", "train"} for s in test):
            raise ValueError("候选曾用保留对局训练或调参")
        fit = set(candidate.report["fit_content"])
        if any(s.content in fit for s in test):
            raise ValueError("候选训练或调参数据与人工保留集存在重复观测")
        predictions = [candidate.runtime.predict(s.state) for s in test]
        allowed = candidate.report["comparison"]["allowed"]
        score = evaluate(test, predictions, threshold=threshold, allowed=allowed)
        by_episode = {}
        for key, ids in grouped.items():
            report = evaluate(
                [test[i] for i in ids],
                [predictions[i] for i in ids],
                threshold=threshold,
                allowed=allowed,
            )
            by_episode[key] = {
                k: {
                    field: report[k][field]
                    for field in ("sample_count", "macro_f1", "survival_misses", "false_casts")
                }
                for k in ("rule", "raw", "effective")
            }
        result["models"].append(
            {
                "id": candidate.fingerprint,
                "source": candidate.report["source"],
                "episodes": by_episode,
                "metrics": score["raw"],
                "comparison": score,
            }
        )
    return result


class Registry:
    """The active pointer is replaced last, after validating an independent local copy."""

    def __init__(self, root):
        self.root = Path(root)
        self.pointer = self.root / "current.json"

    def history(self):
        if not self.pointer.exists():
            return []
        return json.loads(self.pointer.read_text(encoding="utf-8"))["history"]

    def _path(self, v):
        if not re.fullmatch("[a-f0-9]{64}", v):
            raise ValueError("非法候选标识")
        return self.root / "versions" / f"{v}.pt"

    def _save(self, history):
        tmp = self.root / f".{uuid.uuid4().hex}.json"
        dump_json(tmp, {"version": 1, "history": history})
        os.replace(tmp, self.pointer)

    def _open(self, entry, actions=None, threshold=None):
        allowed = entry["actions"] if actions is None else set(entry["actions"]) & set(actions)
        c = Candidate.open(self._path(entry["id"]), active=allowed, threshold=threshold)
        if c.fingerprint != entry["id"]:
            raise RuntimeError("候选版本已被更改")
        return c

    def select(self, path, *, activate=()):
        path = Path(path)
        c = Candidate.open(path, active=activate)
        if activate and not c.eligible:
            raise ValueError("此候选只能旁路比较，不能参与执行")
        dest = self._path(c.fingerprint)
        dest.parent.mkdir(parents=True, exist_ok=True)
        for src, target in [(path, dest), (report_path(path), report_path(dest))]:
            if not target.exists():
                shutil.copyfile(src, target)
            elif digest(src) != digest(target):
                raise ValueError("归档内容与版本不一致")
        entry = {"id": c.fingerprint, "actions": sorted(activate)}
        self._open(entry)
        history = self.history()
        if not history or history[-1] != entry:
            self._save(history + [entry])
        return c.fingerprint

    def current(self, *, actions=None, threshold=None):
        history = self.history()
        return self._open(history[-1], actions, threshold) if history else None

    def rollback(self):
        history = self.history()
        if not history:
            return None
        history.pop()
        if history:
            self._open(history[-1])
            # Rollback never silently re-enables opt-in model actions.
            history[-1]["actions"] = []
        self._save(history)
        return history[-1]["id"] if history else None


def candidate_from_env():
    actions = frozenset(
        filter(None, (s.strip() for s in os.getenv("WZRY_POLICY_ACTIONS", "").split(",")))
    )
    threshold = float(os.getenv("WZRY_HUMAN_POLICY_CONFIDENCE", ".8"))
    if os.getenv("WZRY_POLICY_REGISTRY"):
        return Registry(os.environ["WZRY_POLICY_REGISTRY"]).current(actions=actions, threshold=threshold)
    return Candidate.open(
        os.getenv("WZRY_HUMAN_POLICY_PATH", "models/human_policy.pt"),
        active=actions,
        threshold=threshold,
    )
