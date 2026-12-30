"""Composition root for a single live session. Never used by file replay."""

from __future__ import annotations

from dataclasses import asdict
import logging
import os
from pathlib import Path
from time import monotonic

from wzry_ai.control.permissions import RunOptions
from wzry_ai.runtime.layout import Layout
from wzry_ai.replay.trace import encode
from .session import Commands, Session

logger = logging.getLogger(__name__)


def flag(name, default=False):
    return os.environ.get(name, str(int(default))).strip().lower() in {"1", "true", "on", "yes"}


def size(name):
    value = os.environ.get(name, "").strip().lower()
    if not value:
        return None
    w, h = map(int, value.replace(",", "x").split("x"))
    return (w, h)


def infer_layout(frame, services):
    touch = size("WZRY_TOUCH_SIZE")
    if not touch:
        touch = tuple(services.emulator_config.client_size)
        if (touch[0] > touch[1]) != (frame.size[0] > frame.size[1]):
            touch = touch[::-1]
    rotation = {"identity": 0, "rotate_cw": 270, "rotate_ccw": 90, "flip_180": 180}
    raw_rotation = rotation[os.environ.get("WZRY_TOUCH_RAW_TRANSFORM", "identity")]
    return Layout(frame.size, touch, raw=size("WZRY_TOUCH_RAW_SIZE"), raw_rotation=raw_rotation)


def configuration(layout, backend):
    from wzry_ai.battle.engine import Engine
    from wzry_ai.resources.maps import NavigationMap
    from wzry_ai.skills.hero_skill_logic_base import HeroSkillLogicBase
    from wzry_ai.config.keys import ACTION_KEYS

    options = {
        "concurrent": backend != "adb",
        "aim": backend == "scrcpy" and layout.aim_radius > 0,
        "scale": (1920 / layout.view[0], 1080 / layout.view[1]),
        "practice": flag("WZRY_PRACTICE_CONFIRMED"),
        "react_to_events": flag("WZRY_EVENT_REACTIONS"),
    }
    if os.environ.get("WZRY_HEROES"):
        options["heroes"] = [name.strip() for name in os.environ["WZRY_HEROES"].split(",")]
    if options["practice"] and os.getenv("WZRY_RALLY"):
        options["rally"] = tuple(map(int, os.environ["WZRY_RALLY"].split(",")))
    if os.environ.get("WZRY_AUTO_LEVEL_KEYS"):
        options["levels"] = [
            next(k for k, v in ACTION_KEYS.items() if v == key)
            for key in HeroSkillLogicBase._parse_auto_level_up_keys()
        ]
    if os.environ.get("WZRY_MAP_DIR") or os.environ.get("WZRY_MAP_ID"):
        options["nav"] = NavigationMap.load(
            os.environ.get("WZRY_MAP_DIR"), expected=os.environ.get("WZRY_MAP_ID")
        )
    if os.getenv("WZRY_FOLLOW_MODEL"):
        from wzry_ai.learning.follow import Ranker

        try:
            options["follow_ranker"] = Ranker.open(os.environ["WZRY_FOLLOW_MODEL"])
        except (OSError, ValueError, TypeError) as exc:
            logger.warning("跟随旁路未启用 (%s)", type(exc).__name__)
    if flag("WZRY_HUMAN_POLICY_ENABLED"):
        try:
            from wzry_ai.learning.candidates import candidate_from_env

            options["policy"] = candidate_from_env()
        except Exception as exc:
            logger.warning("候选策略不可用，保留规则 (%s)", type(exc).__name__)
    return Engine(**options)


