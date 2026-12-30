# 配置与权限

[可复制的变量清单](../.env.example)采用关闭控制、录制、事件、预览和学习的配置。程序读取进程环境，不自动加载 `.env`。请在进程启动前设置，模型路径等配置在导入模块时解析。表中是建议值，明确标注旧入口差异。

- macOS / Linux 可用 `export WZRY_MODEL1_WEIGHTS="models/best_perfect.pt"`。
- PowerShell 可用 `$env:WZRY_MODEL1_WEIGHTS = "models/best_perfect.pt"`。
- `scripts/wz.py live` 显式构造模式、设备、范围、帧源、英雄、事件、布局、地图、战场标定和跟随对照参数，请通过相应命令行选项传入。GUI 为子进程按本次表单重建这些值，操作权限、练习确认与录制需独立核对。

## 怎样决定是否允许操作

| 模式 | 设备与数据 | 自动操作 |
|---|---|---|
| observe | 仅指定设备的画面，记录按需开启 | 禁止 |
| demo | 画面加人工输入，自动生成示范轨迹 | 禁止 |
| replay | 本地文件与虚拟时钟，不连接设备 | 禁止 |
| execute | 明确设备、经校准的布局和非空范围 | 每个请求必须通过阶段、身份、时效、合法性和低层授权检查 |

`ui` 允许经确认的练习界面交互。`battle` 允许移动与施法。`maintenance` 单独允许局内升级和购买。`prepare` 允许唤醒、请求关闭锁屏与开启充电常亮，可能改变设备设置，首次观察和常规练习无需勾选。仅对自行管理的设备按需使用。启用后请核对设备原有常亮设置。

局内操作还需人机练习上下文。不要对未知画面手工确认。暂停、断流重连、回退或撤权后只允许释放已经持有的触点。重新授权需停止并重新启动会话。文件回放不请求设备权限。采集通道的建立和游戏按键发送分别计量。

临时故障由当前会话单独处理。单帧误认、过期和关键感知通道失败会松手并挂起。恢复要逐帧重验原权限，连续三帧正常后只发送最新请求。连续三次故障或等待超过 2.5 秒会撤销权限。旧动作和旧触点不重放。仅漏掉自身头像时当帧禁止动作，长时间缺失需重新确认。参见[排错指南](TROUBLESHOOTING.md)。

## 布局如何填写

先对原始画面用 `crop` 指定左、上、宽、高，再顺时针旋转 0、90、180 或 270 度，缩放到 1920×1080。小地图框、状态图区、按键中心和摇杆都用该参考平面坐标。小地图内部坐标独立归一到 360×380。`view` 表示视野在小地图中的宽高。`raw`、`raw_rotation` 用于原始触摸与显示坐标的换算。`tether_dy` 是明世隐连线相对血条中心的纵向偏移。

```sh
python scripts/wz.py calibrate --video 1280x720 --touch 1920x1080 --raw 1080x1920 --raw-rotation 90 --buttons "q=1450,933;e=1555,794" --joystick 288,885,108 -o logs/landscape.json
```

以实际截图和触摸范围为准。校准会验证边界、摇杆和点击点往返，几何正确仍需人工预览确认按钮位置。横竖屏、黑边、系统缩放或游戏布局变化时重新保存。可选局部模板需为特征清晰、边长 12 到 150 像素的图像。

### 定向施法和局面识别

布局字段 `aim_radius` 默认 0，旧布局保持原有指纹。按 1920×1080 参考平面实测技能轮盘半径后，使用校准参数 `--aim-radius` 写入 24–128 的整数。Q、E、R 三个圆都要在屏幕内。只允许 scrcpy 执行定向拖动。ADB 和窗口按键只支持无歧义点按。设备布局不确定时保持 0。

`check` 接受 `--arena` 和 `--follow-model`，可同时加 `--offline` 验证本地配置。文件回放和实时 CLI 使用显式参数。结构化轨迹直接重用当时的观测，不能再传 `--arena`。见[战场标定](RESOURCES.md)和[跟随排序](LEARNING.md)。

## 设备与会话

