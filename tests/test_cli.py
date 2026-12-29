from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import pytest

from wzry_ai.app.operator import adb_probe, make_layout, verify_layout
from wzry_ai.cli import main
from wzry_ai.replay.trace import compare, read_trace
from tests.test_learning_timeline import record_demo


def test_script_help_without_checkout_paths(tmp_path):
    script = Path(__file__).resolve().parents[1] / "scripts/wz.py"
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    result = subprocess.run(
        [sys.executable, "-S", str(script), "--help"],
        env=env,
        cwd=tmp_path,
        capture_output=True,
        encoding="utf-8",
    )
    assert result.returncode == 0 and "rollback" in result.stdout, result.stderr


def test_check_has_no_device_or_download(monkeypatch, capsys):
    monkeypatch.setattr("wzry_ai.app.operator.adb_probe", lambda *a, **kw: pytest.fail("active device"))
    assert main(["check", "--offline"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] and out["states"] == 28 and out["labels"] == 387 and not out["models"]
    assert main(["check", "--offline", "--device", "a"]) == 2
    for args in [("observe", "--scopes", "battle"), ("execute",), ("demo", "--scopes", "ui")]:
        assert main(["live", "--device", "a", "--mode", *args]) == 2


def test_selected_device_probe_never_substitutes(monkeypatch):
    from types import SimpleNamespace

    calls = []

    def run(args, **kwargs):
        calls.append(args)
        out = (
            b"device\n"
            if args[-1] == "get-state"
            else b"Physical size: 1080x2400\nOverride size: 720x1600\n"
        )
        return SimpleNamespace(stdout=out, returncode=0)

    monkeypatch.setattr(subprocess, "run", run)
    info, img = adb_probe("selected", adb="tool")
    assert img is None and info["wm_size"] == (720, 1600)
    assert calls == [
        ["tool", "-s", "selected", "get-state"],
        ["tool", "-s", "selected", "shell", "wm", "size"],
    ]
    assert "selected" not in json.dumps(info)
    with pytest.raises(ValueError):
        adb_probe(" ")


def test_calibration_paths_and_config(tmp_path):
    p = tmp_path / "layout.json"
    assert (
        main(
            [
                "calibrate",
                "--video",
                "1080x2400",
                "--rotation",
                "90",
                "--touch",
                "720x1600",
                "--buttons",
                "q=1490,910;e=1600,825",
                "-o",
                str(p),
            ]
        )
        == 0
    )
    assert json.loads(p.read_text())["buttons"][0] == ["q", 1490, 910]
    assert main(["check", "--offline", "--layout", str(p)]) == 0
    assert verify_layout(make_layout("1280x720"))["error_px"] == 0
    assert main(["calibrate", "--video", "300x400", "-o", str(tmp_path / "x.json")]) == 2
    assert main(["calibrate", "--video", "1280x720", "-o", str(p)]) == 2


def test_report_and_redacted_clip_no_device_or_metadata(tmp_path):
    src = tmp_path / "source.jsonl"
    clip = tmp_path / "clip.jsonl"
    replay = tmp_path / "replayed.jsonl"
    private = "SENSITIVE_PRIMARY_SERIAL_192.168.0.1"
    record_demo(src, session=private)
    doc = list(read_trace(src))
    doc[0]["resources"]["path"] = private
    for r in doc[1:]:
        r["observation"]["at"] += 1000000
        r["observation"]["signals"]["link"] = private
        r["observation"]["signals"][private] = "ready"
        r["observation"]["ui"]["hits"][private] = [10, 10]
        r["observation"]["minimap"][0]["key"] = private
        r["decision"]["blocked"] = private
        r["observation"]["layout"] = private
        r["observation"]["events"] = [{"name": private, "confidence": 1, "owner": private}]
        for i in r["inputs"]:
            i["payload"]["path"] = private
    src.write_text("".join(json.dumps(row) + "\n" for row in doc))
    assert main(["export", str(src), "--first", "2", "--last", "7", "-o", str(clip)]) == 0
    assert private not in clip.read_text() and "1000000" not in clip.read_text()
    rows = list(read_trace(clip))
    assert len(rows) == 7 and all(not r["inputs"] and not r["receipts"] for r in rows[1:])
    assert main(["replay", str(clip), "-o", str(replay), "--require-match"]) == 0
    assert main(["compare", str(clip), str(replay), "--strict"]) == 0
    assert main(["compare", str(src), str(replay), "--strict"]) == 1
    assert compare(clip, replay)["changed"] == 0
    assert main(["export", str(src), "--first", "200", "-o", str(tmp_path / "empty.jsonl")]) == 2


def test_cli_audit_review_and_train(tmp_path):
    src = tmp_path / "source.jsonl"
    report = tmp_path / "audit.json"
    reviews = tmp_path / "review.json"
    record_demo(src)
    assert main(["audit", str(src), "--samples", "-o", str(report)]) == 0
    sample = json.loads(report.read_text())["samples"][0]
    assert (
        main(
            [
                "review",
                str(src),
                "--id",
                sample["id"],
                "--action",
                "exclude",
                "--reason",
                "遮挡",
                "--reviews",
                str(reviews),
            ]
        )
        == 0
    )
    pytest.importorskip("torch")
    dest = tmp_path / "a.pt"
    assert main(["train", str(src), "--reviews", str(reviews), "-o", str(dest), "--epochs", "1"]) == 0
    assert json.loads((tmp_path / "a_report.json").read_text())["sample_count"] == 10
    assert main(["select", str(dest), "--registry", str(tmp_path / "reg")]) == 0
    assert main(["select", str(dest), "--registry", str(tmp_path / "reg"), "--activate", "cast_q"]) == 2
    assert main(["rollback", "--registry", str(tmp_path / "reg")]) == 0
