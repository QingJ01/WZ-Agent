"""Shared, read-only preflight and calibration helpers for CLI and GUI."""

from __future__ import annotations

from importlib.util import find_spec
import json
from math import dist
from pathlib import Path
import re
import subprocess

from wzry_ai.runtime.layout import Layout


def numbers(text, length):
    result = tuple(int(x.strip()) for x in re.split(r"[xX,，×]", text))
    if len(result) != length:
        raise ValueError(f"需要 {length} 个数字，以逗号分隔")
    return result


def make_layout(
    video,
    touch="",
    crop="",
    rotation=0,
    raw="",
    raw_rotation=0,
    minimap="0,0,360,380",
    view="101x57",
    joystick="288,885,108",
    buttons="",
    state_roi="",
    tether_dy=104,
    aim_radius=0,
):
    points = []
    for entry in filter(str.strip, buttons.split(";")):
        key, coords = entry.split("=", 1)
        points.append((key.strip(), *numbers(coords, 2)))
    layout = Layout(
        numbers(video, 2),
        numbers(touch or video, 2),
        numbers(crop, 4) if crop else None,
        int(rotation),
        numbers(raw, 2) if raw else None,
        int(raw_rotation),
        numbers(minimap, 4),
        view=numbers(view, 2),
        joystick=numbers(joystick, 3),
        buttons=tuple(points),
        state_roi=numbers(state_roi, 4) if state_roi else None,
        tether_dy=int(tether_dy),
        aim_radius=int(aim_radius),
    )
    verify_layout(layout)
    return layout


def verify_layout(layout):
    if not layout.landscape:
        raise ValueError("校准后仍是竖屏，请核对裁切和旋转")
    points = [(0, 0), (1919, 1079), layout.joystick[:2], *layout.taps.values()]
    if layout.aim_radius:
        for k in ("q", "e", "r"):
            x, y = layout.taps[k]
            r = layout.aim_radius
            points.extend([(x + r, y), (x, y + r), (x - r, y), (x, y - r)])
    err = max(dist(layout.from_raw(layout.to_raw(p)), p) for p in points)
    if err > 1e-4:
        raise ValueError("按键坐标往返超差")
    return {
        "layout": layout.fingerprint,
        "video": layout.video,
        "touch": layout.touch,
        "checked_points": len(points),
        "aim_radius": layout.aim_radius,
        "error_px": round(err, 6),
    }


def calibration_view(image, layout):
    import cv2

    display = layout.normalize(image).copy()
    x, y, w, h = layout.minimap
    cv2.rectangle(display, (x, y), (x + w - 1, y + h - 1), (0, 225, 245), 3)
    if layout.state_roi:
        x, y, w, h = layout.state_roi
        cv2.rectangle(display, (x, y), (x + w - 1, y + h - 1), (244, 142, 25), 2)
    x, y, r = layout.joystick
    cv2.circle(display, (x, y), r, (20, 220, 250), 3)
    for key, (x, y) in layout.taps.items():
        if layout.aim_radius and key in {"q", "e", "r"}:
            cv2.circle(display, (x, y), layout.aim_radius, (220, 170, 45), 2)
        cv2.drawMarker(display, (x, y), (45, 220, 255), markerSize=28, thickness=3)
        cv2.putText(
            display,
            key,
            (min(1830, x + 18), max(34, y - 10)),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.9,
            (45, 220, 255),
            2,
        )
    return display


