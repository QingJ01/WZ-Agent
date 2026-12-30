# WZ-Agent 运行架构

[实测与边界](docs/upgrade/IMPLEMENTATION.md) · [配置](docs/CONFIGURATION.md) · [测试](tests/README.md) · [早期规划](docs/UPGRADE_PLAN.md)

## 1. 入口与所有权

`scripts/wz.py` 和 `python -m wzry_ai` 共用 [cli.py](src/wzry_ai/cli.py)。`GUI.py` 和 `gui` 打开 [Tk 控制台](src/wzry_ai/app/gui_launcher.py)。旧实时入口经 `app/orchestration.py` 进入同一个 [run_game_loop](src/wzry_ai/app/game_loop.py)。离线入口没有设备实例。检测、训练、窗口输入均在需要时加载相应依赖。

```mermaid
flowchart TD
  UI[中文控制台或 CLI] --> S[Session 与 GameServices]
  S --> F[选定设备的 scrcpy 或 ADB]
  F --> H[FrameHub 最新只读帧]
  H --> V[Vision 共享感知]
  Movie[录像或图片] --> V
  V --> O[Observation]
  Trace[v3 观测轨迹] --> O
  O --> E[Engine.step]
  E --> U[练习界面与英雄确认]
  U --> C[每局独立上下文]
  C --> T[实体表与事件时间线]
  T --> N[跟随与保护目标 / 导航]
  T --> Skills[英雄规则 / 可选候选]
  N --> A[仲裁]
  Skills --> A
  U --> A
  A --> D[Decision]
  D --> L[轨迹 / 预览 / 差异报告]
  D --> W[会话唯一 Dispatcher]
  W --> G[Gate 逐次授权与范围检查]
  G --> B[ADB / scrcpy / Win32]
  B --> R[Receipt 与后续视觉反馈]
  R --> E
  R --> L
  L --> Data[按局审核 / 训练 / 保留集评估 / 版本库]
```

图中的 Dispatcher 只在实时会话存在，观察和示范的设备操作范围为空。练习界面也只能产生建议。离线文件至多产生新轨迹和本地报告。

## 2. 画面、坐标和时序

- [GameServices](src/wzry_ai/app/services.py) 只绑定显式序列号，维护实际帧源。scrcpy 的解码、控制请求与首帧等待分开。自动回退和重连先撤权，使旧代次回调失效。MuMu 依所选端口确认窗口。不能唯一确定时中止。
- [FrameHub](src/wzry_ai/runtime/frame_hub.py) 复制一次源图并只读发布。每个 Cursor 有独立读进度。单槽只保留最新画面，慢消费者会跳过旧帧。时钟使用单调时间。采集代次、帧号和时间共同约束顺序，退回旧代或时间倒退会被拒绝。
- [Layout](src/wzry_ai/runtime/layout.py) 把视频裁切、旋转与触控坐标连接到 1920×1080 屏幕和 360×380 小地图。原始 getevent、设备触控、视频、归一屏幕、小地图和导航网格各有转换入口。校准版本指纹随轨迹保存，运行中画幅不匹配会停止会话。
- [Session](src/wzry_ai/app/session.py) 持有感知 worker、容量为 1 的处理结果队列、可选采集 worker、命令通道与唯一决策循环。感知、输入、GUI 不各跑一套英雄状态。监督器负责停机、心跳、预算和 join。暂停时清空示范输入，恢复时忽略暂停前帧，不恢复控制。退出先释放触点再关闭采集。
- GUI 与实时子进程用单向命令文件、原子更新的状态文件通信。完整画面和小地图分别按需保留最后一帧。原图与标注共用一个位置。重算、审核等长任务在后台处理，由 Tk 主线程应用结果。

## 3. 感知与局势

[contracts.py](src/wzry_ai/runtime/contracts.py) 定义了 Observation、Detection、Interface、Event、MapCue、Intent、Decision 和 Receipt。Observation 携带每一路的有效性、观测龄和耗时。空检测、未调度、关闭、超时和失败有不同语义。缺失生命值或技能状态保持未知。

