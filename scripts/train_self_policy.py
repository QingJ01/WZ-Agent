"""Train an imitation policy from runtime decision records."""

from __future__ import annotations

import argparse
from collections import Counter
import json
from pathlib import Path
import sys
from typing import Any, Iterable

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = REPO_ROOT / "src"
for candidate in (str(REPO_ROOT), str(SRC_ROOT)):
    if candidate not in sys.path:
        sys.path.insert(0, candidate)

from wzry_ai.learning.trainer import train
from wzry_ai.learning.human_policy import (
    ACTION_TO_INDEX,
    INDEX_TO_ACTION,
    extract_features,
)


def load_decision_rows(
    paths: Iterable[str | Path],
    *,
    include_model_actions: bool = False,
    include_control_disabled_actions: bool = False,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for path in _iter_jsonl_paths(paths):
        with path.open("r", encoding="utf-8") as handle:
            for line in handle:
                stripped = line.strip()
                if not stripped:
                    continue
                try:
                    row = json.loads(stripped)
                except json.JSONDecodeError:
                    continue
                if row.get("schema_version") != 1:
                    continue
                action_source = str(row.get("action_source", "")).lower()
                if not include_model_actions and action_source == "model":
                    continue
                action = _action_from_row(row)
                if action_source == "control_disabled":
                    if not include_control_disabled_actions:
                        continue
                    if action in {None, "no_op"}:
                        continue
                if action is not None and action in ACTION_TO_INDEX:
                    rows.append(row)
    return rows


def prepare_dataset(
    paths: Iterable[str | Path],
    *,
    include_model_actions: bool = False,
    include_control_disabled_actions: bool = False,
) -> tuple[list[list[float]], list[int]]:
    if include_model_actions or include_control_disabled_actions:
        raise ValueError("请用 load_decision_rows 查看模型建议，未执行动作不能作为规则示范")
    from wzry_ai.learning.samples import audit

    # Retain v1 array conversion for old exports with no source declaration.
    # The actual trainer requires an explicit rule source and a send receipt for v3.
    data = audit(paths, sources={"rule", "unknown"}, hero="yao")
    rows = [s for s in data.samples if s.action in ACTION_TO_INDEX]
    return [extract_features(s.state) for s in rows], [ACTION_TO_INDEX[s.action] for s in rows]


def train_self_policy(
    paths: Iterable[str | Path],
    *,
    output: str | Path = "models/self_policy.pt",
    epochs: int = 20,
    lr: float = 1e-3,
    min_samples: int = 20,
    min_action_samples: int = 20,
    report_path: str | Path | None = None,
    reviews=None,
    manifest=None,
    seed=42,
    include_model_actions: bool = False,
    include_control_disabled_actions: bool = False,
) -> Path:
    if include_model_actions or include_control_disabled_actions:
        raise ValueError("模型输出与未发送的建议仅供审核，不能混入规则示范")
    return train(
        paths,
        output,
        source="rule",
        epochs=epochs,
        lr=lr,
        min_samples=min_samples,
        min_action_samples=min_action_samples,
        report_file=report_path,
        reviews=reviews,
        manifest=manifest,
        seed=seed,
    )


def build_training_report(
    labels: list[int],
    *,
    min_samples: int = 20,
    min_action_samples: int = 20,
) -> dict[str, Any]:
    action_counts = Counter(INDEX_TO_ACTION[label] for label in labels)
    rare_actions = {
        action: count for action, count in sorted(action_counts.items()) if count < min_action_samples
    }
    return {
        "source": "self_decision_records",
        "sample_count": len(labels),
        "min_samples": min_samples,
        "ready": len(labels) >= min_samples,
        "action_counts": dict(sorted(action_counts.items())),
        "covered_action_count": len(action_counts),
        "missing_actions": [
            action for action in INDEX_TO_ACTION.values() if action_counts.get(action, 0) == 0
        ],
        "per_action_min_samples": min_action_samples,
        "rare_actions": rare_actions,
    }


def default_report_path(output: str | Path) -> Path:
    output_path = Path(output)
    return output_path.with_name(f"{output_path.stem}_report.json")


def write_training_report(report: dict[str, Any], path: str | Path) -> Path:
    report_path = Path(path)
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True),
        encoding="utf-8",
    )
    return report_path


def _action_from_row(row: dict[str, Any]) -> str | None:
    key = "selected_action" if row.get("action_source") == "control_disabled" else "executed_action"
    payload = row.get(key)
    if isinstance(payload, dict) and payload.get("action") in ACTION_TO_INDEX:
        return payload["action"]
    return None


def _iter_jsonl_paths(paths: Iterable[str | Path]):
    for raw_path in paths:
        path = Path(raw_path)
        if path.is_dir():
            yield from sorted(path.rglob("*.jsonl"))
        elif path.exists():
            yield path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("paths", nargs="+", help="Decision JSONL file or directory paths")
    parser.add_argument("--output", default="models/self_policy.pt")
    parser.add_argument("--epochs", type=int, default=20)
    parser.add_argument("--lr", type=float, default=1e-3)
    parser.add_argument("--min-samples", type=int, default=20)
    parser.add_argument("--min-action-samples", type=int, default=20)
    parser.add_argument("--report")
    parser.add_argument("--reviews")
    parser.add_argument("--manifest")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument(
        "--exclude-control-disabled-actions",
        action="store_true",
        help="Compatibility option, now the default.",
    )
    args = parser.parse_args(argv)

    try:
        output = train_self_policy(
            args.paths,
            output=args.output,
            epochs=args.epochs,
            lr=args.lr,
            min_samples=args.min_samples,
            min_action_samples=args.min_action_samples,
            report_path=args.report,
            reviews=args.reviews,
            manifest=args.manifest,
            seed=args.seed,
        )
    except (OSError, ValueError, RuntimeError) as exc:
        print(str(exc))
        return 1
    print(f"saved {output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