def adb_probe(serial, *, adb=None, screenshot=False):
    """No auto-connect, taps, unlock, foreground changes or mirroring service."""
    from wzry_ai.config.base import ADB_PATH

    if not serial.strip() or serial.startswith("-") or re.search(r"\s", serial):
        raise ValueError("请明确选择一台已授权设备")

    def read(*args):
        result = subprocess.run([adb or ADB_PATH, "-s", serial, *args], capture_output=True, timeout=8)
        if result.returncode:
            raise RuntimeError("设备预检失败，请检查连接、序列号和 USB 调试授权")
        return result.stdout

    if read("get-state").strip() != b"device":
        raise ValueError("设备未就绪，请解锁并确认调试授权")
    sizes = re.findall(rb"(\d+)x(\d+)", read("shell", "wm", "size"))
    info = {
        "device": "online",
        "wm_size": tuple(map(int, sizes[-1])) if sizes else None,
        "device_writes": 0,
    }
    frame = None
    if screenshot:
        import cv2
        import numpy as np

        frame = cv2.imdecode(
            np.frombuffer(read("exec-out", "screencap", "-p"), np.uint8), cv2.IMREAD_COLOR
        )
        if frame is None:
            raise ValueError("设备未返回可解码截图")
        info["screenshot"] = frame.shape[1::-1]
    return info, frame


def preflight(
    *,
    events=False,
    paths=None,
    layout=None,
    map_dir=None,
    map_id=None,
    arena=None,
    follow_model=None,
    inspect_vision=True,
):
    from wzry_ai.config.model_manifest import MODELS, read_labels, verify_model
    from wzry_ai.game_manager.practice_flow import coverage
    from wzry_ai.resources.maps import NavigationMap

    data = {
        "device_writes": 0,
        "states": len(coverage()),
        "models": {},
        "errors": [],
        "warnings": [],
        "available": {
            m: find_spec(m) is not None
            for m in ("torch", "ultralytics", "adbutils", "scrcpy", "tkinter", "win32api", "PIL")
        },
    }
    data["labels"] = len(read_labels())
    try:
        nav = NavigationMap.load(map_dir, expected=map_id)
        data["map"] = nav.version
        if arena:
            from wzry_ai.detection.arena import ArenaReader

            data["arena"] = ArenaReader(arena, nav).summary()
            data["warnings"].extend(data["arena"]["warnings"])
    except (OSError, ValueError, KeyError, TypeError) as exc:
        data["errors"].append(f"地图校验失败，请检查整套地图文件。{exc}")
    if follow_model:
        from wzry_ai.learning.follow import Ranker, FEATURES, SCHEMA

        try:
            ranker = Ranker.open(follow_model)
            data["follow_ranker"] = dict(
                schema=SCHEMA,
                dimension=len(FEATURES),
                fingerprint=ranker.fingerprint,
                shadow_only=True,
            )
        except (OSError, ValueError, TypeError, OverflowError) as exc:
            data["errors"].append(f"跟随排序模型无效。{exc}")
    if layout:
        data.update(verify_layout(Layout.load(layout)))
    if inspect_vision:
        from wzry_ai.game_manager.interface import InterfaceReader, REQUIRED
        from wzry_ai.config.base import HERO_SELECT_PRIORITY

        reader = InterfaceReader()
        expected = REQUIRED | {
            f"{role}:{key}" for role in ("hero", "skill") for key in HERO_SELECT_PRIORITY
        }
        data["interface"] = {
            "templates": len(reader.templates),
            "version": reader.fingerprint,
            "missing": sorted(expected - reader.templates.keys()),
            "coverage": reader.coverage(),
        }
        if data["interface"]["missing"]:
            data["warnings"].append("缺少界面模板，请人工接管未识别的界面。")
        for name, spec in MODELS.items():
            if name == "events" and not events:
                data["models"][name] = "disabled"
                continue
            try:
                data["models"][name] = {
                    "id": verify_model(name, (paths or {}).get(name)),
                    "classes": spec.count,
                }
            except (ValueError, OSError) as e:
                data["models"][name] = "unavailable"
                data["warnings" if name == "events" else "errors"].append(str(e))
        if not all(data["available"][m] for m in ("torch", "ultralytics")):
            data["errors"].append("请安装视觉依赖。观测轨迹仍可离线回放")
    data["ok"] = not data["errors"]
    return data


def json_file(path):
    return json.loads(Path(path).read_text(encoding="utf-8")) if path else None


def load_assets(sources, *, reviews=None, index=None):
    from wzry_ai.resources.catalog import collect

    if not index:
        default = Path(__file__).resolve().parents[3] / "docs" / "upgrade" / "reference-index.json"
        index = default if default.is_file() else None
    return collect(sources, reviews=json_file(reviews), legacy_index=json_file(index))


