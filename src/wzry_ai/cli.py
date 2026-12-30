"""Local practice and offline inspection commands. Import only the selected tool."""

from __future__ import annotations

from wzry_ai.config.hero_profiles import DEFAULT_HEROES

import argparse
from contextlib import contextmanager
import json
from math import isfinite
import os
from pathlib import Path
import subprocess
import sys
from zipfile import BadZipFile

from .app import operator as op
from .runtime.layout import Layout


def parser():
    root = argparse.ArgumentParser(prog="wz", description="WZ-Agent · 离线回放、练习会话与模型评估")
    subs = root.add_subparsers(dest="command", required=True)

    def command(name, help_text):
        return subs.add_parser(name, help=help_text, description=help_text)

    def output(p, required=False):
        p.add_argument("-o", "--output", required=required, help="新文件或新目录")

    def map_options(p):
        p.add_argument("--map-dir", help="已构建的地图目录")
        p.add_argument("--map-id", help="指定预期地图版本")

    def visual(p):
        p.add_argument("--layout")
        p.add_argument("--arena", help="可选本地战场标定 JSON，与导航地图绑定")
        p.add_argument("--events", action="store_true", help="可选事件模型")
        map_options(p)

    command("gui", "打开中文控制台")
    p = command("example", "生成无设备三英雄回放和练习用合成训练数据")
    p.add_argument("--trace-only", action="store_true", help="省略训练示例")
    output(p, True)
    p = command("check", "检查模型、布局、界面和地图。默认不连接设备")
    visual(p)
    p.add_argument("--follow-model", help="校验跟随排序 JSON，仅对照")
    p.add_argument("--offline", action="store_true", help="只检查结构化回放依赖")
    p.add_argument("--device", help="额外只读检查指定设备")
    p.add_argument("--adb")
    output(p)
    p = command("calibrate", "校准画面、触控、原始坐标、摇杆与按键")
    p.add_argument("--video", required=True, help="画面宽x高")
    p.add_argument("--touch", default="")
    p.add_argument("--crop", default="", help="旋转前的 左,上,宽,高")
    p.add_argument("--rotation", type=int, default=0)
    p.add_argument("--raw", default="")
    p.add_argument("--raw-rotation", type=int, default=0)
    p.add_argument("--minimap", default="0,0,360,380")
    p.add_argument("--view", default="101x57")
    p.add_argument("--buttons", default="", help="示例 q=1500,900;e=1600,820")
    p.add_argument(
        "--aim-radius",
        type=int,
        default=0,
        help="技能拖动半径，0 关闭，标定后 24–128，执行仅限 scrcpy",
    )
    p.add_argument("--joystick", default="288,885,108")
    p.add_argument("--state-roi", default="", help="形态或链接图标特征区 左,上,宽,高")
    p.add_argument("--tether-dy", type=int, default=104, help="连接线相对血条中心的垂直偏移")
    p.add_argument("--image", help="本地截图")
    p.add_argument("--preview", help="校准预览 PNG，含截图，仅本地使用")
    output(p, True)

    p = command("live", "明确选择一台练习设备，默认只观察")
    p.add_argument("--device", required=True)
    p.add_argument("--mode", choices=("observe", "demo", "execute"), default="observe")
    p.add_argument("--scopes", default="", help="逗号分隔 ui,battle,maintenance,prepare")
    p.add_argument("--source", choices=("auto", "adb", "scrcpy"), default="auto")
    p.add_argument("--one-match", action="store_true", help="仅本场手机练习，切换应用、结算或撤权时停止")
    p.add_argument("--duration", type=float, default=0)
    p.add_argument("--follow-model", help="跟随排序 JSON，仅对照")
    p.add_argument("--heroes", default=DEFAULT_HEROES)
    p.add_argument("--max-frames", type=int, default=0)
    p.add_argument("--practice", action="store_true", help="确认当前设备已在受控人机练习中")
    visual(p)
    output(p)
    p = command("replay", "录像或 v3 观测轨迹重放，禁用设备")
    p.add_argument("source")
    p.add_argument("--max-frames", type=int, default=0)
    p.add_argument("--preview", help="逐帧叠加图目录，录像预览含原始画面")
    p.add_argument("--require-match", action="store_true", help="要求轨迹的决策资源相同")
    p.add_argument("--follow-model", help="跟随排序 JSON，仅对照")
    p.add_argument("--candidate", help="仅用于旁路对照")
    p.add_argument("--practice", action="store_true")
    visual(p)
    output(p, True)
    p = command("compare", "按采集代次和帧号比较两个轨迹")
    p.add_argument("left")
    p.add_argument("right")
    p.add_argument("--strict", action="store_true", help="有差异时返回非零退出码")
    output(p)
    p = command("export", "重新生成脱敏观测片段，不导出原始输入或图片")
    p.add_argument("source")
    p.add_argument("--first", type=int, default=1)
    p.add_argument("--last", type=int)
    output(p, True)

    for name, details in [
        ("audit-assets", "检查头像来源、类别、未审核编号和冲突"),
        ("dataset", "生成带来源分区与抽检图的本地合成数据集"),
    ]:
        p = command(name, details)
        p.add_argument("sources", nargs="+")
        p.add_argument("--index")
        p.add_argument("--reviews", help="素材内容 SHA-256 到英雄键或 null 的审核表")
        if name == "dataset":
            p.add_argument("--count", type=int, default=60)
            p.add_argument("--seed", type=int, default=2026)
            p.add_argument("--size", type=int, default=384)
        output(p, True)
    p = command("arena-build", "从本地参考底图生成战场标定初稿")
    p.add_argument("sources", nargs="+")
    p.add_argument("--arena-evidence", help="可选，已校准的倒塔及己方小兵图标目录")
    p.add_argument("--playfield", help="参考底图映射到的小地图左,上,右,下边界")
    p.add_argument(
        "--tower-radius", type=float, required=True, help="以小地图像素为单位，需依据目标画面校准"
    )
    line = p.add_mutually_exclusive_group()
    line.add_argument("--roster", help="固定阵容 JSON")
    line.add_argument("--slots", help="加载界面十个头像区域 JSON")
    map_options(p)
    output(p, True)
    p = command("portrait-benchmark", "按模拟对局对照两阶段头像识别和默认小地图模型")
    p.add_argument("sources", nargs="+")
    p.add_argument("--weights")
    p.add_argument("--games", type=int, default=20)
    p.add_argument("--seed", type=int, default=3969)
    p.add_argument("--no-baseline", action="store_true", help="跳过 387 类权重推理")
    output(p, True)
    p = command("benchmark", "逐图检查合成数据集上的小地图检测和阵营错误")
    p.add_argument("dataset")
    p.add_argument("--split", choices=("train", "val", "test"))
    p.add_argument("--weights")
    p.add_argument("--confidence", type=float, help="仅供本次离线检测评估的阈值")
    p.add_argument("--max-frames", type=int, default=0)
    output(p, True)
    p = command("map", "从标注或网格构建独立版本，可与旧网格对比")
    p.add_argument("source")
    p.add_argument("--anchors", default="0,0,349,349", help="小地图上的左,上,右,下")
    p.add_argument("--rotation", type=int, default=0)
    p.add_argument("--radius", type=int, default=3)
    p.add_argument("--clearance", type=float, default=3.0)
    p.add_argument("--reviewed", action="store_true", help="确认已审阅整个图幅的可玩范围")
    p.add_argument("--compare", help="另一份网格或标注")
    output(p, True)
    p = command("routes", "检查 JSON 路线清单中的网格起终点")
    p.add_argument("pairs")
    p.add_argument(
        "--plane", choices=("grid", "minimap"), default="grid", help="起终点采用网格或小地图坐标"
    )
    map_options(p)
    output(p)
    p = command("match-report", "逐局统计控制、附身、跟随与技能闲置")
    p.add_argument("source")
    output(p)
    p = command("follow-example", "生成离线跟随示范，仅验证流程")
    p.add_argument("--games", type=int, default=15)
    p.add_argument("--seed", type=int, default=3969)
    output(p, True)
    for name, title in [
        ("follow-audit", "审核摇杆方向与候选队友"),
        ("follow-train", "按局训练跟随排序，仅对照"),
        ("follow-evaluate", "使用冻结的留出对局复评跟随排序"),
    ]:
        p = command(name, title)
        p.add_argument("paths", nargs="+")
        p.add_argument("--reviews", help="跟随样本纠错 JSON")
        if name == "follow-evaluate":
            p.add_argument("--model", required=True)
            p.add_argument("--manifest", required=True)
        else:
            p.add_argument("--seed", type=int, default=42)
        if name == "follow-train":
            p.add_argument("--epochs", type=int, default=60)
        if name == "follow-audit":
            p.add_argument("--samples", action="store_true")
        output(p, name == "follow-train")
    for name, details in [
        ("audit", "审核 v1/v2/v3 数据、时钟、来源和按局拆分"),
        ("review", "记录指定样本的人工纠错或剔除"),
        ("train", "按局训练瑶的人工示范或规则模仿模型"),
        ("evaluate", "在同一批人工保留对局上比较规则和候选"),
    ]:
        p = command(name, details)
        p.add_argument("paths", nargs="+")
        p.add_argument("--reviews", required=name == "review", help="单独的人工纠错 JSON")
        if name != "review":
            p.add_argument("--seed", type=int, default=42)
            output(p, name == "train")
        if name == "audit":
            p.add_argument("--source", choices=("human", "rule", "model"))
            p.add_argument("--hero")
            p.add_argument("--samples", action="store_true", help="列出样本编号和标签供纠错")
        if name == "review":
            p.add_argument("--id", required=True)
            p.add_argument("--action", required=True, help="动作名或 exclude")
            p.add_argument("--reason", required=True)
        if name in {"train", "evaluate"}:
            p.add_argument("--manifest", help="冻结拆分清单")
            p.add_argument("--threshold", type=float, default=0.8)
        if name == "train":
            p.add_argument("--source", choices=("human", "rule"), default="human")
            p.add_argument("--epochs", type=int, default=20)
            p.add_argument("--lr", type=float, default=0.001)
            p.add_argument("--allowed", default="cast_q,cast_e,basic_attack")
        if name == "evaluate":
            p.add_argument("--model", dest="models", action="append", required=True)
    for name, help_text in [
        ("select", "登记本地模型版本，默认仅对照"),
        ("rollback", "回退一个版本，回退后默认仅对照或恢复规则"),
        ("versions", "显示候选历史与生效范围"),
    ]:
        p = command(name, help_text)
        p.add_argument("--registry", default="models/policies")
        if name == "select":
            p.add_argument("model")
            p.add_argument("--activate", default="", help="只接受报告达标且与评估匹配的动作清单")
    return root


