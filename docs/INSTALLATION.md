# 安装与运行

所有命令从仓库根目录运行。建议使用 Python 3.12，先选择最小依赖，再按任务增加组件。平台签收状态见[实测记录](upgrade/IMPLEMENTATION.md)。

## 创建环境

macOS 或 Linux

```sh
python3.12 -m venv .venv
source .venv/bin/activate
```

Windows PowerShell

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
```

| 安装命令 | 内容 |
|---|---|
| `python -m pip install -r requirements-base.txt` | JSONL 回放、轨迹审核、地图和图像工具。含 NumPy、OpenCV、Pillow |
| `python -m pip install -r requirements-test.txt` | 基础组件加 pytest，适合无权重回归 |
| `python -m pip install -r requirements-training.txt` | 基础组件加 Torch，离线训练和候选比较 |
| `python -m pip install -r requirements-vision.txt` | 训练组件加 torchvision、Ultralytics，用于本地检测 |
| `python -m pip install -r requirements-android.txt` | Python scrcpy 所需的 adbutils、PyAV 和 setuptools，客户端另装 |
| `python -m pip install -r requirements-windows.txt` | Windows 窗口适配，仅 Windows 选择安装 |
| `python -m pip install -r requirements.txt` | 视觉、训练、Android 支撑包与 Windows 条件依赖 |
| `python -m pip install -r requirements-dev.txt` | 前一项加测试、Ruff 和 Pyright |

旧 OCR 脚本可在独立环境使用 `requirements-ocr.txt`。Tk 随 Python 发行版或由系统另装。用 `python -c "import tkinter"` 检查导入，图形界面还需要可用显示服务。无显示环境可用 CLI。

## 无设备自检

```sh
python scripts/wz.py check --offline
python scripts/wz.py example -o logs/first --trace-only
python scripts/wz.py replay logs/first/practice.jsonl --require-match -o logs/first/run.jsonl
python scripts/wz.py compare logs/first/practice.jsonl logs/first/run.jsonl --strict
python scripts/wz.py gui
```

新建输出文件和生成目录，不覆盖已有轨迹或权重。无需激活虚拟环境时可将 `python` 换成 `.venv/bin/python` 或 `.\.venv\Scripts\python.exe`。已将 `src` 加入 Python 搜索路径的开发者也可用 `python -m wzry_ai`。

## 视觉与录像

完整克隆已包含 `models/best_perfect.pt`、`models/WZRY-health.pt` 和可选事件权重 `models/wzry.pt`。安装 `requirements-vision.txt` 后运行下方预检，确认 `models` 中的 `minimap`、`health`、`events` 分别为 387、3、8 类。事件检测默认关闭，权重缺失时程序不会自动下载。只使用可信来源的文件。若旧工作区已有同名自备文件，请先备份到仓库外再拉取更新。可通过[环境变量](CONFIGURATION.md)替换路径。允许的模型指纹、标签次序和角色定义在 [model_manifest.py](../src/wzry_ai/config/model_manifest.py)。

```sh
python scripts/wz.py check --events -o logs/preflight.json
python scripts/wz.py calibrate --video 2400x1080 --crop 240,0,1920,1080 --touch 2400x1080 --image logs/frame.png --preview logs/markers.png -o logs/mine.json
python scripts/wz.py replay logs/recording.mp4 --events --layout logs/mine.json --preview logs/frames -o logs/observations.jsonl
```

该示例假定左右各 240 像素黑边。实际画面铺满时去掉裁切，依照预览重新标定按钮、摇杆、视野和小地图。录像与布局尺寸必须一致。回放的 `--preview` 请指定新目录或空目录，避免覆盖旧预览。完整帧预览会写出本地原图内容，勿公开。只重算规则时改用上一步的 JSONL。

## 设备观察

1. 自行准备 adb。优先配置 `WZRY_ADB_PATH` 或使用 PATH 中的 `adb`。先在设备侧授权连接，再用 `adb devices -l` 核对唯一序列号。MuMu 还需安装 Windows 组件并明确对应的 ADB 端口。
2. 若只用 ADB 截图，安装视觉组件并选择 `--source adb`。若需要 scrcpy，先装 Android 支撑包，再执行 `python -m pip install --no-deps scrcpy-client==0.4.1`。此处手动拆装是为了与本项目已测试的 PyAV 17.0.1 配合。客户端声明的旧 av 版本与此环境不相符，`pip check` 可能报冲突，升级后须重跑适配测试。保留 `setuptools<81` 供旧组件导入。
3. 默认服务器选择可用的 `scrcpy/scrcpy-server`，否则使用 Python 客户端内置的 v1.24。使用本地 3.x 服务端时配套同版工具并核对版本，必要时指定 `WZRY_SCRCPY_SERVER_VERSION`。仅有桌面版 scrcpy 可执行文件无法代替 Python 客户端。
4. 将命令中的 `SERIAL` 换成刚刚核对的设备。先读设备状态，再启动限时观察。预检和观察均不发送游戏输入。scrcpy 会启动采集服务，若要求完全不连接设备，改用文件回放。

```sh
python scripts/wz.py check --device SERIAL --layout logs/mine.json
python scripts/wz.py live --device SERIAL --source adb --mode observe --duration 30 --layout logs/mine.json -o logs/observe.jsonl
```

`auto` 允许 scrcpy 失败后尝试 ADB，强制指定源时失败会报错。切换源后应核对尺寸和画面方向。执行模式需要单独配置，详见[权限与布局](CONFIGURATION.md)。会话可用 Ctrl+C 或控制台停止，检查同名 `.stats.json` 的发送与未确认释放计数。设备上存在残留触点或操作未确认时先中止并人工核对。

## 兼容入口

`GUI.py` 打开中文控制台，`Master_Auto.py` 和 `scripts/master_auto.py` 保留旧入口并读取进程环境。所有实时入口均需明确指定设备。项目不会自动加载 `.env`。首次使用建议采用带 `--duration` 的新 CLI 或 GUI 观察模式。