def replay_options(
    source,
    *,
    layout=None,
    map_dir=None,
    map_id=None,
    candidate=None,
    follow_model=None,
    practice=False,
):
    from wzry_ai.replay.player import engine_for

    options = {}
    if map_dir or map_id:
        from wzry_ai.resources.maps import NavigationMap

        options["nav"] = NavigationMap.load(map_dir, expected=map_id)
    if follow_model:
        from wzry_ai.learning.follow import Ranker

        options["follow_ranker"] = Ranker.open(follow_model)
    if candidate:
        from wzry_ai.learning.candidates import Candidate

        options["policy"] = Candidate.open(candidate)
    if practice:
        options["practice"] = True
    return engine_for(source, layout, **options)


def explain(reason):
    return {
        "practice_unconfirmed": "未确认人机练习。仅在已核实的练习环境重新开会话。",
        "unknown_ui": "未识别当前界面。请检查遮挡、布局和界面模板。",
        "manual_intervention": "需要人工接管。处理登录、弹窗或限制后重新观察。",
        "selection_mismatch": "选人与局内身份不同，请核对英雄和小地图。",
        "identity_changed": "身份与本局不符。已松手，等待原英雄重新确认。",
        "perception_error": "关键感知通道异常。请查看小地图、界面、血条和标定状态。",
        "recovering": "暂时挂起。需要连续三帧满足原授权、身份和时效。",
        "rider_occluded": "附身头像被遮挡。当前帧不操作，等待原宿主再次出现。",
        "unverified_overlap": "附身定位证据不足。已松手，等待新画面。",
        "recovery_timeout": "恢复超时，控制已撤销。请核验设备和练习画面。",
        "arena_mismatch": "战场标定和导航地图不一致。请重新核对地图版本。",
        "button_busy": "上一触点尚未抬起，当前点按未发送。",
        "no_identity": "未定位自己。检查小地图裁切和模型。",
        "unsupported_hero": "当前英雄尚未注册可执行策略。",
        "confirming_identity": "等待下一帧确认英雄。",
        "debounce": "等待第二次界面确认。",
        "conflict": "存在互斥动作，已保留优先级更高的建议。",
        "expired": "画面已超时。检查帧源延迟，或关闭事件检测。",
        "revoked": "控制已撤销。请检查连接并重新启动会话。",
        "scope_denied": "没有该动作的权限。检查运行方式与授权范围。",
        "layout_changed": "尺寸或布局改变，请重新校准。",
        "shadow": "候选仅对照，继续使用规则。",
        "low_confidence": "候选置信度不足，继续使用规则。",
        "retry_budget": "达到重试上限，请人工检查当前界面。",
        "observe": "观察模式只显示建议，不发送输入。",
        "demo": "示范模式只记录人工操作。",
        "ambiguous_continue": "继续按钮缺少结算上下文。请人工确认界面后重新开始。",
        "missing_target": "未找到已审核按钮，请检查界面和模板。",
        "map_unavailable": "地图不匹配，移动暂停。请重新选择配套的地图版本。",
        "hero_unconfirmed": "尚未识别技能卡或可选英雄，请检查选人界面。",
        "match_cancelled": "匹配已取消，返回大厅后重新开始。",
        "protected": "本帧有保命或互斥动作，保留规则。",
        "not_legal": "模型动作不在当前合法建议中，保留规则。",
        "stage_timeout": "当前界面等待超时，请检查画面和网络后重新观察。",
        "stuck_stop": "连续三次重规划仍无进展，移动已停止，请检查地图。",
        "unreachable": "地图中找不到可行路径，请核对角色位置与障碍。",
        "ambiguous_self": "检测到多个自己，请检查区域和类别表。",
        "unexpected_transition": "与前一界面不匹配，请处理异常界面并重新确认人机练习。",
    }.get(reason, "保持观察，检查权限、布局与最近的观测。" if reason else "")