[Vision](src/wzry_ai/detection/vision.py) 先归一画面，按 [模型清单](src/wzry_ai/config/model_manifest.py) 启用小地图和血条检测，可单独开启事件。UI 和事件默认按 4 Hz、3 Hz 调度。已在局内时，完整界面扫描间隔至少 1 秒，其间仍按 UI 频率检查阻断界面和结算。实时[事件采样器](src/wzry_ai/detection/event_sampler.py)由监督器管理，待处理帧和完成结果各一槽。切换身份、界面、代次或从暂停恢复后，旧结果失效。事件观测超过 500 毫秒丢弃，保命时限从源帧时刻算起。录像保持同步，实时轨迹则回放实际收到的观测。界面识别仅返回状态、可见控件与分数。图标和局部模板返回形态、就绪、链接、姿态等信号。明世隐链接对象需图标和连接线共同支持。

[跟踪融合](src/wzry_ai/detection/fusion.py) 根据阵营、方向、距离和历史轨迹关联头像与血条。冲突或遮挡时允许匿名实体，避免硬认目标。事件进入开始、持续和结束时间线。无法归属的威胁不单独触发保命动作。事件反应默认关闭。

[地图构建](src/wzry_ai/resources/maps.py) 将网格或多边形转换为版本化的二值图、膨胀层、距离层及导航派生数据。加载时校验版本、尺寸和各层内容。内置图绑定已核验的层，旧文本图不得混装。路径搜索先检查连通性，限制对角穿角。A* 预算耗尽后可用四邻域搜索补全。路径压缩和直接移动都需要检查沿途栅格。

[战场读取器](src/wzry_ai/detection/arena.py) 校验操作员选定的地图指纹与模板，再读取站点、移动标记和 HUD。可选的[本局头像库](src/wzry_ai/detection/portraits.py)根据色环与已确认阵容补检。没有阵容时不猜人。`Observation.cues` 只记录事实，`arena_map` 绑定导航版本。回放读取这些数据，不采纳轨迹中的资源路径。

## 4. 一局如何推进

1. [PracticeFlow](src/wzry_ai/game_manager/practice_flow.py) 对界面观察做防抖、退避、重试和状态前置检查，保留人机入口上下文。支持首选、占用改选、取消匹配、结算与下一局。未知界面、未核对的弹窗和无对局上下文的结算不发送动作。
2. [Engine](src/wzry_ai/battle/engine.py) 只接受按序观测。自身身份连续确认后由 [hero_registry](src/wzry_ai/battle/hero_registry.py) 创建唯一的英雄策略。失去身份时停止相关操作。重连、遮挡和真实换局分别处理，减少把同一场的片段拆进不同训练分区的风险。正常跨局销毁上下文、清空冷却与旧反馈。
3. [Episode](src/wzry_ai/battle/episode.py) 更新实体、事件和战斗状态。[导航](src/wzry_ai/movement/navigation.py) 将跟随位置与保护对象分开评分，加入切换迟滞、失联超时、仅小地图降级和有限脱困。位置不明时不猜方向。撤退和回城会重新评估威胁。
4. [三英雄规则](src/wzry_ai/skills/support_policy_v2.py) 共享每局接口。瑶复用决策脑处理正常、附身和鹿灵。蔡文姬根据覆盖、血量和敌情建议治疗与控制。明世隐处理断链、切换、明确链接下的治疗和自身保命。维护请求要求画面证据。按键含义由 [config/keys.py](src/wzry_ai/config/keys.py) 统一维护。
5. [仲裁](src/wzry_ai/control/arbiter.py) 检查动作格式、阶段、能力、互斥、触点并发和时效。候选只可重排三种已有进攻动作。ADB 单触点路径不并发。局内建议有效期上限 250 毫秒，UI 上限 450 毫秒。
6. [Dispatcher](src/wzry_ai/control/dispatch.py) 再核对英雄、局号、请求顺序、画面、目标及可见控件。[Gate](src/wzry_ai/control/permissions.py) 将权限绑定设备、范围、线程和时限。撤销永久有效，仅能释放已持有的接触。反馈以请求号对齐。发送成功后仍要在后续帧验证，超时为未确认。明世隐换链还需实体 ID 一致。

### 遮挡与恢复