def _csv(value):
    return frozenset(v.strip() for v in value.split(",") if v.strip())


def _new(path):
    dest = Path(path)
    if dest.exists():
        raise FileExistsError(f"输出已存在，请另选新路径 {dest}")
    dest.parent.mkdir(parents=True, exist_ok=True)
    return dest


def write_report(path, data):
    if path:
        with _new(path).open("x", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False)
            f.write("\n")
    return data


@contextmanager
def _environment(overrides):
    old = {key: os.environ.get(key) for key in overrides}
    try:
        for key, value in overrides.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        yield
    finally:
        for key, value in old.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def live(a):
    from .control.permissions import RunOptions

    if not a.device.strip() or not isfinite(a.duration) or a.duration < 0 or a.max_frames < 0:
        raise ValueError("设备或会话时限无效")
    if a.mode == "execute" and not a.layout:
        raise ValueError("执行前请先校准并指定 --layout")
    if a.one_match and (not a.practice or a.source != "scrcpy" or a.mode != "execute"):
        raise ValueError("单局控制需要 scrcpy、执行模式和练习确认")
    if a.output:
        _new(a.output)
    overrides = {
        "WZRY_FRAME_SOURCE": a.source,
        "WZRY_ONE_MATCH": str(int(a.one_match)),
        "WZRY_RUN_MODE": a.mode,
        "WZRY_ADB_DEVICE": a.device.strip(),
        "WZRY_CONTROL_SCOPES": a.scopes,
        "WZRY_HUMAN_DEMO_ENABLED": str(int(a.mode == "demo")),
        "WZRY_PRACTICE_CONFIRMED": str(int(a.practice)),
        "WZRY_HEROES": a.heroes,
        "WZRY_LAYOUT": a.layout,
        "WZRY_MAP_DIR": a.map_dir,
        "WZRY_MAP_ID": a.map_id,
        "WZRY_ARENA": a.arena,
        "WZRY_FOLLOW_MODEL": a.follow_model,
        "WZRY_EVENTS_ENABLED": str(int(a.events)),
    }
    if a.mode != "execute" and a.scopes.strip():
        raise ValueError("只有执行模式可以申请权限")
    with _environment(overrides):
        options = RunOptions.from_env()
        if options.mode != a.mode:
            raise ValueError("当前环境已显式禁止控制，请使用观察模式")
        from .app.game_loop import run_game_loop

        return run_game_loop(
            options=options, max_frames=a.max_frames, duration=a.duration, output=a.output
        )


