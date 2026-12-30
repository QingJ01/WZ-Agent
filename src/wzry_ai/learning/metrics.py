"""Same denominators for rule, raw predictions and final legal decisions."""

from __future__ import annotations

from collections import Counter, defaultdict
from math import sqrt

from .human_policy import RUNTIME_EXECUTABLE_ACTION_NAMES as EXECUTABLE

PROTECTED = {"cast_f", "cast_active_item", "recover", "attach_teammate"}
OFFENSIVE = {"cast_q", "cast_e", "basic_attack"}


def _interval(k, n):
    if not n:
        return None
    p = k / n
    z = 1.96
    center = (p + z * z / (2 * n)) / (1 + z * z / n)
    span = z * sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / (1 + z * z / n)
    return [round(max(0, center - span), 6), round(min(1, center + span), 6)]


def metrics(actual, predicted, confidences=None):
    if len(actual) != len(predicted):
        raise ValueError("预测与实际标签数量不一致")
    cm = defaultdict(Counter)
    if confidences is not None and len(confidences) != len(actual):
        raise ValueError("置信度与预测数量不一致")
    for truth, guess in zip(actual, predicted):
        cm[truth][guess] += 1
    return score_matrix(cm, sum(confidences) / len(confidences) if confidences else None)


def score_matrix(cm, mean_confidence=None):
    """Derive all count-based gates from the same matrix, including at load time."""
    total = correct = misses = false_casts = 0
    labels = set(cm)
    for truth, row in cm.items():
        labels.update(row)
        for guess, n in row.items():
            total += n
            correct += n if truth == guess else 0
            misses += n if truth in PROTECTED and guess != truth else 0
            false_casts += n if truth != guess and guess not in {"no_op", "stay_attached"} else 0
    actions = {}
    for key in sorted(labels | EXECUTABLE):
        tp = cm.get(key, {}).get(key, 0)
        guesses = sum(v.get(key, 0) for v in cm.values())
        n = sum(cm.get(key, {}).values())
        precision = tp / guesses if guesses else 0.0
        recall = tp / n if n else 0.0
        actions[key] = {
            "samples": n,
            "predicted": guesses,
            "correct": tp,
            "precision": round(precision, 6) if guesses else None,
            "recall": round(recall, 6) if n else None,
            "recall_ci95": _interval(tp, n),
            "f1": round(2 * tp / (n + guesses), 6) if n + guesses else None,
        }
    # Use classes observed in the common truth, so a missing prediction counts as zero.
    support = set(cm)
    return {
        "sample_count": total,
        "accuracy": correct / total if total else None,
        "accuracy_ci95": _interval(correct, total),
        "actions": actions,
        "macro_f1": sum(actions[k]["f1"] for k in sorted(support)) / len(support) if support else None,
        "macro_recall": sum(actions[k]["recall"] for k in sorted(support)) / len(support)
        if support
        else None,
        "confusion_matrix": {k: dict(v) for k, v in cm.items()},
        "survival_misses": misses,
        "survival_events": sum(sum(v.values()) for k, v in cm.items() if k in PROTECTED),
        "false_casts": false_casts,
        "mean_confidence": mean_confidence,
    }


def ranking_locked(proposals):
    """Used both when replaying the actual arbiter and when scoring its recorded proposals."""
    return any(
        p.aim or p.action in PROTECTED | {"recall", "detach"} or p.priority >= 90 for p in proposals
    )


def rank_reason(rule, guess, confidence, threshold, legal):
    if guess not in EXECUTABLE:
        return "forbidden"
    if not threshold <= confidence <= 1:
        return "low_confidence"
    if guess not in legal:
        return "not_legal"
    if rule not in OFFENSIVE or guess not in OFFENSIVE:
        return "protected"
    return ""


def evaluate(samples, predictions, *, threshold=0.8, allowed=OFFENSIVE):
    if not 0.5 <= threshold <= 1 or not set(allowed) <= OFFENSIVE:
        raise ValueError("候选动作范围或置信度不正确")
    if len(samples) != len(predictions):
        raise ValueError("预测行数不匹配")
    actual = [s.action for s in samples]
    baseline = [s.baseline for s in samples]
    names = [p.action for p in predictions]
    confidences = [p.confidence for p in predictions]
    legal = disagreements = 0
    effective = []
    counts = Counter()
    reasons = Counter()
    groups = defaultdict(set)
    last = {}
    for s, p in zip(samples, predictions):
        legal += p.action in s.legal
        disagreements += s.baseline != p.action
        reason = rank_reason(s.baseline, p.action, p.confidence, threshold, s.legal)
        if s.protected:
            reason = "protected"
        if not reason and p.action not in allowed:
            reason = "not_enabled"
        reasons[reason or "selected"] += 1
        effective.append(s.baseline if reason else p.action)
        group = s.episode, s.action
        if s.action_at - last.get(group, -10) >= 1.0:
            last[group] = s.action_at
            counts[s.action] += 1
            groups[s.action].add(s.episode)
    return {
        "rule": metrics(actual, baseline),
        "raw": metrics(actual, names, confidences),
        "effective": metrics(actual, effective),
        "legal_count": legal,
        "legal_rate": legal / len(samples) if samples else None,
        "disagreements": disagreements,
        "episodes": len({s.episode for s in samples}),
        "independent": dict(counts),
        "episodes_by_action": {k: len(v) for k, v in groups.items()},
        "reasons": dict(reasons),
        "threshold": threshold,
        "allowed": sorted(allowed),
    }


def assess(report, allowed=OFFENSIVE):
    if not report:
        return ["missing_report"]
    try:
        return _assess(report, allowed)
    except (KeyError, TypeError, ValueError, AttributeError):
        return ["invalid_report"]


def _assess(report, allowed):
    problems = []
    if report.get("hero") != "yao":
        problems.append("wrong_hero")
    if report.get("source") not in {"human", "rule"}:
        problems.append("unknown_source")
    if report.get("schema_version") != 3 or report.get("feature_version") != 2:
        problems.append("schema")
    if report["synthetic"] or report["legacy_ungrouped"]:
        problems.append("unverified_data")
    quality = report["data_quality"]
    if quality["coordinate_out_of_bounds_count"] or quality["clock_exclusions"]:
        problems.append("quality")
    if report.get("partition", {}).get("cross_partition_duplicates", 1) or not report.get(
        "validation", {}
    ).get("enabled"):
        problems.append("split")
    test = report.get("comparison", {})
    if report.get("evaluation_source") != "human" or not test.get("episodes", 0):
        problems.append("no_human_test")
        return problems
    if not allowed or not set(allowed) <= OFFENSIVE or set(test["allowed"]) != set(allowed):
        problems.append("scope")
    for name in sorted(PROTECTED | set(allowed)):
        if test["independent"].get(name, 0) < 30 or test["episodes_by_action"].get(name, 0) < 5:
            problems.append("insufficient_" + name)
    base, model = test["rule"], test["effective"]
    if model["survival_misses"] > base["survival_misses"]:
        problems.append("survival")
    if model["false_casts"] > base["false_casts"]:
        problems.append("false_casts")
    if model["macro_f1"] <= base["macro_f1"]:
        problems.append("macro_f1")
    return problems