- [状态记忆](src/wzry_ai/battle/memory.py) 对小幅血量波动平滑，用 0.72 秒窗口检测趋势。受伤或近敌可打断回城。近敌立即留存，远敌需两帧匹配。失联后的 6 秒内按每秒 9 个小地图像素扩展威胁范围，影响起读和避险，无法单独中断回城。
- [附身跟踪](src/wzry_ai/detection/attachment.py) 在引擎和发送端各自核对上一时刻的目标、本帧形态、唯一中心血条和幸存头像。只能依据这些证据向可见敌人施放一、二技能，不写入自身血量，不认定宿主选中，也不能据此解除挂起。
- [战场状态](src/wzry_ai/movement/field.py) 根据加载阶段和出生轨迹确认己方基地，或使用标定基地。敌塔未知时默认保留风险，短期通行证据和明确摧毁分开处理。复用避塔路线仍要逐段重验障碍和塔圈。回家路线被敌人封住时，允许先向安全方向拉开距离。己方兵线可作临时掩护，明确遭受塔攻击时优先脱离。短暂身份丢失会打断连续证据，同局同英雄重新确认后仍保留威胁与回城保护。
- [瞄准](src/wzry_ai/control/aim.py) 对队友检查关联置信度、射程与方向间隔，对可见敌人允许向人群拖动，距离不超过 60 个标准屏幕像素则点按。只有经过标定的 scrcpy 才能执行。摇杆租期与按键释放分开调度。回执分别描述执行结果、技能形态和实际对象。
- [挂起和恢复](src/wzry_ai/control/recovery.py) 在短暂误认、检测失败或动作过期时先释放输入。由 Dispatcher 重验原设备、代次、布局、局号、英雄、练习状态及范围，连续三帧重新确认后只处理当前帧。持续感知异常会保持松手并在 30 秒后提示。主动停止、权限撤销、上下文改变或释放失败都禁止自动恢复。

## 5. 回放与学习

- [录像](src/wzry_ai/replay/video.py) 将帧序号与视频时间变成可重复观测。[播放器](src/wzry_ai/replay/player.py) 也可以从 v3 JSONL 直接读取观测。快退会重新构造并重演历史。新策略的建议与原始已发送回执分开保存，防止把另一套动作当成实测。
- [轨迹格式](src/wzry_ai/replay/trace.py) 保存一行会话头和逐帧记录。按代次与帧号对齐比较，分别列出感知字段差异、动作、目标、阶段和拒绝原因。耗时抖动不计入感知内容差异。导出由 [redact.py](src/wzry_ai/replay/redact.py) 用允许字段重新生成，省略原始画面、输入和绝对时钟。
- [采集](src/wzry_ai/learning/capture.py) 使用设备时间校准或目标窗口按键边沿。[样本审核](src/wzry_ai/learning/samples.py) 只匹配操作前的观测，区分人工、规则和模型。训练先分局，再拟合。检查点绑定特征版本、动作索引与报告。[版本库](src/wzry_ai/learning/candidates.py) 按内容归档、比对、回退。详见[学习流程](docs/LEARNING.md)。

- [跟随排序](src/wzry_ai/learning/follow.py) 用人工移动弱标签训练，评估逻辑见 [follow_data.py](src/wzry_ai/learning/follow_data.py)。模型只接收局面副本，结果保存在 `follow_shadow`。不创建或改动任何动作。
- [逐局报告](src/wzry_ai/replay/match_report.py) 用源时钟、健康状态、反馈、原始回执及授权遥测计算覆盖率和结果。轨迹格式仍为 v3。决策版本为 `practice-v5`。严格复算检查版本、配置、地图、技能模型及跟随模型，普通模式仍能读取旧观测。

## 6. 扩展与回归

新增英雄时在 [hero_profiles.py](src/wzry_ai/config/hero_profiles.py) 声明英雄键、名称、排序、策略类名、技能类型、射程、站位和信号条件。在 [support_policy_v2.py](src/wzry_ai/skills/support_policy_v2.py) 实现策略并提供界面模板。注册表、配置、图标条件、选人顺序和入口白名单从描述生成。新手势仍需单独定义识别、校准和发送检查，增加保护、禁止和跨局测试。

新增模型时登记来源、文件哈希、标签摘要和输入约束，补错误角色与禁用路径测试。新增布局或地图版本时补往返与错版测试。所有新环境变量同步 [.env.example](.env.example) 和 [配置表](docs/CONFIGURATION.md)。

`utils/frame_manager.py`、旧技能线程和旧训练函数用于兼容现有导入。新实时主循环只使用上文的会话、每局引擎和写入路径。变更时从主入口追踪真实调用，并执行[分层回归](tests/README.md)。