def make_vision(*, events=None, icons=None, paths=None, buy_template=None, arena=None, nav=None):
    from wzry_ai.detection.vision import Vision

    if arena is None:
        arena = os.environ.get("WZRY_ARENA")
    reader = None
    if arena:
        from wzry_ai.detection.arena import ArenaReader
        from wzry_ai.resources.maps import NavigationMap

        reader = ArenaReader(
            arena,
            nav
            or NavigationMap.load(
                os.environ.get("WZRY_MAP_DIR"), expected=os.environ.get("WZRY_MAP_ID")
            ),
        )
    button_templates = {}
    if buy_template is None:
        buy_template = os.environ.get("WZRY_BUY_TEMPLATE")
    for name, path in (
        ("buy_item", buy_template),
        ("attack_stance", os.getenv("WZRY_ATTACK_STANCE_TEMPLATE")),
        ("defense_stance", os.getenv("WZRY_DEFENSE_STANCE_TEMPLATE")),
        ("recall_casting", os.getenv("WZRY_RECALL_TEMPLATE")),
    ):
        if not path:
            continue
        import cv2
        import numpy as np

        p = Path(path)
        tile = cv2.imdecode(np.frombuffer(p.read_bytes(), np.uint8), cv2.IMREAD_COLOR)
        if (
            tile is None
            or min(tile.shape[:2]) < 12
            or max(tile.shape[:2]) > 150
            or tile.std(axis=(0, 1)).max() < 10
        ):
            raise ValueError(f"{name} 模板无效，应提供有明显特征的 12–150 像素局部图")
        button_templates[name] = tile
    training_hud = None
    if os.getenv("WZRY_PRACTICE_ALLIES"):
        from wzry_ai.detection.phone import TrainingHUD

        if not flag("WZRY_ONE_MATCH") or not flag("WZRY_PRACTICE_CONFIRMED"):
            raise ValueError("手机阵容标定仅适用于已确认的单局训练")
        training_hud = TrainingHUD([key.strip() for key in os.environ["WZRY_PRACTICE_ALLIES"].split(",")])
    return Vision(
        training_hud=training_hud,
        events=flag("WZRY_EVENTS_ENABLED") if events is None else events,
        icons=flag("WZRY_ICONS_ENABLED", True) if icons is None else icons,
        paths=paths,
        ui_hz=float(os.environ.get("WZRY_UI_HZ", "30" if flag("WZRY_ONE_MATCH") else "4")),
        event_hz=float(os.environ.get("WZRY_EVENT_HZ", "3")),
        button_templates=button_templates,
        arena=reader,
    )


def select_backend(services):
    if not services._should_use_android_device():
        return "win32"
    value = os.environ.get("WZRY_INPUT_MODE", "auto").strip().lower()
    if value in {"adb", "android", "touch"}:
        return "adb"
    if value in {"scrcpy", "scrcpy_touch"} and services.source != "scrcpy" and not services.gate.revoked:
        if services.gate.options.mode == "execute":
            raise ValueError("scrcpy 触控需要有效的 scrcpy 帧源")
    return services.source


