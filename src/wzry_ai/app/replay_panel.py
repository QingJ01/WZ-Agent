"""Offline player and trace comparison controls for the operator console."""

from __future__ import annotations

import threading

from . import operator as op
from wzry_ai.runtime.layout import Layout


class ReplayPanel:
    def _replay_panel(self):
        self.player = None
        self.player_key = None
        self.playing = False
        self.cancel_replay = threading.Event()
        page = self.tab("回放")
        self.replay_source = self.var()
        self.replay_layout = self.var()
        self.replay_output = self.var(self.fresh_name("replay", ".jsonl"))
        self.replay_other = self.var()
        self.replay_candidate = self.var()
        self.position = self.var("1")
        self.export_end = self.var()
        self.frame_status = self.var("选择录像、图片或 v3 JSONL 轨迹。文件回放不连接设备。")
        self.entry(page, "录像或观测文件", self.replay_source, "file")
        self.entry(page, "录像布局（可选）", self.replay_layout, "file")
        self.entry(page, "对照模型（可选）", self.replay_candidate, "file")
        self.entry(page, "新轨迹输出", self.replay_output, "new.jsonl")
        self.entry(page, "比较另一条轨迹", self.replay_other, "file")
        bar = self.buttons(
            page,
            ("播放", self.play),
            ("暂停", self.pause),
            ("单步", self.step),
            ("回到开头", lambda: self.jump(1)),
            ("定位", self.jump),
        )
        self.ttk.Entry(bar, textvariable=self.position, width=7).pack(side="left", padx=3)
        self.ttk.Label(bar, text="至").pack(side="left")
        self.ttk.Entry(bar, textvariable=self.export_end, width=7).pack(side="left", padx=3)
        self.ttk.Button(bar, text="导出脱敏片段", command=lambda: self._guard(self.export)).pack(
            side="left"
        )
        self.buttons(
            page,
            ("完整重算并保存", self.render),
            ("取消重算", self.cancel_replay.set),
            ("比较轨迹", self.diff),
            ("逐局指标", self.match_stats),
            ("将输出设为输入", self.use_output),
        )
        from wzry_ai.replay.trace import MARKERS

        self.marker = self.var(MARKERS[0])
        self.episode_search = self.var()
        find = self.buttons(page, ("生成离线示例", self.example))
        self.ttk.Label(find, text="局号（可留空）").pack(side="left", padx=(12, 4))
        self.ttk.Entry(find, textvariable=self.episode_search, width=6).pack(side="left")
        self.ttk.Combobox(
            find, state="readonly", values=MARKERS, textvariable=self.marker, width=12
        ).pack(side="left", padx=5)
        self.ttk.Button(find, text="下一个", command=lambda: self._guard(self.find)).pack(side="left")
        self.label(page, variable=self.frame_status, width=970)
        box = self.ttk.Frame(page)
        box.pack(fill="both", expand=True)
        self.frame_view = self.ttk.Label(box, text="等待加载", anchor="center")
        self.frame_view.pack(side="left", padx=(0, 10))
        self.frame_info = self.output(box, 8)

    def example(self):
        from wzry_ai.replay.example import generate_example

        self.pause()
        root = self.app._resolve_user_path(self.fresh_name("tutorial"))

        def done(info):
            self.replay_source.set(str(root / info["trace"]))
            self.replay_layout.set("")
            self.replay_candidate.set("")
            self.replay_other.set("")
            self.replay_output.set(self.fresh_name("replay", ".jsonl"))
            self.audit_dir.set(str(root / "data" / "human"))
            self.eval_path.set(str(root / "data" / "human"))
            self.position.set("1")
            self.frame_status.set(
                f"三英雄合成示例已生成 · {info['frames']} 帧 · 数据复核已指向合成人工记录"
            )
            self.jump(1)

        self.submit("生成离线示例", lambda: generate_example(root), done)

    def find(self):
        from wzry_ai.replay.trace import next_marker

        self.pause()
        source = self.path(self.replay_source)
        kind = self.marker.get()
        episode = int(self.episode_search.get()) if self.episode_search.get().strip() else None
        after = (
            self.player.index if self.player and self.player_key and self.player_key[0] == source else 0
        )

        def done(position):
            if position is None:
                self.frame_status.set(f"已到末尾 · 后续没有匹配的「{kind}」")
            else:
                self.jump(position)

        self.submit("查找轨迹", lambda: next_marker(source, kind, episode=episode, after=after), done)

    def _replay_inputs(self):
        source = self.path(self.replay_source)
        name = self.path(self.replay_layout, True)
        layout = Layout.load(name) if name else None
        nav = self.path(self.map_dir, True)
        mid = self.map_id.get()
        arena = self.path(self.arena, True)
        follow_model = self.path(self.follow_model, True)
        policy = self.path(self.replay_candidate, True)
        events = self.events.get()
        icons = self.icons.get()
        paths = self.model_paths()
        buy = self.path(self.buy, True)
        key = (
            source,
            source.stat().st_mtime_ns,
            layout,
            nav,
            mid,
            arena,
            follow_model,
            policy,
            events,
            icons,
            tuple(paths.values()),
            buy,
        )

        def options():
            result = {
                "engine": op.replay_options(
                    source,
                    layout=layout,
                    map_dir=nav,
                    map_id=mid,
                    candidate=policy,
                    follow_model=follow_model,
                ),
                "layout": layout,
            }
            if source.suffix.lower() != ".jsonl":
                from .game_loop import make_vision

                result["vision"] = make_vision(
                    events=events,
                    icons=icons,
                    paths=paths,
                    buy_template=buy or "",
                    arena=arena or "",
                    nav=result["engine"].nav,
                )
            return result

        return source, key, options

    def play(self):
        self.playing = True
        try:
            self.next_frame()
        except Exception:
            self.playing = False
            raise

    def pause(self):
        self.playing = False

    def step(self):
        self.pause()
        self.next_frame()

    def jump(self, index=None):
        self.pause()
        self.next_frame(int(self.position.get()) if index is None else index)

    def next_frame(self, index=None):
        from wzry_ai.replay.player import Player, replay, overlay

        if self.busy:
            return
        source, key, options = self._replay_inputs()
        player = self.player
        reset = not player or self.player_key != key or (player.ended and index is None)

        def advance():
            def factory():
                return replay(source, **options())

            active = player
            if reset:
                if active:
                    active.close()
                active = Player(factory(), factory=factory)
            try:
                frame = active.seek(index) if index is not None else active.advance(single=True)
                if frame is None:
                    raise ValueError("没有可显示的帧")
                return active, overlay(frame), frame.step
            except Exception:
                active.close()
                raise

        def display(result):
            self.player, image, step = result
            self.player_key = key
            if self.player.ended:
                self.pause()
            self.position.set(str(self.player.index))
            self.show_image(self.frame_view, image, (510, 287))
            d = step.decision
            reason = d.blocked or next((v for _, v in d.rejected), "")
            prefix = "已结束" if self.player.ended else f"第 {self.player.index} 条"
            self.frame_status.set(
                f"{prefix} · 局 {d.episode} · 帧 {d.frame} · {d.hero} {d.stage} · {reason} {op.explain(reason)}"
            )
            self.show(
                self.frame_info,
                {
                    "动作": [i.action for i in d.accepted],
                    "拒绝": d.rejected,
                    "历史回执": [(r.action, r.outcome, r.reason) for r in step.receipts],
                    "候选": d.candidate,
                    "界面": step.observation.ui.state,
                    "技能": step.observation.signals,
                    "检测": step.observation.status,
                    "局势": d.world,
                },
            )

        self.submit("播放", advance, display)

    def match_stats(self):
        from wzry_ai.replay.match_report import match_report

        self.pause()
        source = self.path(self.replay_source)
        if source.suffix.lower() != ".jsonl":
            raise ValueError("请先重算并选择输出的观测轨迹")
        self.submit(
            "逐局指标", lambda: match_report(source), lambda data: self.show(self.frame_info, data)
        )

    def render(self):
        from wzry_ai.replay.player import run_replay

        self.pause()
        source, _, options = self._replay_inputs()
        dest = self.path(self.replay_output)
        if dest.suffix.lower() != ".jsonl":
            raise ValueError("输出必须为新的 JSONL 文件")
        if self.busy:
            raise ValueError("请等待当前任务完成")
        self.cancel_replay.clear()

        def complete(report):
            self.frame_status.set(f"重放完成 · {report['frames']} 帧 · 设备写入 0 次")
            self.show(self.frame_info, report)
            self.replay_other.set(str(dest))

        self.frame_status.set("正在重算。取消后保留已经写入的观测。")
        self.submit(
            "重算回放",
            lambda: run_replay(source, dest, **options(), cancelled=self.cancel_replay.is_set),
            complete,
        )

    def use_output(self):
        self.pause()
        self.replay_source.set(str(self.path(self.replay_output)))
        self.replay_output.set(self.fresh_name("replay", ".jsonl"))
        self.replay_other.set("")

    def diff(self):
        from wzry_ai.replay.trace import compare

        self.pause()
        left, right = self.path(self.replay_source), self.path(self.replay_other)

        def display(result):
            self.frame_status.set(
                f"{result['frames']} 帧 · 决策差异 {result['changed']} · "
                f"感知差异 {result['perception_changed']}"
            )
            self.show(self.frame_info, result)

        self.submit("比较轨迹", lambda: compare(left, right), display)

    def export(self):
        from wzry_ai.replay.redact import export_clip

        self.pause()
        source = self.path(self.replay_source)
        first = int(self.position.get())
        last = int(self.export_end.get()) if self.export_end.get().strip() else None
        output = self.app.filedialog.asksaveasfilename(
            defaultextension=".jsonl", initialfile="clip.jsonl"
        )
        if not output:
            return
        self.submit(
            "导出诊断",
            lambda: export_clip(source, output, first=first, last=last),
            lambda report: self.frame_status.set(
                f"已导出 {report['frames']} 条脱敏观测。已移除图片和原始输入，按规则重新计算。"
            ),
        )
