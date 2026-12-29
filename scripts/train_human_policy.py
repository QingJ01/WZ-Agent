"""Train a first-stage human imitation policy from v2 demonstrations or v3 episode traces."""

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

from wzry_ai.learning.human_policy import (
    ACTION_NAMES, ACTION_TO_INDEX, INDEX_TO_ACTION,
    RUNTIME_EXECUTABLE_ACTION_NAMES as RUNTIME_EXECUTABLE_ACTIONS,
    extract_features,
)

from wzry_ai.learning.trainer import train, train_ungrouped as train_policy_from_dataset  # noqa: F401  (legacy API)

ACTION_ALIASES = {"stop": "no_op"}
DEFAULT_COORDINATE_PLANE = (2400, 1080)
COORDINATE_PAIRS = (
    ("x", "y"),
    ("start_x", "start_y"),
    ("end_x", "end_y"),
)

def load_demo_rows(
    paths: Iterable[str | Path],
    *,
    return_skipped: bool = False,
) -> list[dict[str, Any]] | tuple[list[dict[str, Any]], dict[str, int]]:
    rows: list[dict[str, Any]] = []
    skipped_actions: Counter[str] = Counter()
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
                if row.get("schema_version") != 2:
                    continue
                action = normalize_policy_action((row.get("human_action") or {}).get("action"))
                if action in ACTION_TO_INDEX:
                    row = _replace_human_action(row, action)
                    rows.append(row)
                elif action:
                    skipped_actions[str(action)] += 1
    if return_skipped:
        return rows, dict(sorted(skipped_actions.items()))
    return rows


def prepare_dataset(paths: Iterable[str | Path]) -> tuple[list[list[float]], list[int]]:
    from wzry_ai.learning.samples import audit
    data=audit(paths,sources={"human"},hero="yao")
    return [extract_features(s.state) for s in data.samples],[ACTION_TO_INDEX[s.action] for s in data.samples]


def normalize_policy_action(action: Any) -> str | None:
    if action is None:
        return None
    normalized = str(action).strip()
    return ACTION_ALIASES.get(normalized, normalized)


def _replace_human_action(row: dict[str, Any], action: str) -> dict[str, Any]:
    human_action = row.get("human_action")
    if not isinstance(human_action, dict):
        human_action = {}
    if human_action.get("action") == action:
        return row
    replaced = dict(row)
    replaced["human_action"] = dict(human_action)
    replaced["human_action"]["action"] = action
    return replaced


def _dataset_from_rows(rows: list[dict[str, Any]]) -> tuple[list[list[float]], list[int]]:
    features = [extract_features(row.get("state") or {}) for row in rows]
    labels = [ACTION_TO_INDEX[row["human_action"]["action"]] for row in rows]
    return features, labels


def train_policy(
    paths: Iterable[str | Path],
    *,
    output: str | Path = "models/human_policy.pt",
    epochs: int = 20,
    lr: float = 1e-3,
    metadata: dict[str, Any] | None = None,
    report_path: str | Path | None = None,
    validation_fraction: float = 0.2,
    min_action_samples: int = 20,
    max_coordinate_out_of_bounds_ratio: float = 0.05,
    reviews=None, manifest=None, seed=42,
) -> Path:
    return train(paths,output,source="human",epochs=epochs,lr=lr,
                 report_file=report_path,metadata=metadata,fraction=validation_fraction,
                 min_action_samples=min_action_samples,max_bad_coordinates=max_coordinate_out_of_bounds_ratio,
                 reviews=reviews,manifest=manifest,seed=seed)


def build_policy_training_report(
    labels: list[int],
    *,
    source: str,
    min_action_samples: int = 20,
    training: dict[str, Any] | None = None,
    validation: dict[str, Any] | None = None,
) -> dict[str, Any]:
    action_counts = Counter(INDEX_TO_ACTION[label] for label in labels)
    rare_actions = {
        action: count
        for action, count in sorted(action_counts.items())
        if count < min_action_samples
    }
    runtime_unsupported_actions = {
        action: count
        for action, count in sorted(action_counts.items())
        if action not in RUNTIME_EXECUTABLE_ACTIONS
    }
    return {
        "source": source,
        "sample_count": len(labels),
        "action_counts": dict(sorted(action_counts.items())),
        "covered_action_count": len(action_counts),
        "missing_actions": [
            action for action in ACTION_NAMES if action_counts.get(action, 0) == 0
        ],
        "per_action_min_samples": min_action_samples,
        "rare_actions": rare_actions,
        "runtime_unsupported_actions": runtime_unsupported_actions,
        "training": training or {},
        "validation": validation
        or {
            "enabled": False,
            "sample_count": 0,
            "reason": "not evaluated",
        },
    }


