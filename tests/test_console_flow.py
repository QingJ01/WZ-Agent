"""Exercise a withdrawn Tk console. Device and model inputs are local fixtures."""

from pathlib import Path
import json
from time import monotonic, sleep
import pytest

from tests.test_learning_timeline import record_demo
from wzry_ai.app.gui_launcher import GuiLauncherApp
from wzry_ai.replay.trace import compare


def test_console_offline_roundtrip(tmp_path, monkeypatch):
    tk = pytest.importorskip("tkinter")
    pytest.importorskip("PIL.ImageTk")
    pytest.importorskip("torch")

    def forbidden(*args, **kwargs):
        raise AssertionError("不应自动枚举或连接设备")

    monkeypatch.setattr("wzry_ai.app.gui_launcher.run_adb_devices", forbidden)
    monkeypatch.delenv("WZRY_ADB_DEVICE", raising=False)
    try:
        root = tk.Tk()
    except tk.TclError as exc:
        pytest.skip(str(exc))
    root.withdraw()
    try:
        app = GuiLauncherApp(root)
        c = app.console

        def finish():
            deadline = monotonic() + 30
            while c.busy or not c.queue.empty() or app.training_controller.is_running:
                assert monotonic() < deadline, c.busy
                root.update()
                c.poll()
                sleep(0.015)
            root.update_idletasks()
            app._drain_log_queue()
            log = app.log_text.get("1.0", "end")
            assert "未完成" not in log and "Traceback" not in log, log

        assert not app.serial_var.get() and not app.ai_control_enabled_var.get() and not c.practice.get()
        assert len(c.notebook.tabs()) == 10
        assert not c.preview.get() and not app.minimap_preview_enabled_var.get()
        with pytest.raises(ValueError, match="预览"):
            c.send("preview_raw")
        c.check()
        finish()
        assert "387" in c.check_text.get("1.0", "end")
        lay = tmp_path / "layout.json"
        monkeypatch.setattr(app.filedialog, "asksaveasfilename", lambda **kw: str(lay))
        c.save_layout()
        assert json.loads(lay.read_text())["video"] == [1920, 1080]
        _check_probe_and_video(app, tmp_path, monkeypatch, finish)
        monkeypatch.setattr(c, "fresh_name", lambda stem, suffix="": str(tmp_path / (stem + suffix)))
        c.example()
        finish()
        assert c.player.index == 1 and Path(c.audit_dir.get()).is_dir()
        c.episode_search.set("2")
        c.marker.set("开局")
        c.find()
        finish()
        assert c.player.index > 1 and "局 2 " in c.frame_status.get()
        c.episode_search.set("")
        from tests.test_resource_pipeline import image

        assets = tmp_path / "assets"
        assets.mkdir()
        (assets / "777.png").write_bytes(image("red"))
        (assets / "unknown.png").write_bytes(image("black"))
        c.archives.set(str(assets))
        c.audit_assets()
        finish()
        assert len(c.pending_assets) == 2
        c.browse_asset(1)
        portraits = tmp_path / "portraits.json"
        monkeypatch.setattr(app.filedialog, "asksaveasfilename", lambda **kw: str(portraits))
        c.asset_key.set("瑶")
        c.save_asset()
        c.save_asset(True)
        assert set(json.loads(portraits.read_text()).values()) == {"yao", None}
        c.audit_assets()
        finish()
        assert not c.pending_assets
        folder = tmp_path / "demo"
        folder.mkdir()
        for n in range(6):
            record_demo(folder / f"{n}.jsonl", n=n)
        src = folder / "0.jsonl"
        c.replay_source.set(str(src))
        c.replay_output.set(str(tmp_path / "out.jsonl"))
        c.step()
        finish()
        assert c.player.index == 1
        c.jump(8)
        finish()
        assert c.player.index == 8
        c.jump(2)
        finish()
        assert c.player.index == 2
        c.render()
        finish()
        assert compare(src, c.replay_output.get())["changed"] == 0
        c.diff()
        finish()
        assert "决策差异 0" in c.frame_status.get()
        clip = tmp_path / "clip.jsonl"
        monkeypatch.setattr(app.filedialog, "asksaveasfilename", lambda **kw: str(clip))
        c.export_end.set("5")
        c.export()
        finish()
        assert len(clip.read_text().splitlines()) == 5
        c.audit_dir.set(str(folder))
        c.reviews.set(str(tmp_path / "review.json"))
        c.audit()
        finish()
        assert len(c.samples) == 66
        c.sample_list.selection_set(0)
        c.select_sample()
        c.review_note.set("人工复核测试")
        c.review_action.set("recover")
        c.correct()
        finish()
        assert c.samples[0].corrected
        c.to_training()
        assert app.training_notebook.select() == str(app.training_tab)
        model = tmp_path / "grouped.pt"
        app.training_output_var.set(str(model))
        app.training_epochs_var.set("1")
        app.start_training()
        finish()
        assert model.is_file(), app.log_text.get("1.0", "end")
        c.models.set(str(model))
        c.registry.set(str(tmp_path / "versions"))
        c.comparison.set(str(tmp_path / "compare.json"))
        c.eval_path.set(str(folder))
        c.evaluate()
        finish()
        assert "仲裁后" in c.version_text.get("1.0", "end")
        c.change("shadow")
        finish()
        assert c.use_registry.get() and not c.actions.get()
        c.change("rollback")
        finish()
        assert not c.use_registry.get()

        from wzry_ai.replay.example import follow_example

        demos = tmp_path / "follow_demos"
        follow_example(demos, games=5)
        c.audit_dir.set(str(demos))
        c.audit_follow()
        finish()
        assert c.reviewing_follow and len(c.samples) == 155
        c.sample_list.selection_set(0)
        c.select_sample()
        c.review_note.set("另一名队友")
        c.review_action.set(next(k for k in c.samples[0].features if k != c.samples[0].action))
        c.correct()
        finish()
        assert sum(v.corrected for v in c.samples) == 1
        assert Path(c.follow_reviews.get()).is_file()
        with pytest.raises(ValueError, match="跟随"):
            c.to_training()
        c.train_follow()
        finish()
        assert Path(c.follow_model.get()).is_file()
        c.evaluate_follow()
        finish()
        assert "已复评" in c.audit_status.get()
        c.check()
        finish()
        assert "follow_ranker" in c.check_text.get("1.0", "end")
        c.audit_dir.set(str(folder))
        c.audit()
        finish()
        assert not c.reviewing_follow and len(c.samples) == 66
        c.shutdown()
    finally:
        root.destroy()


