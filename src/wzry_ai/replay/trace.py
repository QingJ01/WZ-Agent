"""Append-only episode traces. No image payloads, serial numbers or original paths."""

from __future__ import annotations

from dataclasses import asdict, dataclass
import json
from math import isfinite
from pathlib import Path
from typing import Iterator, TextIO
import uuid

from wzry_ai.runtime.contracts import Decision, Intent, Observation, Receipt

VERSION = 3


def encode(payload) -> str:
    return json.dumps(
        payload, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":")
    )


@dataclass(frozen=True)
class Step:
    observation: Observation
    decision: Decision
    receipts: tuple[Receipt, ...] = ()
    inputs: tuple[dict, ...] = ()
    # The proposal associated with a historical receipt stays independent of
    # the policy recomputed on this pass. None means a first-hand capture.
    recorded: tuple[Intent, ...] | None = None
    recorded_episode: int | None = None
    telemetry: dict | None = None


class TraceWriter:
    def __init__(self, path: str | Path, resources: dict, *, mode: str, session: str = ""):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.session = session or uuid.uuid4().hex
        # Do not silently truncate a collected trace when re-running a comparison.
        self.stream: TextIO = self.path.open("x", encoding="utf-8")
        self.write(
            {
                "schema_version": VERSION,
                "kind": "header",
                "session": self.session,
                "resources": resources,
                "mode": mode,
            }
        )

    def write(self, record: dict):
        self.stream.write(encode(record) + "\n")
        self.stream.flush()

    def append(self, step: Step):
        self.write({"kind": "step", **asdict(step)})

    def close(self):
        self.stream.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def _invalid_number(value):
    raise ValueError("JSON 含非有限数值")


def _finite_float(value):
    number = float(value)
    if not isfinite(number):
        _invalid_number(value)
    return number


def rows(path: str | Path) -> Iterator[dict]:
    with Path(path).open(encoding="utf-8") as stream:
        for index, line in enumerate(stream, 1):
            if not line.strip():
                continue
            try:
                row = json.loads(line, parse_constant=_invalid_number, parse_float=_finite_float)
                if not isinstance(row, dict):
                    raise ValueError("记录应为对象")
            except ValueError as exc:
                raise ValueError(f"{Path(path).name} 第 {index} 行 {exc}") from exc
            yield row


