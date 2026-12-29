import subprocess
import sys

import pytest

from wzry_ai.config import model_manifest as manifest
from wzry_ai.app.gui_launcher import RuntimeLaunchConfig, validate_runtime_config


def test_label_order_and_all_three_teams():
    rows = manifest.read_labels()
    assert len(rows) == 387 and rows[53][0] == "yuji_red"
    labels = [row[0] for row in rows.values()]
    labels[0], labels[-1] = labels[-1], labels[0]
    with pytest.raises(ValueError, match="次序"):
        manifest.verify_labels("minimap", labels)
    with pytest.raises(ValueError, match="369"):
        manifest.verify_labels("minimap", labels[:369])


def test_optional_detector_is_not_required(tmp_path, monkeypatch):
    roles = []
    monkeypatch.setattr(manifest, "verify_model", lambda role, path: roles.append(role))
    manifest.check_resources(events=False)
    assert roles == ["minimap", "health"]
    opts = dict(
        mode="android", adb_path="adb", adb_serial="foo", repo_root=tmp_path, model3_weights="missing.pt"
    )
    assert not validate_runtime_config(RuntimeLaunchConfig(**opts))
    assert "missing" in validate_runtime_config(RuntimeLaunchConfig(**opts, events_enabled=True))


def test_reject_incompatible_models_before_loading(tmp_path, monkeypatch):
    pt = tmp_path / "best_perfect.pt"
    with pytest.raises(FileNotFoundError):
        manifest.verify_model("minimap", pt)
    pt.write_bytes(b"not a checkpoint")
    with pytest.raises(ValueError, match="损坏"):
        manifest.load_detector("minimap", pt)
    for digest, expected in manifest.INCOMPATIBLE.items():
        monkeypatch.setattr(manifest, "digest", lambda p: digest)
        with pytest.raises(ValueError, match=expected[:5]):
            manifest.verify_model("minimap", pt)


def test_imports_do_not_load_device_or_model(tmp_path):
    script = """
import sys
import wzry_ai.app.loop_handlers
from wzry_ai.detection import model1_detector, model2_detector, model3_detector
assert not set(sys.modules).intersection({'ultralytics', 'torch', 'scrcpy', 'adbutils', 'win32gui'})
"""
    subprocess.run([sys.executable, "-c", script], check=True, cwd=tmp_path)