| 环境变量 | 示例值 | 含义 |
|---|---|---|
| `WZRY_RUN_MODE` | `observe` | 默认观察。实时可选 observe、demo、execute。replay 走文件回放命令 |
| `WZRY_AI_CONTROL_ENABLED` | `0` | 0 是执行禁用开关。未设置此项时仍需 execute、设备和授权范围。单独设 1 不会启动控制 |
| `WZRY_CONTROL_SCOPES` | 留空 | 执行请求的范围，逗号分隔 ui、battle、maintenance、prepare。其余模式必须为空 |
| `WZRY_PRACTICE_CONFIRMED` | `0` | 仅本次已在受控人机练习中时确认，也可由观察到人机菜单建立上下文 |
| `WZRY_HEROES` | `yao,caiwenji,mingshiyin` | 首选和替补顺序。实际英雄需经连续画面确认 |
| `WZRY_DEVICE_MODE` | `auto` | auto 将本地回环 TCP 序列号视作 MuMu。非 MuMu 的转发设备请选 android。模拟器可显式选 mumu |
| `WZRY_ADB_PATH` | 留空 | adb 可执行文件，留空时使用解析器。路径含空格请在 shell 赋值时引用 |
| `WZRY_ADB_DEVICE` | 留空 | 必填单台已授权设备的序列号或本地端口地址，回放留空 |
| `WZRY_FRAME_SOURCE` | `auto` | 新 CLI、GUI 默认 auto，首选 scrcpy，失败允许转 adb。旧入口未设置时强制 scrcpy |
| `WZRY_INPUT_MODE` | `auto` | Android 随帧源或强制 adb、scrcpy。MuMu 使用选定窗口与 ADB 界面点击 |
| `WZRY_ADB_SCREENSHOT_FPS` | `8` | ADB 截图采集频率上限，单位帧每秒 |
| `WZRY_SCRCPY_FIRST_FRAME_TIMEOUT` | `10.0` | 等待首帧的秒数，限制为 1 至 30 |
| `WZRY_SCRCPY_SERVER_MODE` | `auto` | auto 优先本地服务端。bundled 固定内置。local 必须提供本地服务端 |
| `WZRY_SCRCPY_SERVER_VERSION` | 留空 | 本地服务端版本覆盖，应与实际 scrcpy-server 相同 |

## 布局与输入

| 环境变量 | 示例值 | 含义 |
|---|---|---|
| `WZRY_LAYOUT` | 留空 | 校准后的 JSON 布局。实时执行必填，优先于旧式尺寸变量 |
| `WZRY_TOUCH_SIZE` | 留空 | 无布局时的触控尺寸，格式 宽x高，默认按所选设备取值 |
| `WZRY_TOUCH_RAW_SIZE` | 留空 | 无布局时的 getevent 原始坐标范围，按宽x高填写 |
| `WZRY_TOUCH_RAW_TRANSFORM` | `identity` | 旧输入映射支持 identity、rotate_cw、rotate_ccw、flip_180。新布局单独配置 raw_rotation |
| `WZRY_SCRCPY_TOUCH_SIZE` | 留空 | 旧控制器的屏幕尺寸覆盖。新会话按已校准视频尺寸发触控 |
| `WZRY_SCRCPY_MOVE_HEARTBEAT_MS` | `80` | 兼容控制器移动心跳间隔，毫秒。新会话由仲裁器管理续期与释放 |
| `WZRY_SCRCPY_MOVE_TOUCH_ID` | `1` | 移动触点编号，须与点击触点不同 |
| `WZRY_SCRCPY_TAP_TOUCH_ID` | `2` | 点击触点编号 |
| `WZRY_ADB_MOVE_MODE` | `motion` | motion 用按下、移动、释放。swipe 改为有限时长滑动 |
| `WZRY_ADB_MOVE_SWIPE_MS` | `650` | 旧 ADB 控制器滑动时长。新会话限制每次滑动为 100 毫秒 |
| `WZRY_AUTO_LEVEL_KEYS` | 留空 | 升级优先级，可用 3,1,2。仍需可见加点提示和 maintenance 权限 |

## 视觉与导航