def _validated(row):
    """Validate types before any record is replayed, displayed or used for training."""
    if row.get("kind") != "step" or not all(
        isinstance(row.get(k), dict) for k in ("observation", "decision")
    ):
        raise ValueError("轨迹含未知记录或重复会话头")
    telemetry = row.get("telemetry")
    if telemetry is not None and (
        not isinstance(telemetry, dict)
        or not telemetry.keys() <= {"decision_age_ms", "authorized", "suspended"}
        or any(type(value) is not bool for k, value in telemetry.items() if k != "decision_age_ms")
        or type(telemetry.get("decision_age_ms")) not in (float, int)
        or not isfinite(telemetry["decision_age_ms"])
        or telemetry["decision_age_ms"] < 0
    ):
        raise ValueError("帧龄与控制状态无效")
    o, d = row["observation"], row["decision"]
    obs = Observation.from_dict(o)
    if (
        type(obs.frame) is not int
        or type(o["generation"]) is not int
        or type(obs.at) not in (int, float)
        or not isinstance(obs.layout, str)
        or not all(
            isinstance(v, str) for v in (obs.ui.source, obs.ui.selected, obs.ui.state, obs.ui.blocked)
        )
    ):
        raise ValueError("观测类型错误")
    if any(len(p) != 2 or not all(type(v) in (int, float) for v in p) for p in obs.ui.hits.values()):
        raise ValueError("界面坐标格式错误")
    for v in (*obs.bars, *obs.minimap, *obs.events):
        if v.box and (len(v.box) != 4 or not all(type(p) is int and abs(p) < 2**30 for p in v.box)):
            raise ValueError("检测框格式错误")
    if (
        not all(isinstance(v.key, str) for v in (*obs.bars, *obs.minimap))
        or not all(isinstance(v.name, str) and isinstance(v.owner, str) for v in obs.events)
        or not all(isinstance(v, str) for v in (*obs.status.values(), *obs.signals.values()))
        or not all(isfinite(v) and v >= 0 for v in obs.timing_ms.values())
    ):
        raise ValueError("检测结果格式错误")
    if (
        obs.frame != d["frame"]
        or obs.generation != d["generation"]
        or type(d["frame"]) is not int
        or type(d["generation"]) is not int
        or type(d["episode"]) is not int
        or d["episode"] < 0
    ):
        raise ValueError("示范观测和决策编号错位")
    if (
        not all(isinstance(d[k], str) for k in ("hero", "stage", "blocked"))
        or not all(isinstance(d[k], dict) for k in ("candidate", "state"))
        or not isinstance(d["world"], dict)
        or not isinstance(d["rejected"], list)
        or not all(
            isinstance(r, list) and len(r) == 2 and all(isinstance(s, str) for s in r)
            for r in d["rejected"]
        )
    ):
        raise ValueError("决策结构错误")
    for group in (
        d["proposed"],
        d["accepted"],
        row["recorded"] if row.get("recorded") is not None else [],
    ):
        if not isinstance(group, list):
            raise ValueError("动作列表格式错误")
        for obj in group:
            intent = Intent(**obj)
            if intent.aim:
                from wzry_ai.control.arbiter import valid_shape

                if not valid_shape(intent):
                    raise ValueError("定向动作无效")
            if (
                not all(
                    isinstance(v, str)
                    for v in (
                        intent.action,
                        intent.reason,
                        intent.scope,
                        intent.target,
                        intent.source,
                        *intent.expected,
                    )
                )
                or type(intent.priority) is not int
                or type(intent.ttl_ms) is not int
            ):
                raise ValueError("动作格式错误")
    episode = row.get("recorded_episode")
    if episode is not None and (type(episode) is not int or episode < 0):
        raise ValueError("历史局号错误")
    for field in ("receipts", "inputs"):
        if not isinstance(row.get(field, []), list):
            raise ValueError("回执或示范格式错误")
    for receipt in row.get("receipts", []):
        item = Receipt(**receipt)
        if not all(
            isinstance(v, str)
            for v in (item.request_id, item.action, item.target, item.outcome, item.reason)
        ):
            raise ValueError("回执格式错误")
    for item in row.get("inputs", []):
        if (
            not isinstance(item, dict)
            or not isinstance(item.get("payload", {}), dict)
            or not isinstance(item.get("action", ""), str)
            or not isinstance(item.get("source", ""), str)
        ):
            raise ValueError("示范格式错误")
    return obs


def read_trace(path: str | Path) -> Iterator[dict]:
    """One header and one session per file. Reject mixing recordings or reordering frames."""
    stream = rows(path)
    first = next(stream, {})
    if (
        first.get("kind") != "header"
        or first.get("schema_version") != VERSION
        or not first.get("session")
    ):
        raise ValueError("需要 v3 观测轨迹，旧示范请用数据导入功能")
    resources = first.get("resources")
    if (
        not isinstance(first["session"], str)
        or first.get("mode") not in ("observe", "demo", "execute", "replay")
        or not isinstance(resources, dict)
        or not isinstance(resources.get("config", {}), dict)
    ):
        raise ValueError("无效的 v3 会话配置")
    yield first
    last: Observation | None = None
    for index, row in enumerate(stream, 2):
        try:
            obs = _validated(row)
        except (KeyError, TypeError, ValueError, AttributeError, IndexError, OverflowError) as exc:
            raise ValueError(f"{Path(path).name} 第 {index} 条轨迹格式错误 · {exc}") from exc
        if last and (
            obs.generation < last.generation
            or (obs.generation == last.generation and (obs.frame <= last.frame or obs.at < last.at))
        ):
            raise ValueError(f"帧顺序错误 {obs.frame}")
        last = obs
        yield row
    if last is None:
        raise ValueError("空轨迹")


