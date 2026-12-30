"""Causal weak labels, frozen partitions and non-executing follow comparisons."""

import json
from pathlib import Path

import pytest

from tests.test_episode_engine import Engine, battle, board, sent
from wzry_ai.app.operator import replay_options
from wzry_ai.learning.follow import FEATURES, SCHEMA, History, Ranker
from wzry_ai.learning.follow_data import audit, evaluate_saved, infer, train
from wzry_ai.replay.example import follow_example
from wzry_ai.replay.match_report import match_report
from wzry_ai.replay.player import replay, run_replay
from wzry_ai.replay.trace import Step, TraceWriter, read_trace
from wzry_ai.runtime.contracts import Receipt


def _rewritten(path, changes):
    records = list(read_trace(path))
    changes(records)
    Path(path).write_text("".join(json.dumps(v) + "\n" for v in records))


def test_causal_history_reset_known_bits_and_identity():
    history = History()
    row = {
        "id": "a",
        "key": "houyi",
        "hp": None,
        "distance": 200,
        "offset": [200.0, 0.0],
        "preference": 0.5,
        "pressure": 0.1,
        "hurt": 0.0,
        "displacement": 0.0,
    }
    world = {"hp_filtered": None, "follow_candidates": [row]}
    x = history.encode(world, 0, "one")["a"]
    assert x[FEATURES.index("self_hp_known")] == x[FEATURES.index("ally_hp_known")] == 0
    assert x[FEATURES.index("hero/houyi")] == 1
    world["hp_filtered"] = 0
    row.update(hp=21, distance=150, offset=[150, 0])
    observed = history.encode(world, 0.15, "one")["a"]
    assert (
        observed[0] == 0
        and observed[1] == 1
        and observed[3] == 1
        and observed[FEATURES.index("closing_speed")] > 0
    )
    assert not history.encode(world, 0.16, "two")["a"][FEATURES.index("has_previous")]
    assert not history.encode(world, 2.0, "two")["a"][FEATURES.index("has_previous")]


def test_no_future_frame_unverified_clock_or_ambiguous_move(tmp_path):
    dest = tmp_path / "data"
    follow_example(dest, games=3)
    path = next(dest.glob("*.jsonl"))

    def change(rows):
        for row in rows[6:]:
            row["inputs"] = []
        rows[2]["inputs"][0]["at"] = 0
        rows[3]["inputs"][0]["payload"]["clock_verified"] = False
        rows[4]["inputs"][0]["payload"]["dx"] = 1.3
        rows[5]["inputs"][0]["at"] += 1.0

    _rewritten(path, change)
    _, r = audit([path])
    assert (
        r["samples"] == 0
        and r["excluded"]["bad_input_or_clock"] == 2
        and r["excluded"]["no_prior_frame"] == 2
    )
    rows = [
        {"id": "a", "offset": [100, 0], "distance": 100},
        {"id": "b", "offset": [200, 0], "distance": 200},
    ]
    assert infer((1, 0), rows, {"a": (), "b": ()}) is None
    assert infer((0, -1), rows, {"a": (), "b": ()}) is None


def test_frozen_data_no_leakage_or_activation(tmp_path):
    dest = tmp_path / "data"
    follow_example(dest, games=6)
    model = tmp_path / "new"
    report = train([dest], model, epochs=5)
    assert report["schema"] == SCHEMA and report["dimension"] == len(FEATURES) > 42
    assert report["synthetic"] == report["samples"] == 186 and report["shadow_only"]
    assert not report["partition"]["cross_partition_duplicates"]
    assert set(report["partition"]["episodes"].values()) == {"train", "dev", "test"}
    frozen = model / "split.json"
    weights = model / "model.json"
    assert evaluate_saved([dest], weights, frozen)["test"] == report["metrics"]["test"]
    path = next(dest.glob("*.jsonl"))
    baseline = list(replay(path))
    engine = replay_options(path, follow_model=weights)
    assert engine.resources["follow_ranker"] == report["model"]
    shadow = list(replay(path, engine))
    assert [f.step.decision.accepted for f in baseline] == [
        f.step.decision.accepted for f in shadow
    ]
    assert any(f.step.decision.world.get("follow_shadow", {}).get("candidate") for f in shadow)
    output = tmp_path / "shadow.jsonl"
    run_replay(path, output, engine=replay_options(path, follow_model=weights))
    with pytest.raises(ValueError):
        list(replay(output, require_match=True))
    assert (
        len(list(replay(output, replay_options(output, follow_model=weights), require_match=True)))
        == 32
    )
    assert match_report(output)["episodes"][0]["follow"]["shadow_compared"] > 0
    parts, _ = audit([dest])
    sample = parts["test"][0]
    notes = tmp_path / "notes.json"
    new_target = next(k for k in sample.features if k != sample.action)
    notes.write_text(json.dumps({sample.id: {"target": new_target, "reason": "模拟复核"}}))
    assert audit([dest], reviews=notes)[1]["corrected"] == 1
    with pytest.raises(ValueError):
        evaluate_saved([dest], weights, frozen, reviews=notes)
    notes.write_text(json.dumps({sample.id: {"target": "bad", "reason": "演示"}}))
    with pytest.raises(ValueError):
        audit([dest], reviews=notes)
    doc = json.loads(weights.read_text())
    doc["weights"][0] += 0.1
    weights.write_text(json.dumps(doc))
    with pytest.raises(ValueError):
        Ranker.open(weights)


