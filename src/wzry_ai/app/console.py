"""Tk composition and worker boundary. No widget is accessed by a worker."""

from __future__ import annotations

from wzry_ai.config.hero_profiles import DEFAULT_HEROES

import json
from pathlib import Path
from queue import Empty, SimpleQueue
import threading
import uuid

from . import operator as op
from .review_panels import ReviewPanels
from .replay_panel import ReplayPanel
from wzry_ai.runtime.layout import Layout


class Console(ReviewPanels, ReplayPanel):
    def __init__(self, app, notebook):
        self.app = app
        self.tk = app.tk
        self.ttk = app.ttk
        self.notebook = notebook
        self.queue = SimpleQueue()
        self.busy = ""
        self.stopping = threading.Event()
        self.screen = None
        self.calibrated = self.var()
        self.map_dir = self.var()
        self.map_id = self.var()
        self.arena = self.var()
        self.follow_model = self.var()
        self.heroes = self.var(DEFAULT_HEROES)
        self.practice = self.flag()
        self.events = self.flag()
        self.icons = self.flag(True)
        self.preview = self.flag()
        self.buy = self.var()
        self.scopes = {k: self.flag(k == "battle") for k in ("ui", "battle", "maintenance", "prepare")}
        self.actions = self.var()
        self.use_registry = self.flag()
        self.registry = self.var("models/policies")
        self.reviews = self.var()
        self.split_path = self.var()
        self.last_status = None
        self.last_image = None
        self._calibration_panel()
        self._live_panel()
        self._replay_panel()
        self._resources_panel()
        self._audit_panel()

    def var(self, default=""):
        return self.tk.StringVar(master=self.app.root, value=default)

    def flag(self, default=False):
        return self.tk.BooleanVar(master=self.app.root, value=default)

    def body(self, shell, *, padding=0):
        """Keep the session stop button visible even on a short display."""
        canvas = self.tk.Canvas(
            shell,
            highlightthickness=0,
            borderwidth=0,
            background=self.ttk.Style().lookup("TFrame", "background") or "#efefef",
        )
        ver = self.ttk.Scrollbar(shell, command=canvas.yview)
        hor = self.ttk.Scrollbar(shell, orient="horizontal", command=canvas.xview)
        shell.rowconfigure(0, weight=1)
        shell.columnconfigure(0, weight=1)
        canvas.grid(row=0, column=0, sticky="nsew")
        canvas.configure(yscrollcommand=ver.set, xscrollcommand=hor.set)
        page = self.ttk.Frame(canvas, padding=padding)
        page.shell = shell
        item = canvas.create_window((0, 0), window=page, anchor="nw")

        def resize(_):
            w, h = canvas.winfo_width(), canvas.winfo_height()
            rw, rh = page.winfo_reqwidth(), page.winfo_reqheight()
            if rh > h:
                ver.grid(row=0, column=1, sticky="ns")
            else:
                ver.grid_remove()
            if rw > w:
                hor.grid(row=1, column=0, sticky="ew")
            else:
                hor.grid_remove()
            canvas.itemconfigure(item, width=max(w, rw), height=max(h, rh))
            canvas.configure(scrollregion=(0, 0, max(w, rw), max(h, rh)))

        canvas.bind("<Configure>", resize)
        page.bind("<Configure>", resize)

        def scroll(event):
            if (
                not shell.winfo_ismapped()
                or not str(event.widget).startswith(str(canvas))
                or event.widget.winfo_class() in {"Listbox", "Text", "TCombobox"}
            ):
                return
            if canvas.yview() != (0.0, 1.0):
                canvas.yview_scroll(-1 if event.num == 4 or event.delta > 0 else 1, "units")

        for name in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
            self.app.root.bind(name, scroll, add="+")
        return page

    def tab(self, title):
        shell = self.ttk.Frame(self.notebook)
        self.notebook.add(shell, text=title)
        return self.body(shell, padding=10)

    def browse(self, variable, kind):
        dialog = self.app.filedialog
        if kind == "dir":
            value = dialog.askdirectory()
        elif kind == "multiple":
            value = ";".join(dialog.askopenfilenames())
        elif kind.startswith("new"):
            value = dialog.asksaveasfilename(defaultextension=kind[3:])
        else:
            value = dialog.askopenfilename()
        if value:
            variable.set(value)

    def entry(self, parent, name, var, kind=None, *, width=30):
        row = self.ttk.Frame(parent)
        row.pack(fill="x", pady=3)
        self.ttk.Label(row, text=name, width=14).pack(side="left")
        self.ttk.Entry(row, textvariable=var, width=width).pack(side="left", fill="x", expand=True)
        if kind:
            self.ttk.Button(row, text="选择", width=5, command=lambda: self.browse(var, kind)).pack(
                side="left", padx=(5, 0)
            )
        return row

    def buttons(self, parent, *pairs):
        row = self.ttk.Frame(parent)
        row.pack(fill="x", pady=4)
        for label, fn in pairs:
            self.ttk.Button(row, text=label, command=lambda f=fn: self._guard(f)).pack(
                side="left", padx=(0, 4)
            )
        return row

    def checks(self, parent, *pairs):
        row = self.ttk.Frame(parent)
        row.pack(fill="x", pady=3)
        for name, flag in pairs:
            self.ttk.Checkbutton(row, text=name, variable=flag).pack(side="left", padx=(0, 9))
        return row

    def label(self, parent, text="", *, variable=None, width=510):
        widget = self.ttk.Label(
            parent, text=text, textvariable=variable, wraplength=width, justify="left"
        )
        widget.pack(fill="x", pady=4)
        return widget

    def side(self, page, title, *, left=True):
        frame = self.ttk.LabelFrame(page, text=title, padding=10)
        frame.pack(
            side="left" if left else "right", fill="both", expand=not left, padx=(0, 10) if left else 0
        )
        return frame

    def output(self, parent, height=10):
        from tkinter.scrolledtext import ScrolledText

        text = ScrolledText(parent, height=height, width=38, wrap="word", state="disabled")
        text.pack(fill="both", expand=True, pady=4)
        return text

    def show(self, text, value):
        if not isinstance(value, str):
            value = json.dumps(value, ensure_ascii=False, indent=2)
        text.configure(state="normal")
        text.delete("1.0", "end")
        text.insert("end", value)
        text.configure(state="disabled")

    def show_image(self, label, img, box=(576, 324)):
        from PIL import Image, ImageTk

        source = Image.fromarray(img[:, :, ::-1])
        source.thumbnail(box, Image.Resampling.LANCZOS)
        label.image = ImageTk.PhotoImage(source)
        label.configure(image=label.image, text="")

    def path(self, var, optional=False):
        value = var.get().strip()
        if not value:
            if optional:
                return None
            raise ValueError("请先选择文件或目录")
        return self.app._resolve_user_path(value)

    def paths(self, var):
        values = [self.app._resolve_user_path(s.strip()) for s in var.get().split(";") if s.strip()]
        if not values:
            raise ValueError("请先选择来源文件或目录")
        return values

    def fresh_name(self, stem, suffix=""):
        return f"logs/console/{stem}-{uuid.uuid4().hex[:10]}{suffix}"

    def _guard(self, fn):
        try:
            return fn()
        except Exception as exc:
            self.app._append_log(f"未完成 · {exc}")
            return None

    def submit(self, name, work, done=None, *, independent=False):
        if not independent:
            if self.busy or self.stopping.is_set():
                self.app._append_log(f"请先等待当前任务完成 · {self.busy}")
                return False
            self.busy = name
        if name != "播放":
            self.app._append_log(f"{name}…")
        results = self.queue

        def work_loop():
            try:
                results.put((name, done, work(), None, independent))
            except Exception as exc:
                results.put((name, done, None, str(exc), independent))

        threading.Thread(target=work_loop, daemon=True, name="ConsoleWorker").start()
        return True

    def poll(self):
        while True:
            try:
                name, done, data, error, independent = self.queue.get_nowait()
            except Empty:
                break
            if not independent:
                self.busy = ""
            if error is not None:
                self.app._append_log(f"{name}未完成 · {error}")
                if name == "播放":
                    self.playing = False
            elif done and not self.stopping.is_set():
                self._guard(lambda: done(data))
            elif name != "播放":
                self.app._append_log(f"{name}完成")
        if self.stopping.is_set():
            return
        if self.playing and not self.busy:
            self._guard(self.next_frame)
        self._guard(self._read_live)

    def shutdown(self):
        self.stopping.set()
        self.playing = False
        self.cancel_replay.set()
        if self.player and not self.busy:
            self.player.close()

    def device_controls(self, parent):
        box = self.ttk.Frame(parent)
        box.grid(row=8, column=0, columnspan=3, sticky="ew", padx=8)
        self.checks(
            box,
            ("界面", self.scopes["ui"]),
            ("战斗", self.scopes["battle"]),
            ("升级与购买", self.scopes["maintenance"]),
            ("设备准备", self.scopes["prepare"]),
        )
        self.checks(
            box, ("已确认人机练习", self.practice), ("事件检测", self.events), ("技能图标", self.icons)
        )
        self.entry(box, "已校准布局", self.calibrated, "file")
        self.entry(box, "选人顺序", self.heroes)
        self.label(box, "默认只观察。控制开关和练习确认仅限本次启动。")

    def session_options(self):
        return dict(
            control_scopes=",".join(k for k, v in self.scopes.items() if v.get()),
            events_enabled=self.events.get(),
            icons_enabled=self.icons.get(),
            layout_path=self.calibrated.get().strip(),
            live_preview=self.preview.get(),
            practice=self.practice.get(),
            heroes=self.heroes.get(),
            map_dir=self.map_dir.get().strip(),
            map_id=self.map_id.get().strip(),
            arena=self.arena.get().strip(),
            follow_model=self.follow_model.get().strip(),
            buy_template=self.buy.get().strip(),
            policy_registry=self.registry.get().strip() if self.use_registry.get() else "",
            policy_actions=self.actions.get().strip() if self.use_registry.get() else "",
        )

    def training_controls(self, page):
        box = self.ttk.Frame(page)
        box.grid(row=5, column=0, columnspan=3, padx=8, sticky="ew")
        self.entry(box, "复核记录（可选）", self.reviews, "file")
        self.entry(box, "冻结拆分（可选）", self.split_path, "file")
        self.label(
            box,
            "同局样本不会跨分区。旧数据只进训练集，合成数据仅可对照。训练完成后请到版本页比较。",
            width=820,
        )

    def training_options(self):
        return {"reviews": self.path(self.reviews, True), "manifest": self.path(self.split_path, True)}

    def _calibration_panel(self):
        self.calibration = self.tab("校准")
        form = self.side(self.calibration, "原始画面 → 1920 × 1080 参考平面")
        self.fields = {}
        for key, name, default in [
            ("video", "画面宽 × 高", "1920x1080"),
            ("touch", "触控宽 × 高", ""),
            ("crop", "裁切 左上宽高", ""),
            ("rotation", "画面顺时针 °", "0"),
            ("raw", "触摸原始宽高", ""),
            ("raw_rotation", "触摸顺时针 °", "0"),
            ("minimap", "小地图 左上宽高", "0,0,360,380"),
            ("view", "视野宽高", "101x57"),
            ("joystick", "摇杆 横纵半径", "288,885,108"),
            ("buttons", "按键覆盖", ""),
            ("state_roi", "状态图区 左上宽高", ""),
            ("aim_radius", "施法拖动半径（0 关闭）", "0"),
            ("tether_dy", "连线垂直偏移", "104"),
        ]:
            self.fields[key] = self.var(default)
            self.entry(form, name, self.fields[key], width=24)
        self.label(
            form, "尺寸留空时使用画面尺寸。坐标以逗号分隔。按键示例 q=1450,933;e=1555,794", width=380
        )
        self.buttons(
            form,
            ("载入布局", self.load_layout),
            ("预览标记", self.draw),
            ("保存并选用", self.save_layout),
        )
        right = self.side(self.calibration, "布局预览 · 截图只在内存中显示", left=False)
        self.buttons(
            right, ("选择本地截图", self.local_screen), ("读取所选设备截图", lambda: self.probe(True))
        )
        self.cal_view = self.label(right, "可离线加载截图核对小地图、按钮和摇杆。")
        self.check_text = self.output(right, 6)

    def values(self):
        return op.make_layout(**{k: v.get().strip() for k, v in self.fields.items()})

    def load_layout(self):
        path = self.app.filedialog.askopenfilename()
        if not path:
            return
        layout = Layout.load(path)
        op.verify_layout(layout)
        for key, var in self.fields.items():
            value = getattr(layout, key)
            if key == "buttons":
                value = ";".join(f"{k}={x},{y}" for k, x, y in value)
            elif isinstance(value, tuple):
                value = ",".join(map(str, value))
            var.set("" if value is None else str(value))
        self.calibrated.set(path)
        self.draw()

    def draw(self):
        layout = self.values()
        self.show(self.check_text, op.verify_layout(layout))
        if self.screen is not None:
            self.show_image(self.cal_view, op.calibration_view(self.screen, layout))

    def save_layout(self):
        layout = self.values()
        name = self.app.filedialog.asksaveasfilename(defaultextension=".json", initialfile="layout.json")
        if name:
            if Path(name).suffix.lower() != ".json":
                raise ValueError("请选择 JSON 文件")
            layout.save(name)
            self.calibrated.set(name)
            self.show(self.check_text, f"已选用 {layout.fingerprint}\n{name}")

    def local_screen(self):
        from wzry_ai.replay.video import frames, IMAGE_SUFFIXES

        path = self.app.filedialog.askopenfilename()
        if path and Path(path).suffix.lower() in IMAGE_SUFFIXES:
            self._screen(next(frames(path)).image)

    def _screen(self, image):
        self.screen = image
        self.fields["video"].set("x".join(map(str, image.shape[1::-1])))
        self.show_image(self.cal_view, image)
        self.draw()

    def probe(self, screenshot=False):
        serial = self.app.serial_var.get().strip()
        adb = self.app.adb_path_var.get().strip()

        def show(data):
            info, frame = data
            self.app._append_log(f"设备已授权 · 系统尺寸 {info['wm_size']} · 无控制输入")
            if frame is not None:
                self._screen(frame)

        self.submit("只读设备预检", lambda: op.adb_probe(serial, adb=adb, screenshot=screenshot), show)

    def model_paths(self):
        return {
            name: self.path(v, True)
            for name, v in (
                ("minimap", self.app.model1_weights_var),
                ("health", self.app.model2_weights_var),
                ("events", self.app.model3_weights_var),
            )
        }

    def check(self):
        paths = self.model_paths()
        events = self.events.get()
        layout = self.path(self.calibrated, True)
        nav = self.path(self.map_dir, True)
        mid = self.map_id.get()
        arena = self.path(self.arena, True)
        follow_model = self.path(self.follow_model, True)

        def show(data):
            self.show(self.check_text, data)
            self.notebook.select(self.calibration.shell)
            for line in data["errors"] + data["warnings"]:
                self.app._append_log(line)
            self.app._append_log(
                f"已检查 {data['labels']} 个类别、{data['states']} 个界面状态 · "
                f"缺失模板 {', '.join(data['interface']['missing']) or '无'}"
            )

        self.submit(
            "检查本地资源",
            lambda: op.preflight(
                events=events,
                layout=layout,
                paths=paths,
                map_dir=nav,
                map_id=mid,
                arena=arena,
                follow_model=follow_model,
            ),
            show,
        )

    def _live_panel(self):
        self.live = self.tab("实时")
        self.checks(self.live, ("下次启动预览完整画面（本地缓存最后一帧，可能包含聊天）", self.preview))
        self.buttons(
            self.live,
            ("原始画面", lambda: self.send("preview_raw")),
            ("标注画面", lambda: self.send("preview_overlay")),
            ("暂停", lambda: self.send("pause")),
            ("继续观察", lambda: self.send("resume")),
            ("撤销控制", lambda: self.send("observe")),
            ("停止会话", self.app.stop_runtime),
        )
        self.live_state = self.var("等待启动。请在设备预检页选择设备和帧源。")
        self.label(self.live, variable=self.live_state, width=900)
        box = self.ttk.Frame(self.live)
        box.pack(fill="both", expand=True)
        self.live_image = self.ttk.Label(box, text="已关闭完整画面预览", anchor="center")
        self.live_image.pack(side="left", padx=(0, 12))
        self.live_text = self.output(box)

    def started(self, config):
        mode = (
            "采集示范"
            if config.human_demo_enabled
            else "授权 " + config.control_scopes
            if config.ai_control_enabled
            else "只观察"
        )
        self.live_state.set(mode + " · 等待首帧")
        self.live_image.configure(
            image="", text="等待画面" if config.live_preview else "已关闭完整画面预览"
        )
        self.live_image.image = None
        self.show(self.live_text, "")
        self.last_status = self.last_image = None
        self.notebook.select(self.live.shell)

    def send(self, cmd):
        if cmd.startswith("preview_") and not getattr(self.app.controller, "preview", None):
            raise ValueError("请在启动会话前勾选完整画面预览")
        if not self.app.controller.send(cmd):
            raise ValueError("当前没有运行中的会话")
        self.live_state.set(
            {
                "pause": "已请求暂停并释放",
                "resume": "已请求继续",
                "observe": "已请求永久撤销本次控制",
                "preview_raw": "已请求显示原始画面",
                "preview_overlay": "已请求显示标注画面",
            }[cmd]
        )

    def _read_live(self):
        c = self.app.controller
        if not c.is_running:
            if self.last_status is not None:
                self.live_state.set("会话已结束，以下为最后一帧")
                self.last_status = None
            return
        try:
            if c.status.is_file() and c.status.stat().st_mtime_ns != self.last_status:
                self.last_status = c.status.stat().st_mtime_ns
                data = op.json_file(c.status)
                reason = data.get("blocked") or next(
                    (r["reason"] for r in data.get("receipts", []) if r["outcome"] != "sent"), ""
                )
                reason = reason or next((v for _, v in data.get("rejected", [])), "")
                reason = reason or data.get("candidate", {}).get("rejected", "")
                mode = {"observe": "观察", "demo": "采集示范", "execute": "执行"}.get(
                    data.get("mode"), "观察"
                )
                control = data.get("control", {})
                if control.get("suspended"):
                    mode = f"已松手，恢复确认 {control['confirmations']}/3"
                    if control.get("attention"):
                        mode += " · 已等待 30 秒，请检查画面"
                    reason = control["cause"]
                if data["revoked"]:
                    mode = "控制已撤销"
                    reason = reason or "revoked"
                shadow = data.get("follow_shadow") or {}
                if shadow.get("candidate"):
                    mode += f" · 跟随对照 {shadow['candidate']}（规则 {shadow['rule']}）"
                self.live_state.set(
                    f"{mode} · 局 {data.get('episode', 0)} · 帧 {data['frame']} · "
                    f"{data.get('age_ms', '?')} ms · 跳帧 {data.get('skipped', 0)} · "
                    f"{data['source']} · {data['stage']} · {data['hero']} · {reason} {op.explain(reason)}"
                )
                self.show(self.live_text, data)
            if c.preview and c.preview.is_file() and c.preview.stat().st_mtime_ns != self.last_image:
                self.last_image = c.preview.stat().st_mtime_ns
                from wzry_ai.replay.video import frames

                self.show_image(self.live_image, next(frames(c.preview)).image, (620, 349))
        except (ValueError, OSError):
            self.last_status = self.last_image = None