def operate(a):
    command = a.command
    if command == "example":
        from .replay.example import generate_example

        return generate_example(a.output, training=not a.trace_only)
    if command == "gui":
        from .app.gui_launcher import main

        main([])
        return None
    if command == "match-report":
        from .replay.match_report import match_report

        return write_report(a.output, match_report(a.source))
    if command == "follow-example":
        from .replay.example import follow_example

        return follow_example(a.output, games=a.games, seed=a.seed)
    if command in {"follow-audit", "follow-train", "follow-evaluate"}:
        from .learning.follow_data import (
            audit as audit_follow,
            train as train_follow,
            evaluate_saved,
        )

        if command == "follow-train":
            report = train_follow(
                a.paths, a.output, seed=a.seed, reviews=a.reviews, epochs=a.epochs
            )
            return {k: v for k, v in report.items() if k != "partition"}
        if command == "follow-evaluate":
            return write_report(
                a.output, evaluate_saved(a.paths, a.model, a.manifest, reviews=a.reviews)
            )
        parts, report = audit_follow(a.paths, seed=a.seed, reviews=a.reviews)
        if a.samples:
            report["examples"] = [s.summary() for group in parts.values() for s in group]
        return write_report(a.output, report)
    if command == "check":
        if a.offline and a.device:
            raise ValueError("离线预检不能读取设备")
        info = op.preflight(
            events=a.events,
            layout=a.layout,
            map_dir=a.map_dir,
            map_id=a.map_id,
            arena=a.arena,
            follow_model=a.follow_model,
            inspect_vision=not a.offline,
        )
        if a.device:
            info["probe"] = op.adb_probe(a.device, adb=a.adb)[0]
        return write_report(a.output, info)
    if command == "calibrate":
        fields = {k: v for k, v in vars(a).items() if k not in {"command", "output", "image", "preview"}}
        layout = op.make_layout(**fields)
        dest = _new(a.output)
        if dest.suffix.lower() != ".json" or bool(a.image) != bool(a.preview):
            raise ValueError("布局需要保存为 JSON。预览请同时提供 --image 和 --preview")
        if a.image:
            import cv2
            from .replay.video import frames, IMAGE_SUFFIXES

            if (
                Path(a.image).suffix.lower() not in IMAGE_SUFFIXES
                or Path(a.preview).suffix.lower() != ".png"
            ):
                raise ValueError("预览需要本地截图和新 PNG 文件")
            img = op.calibration_view(next(frames(a.image)).image, layout)
            ok, encoded = cv2.imencode(".png", img)
            if not ok:
                raise ValueError("无法编码预览")
            _new(a.preview).write_bytes(encoded.tobytes())
        layout.save(dest)
        return op.verify_layout(layout)
    if command == "live":
        return live(a)
    if command == "replay":
        from .replay.player import run_replay

        if a.max_frames < 0 or Path(a.output).suffix.lower() != ".jsonl":
            raise ValueError("请指定非负的帧数和 JSONL 输出")
        layout = Layout.load(a.layout) if a.layout else None
        engine = op.replay_options(
            a.source,
            layout=layout,
            map_dir=a.map_dir,
            map_id=a.map_id,
            candidate=a.candidate,
            follow_model=a.follow_model,
            practice=a.practice,
        )
        vision = None
        if Path(a.source).suffix.lower() != ".jsonl":
            from .app.game_loop import make_vision

            vision = make_vision(events=a.events, arena=a.arena or "", nav=engine.nav)
        elif a.arena:
            raise ValueError("结构化轨迹使用已记录的观测，无需指定 --arena")
        return run_replay(
            a.source,
            a.output,
            engine=engine,
            layout=layout,
            vision=vision,
            max_frames=a.max_frames,
            preview=a.preview,
            require_match=a.require_match,
        )
    if command == "compare":
        from .replay.trace import compare

        return write_report(a.output, compare(a.left, a.right))
    if command == "export":
        from .replay.redact import export_clip

        return export_clip(a.source, a.output, first=a.first, last=a.last)
    if command in {"dataset", "audit-assets"}:
        assets = op.load_assets(a.sources, reviews=a.reviews, index=a.index)
        if command == "audit-assets":
            report = write_report(a.output, assets.report)
            return {k: v for k, v in report.items() if k not in {"records", "labels"}}
        from .resources.dataset import generate

        report = generate(assets, a.output, count=a.count, seed=a.seed, size=a.size)
        return {
            "samples": len(report["records"]),
            "missing_classes": len(report["missing_classes"]),
            "partitions": report["partitions"],
            "synthetic": True,
        }
    if command == "arena-build":
        from .resources.arena_builder import build
        from .resources.maps import NavigationMap

        return build(
            op.load_assets(a.sources),
            NavigationMap.load(a.map_dir, expected=a.map_id),
            a.output,
            radius=a.tower_radius,
            evidence=a.arena_evidence,
            roster=op.json_file(a.roster),
            slots=op.json_file(a.slots),
            rect=op.numbers(a.playfield, 4) if a.playfield else None,
        )
    if command == "portrait-benchmark":
        from .resources.portrait_benchmark import evaluate

        report = evaluate(
            op.load_assets(a.sources),
            games=a.games,
            seed=a.seed,
            baseline=not a.no_baseline,
            weights=a.weights,
        )
        write_report(a.output, report)
        return {"games": a.games, "synthetic": True, "test": report["scores"]["test"]["total"]}
    if command == "benchmark":
        from .resources.benchmark import benchmark

        if a.max_frames < 0:
            raise ValueError("帧数不能为负数")
        data = benchmark(
            a.dataset, weights=a.weights, split=a.split, max_frames=a.max_frames, confidence=a.confidence
        )
        write_report(a.output, data)
        return {k: v for k, v in data.items() if k != "failed_cases"}
    if command == "map":
        from .resources.maps import Anchors, build_map, grid_from, compare_grids, NavigationMap

        other = grid_from(a.compare, reviewed=a.reviewed) if a.compare else None
        doc = build_map(
            a.source,
            a.output,
            anchors=Anchors(op.numbers(a.anchors, 4), a.rotation),
            radius=a.radius,
            clearance=a.clearance,
            reviewed=a.reviewed,
        )
        nav = NavigationMap.load(a.output, expected=doc["id"])
        if other is not None:
            doc["difference"] = compare_grids(nav.layers.binary_grid, other)
        return doc
    if command == "routes":
        from .resources.maps import NavigationMap, route_report

        nav = NavigationMap.load(a.map_dir, expected=a.map_id)
        return write_report(a.output, route_report(nav, op.json_file(a.pairs), plane=a.plane))
    if command in {"audit", "review"}:
        from .learning.samples import audit, correct

        if command == "review":
            data = audit(a.paths)
            sample = next((s for s in data.samples if s.id == a.id), None)
            if not sample:
                raise ValueError("未找到该样本，请重新审核")
            correct(a.reviews, sample, None if a.action == "exclude" else a.action, a.reason)
            return {"sample": a.id, "action": a.action}
        data = audit(
            a.paths,
            sources={a.source} if a.source else None,
            hero=a.hero,
            reviews=a.reviews,
            seed=a.seed,
        )
        if a.samples:
            data.report["samples"] = [
                {
                    k: getattr(s, k)
                    for k in (
                        "id",
                        "episode",
                        "hero",
                        "frame",
                        "source",
                        "action",
                        "baseline",
                        "corrected",
                    )
                }
                for s in data.samples
            ]
        return write_report(a.output, data.report)
    if command == "train":
        from .learning.trainer import train, report_path

        _new(a.output)
        path = train(
            a.paths,
            a.output,
            source=a.source,
            epochs=a.epochs,
            lr=a.lr,
            seed=a.seed,
            reviews=a.reviews,
            manifest=a.manifest,
            threshold=a.threshold,
            allowed=_csv(a.allowed),
        )
        info = op.json_file(report_path(path))
        return {
            "model": str(path),
            "report": str(report_path(path)),
            "eligible": info["eligible"],
            "exclusions": info["exclusions"],
            "split": info["partition"]["samples"],
        }
    if command == "evaluate":
        from .learning.candidates import compare_candidates

        return write_report(
            a.output,
            compare_candidates(
                a.paths,
                a.models,
                reviews=a.reviews,
                manifest=a.manifest,
                seed=a.seed,
                threshold=a.threshold,
            ),
        )
    from .learning.candidates import Registry

    reg = Registry(a.registry)
    if command == "select":
        reg.select(a.model, activate=_csv(a.activate))
    elif command == "rollback":
        reg.rollback()
    history = reg.history()
    return {"current": history[-1] if history else "rules", "history": history}


def main(argv=None):
    args = parser().parse_args(argv)
    try:
        result = operate(args)
        if result is not None:
            print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))
        if args.command == "check" and not result["ok"]:
            return 1
        if (
            args.command == "compare"
            and args.strict
            and (result["changed"] or result["perception_changed"])
        ):
            return 1
        return 0
    except KeyboardInterrupt:
        return 130
    except (
        ValueError,
        OSError,
        RuntimeError,
        KeyError,
        ImportError,
        TypeError,
        subprocess.SubprocessError,
        BadZipFile,
    ) as exc:
        print(f"未完成 · {exc}", file=sys.stderr)
        return 2