def _write_status(path, data):
    dest = Path(path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(".pending")
    tmp.write_text(encode(data) + "\n", encoding="utf-8")
    os.replace(tmp, dest)


def preview_sink(session):
    from .loop_handlers import MinimapPreviewWriter
    from wzry_ai.replay.player import overlay
    import cv2

    mp = MinimapPreviewWriter(
        path=os.getenv("WZRY_GUI_MINIMAP_PATH") or "logs/preview/minimap.jpg",
        enabled=flag("WZRY_GUI_MINIMAP_PREVIEW"),
    )
    live = MinimapPreviewWriter(
        path=os.getenv("WZRY_LIVE_PREVIEW") or "logs/preview/live.jpg",
        enabled=bool(os.getenv("WZRY_LIVE_PREVIEW")),
    )
    status = os.getenv("WZRY_SESSION_STATUS")
    last = -1.0

    def publish(preview):
        nonlocal last
        now = monotonic()
        if now - last < 0.25:
            return
        last = now
        obs = preview.step.observation
        d = preview.step.decision
        if mp.enabled:
            mp.write(session.layout.crop_minimap(session.layout.normalize(preview.image)), now=now)
        if live.enabled or flag("WZRY_DEBUG_WINDOWS"):
            # Use one cache slot even when switching views. Do not save a second copy.
            debug = flag("WZRY_DEBUG_WINDOWS")
            if not session.preview_raw or debug:
                rendered = cv2.resize(overlay(preview), (960, 540))
            if live.enabled and session.preview_raw:
                h, w = preview.image.shape[:2]
                scale = min(960 / w, 540 / h, 1.0)
                live.write(
                    cv2.resize(preview.image, (max(1, round(w * scale)), max(1, round(h * scale)))),
                    now=now,
                )
            elif live.enabled:
                live.write(rendered, now=now)
            if debug:
                cv2.imshow("WZ-Agent", rendered)
                session.services._windows_open = True
                if cv2.waitKey(1) & 255 in {27, ord("q")}:
                    session.command("stop")
        if status:
            options = session.writer.gate.options
            _write_status(
                status,
                {
                    "frame": obs.frame,
                    "status": obs.status,
                    "stage": d.stage,
                    "hero": d.hero,
                    "episode": d.episode,
                    "mode": options.mode,
                    "scopes": sorted(options.scopes),
                    "preview": ("raw" if session.preview_raw else "overlay")
                    if live.enabled
                    else "off",
                    "age_ms": round((now - obs.at) * 1000, 1),
                    "skipped": session.cursor.skipped,
                    "overwritten": session.counts["overwritten"],
                    "signals": obs.signals,
                    "timing_ms": obs.timing_ms,
                    "input_drops": session.demo.dropped if session.demo else 0,
                    "world": d.world,
                    "candidate": d.candidate,
                    "follow_shadow": d.world.get("follow_shadow"),
                    "blocked": d.blocked,
                    "actions": [i.action for i in d.accepted],
                    "rejected": d.rejected,
                    "receipts": [asdict(r) for r in preview.step.receipts],
                    "revoked": session.writer.gate.revoked,
                    "control": session.writer.status(),
                    "source": session.services.source,
                },
            )

    return publish


def run_game_loop(adb_device=None, *, options=None, max_frames=0, duration=0, layout=None, output=None):
    from wzry_ai.control.dispatch import SessionTransport
    from .services import GameServices

    options = options or RunOptions.from_env(device=adb_device)
    if output and Path(output).exists():
        raise FileExistsError("轨迹已存在，请指定新的输出文件")
    if not options.device:
        raise ValueError("请明确指定需要观察的设备序列号")
    if layout is None and os.environ.get("WZRY_LAYOUT"):
        layout = Layout.load(os.environ["WZRY_LAYOUT"])
    if options.mode == "execute" and not layout:
        raise ValueError("执行前请在设备预检中确认布局")
    commands = Commands(os.environ.get("WZRY_SESSION_COMMANDS"))
    vision = make_vision()
    services = GameServices(adb_device, options=options)
    if not services.initialize():
        raise RuntimeError("设备或帧源初始化失败，请检查所选设备、连接授权和帧源")
    session = None
    try:
        frame = services.hub.subscribe().read(5.0)
        if not frame:
            raise RuntimeError("设备没有返回有效画面")
        layout = layout or infer_layout(frame, services)
        if layout.video != frame.size or not layout.landscape:
            raise ValueError("布局与画面不匹配，请重新校准")
        backend = select_backend(services)
        engine = configuration(layout, backend)
        transport = SessionTransport(
            services.adb_device,
            layout,
            backend,
            client=getattr(services.scrcpy_tool, "client", None),
            window=services.emulator_config.window_title,
        )
        demo = None
        if options.mode == "demo":
            from wzry_ai.learning.capture import create_inbox

            demo = create_inbox(services, layout)
        if not output and (demo or flag("WZRY_DECISION_RECORDING")):
            folder = (
                (os.getenv("WZRY_HUMAN_DEMO_DIR") or "logs/human_demos")
                if demo
                else (os.getenv("WZRY_DECISION_RECORD_DIR") or "logs/decision_records")
            )
            output = Path(folder) / f"{options.mode}-{services.hub.session}.jsonl"
        session = Session(
            services,
            vision,
            layout,
            engine=engine,
            transport=transport,
            trace=output,
            commands=commands,
            demo=demo,
        )
        logger.info("会话已启动 · %s · %s · %s", options.mode, services.source, layout.fingerprint)
        return session.run(max_frames=max_frames, duration=duration, preview=preview_sink(session))
    except KeyboardInterrupt:
        logger.info("用户终止会话")
    finally:
        if session:
            session.writer.stop()
        services.cleanup()
        if session and hasattr(session, "started"):
            report = session.report()
            logger.info(
                "会话结束 · %s 帧 · %s 次发送 · %s 次未确认释放",
                report["frames"],
                report["sent"],
                report["unconfirmed_releases"],
            )
            if session.trace_created and output:
                dest = Path(output).with_suffix(".stats.json")
                if not dest.exists():
                    _write_status(
                        dest,
                        {
                            **report,
                            "workers": [
                                {k: v for k, v in w.items() if k != "error"} for w in report["workers"]
                            ],
                        },
                    )