def _check_probe_and_video(app, root, monkeypatch, finish):
    """Read a simulated device screenshot and render local video via the GUI."""
    from types import SimpleNamespace
    import cv2
    import numpy as np
    from tests.test_vision_session import fake_detectors
    from wzry_ai.app import operator
    from wzry_ai.detection.vision import Vision

    c = app.console
    calls = []
    screen = np.full((360, 640, 3), 34, np.uint8)
    screenshot = cv2.imencode(".png", screen)[1].tobytes()

    def adb(args, **kw):
        assert args[:3] == ["fixture-tool", "-s", "fixture"]
        commands = {
            ("get-state",): b"device\n",
            ("shell", "wm", "size"): b"Physical size: 640x360\n",
            ("exec-out", "screencap", "-p"): screenshot,
        }
        calls.append(args)
        return SimpleNamespace(returncode=0, stdout=commands[tuple(args[3:])])

    with monkeypatch.context() as mp:
        mp.setattr(operator, "subprocess", SimpleNamespace(run=adb))
        app.adb_path_var.set("fixture-tool")
        app.serial_var.set("fixture")
        c.probe(True)
        finish()
        assert len(calls) == 3 and np.array_equal(c.screen, screen)
        assert c.fields["video"].get() == "640x360"
        app.serial_var.set("")
        lay = root / "calibration.json"
        mp.setattr(app.filedialog, "asksaveasfilename", lambda **kw: str(lay))
        c.save_layout()
        assert json.loads(lay.read_text())["video"] == [640, 360]
        video = root / "recording.avi"
        out = root / "detected.jsonl"
        writer = cv2.VideoWriter(str(video), cv2.VideoWriter_fourcc(*"MJPG"), 10.0, (640, 360))
        try:
            for _ in range(4):
                writer.write(screen)
        finally:
            writer.release()
        mp.setattr(
            "wzry_ai.app.game_loop.make_vision",
            lambda **kw: Vision(events=True, detectors=fake_detectors()),
        )
        c.replay_source.set(str(video))
        c.replay_layout.set(str(lay))
        c.replay_output.set(str(out))
        c.step()
        finish()
        assert c.player.index == 1 and c.frame_view.image
        c.render()
        finish()
        assert len(out.read_text().splitlines()) == 5 and len(calls) == 3
        c.use_output()
        c.replay_layout.set("")
        c.replay_output.set(str(root / "verified.jsonl"))
        c.render()
        finish()
        c.diff()
        finish()
        assert "决策差异 0" in c.frame_status.get()
        assert "感知差异 0" in c.frame_status.get()
        assert len(calls) == 3