def test_deduplicate_and_reject_mixed_or_too_few_episodes(tmp_path):
    dest = tmp_path / "data"
    follow_example(dest, games=3)
    path = next(dest.glob("*.jsonl"))
    assert audit([path, path])[1]["samples"] == 31
    with pytest.raises(ValueError):
        train([path], tmp_path / "one")
    _rewritten(path, lambda rows: rows[0]["resources"].update(synthetic=False))
    with pytest.raises(ValueError):
        train([dest], tmp_path / "mixed")
    _rewritten(path, lambda rows: rows[0].update(mode="execute"))
    assert audit([path])[1]["samples"] == 0


def test_match_report_counts_observed_evidence_only(tmp_path):
    e = Engine(nav=board(), practice=True)
    source = tmp_path / "diagnostic.jsonl"
    with TraceWriter(source, {**e.resources, "synthetic": True}, mode="execute") as w:
        for n in range(1, 10):
            o = battle(
                n,
                ally_x=102,
                hp=0 if n in {7, 8} else 85,
                signals={
                    "form": "attached" if n in {3, 4} else "normal",
                    "q": "ready",
                    "r": "ready" if n < 5 else "cooldown",
                },
            )
            d = e.step(o)
            rs = (
                tuple(
                    Receipt(d.request_id(j), i.action, "sent", "ok", i.target)
                    for j, i in enumerate(d.accepted)
                )
                if n == 2
                else ()
            )
            if rs:
                sent(e, d, o)
            w.append(
                Step(
                    o,
                    d,
                    rs,
                    telemetry={
                        "authorized": n != 5,
                        "suspended": n == 5,
                        "decision_age_ms": n * 10,
                    },
                )
            )
    summary = match_report(source)["episodes"][0]
    assert summary["observed_death_lower_bound"] == 1
    assert summary["attached_s"] == summary["verified_host_s"] == 0.2
    assert summary["control"]["online_rate"] == 0.875
    assert summary["targets"]["correct"] == 1 and summary["targets"]["unknown"] == 0
    assert summary["decision_age_ms"]["p50"] == 55
    assert summary["skills"]["q"]["idle_s"] > 0
    assert summary["follow"]["within_rate"] == 1.0


@pytest.mark.parametrize("result", ["finished", "cancelled", "unknown", "missing"])
def test_recall_needs_positive_outcome_evidence(tmp_path, result):
    e = Engine(nav=board(), practice=True)
    source = tmp_path / "recall.jsonl"
    with TraceWriter(source, {**e.resources, "synthetic": True}, mode="execute") as w:
        for n in range(1, 68):
            signal = "ready" if n <= 2 else "casting" if 3 <= n < 6 else result
            o = battle(n, hp=24, at=n * 0.132, signals={"recall": signal, "r": "cooldown"})
            if result == "missing" and n == 6:
                from dataclasses import replace

                o = replace(o, signals={"recall": "finished"}, status={"icons": "expired"})
            d = e.step(o)
            rs = (
                tuple(
                    Receipt(d.request_id(j), i.action, "sent", "ok", i.target)
                    for j, i in enumerate(d.accepted)
                )
                if n == 2
                else ()
            )
            if rs:
                sent(e, d, o)
            w.append(Step(o, d, rs))
    report = match_report(source)["episodes"][0]["recall"]
    assert report["sent"] == report["clear_at_request"] == report["casting_seen"] == 1
    assert report["moved_before_8s"] == 0
    assert report["unknown"] == (result in {"unknown", "missing"})
    assert report["finished"] == (result == "finished")
    assert report["cancelled"] == (result == "cancelled")


def test_legacy_ranker_does_not_require_new_class_or_own_aim():
    from wzry_ai.learning.human_policy import ACTION_NAMES
    from wzry_ai.learning.metrics import PROTECTED, ranking_locked
    from wzry_ai.runtime.contracts import Intent

    assert "detach" not in ACTION_NAMES and set(PROTECTED) <= set(ACTION_NAMES)
    assert ranking_locked([Intent("detach", "clear")])
    assert ranking_locked([Intent("cast_q", "enemy", target="e", aim=(1.0, 0.0))])
    assert not ranking_locked([Intent("cast_q", "enemy")])


def test_follow_review_cannot_overwrite_action_file(tmp_path):
    from wzry_ai.learning.follow_data import correct

    dest = tmp_path / "data"
    follow_example(dest, games=4)
    sample = audit([dest])[0]["test"][0]
    notes = tmp_path / "notes.json"
    notes.write_text('{"version":1,"reviews":{}}')
    with pytest.raises(ValueError):
        correct(notes, sample, "exclude", "不跟随")
    assert json.loads(notes.read_text())["version"] == 1
    path = tmp_path / "follow.json"
    with pytest.raises(ValueError):
        correct(path, sample, sample.action, "")
    correct(path, sample, "exclude", "不跟随")
    assert audit([dest], reviews=path)[1]["excluded"]["review"] == 1


def test_export_preserves_synthetic_label_without_model_or_telemetry(tmp_path):
    from wzry_ai.replay.redact import export_clip

    demos = tmp_path / "demo"
    follow_example(demos, games=3)
    dest = tmp_path / "clean.jsonl"
    export_clip(next(demos.glob("*.jsonl")), dest)
    report = match_report(dest)
    assert report["synthetic"] and report["redacted"]
    assert report["mode"] == "replay" and report["evidence_mode"] == "replay"
    assert report["episodes"][0]["control"]["online_rate"] is None
    assert not audit([dest])[1]["samples"]