def build_human_demo_quality_report(rows: list[dict[str, Any]]) -> dict[str, Any]:
    coordinate_sample_count = 0
    coordinate_out_of_bounds_count = 0
    coordinate_plane_counts: Counter[str] = Counter()
    coordinate_out_of_bounds_actions: Counter[str] = Counter()

    for row in rows:
        width, height = _row_coordinate_plane(row)
        human_action = row.get("human_action")
        if not isinstance(human_action, dict):
            continue
        payload = human_action.get("payload")
        if not isinstance(payload, dict):
            continue
        action = str(human_action.get("action") or "unknown")
        for x, y in _payload_coordinate_pairs(payload):
            coordinate_sample_count += 1
            coordinate_plane_counts[f"{width}x{height}"] += 1
            if x < 0 or y < 0 or x >= width or y >= height:
                coordinate_out_of_bounds_count += 1
                coordinate_out_of_bounds_actions[action] += 1

    ratio = (
        coordinate_out_of_bounds_count / coordinate_sample_count
        if coordinate_sample_count
        else 0.0
    )
    warnings: list[dict[str, Any]] = []
    if coordinate_out_of_bounds_count:
        warnings.append(
            {
                "code": "coordinate_out_of_bounds",
                "message": (
                    "human action coordinates exceed the recorded game coordinate plane"
                ),
                "count": coordinate_out_of_bounds_count,
                "sample_count": coordinate_sample_count,
                "ratio": round(ratio, 6),
            }
        )

    return {
        "coordinate_sample_count": coordinate_sample_count,
        "coordinate_out_of_bounds_count": coordinate_out_of_bounds_count,
        "coordinate_out_of_bounds_ratio": round(ratio, 6),
        "coordinate_plane_counts": dict(sorted(coordinate_plane_counts.items())),
        "coordinate_out_of_bounds_actions": dict(
            sorted(coordinate_out_of_bounds_actions.items())
        ),
        "warnings": warnings,
    }


def _payload_coordinate_pairs(payload: dict[str, Any]) -> list[tuple[float, float]]:
    pairs: list[tuple[float, float]] = []
    for x_key, y_key in COORDINATE_PAIRS:
        x_value = payload.get(x_key)
        y_value = payload.get(y_key)
        if isinstance(x_value, (int, float)) and isinstance(y_value, (int, float)):
            pairs.append((float(x_value), float(y_value)))
    return pairs


def _row_coordinate_plane(row: dict[str, Any]) -> tuple[int, int]:
    metadata = row.get("metadata")
    if isinstance(metadata, dict):
        for key in ("touch_size", "game_size", "coordinate_plane"):
            parsed = _parse_size_like(metadata.get(key))
            if parsed is not None:
                return parsed
    state = row.get("state")
    if isinstance(state, dict):
        parsed = _parse_size_like(state.get("game_size"))
        if parsed is not None:
            return parsed
    return DEFAULT_COORDINATE_PLANE


def _parse_size_like(value: Any) -> tuple[int, int] | None:
    if isinstance(value, (list, tuple)) and len(value) == 2:
        try:
            width = int(value[0])
            height = int(value[1])
        except (TypeError, ValueError):
            return None
        if width > 0 and height > 0:
            return width, height
        return None
    if isinstance(value, dict):
        try:
            width = int(value.get("width"))
            height = int(value.get("height"))
        except (TypeError, ValueError):
            return None
        if width > 0 and height > 0:
            return width, height
        return None
    if isinstance(value, str):
        parts = value.lower().replace("x", ",").split(",")
        if len(parts) == 2:
            try:
                width = int(parts[0].strip())
                height = int(parts[1].strip())
            except ValueError:
                return None
            if width > 0 and height > 0:
                return width, height
    return None


def default_report_path(output: str | Path) -> Path:
    output_path = Path(output)
    return output_path.with_name(f"{output_path.stem}_report.json")


def write_policy_training_report(report: dict[str, Any], path: str | Path) -> Path:
    report_path = Path(path)
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True),
        encoding="utf-8",
    )
    return report_path


def _iter_jsonl_paths(paths: Iterable[str | Path]):
    for raw_path in paths:
        path = Path(raw_path)
        if path.is_dir():
            yield from sorted(path.rglob("*.jsonl"))
        elif path.exists():
            yield path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("paths", nargs="+", help="JSONL file or directory paths")
    parser.add_argument("--output", default="models/human_policy.pt")
    parser.add_argument("--epochs", type=int, default=20)
    parser.add_argument("--lr", type=float, default=1e-3)
    parser.add_argument("--report")
    parser.add_argument("--reviews")
    parser.add_argument("--manifest")
    parser.add_argument("--seed",type=int,default=42)
    parser.add_argument("--validation-fraction", type=float, default=0.2)
    parser.add_argument("--min-action-samples", type=int, default=20)
    parser.add_argument(
        "--max-coordinate-out-of-bounds-ratio",
        type=float,
        default=0.05,
        help="Abort human-demo training if too many touch coordinates exceed the game plane.",
    )
    args = parser.parse_args(argv)

    try:
        output = train_policy(
            args.paths,
            output=args.output,
            epochs=args.epochs,
            lr=args.lr,
            report_path=args.report, reviews=args.reviews,manifest=args.manifest,seed=args.seed,
            validation_fraction=args.validation_fraction,
            min_action_samples=args.min_action_samples,
            max_coordinate_out_of_bounds_ratio=args.max_coordinate_out_of_bounds_ratio,
        )
    except (OSError,ValueError,RuntimeError) as exc:
        print(str(exc))
        return 1
    print(f"saved {output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
