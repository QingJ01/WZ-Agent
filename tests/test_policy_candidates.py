import json
from types import SimpleNamespace

import pytest

from tests.test_learning_timeline import record_demo
from tests.test_episode_engine import battle, board
from wzry_ai.battle.engine import Engine
from wzry_ai.learning.human_policy import (
    ACTION_NAMES,
    FEATURE_DIM,
    HumanPolicyPrediction,
    feature_schema,
    build_human_policy_model,
    load_human_policy,
)
from wzry_ai.learning.trainer import train
from wzry_ai.learning.candidates import Candidate, Registry, compare_candidates, assess
from wzry_ai.learning.metrics import metrics
from wzry_ai.runtime.contracts import Intent


def predictions(action="cast_e", confidence=0.98):
    return SimpleNamespace(predict=lambda state: HumanPolicyPrediction(action, confidence))


def test_model_never_proposes_unavailable_or_unsafe_operations():
    decisions = (Intent("cast_q", "enemy", 50), Intent("cast_e", "enemy", 40))
    allowed = {"cast_q", "cast_e"}
    for action, reason in [
        ("buy_item", "forbidden"),
        ("move", "forbidden"),
        ("attach_teammate", "forbidden"),
        ("recover", "forbidden"),
    ]:
        candidate = Candidate(predictions(action), {}, active=allowed)
        info, changes = candidate.consider("yao", {}, decisions, allowed)
        assert changes is None and info["rejected"] == reason
    info, changes = Candidate(predictions(), {}, active=allowed).consider("yao", {}, decisions, allowed)
    assert info["rejected"] == "missing_report" and changes is None
    info, changes = Candidate(predictions(), {"hero": "caiwenji"}).consider(
        "yao", {}, decisions, allowed
    )
    assert info["rejected"] == "wrong_hero" and changes is None
    info, changes = Candidate(predictions(confidence=0.25), {"hero": "yao"}).consider(
        "yao", {}, decisions, allowed
    )
    assert info["rejected"] == "low_confidence" and not changes
    info, changes = Candidate(predictions(), {"hero": "yao"}).consider("yao", {}, decisions[:1], allowed)
    assert info["rejected"] == "not_legal" and not changes


def test_rank_safe_and_danger_preserved():
    allowed = {"cast_e", "cast_q", "cast_f"}
    sample = (Intent("cast_q", "enemy", 50), Intent("cast_e", "enemy", 40))
    c = Candidate(predictions(), {"hero": "yao"}, active={"cast_e"})
    c.eligible = True  # Isolate the runtime ranking test from offline review.
    info, proposals = c.consider("yao", {}, sample, allowed)
    assert (
        info["rule"] == "cast_q" and proposals[0].source == "policy" and proposals[0].action == "cast_e"
    )
    info, proposals = c.consider("yao", {}, (Intent("cast_f", "low", 90), *sample), allowed)
    assert not proposals and info["rejected"] == "protected"
    engine = Engine(nav=board(), policy=c)
    engine.step(battle(1, "caiwenji"))
    assert not engine.step(battle(2, "caiwenji")).candidate


def test_metrics_and_rare_actions():
    m = metrics(["recover", "recover", "cast_q"], ["cast_q", "recover", "cast_q"])
    assert m["actions"]["recover"]["recall"] == 0.5
    assert m["actions"]["cast_q"]["precision"] == 0.5
    assert m["survival_misses"] == 1 and m["macro_f1"] == pytest.approx(2 / 3, abs=0.0001)
    assert m["sample_count"] == 3
    assert assess({})[0] == "missing_report"


def test_candidate_report_and_rollback(tmp_path):
    pytest.importorskip("torch")
    root = tmp_path / "episodes"
    root.mkdir()
    for i in range(10):
        record_demo(root / f"human-{i}.jsonl", n=i)
        record_demo(root / f"rule-{i}.jsonl", n=10 + i, mode="execute")
    a, b = tmp_path / "a.pt", tmp_path / "b.pt"
    train([root], a, source="human", epochs=2)
    train([root], b, source="rule", epochs=2)
    results = []
    for path in (a, b):
        report = json.loads(path.with_name(path.stem + "_report.json").read_text())
        results.append(report)
        assert report["validation"]["enabled"] and report["test"]["enabled"]
        assert len(report["partition"]["episodes"]) == 10
        assert report["partition"]["cross_partition_duplicates"] == 0
        assert report["hero"] == "yao" and len(report["model_sha256"]) == 64
        assert report["training"]["train_sample_count"] < report["sample_count"]
        assert not report["eligible"]
        assert Candidate.open(path).runtime.feature_version == 2
    report = compare_candidates([root], [a, b])
    assert len(report["models"]) == 2 and report["rule"]["sample_count"] > 0
    assert report["models"][0]["source"] == "human" and report["models"][1]["source"] == "rule"
    assert report["models"][0]["metrics"]["sample_count"] == report["rule"]["sample_count"]
    reg = Registry(tmp_path / "registry")
    va = reg.select(a)
    vb = reg.select(b)
    assert va != vb and reg.current().fingerprint == vb
    assert reg.rollback() == va and reg.current().fingerprint == va
    (tmp_path / "a.pt").write_bytes(b"changed")
    assert reg.current().fingerprint == va  # immutable copy
    with pytest.raises((ValueError, RuntimeError)):
        reg.select(b, activate={"cast_q"})