| 环境变量 | 示例值 | 含义 |
|---|---|---|
| `WZRY_MODEL1_WEIGHTS` | `models/best_perfect.pt` | 小地图模型，387 类 |
| `WZRY_MODEL2_WEIGHTS` | `models/WZRY-health.pt` | 血条模型，3 类 |
| `WZRY_MODEL3_WEIGHTS` | `models/wzry.pt` | 事件模型，8 类，关闭事件时无需提供 |
| `WZRY_EVENTS_ENABLED` | `0` | 加载事件模型并输出事件。新 CLI 以 --events 为准 |
| `WZRY_EVENT_REACTIONS` | `0` | 允许规则利用已确认归属的事件，GUI 启动固定关闭 |
| `WZRY_EVENT_HZ` | `3` | 事件检测频率上限，Hz。实时后台采样，结果超过 500 毫秒失效 |
| `WZRY_UI_HZ` | `4` | 界面检测频率，Hz |
| `WZRY_ICONS_ENABLED` | `1` | 读取技能和状态图标，关闭后相应观测保持未知 |
| `WZRY_BUY_TEMPLATE` | 留空 | 购买提示局部图，缺失时不据此请求购买 |
| `WZRY_ATTACK_STANCE_TEMPLATE` | 留空 | 明世隐攻击姿态模板 |
| `WZRY_DEFENSE_STANCE_TEMPLATE` | 留空 | 明世隐防御姿态模板 |
| `WZRY_RECALL_TEMPLATE` | 留空 | 回城中提示的局部模板 |
| `WZRY_MAP_DIR` | 留空 | 包含清单与全套派生层的地图目录。默认使用仓库内置地图 |
| `WZRY_FOLLOW_MODEL` | 留空 | 仅旁路比较的 follow-v3 排序模型 JSON。清空后恢复纯规则，不能用于接管 |
| `WZRY_ARENA` | 留空 | 可选战场标定 JSON，地图指纹须一致。模板相对于配置文件目录，轨迹不加载本地文件 |
| `WZRY_MAP_ID` | 留空 | 钉住预期地图版本 ID，和实际层校验结果不一致时拒绝使用 |

## 记录与本地预览

| 环境变量 | 示例值 | 含义 |
|---|---|---|
| `WZRY_DECISION_RECORDING` | `0` | 记录实时决策。live 指定 -o 时也写轨迹 |
| `WZRY_DECISION_RECORD_DIR` | `logs/decision_records` | 未显式指定轨迹时的决策记录目录 |
| `WZRY_HUMAN_DEMO_ENABLED` | `0` | 旧入口启用示范，和 execute 互斥。新 CLI 使用 --mode demo |
| `WZRY_HUMAN_DEMO_SOURCE` | `auto` | auto、adb_touch、windows_keyboard。键盘仅采集目标前台窗口的映射按键 |
| `WZRY_HUMAN_DEMO_DIR` | `logs/human_demos` | 未指定 -o 的人工示范保存目录 |
| `WZRY_DEBUG_WINDOWS` | `0` | 显示 OpenCV 调试窗口，需要图形环境 |
| `WZRY_GUI_MINIMAP_PREVIEW` | `0` | 启用小地图最后一帧预览文件，默认关闭 |
| `WZRY_GUI_MINIMAP_PATH` | 留空 | 小地图预览缓存路径，仅限本地 |
| `WZRY_LIVE_PREVIEW` | 留空 | 完整画面最后一帧缓存文件。留空不写。可能含账号或聊天内容 |
| `WZRY_SESSION_COMMANDS` | 留空 | GUI 为子进程分配的命令文件，普通使用留空 |
| `WZRY_SESSION_STATUS` | 留空 | GUI 读取的会话状态文件，普通使用留空 |

## 策略与版本

| 环境变量 | 示例值 | 含义 |
|---|---|---|
| `WZRY_HUMAN_POLICY_ENABLED` | `0` | 显式加载瑶的候选模型。默认仅规则 |
| `WZRY_HUMAN_POLICY_PATH` | `models/human_policy.pt` | 候选权重路径，需要同名 _report.json。未选版本库时使用 |
| `WZRY_HUMAN_POLICY_CONFIDENCE` | `0.80` | 运行时最低置信度，须满足评估阈值约束 |
| `WZRY_POLICY_REGISTRY` | 留空 | 候选版本库目录，设置后优先于直接路径 |
| `WZRY_POLICY_ACTIONS` | 留空 | 默认留空，仅旁路。申请重排仅能使用已评估和授权的进攻动作集合 |

旧训练命令、数据格式及版本约束见[学习流程](LEARNING.md)。保留业务日志与原始轨迹在本机，对外排错优先使用 `export` 导出的白名单片段。