def compare(left: str | Path, right: str | Path) -> dict:
    """Align by source generation and frame, keeping dropped and extra frames visible."""

    def signatures(path):
        source = read_trace(path)
        head = next(source)
        records = {}
        facts = {}
        for row in source:
            d = row["decision"]
            obs = row["observation"]
            key = (obs["generation"], obs["frame"])
            facts[key] = {
                k: v for k, v in obs.items() if k not in {"timing_ms", "frame", "generation", "at"}
            }
            records[key] = {
                "at": obs["at"],
                "hero": d["hero"],
                "stage": d["stage"],
                "episode": d["episode"],
                "blocked": d["blocked"],
                "actions": d["accepted"],
                "rejected": d["rejected"],
                **{
                    k: d["world"].get(k)
                    for k in (
                        "follow",
                        "protect",
                        "battle",
                        "events",
                        "host_id",
                        "linked_id",
                        "anchor",
                        "can_detach",
                        "recent_danger",
                        "towers",
                        "tower_attack_self",
                        "tower_danger",
                        "outnumbered",
                        "navigation",
                        "path",
                        "follow_shadow",
                    )
                },
            }
        return head, records, facts

    a, l, left_facts = signatures(left)
    b, r, right_facts = signatures(right)
    keys = sorted(l.keys() | r.keys())
    changes = []
    perception = []
    for key in keys:
        prev, nxt = l.get(key, {}), r.get(key, {})
        first, second = left_facts.get(key, {}), right_facts.get(key, {})
        fields = sorted(k for k in first.keys() | second.keys() if first.get(k) != second.get(k))
        if fields:
            perception.append({"generation": key[0], "frame": key[1], "fields": fields})
        diff = {
            k: [prev.get(k), nxt.get(k)]
            for k in sorted(prev.keys() | nxt.keys())
            if prev.get(k) != nxt.get(k)
        }
        if diff:
            changes.append({"generation": key[0], "frame": key[1], "changes": diff})
    return {
        "frames": len(keys),
        "changed": len(changes),
        "differences": changes,
        "perception_changed": len(perception),
        "perception_differences": perception,
        "left_resources": a.get("resources"),
        "right_resources": b.get("resources"),
    }


MARKERS = ("开局", "拒绝", "换目标", "无路或卡住", "反馈失败", "事件", "动作", "界面变化")


def next_marker(path, kind, *, after=0, episode=None):
    """One-based record offset. Scan recorded facts, never re-run or send actions."""
    if Path(path).suffix.lower() != ".jsonl":
        raise ValueError("请先将录像重算为 JSONL 轨迹，然后定位")
    if kind not in MARKERS or after < 0 or (episode is not None and episode < 0):
        raise ValueError("定位条件无效")
    source = read_trace(path)
    next(source)
    previous = None
    for position, row in enumerate(source, 1):
        d = row["decision"]
        world = d["world"]
        receipts = row.get("receipts", ())
        start = bool(d["hero"] and (not previous or d["episode"] != previous["episode"]))
        changed = bool(previous and d["stage"] != previous["stage"])
        previous = d
        if position <= after or (episode is not None and d["episode"] != episode):
            continue
        if {
            "开局": start,
            "拒绝": d["blocked"]
            or d["rejected"]
            or any(r["outcome"] == "rejected" for r in receipts),
            "换目标": world.get("selection") == "switch",
            "无路或卡住": world.get("navigation")
            in {"stuck_stop", "map_unavailable", "unreachable", "retreat_blocked", "detour"},
            "反馈失败": any(
                r.get("feedback") in {"unconfirmed", "wrong_target"}
                or r.get("target_feedback") == "wrong_target"
                for r in world.get("feedback", [])
                if isinstance(r, dict)
            )
            or any(r["outcome"] in {"failed", "unconfirmed"} for r in receipts),
            "事件": world.get("events"),
            "动作": d["accepted"],
            "界面变化": changed,
        }[kind]:
            return position
    return None