def test_reject_missing_schema_or_report(tmp_path):
    torch = pytest.importorskip("torch")
    p = tmp_path / "x.pt"
    model = build_human_policy_model(FEATURE_DIM, len(ACTION_NAMES))
    payload = dict(
        input_dim=FEATURE_DIM,
        actions=ACTION_NAMES,
        model_state=model.state_dict(),
        feature_schema=feature_schema(),
    )
    torch.save(payload, p)
    with pytest.raises(RuntimeError, match="报告"):
        load_human_policy(p)
    payload["metadata"] = {"training_report": {"hero": "yao", "sample_count": 1, "source": "human"}}
    payload["feature_schema"] = {**feature_schema(), "version": 99}
    torch.save(payload, p)
    with pytest.raises(RuntimeError):
        Candidate.open(p)


def test_corrupt_files_and_invalid_metrics_cannot_be_selected(tmp_path):
    from wzry_ai.learning.candidates import _verify_report

    torch = pytest.importorskip("torch")
    path = tmp_path / "broken.pt"
    for content in (b"", b"broken"):
        path.write_bytes(content)
        with pytest.raises(RuntimeError, match="损坏"):
            Candidate.open(path)
    directory = tmp_path / "inputs"
    directory.mkdir()
    for i in range(6):
        record_demo(directory / f"{i}.jsonl", n=i)
    valid = tmp_path / "yao.pt"
    train([directory], valid, epochs=1)
    report = tmp_path / "yao_report.json"
    original = report.read_text(encoding="utf-8")
    _verify_report(json.loads(original))
    for change in (
        lambda r: r.pop("data_quality"),
        lambda r: r["data_quality"].pop("clock_exclusions"),
        lambda r: r["comparison"]["effective"].update(macro_f1=2),
        lambda r: r["comparison"]["independent"].update(cast_q=5000),
        lambda r: r["comparison"]["rule"].update(false_casts=-1),
        lambda r: r["validation"].update(confusion_matrix={}),
        lambda r: r.update(eligible=True, exclusions=[]),
    ):
        malformed = json.loads(original)
        change(malformed)
        with pytest.raises(RuntimeError):
            _verify_report(malformed)
        report.write_text(json.dumps(malformed), encoding="utf-8")
        with pytest.raises(RuntimeError):
            Candidate.open(valid)
    assert assess({"hero": "yao"}) == ["invalid_report"]
    checkpoint = torch.load(valid, map_location="cpu", weights_only=True)
    del checkpoint["metadata"]["training_report"]
    torch.save(checkpoint, valid)
    from wzry_ai.config.model_manifest import digest

    report.write_text(
        json.dumps({**json.loads(original), "model_sha256": digest(valid)}), encoding="utf-8"
    )
    with pytest.raises(RuntimeError, match="内嵌"):
        Candidate.open(valid)


def test_acceptance_boundary_requires_all_critical_actions_across_five_games():
    """Exercise the report predicate only. No checkpoint is created or activated."""
    from wzry_ai.learning.metrics import assess, evaluate, PROTECTED
    from wzry_ai.learning.samples import Sample

    samples = []
    predictions = []
    for game in range(5):
        for n in range(6):
            for action in sorted(PROTECTED | {"cast_e"}):
                t = float(len(samples) + 1)
                fallback = "cast_q" if action == "cast_e" else action
                samples.append(
                    Sample(
                        str(len(samples)),
                        str(game),
                        "yao",
                        int(t),
                        t,
                        t,
                        {},
                        "human",
                        action,
                        fallback,
                        (fallback, action),
                        protected=action in PROTECTED,
                    )
                )
                predictions.append(HumanPolicyPrediction(action, 0.93))
    allowed = {"cast_e"}
    comparison = evaluate(samples, predictions, allowed=allowed)
    criteria = dict(
        schema_version=3,
        feature_version=2,
        hero="yao",
        source="human",
        synthetic=0,
        legacy_ungrouped=0,
        data_quality=dict(clock_exclusions=0, coordinate_out_of_bounds_count=0),
        partition=dict(cross_partition_duplicates=0),
        validation=dict(enabled=True),
        comparison=comparison,
        evaluation_source="human",
    )
    assert not assess(criteria, allowed)
    assert "unverified_data" in assess({**criteria, "synthetic": 1}, allowed)
    assert "scope" in assess(criteria, {"cast_q"})
    comparison["episodes_by_action"]["recover"] = 4
    assert "insufficient_recover" in assess(criteria, allowed)
    comparison["episodes_by_action"]["recover"] = 5
    comparison["independent"]["cast_e"] = 29
    assert "insufficient_cast_e" in assess(criteria, allowed)
    comparison["effective"]["false_casts"] = comparison["rule"]["false_casts"] + 1
    assert "false_casts" in assess(criteria, allowed)
