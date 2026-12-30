"""Asset, annotation, data review and version pages for the local console."""

from __future__ import annotations

from pathlib import Path
from . import operator as op


class ReviewPanels:
    def _resources_panel(self):
        panel = self.tab("资源")
        portraits = self.side(panel, "头像与小地图数据集")
        self.archives = self.var()
        self.portrait_review = self.var()
        self.dataset_dir = self.var(self.fresh_name("dataset"))
        self.nimages = self.var("60")
        self.entry(portraits, "头像及背景包", self.archives, "multiple")
        self.entry(portraits, "审核表（可选）", self.portrait_review, "file")
        self.entry(portraits, "新数据集目录", self.dataset_dir)
        self.entry(portraits, "合成样本数", self.nimages)
        self.buttons(
            portraits, ("审核类别", self.audit_assets), ("生成并抽检", lambda: self.audit_assets(True))
        )
        self.label(
            portraits,
            "支持 ZIP 或素材目录，多项用英文分号分隔。旧编号和冲突项需按内容指纹审核。",
            width=420,
        )
        self.dataset_preview = self.label(portraits)
        self.pending_assets = []
        self.asset_index = 0
        self.asset_key = self.var()
        self.asset_name = self.var()
        self.label(portraits, variable=self.asset_name, width=390)
        self.entry(portraits, "中文名或英雄键", self.asset_key, width=20)
        self.buttons(
            portraits,
            ("上一张", lambda: self.browse_asset(-1)),
            ("下一张", lambda: self.browse_asset(1)),
            ("确认归属", self.save_asset),
            ("隔离", lambda: self.save_asset(True)),
        )
        self.assets_output = self.output(portraits, 5)

        nav = self.side(panel, "地图版本与局部模板", left=False)
        self.grid = self.var()
        self.other_grid = self.var()
        self.new_map = self.var(self.fresh_name("maps"))
        self.anchors = self.var("0,0,349,349")
        self.rotation = self.var("0")
        self.radius = self.var("3")
        self.reviewed = self.flag()
        self.entry(nav, "网格或标注", self.grid, "file")
        self.entry(nav, "比较网格", self.other_grid, "file")
        self.entry(nav, "锚点 左上右下", self.anchors)
        self.entry(nav, "旋转角度", self.rotation)
        self.entry(nav, "膨胀半径", self.radius)
        self.entry(nav, "新地图目录", self.new_map)
        self.checks(nav, ("已人工核对整张图的可玩范围", self.reviewed))
        self.buttons(
            nav,
            ("构建并检查", self.build_map),
            ("选用此版本", self.enable_map),
            ("恢复内置", lambda: self._set_map("", "")),
        )
        self.entry(nav, "已选地图目录", self.map_dir, "dir")
        self.entry(nav, "预期版本", self.map_id)
        self.entry(nav, "战场标定 JSON", self.arena, "file")
        self.entry(nav, "购买按钮模板", self.buy, "file")
        self.map_text = self.output(nav, 4)

    def audit_assets(self, generate=False):
        sources = self.paths(self.archives)
        reviews = self.path(self.portrait_review, True)
        dest = self.path(self.dataset_dir)
        count = int(self.nimages.get())

        def work():
            result = op.load_assets(sources, reviews=reviews)
            data = {k: v for k, v in result.report.items() if k not in {"records", "labels"}}
            data["classes"] = len(result.report["labels"])
            image = None
            if generate:
                from wzry_ai.resources.dataset import generate as synthesize
                from wzry_ai.replay.video import frames

                report = synthesize(result, dest, count=count)
                data.update(
                    samples=len(report["records"]),
                    partitions=report["partitions"],
                    unrepresented=len(report["missing_classes"]),
                )
                image = next(frames(next((dest / "preview" / "train").glob("*.png")))).image
            pending = {
                r["sha256"]: (r, result.pending[r["sha256"]])
                for r in result.report["records"]
                if r["sha256"] in result.pending
            }
            data["待复核内容数"] = len(pending)
            return data, image, list(pending.values())

        def show(result):
            data, image, self.pending_assets = result
            self.asset_index = 0
            self.show(self.assets_output, data)
            if image is not None:
                self.show_image(self.dataset_preview, image, (160, 160))
                self.asset_name.set("合成数据抽检图")
                self.pending_assets = []
            else:
                self.browse_asset(0)

        self.submit("合成数据" if generate else "检查素材", work, show)

    def browse_asset(self, step):
        import cv2
        import numpy as np

        self.asset_key.set("")
        self.dataset_preview.configure(image="", text="")
        self.dataset_preview.image = None
        if not self.pending_assets:
            self.asset_name.set("暂无待复核项目")
            return
        self.asset_index = (self.asset_index + step) % len(self.pending_assets)
        obj, raw = self.pending_assets[self.asset_index]
        self.asset_name.set(
            f"{self.asset_index + 1}/{len(self.pending_assets)} · {obj['name']} · "
            f"{obj['status']} · 旧候选 {obj.get('candidate') or '未知'} · {obj['sha256'][:12]}"
        )
        image = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_COLOR)
        if image is not None:
            self.show_image(self.dataset_preview, image, (140, 140))
        else:
            self.dataset_preview.configure(text="无法解码，建议隔离")

    def save_asset(self, exclude=False):
        from wzry_ai.resources.catalog import review_asset

        if not self.pending_assets:
            raise ValueError("请先审核类别并选择待复核头像")
        dest = self.path(self.portrait_review, True)
        if not dest:
            value = self.app.filedialog.asksaveasfilename(
                defaultextension=".json", initialfile="portraits.json"
            )
            if not value:
                return
            self.portrait_review.set(value)
            dest = Path(value)
        obj, _ = self.pending_assets[self.asset_index]
        key = review_asset(dest, obj["sha256"], None if exclude else self.asset_key.get().strip())
        self.app._append_log(f"头像 {obj['sha256'][:12]} 已记录为 {key or '隔离'}。再次审核可刷新统计。")
        self.pending_assets.pop(self.asset_index)
        self.browse_asset(0)

    def build_map(self):
        from wzry_ai.resources.maps import Anchors, build_map, grid_from, compare_grids, NavigationMap

        source = self.path(self.grid)
        other = self.path(self.other_grid, True)
        dest = self.path(self.new_map)
        anchors = Anchors(op.numbers(self.anchors.get(), 4), int(self.rotation.get()))
        radius = int(self.radius.get())
        reviewed = self.reviewed.get()

        def work():
            old = grid_from(other, reviewed=reviewed) if other else None
            doc = build_map(source, dest, anchors=anchors, radius=radius, reviewed=reviewed)
            nav = NavigationMap.load(dest, expected=doc["id"])
            info = {"id": nav.version, "shape": nav.shape}
            if old is not None:
                info["差异"] = compare_grids(nav.layers.binary_grid, old)
            return info

        self.submit("构建并验证地图", work, lambda info: self.show(self.map_text, info))

    def _set_map(self, path, version):
        self.map_dir.set(str(path))
        self.map_id.set(version)
        self.show(self.map_text, "当前地图 · " + (version or "内置"))

    def enable_map(self):
        from wzry_ai.resources.maps import NavigationMap

        path = self.path(self.new_map)
        self.submit(
            "验证版本", lambda: NavigationMap.load(path).version, lambda v: self._set_map(path, v)
        )

    def _audit_panel(self):
        from wzry_ai.learning.human_policy import ACTION_NAMES

        panel = self.tab("数据复核")
        self.audit_dir = self.var("logs/human_demos")
        self.audit_source = self.var("全部")
        self.follow_reviews = self.var()
        self.reviewing_follow = False
        self.action_options = (*ACTION_NAMES, "exclude")
        self.filter_names = {"全部": None, "人工": "human", "规则": "rule", "模型": "model"}
        self.review_action = self.var()
        self.review_note = self.var()
        self.samples = []
        self.entry(panel, "轨迹文件或目录", self.audit_dir, "dir")
        self.entry(panel, "纠错文件", self.reviews, "new.json")
        row = self.buttons(
            panel,
            ("选择文件", lambda: self.browse(self.audit_dir, "file")),
            ("审核", self.audit),
            ("转到训练", self.to_training),
        )
        self.ttk.Combobox(
            row,
            textvariable=self.audit_source,
            values=list(self.filter_names),
            state="readonly",
            width=10,
        ).pack(side="left")
        self.entry(panel, "跟随纠错文件", self.follow_reviews, "new.json")
        self.buttons(
            panel,
            ("审核跟随示范", self.audit_follow),
            ("训练跟随对照", self.train_follow),
            ("复评跟随留出局", self.evaluate_follow),
        )
        self.audit_status = self.var("原始记录只读。选择一行查看局面，纠错或剔除需要说明原因。")
        self.label(panel, variable=self.audit_status, width=960)
        row = self.ttk.Frame(panel)
        row.pack(fill="x", pady=5)
        self.label_box = self.ttk.Combobox(
            row,
            textvariable=self.review_action,
            values=self.action_options,
            state="readonly",
            width=22,
        )
        self.label_box.pack(side="left")
        self.ttk.Label(row, text="   复核原因   ").pack(side="left")
        self.ttk.Entry(row, textvariable=self.review_note).pack(side="left", fill="x", expand=True)
        self.ttk.Button(row, text="保存纠错", command=lambda: self._guard(self.correct)).pack(
            side="left"
        )
        self.ttk.Button(
            row, text="剔除此行", command=lambda: self._guard(lambda: self.correct(True))
        ).pack(side="left")
        box = self.ttk.Frame(panel)
        box.pack(fill="both", expand=True)
        self.sample_list = self.tk.Listbox(box, height=12, width=48, exportselection=False)
        self.sample_list.pack(side="left", fill="both", padx=(0, 6))
        scroll = self.ttk.Scrollbar(box, command=self.sample_list.yview)
        scroll.pack(side="left", fill="y")
        self.sample_list.configure(yscrollcommand=scroll.set)
        self.sample_list.bind("<<ListboxSelect>>", lambda _: self._guard(self.select_sample))
        self.audit_text = self.output(box)

    def audit(self):
        from wzry_ai.learning.samples import audit

        paths = self.paths(self.audit_dir)
        reviews = self.path(self.reviews, True)
        source = self.filter_names[self.audit_source.get()]
        if reviews and not reviews.exists():
            reviews = None

        def display(result):
            self.reviewing_follow = False
            self.label_box.configure(values=self.action_options)
            self.review_action.set("")
            self.samples = result.samples
            self.sample_list.delete(0, "end")
            for s in result.samples:
                self.sample_list.insert(
                    "end",
                    f"{s.episode[:6] or '旧数据'} · {s.frame} · {s.hero} · "
                    f"{s.source} · {s.action} {'✓' if s.corrected else ''}",
                )
            r = result.report
            self.audit_status.set(
                f"{r['episodes']} 局 · {len(self.samples)} 条样本 · {r['frames_without_label']} 帧无标签 · "
                f"{r['corrected']} 条已更正 · 跨分区重复 {r['partition']['cross_partition_duplicates']}"
            )
            self.show(self.audit_text, r)

        self.submit(
            "审核数据",
            lambda: audit(paths, sources={source} if source else None, reviews=reviews),
            display,
        )

    def follow_inputs(self):
        paths = self.paths(self.audit_dir)
        reviews = self.path(self.follow_reviews, True)
        return paths, reviews if reviews and reviews.exists() else None

    def audit_follow(self):
        from wzry_ai.learning.follow_data import audit

        paths, reviews = self.follow_inputs()

        def display(result):
            parts, r = result
            self.reviewing_follow = True
            self.samples = []
            self.label_box.configure(values=())
            self.review_action.set("")
            self.sample_list.delete(0, "end")
            for title, group in (("训练", "train"), ("验证", "dev"), ("留出", "test")):
                for s in parts[group]:
                    self.samples.append(s)
                    self.sample_list.insert(
                        "end",
                        f"{title} · {s.episode[:6]} · {s.frame} · {s.action} {'✓' if s.corrected else ''}",
                    )
            self.audit_status.set(
                f"跟随方向 · {r['episodes']} 局 · {r['samples']} 条 · 已更正 {r['corrected']} · 合成 {r['synthetic']}。"
                "选择一行复核目标。训练仅用于对照。"
            )
            self.show(self.audit_text, {k: v for k, v in r.items() if k != "partition"})

        self.submit("审核跟随方向", lambda: audit(paths, reviews=reviews), display)

    def train_follow(self):
        from wzry_ai.learning.follow_data import train

        paths, reviews = self.follow_inputs()
        dest = self.app._resolve_user_path(self.fresh_name("follow"))

        def display(report):
            self.follow_model.set(str(dest / "model.json"))
            self.audit_status.set(f"跟随对照已生成 · {dest} · 仅比较，不改变动作")
            self.show(self.audit_text, {k: v for k, v in report.items() if k != "partition"})

        self.submit("训练跟随对照", lambda: train(paths, dest, reviews=reviews), display)

    def evaluate_follow(self):
        from wzry_ai.learning.follow_data import evaluate_saved

        paths, reviews = self.follow_inputs()
        model = self.path(self.follow_model)

        def display(result):
            self.audit_status.set(
                f"已复评 {result['test']['samples']} 条留出方向 · 仅比较，不改变动作"
            )
            self.show(self.audit_text, result)

        self.submit(
            "复评跟随留出局",
            lambda: evaluate_saved(paths, model, model.with_name("split.json"), reviews=reviews),
            display,
        )

    def selected(self):
        selected = self.sample_list.curselection()
        if not selected:
            raise ValueError("请先选中样本")
        return self.samples[selected[0]]

    def select_sample(self):
        if not self.sample_list.curselection():
            return
        s = self.selected()
        self.review_action.set(s.action)
        self.review_note.set("")
        if self.reviewing_follow:
            from wzry_ai.learning.follow import FEATURES

            self.label_box.configure(values=(*s.features, "exclude"))
            self.show(
                self.audit_text,
                {
                    **s.summary(),
                    "候选特征": {
                        k: dict(zip(FEATURES, values)) for k, values in s.features.items()
                    },
                },
            )
            return
        self.show(
            self.audit_text,
            {
                "标签": s.action,
                "可选": s.legal,
                "规则": s.baseline,
                "来源": s.source,
                "观测到动作毫秒": round((s.action_at - s.at) * 1000, 2),
                "状态": s.state,
                "样本": s.id,
            },
        )

    def correct(self, exclude=False):
        from wzry_ai.learning.samples import correct

        sample = self.selected()
        name = self.review_action.get()
        if self.reviewing_follow:
            from wzry_ai.learning.follow_data import correct as correct_follow

            if not self.follow_reviews.get().strip():
                self.follow_reviews.set(self.fresh_name("follow-review", ".json"))
            path = self.path(self.follow_reviews)
            reason = self.review_note.get()
            self.submit(
                "保存跟随复核",
                lambda: correct_follow(path, sample, "exclude" if exclude else name, reason),
                lambda _: self.audit_follow(),
            )
            return
        if not self.reviews.get().strip():
            self.reviews.set(self.fresh_name("reviews", ".json"))
        path = self.path(self.reviews)
        reason = self.review_note.get()
        self.submit(
            "保存复核",
            lambda: correct(path, sample, None if exclude or name == "exclude" else name, reason),
            lambda _: self.audit(),
        )

    def to_training(self):
        if self.reviewing_follow:
            raise ValueError("跟随样本请使用“训练跟随对照”")
        items = self.paths(self.audit_dir)
        kinds = {s.source for s in self.samples}
        if len(items) != 1 or len(kinds) != 1 or not kinds <= {"human", "rule"}:
            raise ValueError("请审核单个来源目录，并只筛选人工或规则记录")
        key = "human_demo" if "human" in kinds else "self_decision"
        self.app.training_source_var.set(self.app._training_source_label(key))
        self.app._apply_training_source_defaults(key)
        self.app.training_dataset_var.set(str(items[0]))
        self.app._show_training_tab()

    def add_versions(self):
        page = self.tab("版本")
        self.models = self.var()
        self.eval_path = self.var("logs/human_demos")
        self.comparison = self.var(self.fresh_name("comparison", ".json"))
        self.entry(page, "跟随模型（仅对照）", self.follow_model, "file")
        self.entry(page, "候选文件", self.models, "multiple")
        self.entry(page, "人工留出数据", self.eval_path, "dir")
        self.entry(page, "评估报告输出", self.comparison, "new.json")
        self.entry(page, "版本目录", self.registry, "dir")
        self.entry(page, "申请参与的动作", self.actions)
        self.checks(page, ("下次会话使用版本目录中的候选", self.use_registry))
        self.label(
            page,
            "多候选用英文分号分隔。登记时只选一个。默认仅对照，参与动作需与达标报告完全一致。回退不自动恢复控制。",
            width=940,
        )
        self.buttons(
            page,
            ("使用训练输出", lambda: self.models.set(self.app.training_output_var.get())),
            ("同场比较", self.evaluate),
            ("查看报告", self.inspect),
            ("仅对照登记", lambda: self.change("shadow")),
            ("按报告登记", lambda: self.change("active")),
            ("回退", lambda: self.change("rollback")),
            ("查看历史", lambda: self.change("history")),
        )
        self.version_text = self.output(page, 9)

    def evaluate(self):
        from wzry_ai.learning.candidates import compare_candidates
        from wzry_ai.cli import write_report

        models = self.paths(self.models)
        inputs = self.paths(self.eval_path)
        dest = self.path(self.comparison)
        options = self.training_options()
        thresh = float(self.app.human_policy_confidence_var.get())

        def display(data):
            lines = [
                f"人工保留集 {data['rule']['sample_count']} 条 · 规则宏 F1 {data['rule']['macro_f1']:.3f}"
            ]
            if data["synthetic"]:
                lines.append("含合成数据，仅用于检查流程。")
            for row in data["models"]:
                m = row["comparison"]["effective"]
                lines.append(
                    f"{row['source']} · {row['id'][:12]} · 仲裁后宏 F1 {m['macro_f1']:.3f} · "
                    f"保命遗漏 {m['survival_misses']}/{m['survival_events']} · 误放 {m['false_casts']}"
                )
            self.show(self.version_text, "\n".join(lines) + f"\n逐局明细已写入 {dest}")

        self.submit(
            "比较候选",
            lambda: write_report(dest, compare_candidates(inputs, models, **options, threshold=thresh)),
            display,
        )

    def inspect(self):
        from wzry_ai.learning.candidates import Candidate
        from .gui_launcher import build_training_report_summary

        path = self.paths(self.models)[0]
        self.submit(
            "核对候选",
            lambda: Candidate.open(path).report,
            lambda data: self.show(self.version_text, "\n".join(build_training_report_summary(data))),
        )

    def change(self, op_name):
        from wzry_ai.learning.candidates import Registry

        reg = Registry(self.path(self.registry))
        actions = set(filter(None, (s.strip() for s in self.actions.get().split(","))))
        if op_name == "active" and not actions:
            raise ValueError("请核对报告并填写允许的动作")
        if op_name in {"shadow", "active"}:
            paths = self.paths(self.models)
            if len(paths) != 1:
                raise ValueError("请只选择一个候选版本")

        def work():
            if op_name == "rollback":
                reg.rollback()
            elif op_name != "history":
                reg.select(paths[0], activate=actions if op_name == "active" else ())
            return reg.history()

        def display(history):
            if op_name != "history":
                self.app.human_policy_enabled_var.set(bool(history))
                self.use_registry.set(bool(history))
                if op_name != "active":
                    self.actions.set("")
            self.show(self.version_text, {"当前": history[-1] if history else "规则", "历史": history})

        self.submit("核对策略版本", work, display)
