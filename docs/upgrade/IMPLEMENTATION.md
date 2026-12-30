# M0–M4 实现与验收

> 本页记录 M0–M4 交付时的行为和基准。后续 17 项改动、适用条件和复跑结果见 [P0–P2](P0-P2.md)。

在基线 `ea0711fe16cfa6dd03553483882a02e41c6bafcc` 上完成 [PR01–PR18](DELIVERY.md) 对应的本地实现。编号沿用任务清单，没有创建远端 PR。下面区分代码、离线测试、模拟设备和真实视觉权重。Windows、MuMu、Android 实机、远端 CI、发布包与 M5 的长时间运行签收仍待验证。

[快速开始](../../README.md) · [运行架构](../../ARCHITECTURE.md) · [控制台](../GUI.md) · [资源与地图](../RESOURCES.md) · [学习与回退](../LEARNING.md) · [资料评审](REFERENCE_AUDIT.md)

## 1. 验收概览

本地检查日期为 2026-12-29。平台为 macOS 27.3.1 arm64，Python 3.12.14，NumPy 1.26.4，OpenCV 4.11.0.86，Pillow 13.0.0，Torch 2.10.0，torchvision 0.25.0，Ultralytics 8.4.26，PyAV 17.0.1，adbutils 0.14.1，scrcpy-client 0.4.1，setuptools 80.10.2，pytest 9.2.0。scrcpy 客户端按[安装说明](../INSTALLATION.md)单独安装，仍需设备端验证。

| 检查 | 本机结果 | 覆盖边界 |
|---|---|---|
| 完整回归 | 498 通过，2 跳过，0 失败 | 包含隐藏 Tk 控制台、Torch 训练和模拟输入。跳过本地 scrcpy 工具目录与 Windows adb.exe 要求 |
| 干净快照 | 481 通过，14 跳过，0 失败 | 只复制版本控制文件与待加入的源码、文档、配置、测试，使用 requirements-test.txt，无权重。可选训练、scrcpy 和二进制依赖按情况跳过 |
| 无权重命令行 | 生成 167 帧，重算 167 帧，感知差异、决策差异、设备写入均为 0 | 在干净快照按离线 CI 的顺序执行预检、`example --trace-only`、`replay --require-match`、`compare --strict` 和 pytest。仅本机预演 |
| 固定场景 | 30/30 通过 | 30 项为受控输入的逻辑场景，未收集对应的 30 段实机录像 |
| GUI 和学习定向回归 | 86/86 通过 | 贡献指南的五个测试文件，另有完整隐藏窗口流程 |
| 编译和静态检查 | 编译、Ruff F/E9 和 git diff --check 通过 | 编译主包、脚本、测试及两个根入口。对本次变更的 Python 文件检查 Ruff F、E9 |
| 资源预检 | 387 个有序类别、28 个界面状态、42 份模板，3 个专用模板缺失 | ban_pick、health_cooldown、ranking_hero_select 均不自动操作。事件模型可单独关闭 |
| 离线示例 | 167 帧连续三局，三次重算的感知和决策差异均为 0 | 仅合成观测，零设备写入 |
| 视觉重放 | 1 张参考截图与 30 帧混合视频，视频轨迹三次重算差异均为 0 | 真权重与本地图像，非连续实战 |
| 导航 | 4 套图 × 24 条同锚点路线，96 条可达，296 个路段穿障碍数为 0 | 对膨胀后栅格做几何检查，不证明游戏内地图配准正确 |
| 学习 | 20 个合成对局可审核、纠错、训练、同场比较和连续回退 | 保留纯规则。两份演示模型均拒绝激活 |

## 2. 逐项交付

| 任务 | 核心实现 | 验证重点 |
|---|---|---|
| PR01 统一控制权限 | [RunOptions 与 Gate](../../src/wzry_ai/control/permissions.py)、[设备出口](../../src/wzry_ai/utils/keyboard_controller.py)、[兼容 ADB](../../src/wzry_ai/device/ADBTool.py) | [权限回归](../../tests/test_control_permissions.py)覆盖默认关闭、错设备、跨线程、撤销、低层命令形状、锁等待和维护。scrcpy 关闭控制时仍可传输视频 |
| PR02 统一训练特征 | [human_policy](../../src/wzry_ai/learning/human_policy.py) 的 42 维 v2，v1 枚举独立 | [逐元素一致性](../../tests/test_feature_parity.py)覆盖容器、目标、血量、附身、回城和非法维度 |
| PR03 模型与依赖 | [模型清单](../../src/wzry_ai/config/model_manifest.py)、[离线 CI 定义](../../.github/workflows/offline.yml)、[分组依赖](../INSTALLATION.md) | [模型用例](../../tests/test_model_manifest.py)拒绝旧 369 类、通用 80 类、错角色、缺文件和错序，禁用事件时无需相应文件 |
| PR04 单帧源 | [FrameHub](../../src/wzry_ai/runtime/frame_hub.py)、[GameServices](../../src/wzry_ai/app/services.py) | [单槽与订阅](../../tests/test_session_runtime.py)验证独立游标、原图只读、非有限时钟、代次与错设备 |
| PR05 生命周期 | [会话](../../src/wzry_ai/app/session.py)、[线程监督器](../../src/wzry_ai/utils/thread_supervisor.py) | [故障注入](../../tests/test_live_session.py)验证退出、卡死、重连预算、旧结果丢弃、暂停及释放 |
| PR06 两级回放 | [播放器](../../src/wzry_ai/replay/player.py)、[v3 轨迹](../../src/wzry_ai/replay/trace.py)、[合成样例](../../src/wzry_ai/replay/example.py) | [双路径](../../tests/test_dual_replay.py)验证单步、定位、叠加、资源匹配、历史回执与重算建议分离 |
| PR07 平台与布局 | [Layout](../../src/wzry_ai/runtime/layout.py)、[scrcpy 接口](../../src/wzry_ai/device/ScrcpyTool.py)、[窗口管理](../../src/wzry_ai/device/emulator_manager.py) | [几何和源切换](../../tests/test_session_runtime.py)、[窗口去重](../../tests/test_services.py)。Windows 代码在本机通过模拟对象验证 |
| PR08 头像与数据集 | [身份表](../../src/wzry_ai/resources/catalog.py)、[按来源合成](../../src/wzry_ai/resources/dataset.py)、[检测评估](../../src/wzry_ai/resources/benchmark.py) | [资源回归](../../tests/test_resource_pipeline.py)验证 129 个英雄键、三阵营、别名、冲突隔离、复核指纹、跨分区重复与固定种子 |
| PR09 地图 | [版本化构建](../../src/wzry_ai/resources/maps.py)、[寻路](../../src/wzry_ai/detection/pathfinding_optimized.py) | [固定路线](../../tests/fixtures/route_cases.json)验证地图混用拒绝、连通性、预算耗尽补搜和独立碰撞检查 |
| PR10 跟踪与融合 | [Tracker](../../src/wzry_ai/detection/fusion.py) 联合阵营、方向、距离与历史 | [跟踪用例](../../tests/test_observation_fusion.py)覆盖交叉、匿名、遮挡、去重、失血、身份冲突和乱序，真实误关联率待标注 |
| PR11 事件与图标 | [Vision](../../src/wzry_ai/detection/vision.py)、事件时间线、血量解析 | [视觉回归](../../tests/test_vision_session.py)覆盖可选检测、失败降级、血条与法力条、图标及局部模板。持续事件不重复触发 |
| PR12 局外与英雄上下文 | [只读界面](../../src/wzry_ai/game_manager/interface.py)、[练习流程](../../src/wzry_ai/game_manager/practice_flow.py)、[英雄工厂](../../src/wzry_ai/battle/hero_registry.py) | [流程测试](../../tests/test_practice_flow.py)覆盖首选、替补、超时、取消、弹窗和结算。局内英雄需再次核对 |
| PR13 目标与导航 | [Targets 与 Navigator](../../src/wzry_ai/movement/navigation.py)、[每局上下文](../../src/wzry_ai/battle/episode.py) | [场景测试](../../tests/test_practice_cases.py)覆盖目标迟滞、血条重现、失联、有限重规划和停止 |
| PR14 瑶与仲裁 | [决策引擎](../../src/wzry_ai/battle/engine.py)、[仲裁与反馈](../../src/wzry_ai/control/arbiter.py)、[单写入出口](../../src/wzry_ai/control/dispatch.py) | [写入测试](../../tests/test_action_writer.py)覆盖时效、互斥、单触点降级、释放与未确认。按下技能不能单独证明生效 |
| PR15 三英雄规则 | [英雄策略接口与实现](../../src/wzry_ai/skills/support_policy_v2.py) | [三英雄测试](../../tests/test_episode_engine.py)、[边界测试](../../tests/test_runtime_safeguards.py)覆盖治疗、链接、实际对象核对、低血量、跨局清理和禁止动作 |
| PR16 数据采集与复核 | [人工输入](../../src/wzry_ai/learning/capture.py)、[审核与拆分](../../src/wzry_ai/learning/samples.py)、[脱敏](../../src/wzry_ai/replay/redact.py) | [时间线](../../tests/test_learning_timeline.py)验证先前观测、时钟、来源、窗口焦点、无重复松键、纠错和分区 |
| PR17 评估与版本 | [训练](../../src/wzry_ai/learning/trainer.py)、[指标](../../src/wzry_ai/learning/metrics.py)、[版本库](../../src/wzry_ai/learning/candidates.py) | [候选测试](../../tests/test_policy_candidates.py)验证损坏、报告一致性、未达标旁路、合法动作、保命和回退 |
| PR18 中文控制台 | [GUI](../../src/wzry_ai/app/gui_launcher.py)、[控制台](../../src/wzry_ai/app/console.py)、[回放页](../../src/wzry_ai/app/replay_panel.py)、[审核页](../../src/wzry_ai/app/review_panels.py)、[CLI](../../src/wzry_ai/cli.py) | [隐藏 Tk 验收](../../tests/test_console_flow.py)实际创建十页，模拟设备截图预检、校准、四帧本地录像与注入式检测器、示例、按局查找、头像审核、轨迹导出、纠错、训练、比较、登记和回退 |

## 3. 固定回归场景

运行 `python -m pytest -q -m practice`。每个编号对应一个带 `practice` 标记的可执行断言组，命令 `python -m pytest -q -k test_force_stop` 可单独重现停止场景。

| 编号 | 检查内容 | 对应测试 |
|---|---|---|
| S1 | 只观察，无任何写入 | [`test_observation_input_counts`](../../tests/test_practice_cases.py) |
| S2 | 指定设备与错选保护 | [`test_selected_device_isolation`](../../tests/test_practice_cases.py) |
| S3 | 断流只重试一次 | [`test_stream_reconnect_budget`](../../tests/test_live_session.py) |
| S4 | 人工终止立即松手 | [`test_force_stop`](../../tests/test_practice_cases.py) |
| S5 | 重连后丢弃旧回调 | [`test_fallback_drops_old_callbacks_and_control`](../../tests/test_session_runtime.py) |
| U1 | 人机菜单及首选确认 | [`test_catalog_and_successful_flow`](../../tests/test_practice_flow.py) |
| U2 | 首选被占后选替补 | [`test_alternate_pick_and_preconditions`](../../tests/test_practice_flow.py) |
| U3 | 取消匹配与重试上限 | [`test_timeout_retry_budget_and_cancel`](../../tests/test_practice_flow.py) |
| U4 | 未知弹窗时停止 | [`test_unknown_dialog`](../../tests/test_practice_cases.py) |
| U5 | 三局连续选人和结算 | [`test_three_games_and_settlement`](../../tests/test_practice_cases.py) |
| P1 | 双目标交叉时消歧 | [`test_crossing_and_ambiguous`](../../tests/test_observation_fusion.py) |
| P2 | 头像遮挡及离屏 | [`test_occlusion_invalid_measurement_and_order`](../../tests/test_observation_fusion.py) |
| P3 | 空血条与法力条 | [`test_bar_unknown_empty_mana_and_eighteen_pixel_red`](../../tests/test_vision_session.py) |
| P4 | 连续十帧塔攻击只记一次 | [`test_event_edges_and_ownership`](../../tests/test_observation_fusion.py) |
| P5 | 裁切和旋转坐标往返 | [`test_round_trip_edges`](../../tests/test_practice_cases.py) |
| P6 | 混用地图版本拒绝加载 | [`test_map_rebuild_and_revision`](../../tests/test_resource_pipeline.py) |
| N1 | 仅小地图跟随与丢失 | [`test_navigation_loss_and_maps_only`](../../tests/test_episode_engine.py) |
| N2 | 血条重现后保持身份 | [`test_reacquire_health`](../../tests/test_practice_cases.py) |
| N3 | 优先目标切换与迟滞 | [`test_switch_priority`](../../tests/test_practice_cases.py) |
| N4 | 窄路受阻有限脱困 | [`test_stuck_corridor`](../../tests/test_practice_cases.py) |
| N5 | 敌人出现取消回城 | [`test_retreat_and_safe_recall_interrupted`](../../tests/test_episode_engine.py) |
| Y1 | 瑶附身请求和反馈 | [`test_feedback_only_on_later_visual_evidence`](../../tests/test_episode_engine.py) |
| Y2 | 附身保护与鹿灵解控 | [`test_yao_attached_and_deer`](../../tests/test_episode_engine.py) |
| Y3 | 不确定目标禁止附身 | [`test_priority_hysteresis_and_separate_protection`](../../tests/test_episode_engine.py) |
| C1 | 蔡文姬治疗和控制 | [`test_cai_healing_and_control`](../../tests/test_episode_engine.py) |
| C2 | 蔡文姬紧急保命 | [`test_cai_emergency`](../../tests/test_practice_cases.py) |
| C3 | 满血、远程和重复队友 | [`test_cai_forbidden`](../../tests/test_practice_cases.py) |
| M1 | 明世隐断链重连 | [`test_ming_link_selection_damage_and_disconnection`](../../tests/test_episode_engine.py) |
| M2 | 明确链接才治疗 | [`test_observed_link_association_drives_only_one_teammate`](../../tests/test_runtime_safeguards.py) |
| M3 | 自身残血或队友死亡禁用大招 | [`test_ming_forbidden`](../../tests/test_practice_cases.py) |


## 4. 本地权重与数据证据

### 模型身份

预检与运行时均使用 [model_manifest.py](../../src/wzry_ai/config/model_manifest.py)。[models/](../../models/) 随仓库提供默认小地图、血条和事件三份权重。下表的 `last.pt` 仅用于本地对照，不随仓库分发。

| 角色 | 类别 | SHA-256 |
|---|---:|---|
| 默认小地图 best_perfect.pt | 387 | `39c70091502b6dd6c46cc2683edb09c417219a429329f31df7ace44195807a7a` |
| 小地图对照 last.pt | 387 | `8f43ed73b8375fad8ba73e68bac2db83f5a1e005c145d4f19d7b998476518416` |
| 血条 WZRY-health.pt | 3 | `f8e198d80f2e6c6bf49b0276cd1ac73e37afd607f720e1e588911a8a1c224a74` |
| 可选事件 wzry.pt | 8 | `648523a2cafdb1539defb276623f8d14ff3b26540882ce7b087f899dd8095d3d` |

A02、A05、A07 的命名素材覆盖 129 个英雄及变体，三阵营相同槽位一致。旧数字头像中 109 份同图同名候选等待复核，10 份命名冲突、4 份未找到同图，另有 2 份未知条目。未通过复核的数字条目不自动归类。瑶与曜分别为 `yao` 和 `dongfangyao`，周瑜统一输出权重内的 `zhouyv`，旧 `zhouyu` 仍能解析。三阵营反查均输出正式中文名，兼容“曜”“赢政”“玄策”等别名。

### 同一批 200 张合成小地图

使用固定种子 2026、384×384 画布，覆盖全部 387 个类别，标注框共 978 个。清单指纹为 `b2b57de52f4808d655db524f5e64aa36a3f02eb2e28bced988c8cba5df096430`。只有两个独立背景，全部留在 train。匹配按框 IoU ≥ 0.50 先定位，再核对英雄和阵营。精确率为正确分类框数除以预测数，召回率为正确分类框数除以标注数。误认英雄也会降低召回率。中心误差仅取成功匹配的框。

| 权重 | 置信度 | 预测 | 匹配 | 全对 | 错英雄 | 阵营错误 | 漏框 | 额外框 | 精确率 | 召回率 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 默认 | 0.80 | 633 | 630 | 591 | 39 | 0 | 348 | 3 | 93.36% | 60.43% |
| 对照 | 0.80 | 634 | 631 | 591 | 40 | 0 | 347 | 3 | 93.22% | 60.43% |
| 默认 | 0.65 | 694 | 690 | 626 | 64 | 0 | 288 | 4 | 90.20% | 64.01% |
| 默认 | 0.50 | 729 | 722 | 640 | 82 | 0 | 256 | 7 | 87.79% | 65.44% |
| 默认 | 0.35 | 770 | 759 | 651 | 108 | 0 | 219 | 11 | 84.55% | 66.56% |

默认阈值下两权重平均中心误差分别为 0.577 和 0.579 像素。默认权重在普通场景识别正确 162/247、拥挤 132/242、边缘 147/248、部分遮挡 150/241。空背景没有标注框，因此不报该组召回率。降低阈值能多找出目标，也增加了身份错误。保留默认权重和 0.80，`benchmark --confidence` 仅改变本次离线评估。后续应优先补真实拥挤与边缘片段，并在整局独立保留集评估误关联。

### 实际截图和混合视频

A05 的 1920×1080 参考截图有面板遮挡小地图。三个模型均正常运行。自身与敌人血条读数均为 100%，界面无法确认，`unknown_ui` 阻断动作。由该截图与合成小地图组合的 30 帧视频触发小地图和血条各 30 次、事件检测 10 次。18 帧有明确阻断原因，全段仲裁后建议数和设备写入均为 0。保存观测后，三次按相同资源重算，每次均为 30 帧且两类差异为 0。重复计算的是保存的观测，未将其当作三次独立的视频推理精度测量。

## 5. 路线与地图

[同一组 24 对锚点](../../tests/fixtures/route_cases.json)在 360×380 小地图平面选取。A03、A04 的历史 70² 图放大后与文本 210² 图一致。文本图相对内置 NPY 有 15,780/44,100 格差异，按 A12 的 380×360 尺寸将其余地图做最近邻缩放后，A12 相对内置 NPY 有 3,922/136,800 格差异，相对 210² 文本图有 50,544/136,800 格差异。这些数字衡量文件差异，不能直接解释为地图错误率。原始可玩区缺少完整标注。A06 提供工具代码，没有可直接签收的游戏标注。不要把任意一份旧图设为已验证默认版本。

| 地图 | 网格行×列 | 膨胀半径 | 可达 | 常规预算外补搜 | 路段 | 碰撞 |
|---|---:|---:|---:|---:|---:|---:|
| 内置 | 210×210 | 原配层 | 24/24 | 2 | 76 | 0 |
| 历史 A03 | 70×70 | 1 | 24/24 | 0 | 61 | 0 |
| 文本 | 210×210 | 3 | 24/24 | 3 | 69 | 0 |
| A12 | 380×360 | 5 | 24/24 | 6 | 90 | 0 |

原有 A* 搜索预算会让上述 11 条可达路线误报无路。现在先查连通分量，在预算耗尽时执行完整四邻域补搜。路线压缩后再以[独立线段与栅格交集测试](../../tests/test_resource_pipeline.py)检查 296 个路段，覆盖贴角相交。原图差异、路径补搜和游戏中的动态重规划是不同统计。受控导航测试覆盖连续停滞后的有限重规划和停步。

## 6. 观察通道与延迟

在本机通过 `live --mode observe --source adb` 调用只返回固定截图的本地命令替身，替身只接受所选模拟序列号的 get-state、wm size、screencap。使用实际 PNG 解码、视觉权重、会话逻辑、录制、回放和退出流程。先用 18 帧检查只读指令，再按下表分别处理 60 帧。这里的耗时从开始取帧到进入决策，包含本地替身进程、图像读取和检测，不能推断 USB、scrcpy 或动作真正到达设备的耗时。

| 调度 | 事件 | 采集帧 | 处理帧 | 跳过帧 | P50 毫秒 | P95 毫秒 |
|---|---|---:|---:|---:|---:|---:|
| 原同步 | 关闭 | 65 | 60 | 5 | 132.51 | 139.90 |
| 原同步 | 开启 | 70 | 60 | 10 | 237.58 | 319.27 |
| 现实时会话 | 关闭 | 65 | 60 | 5 | 132.09 | 143.02 |
| 现实时会话 | 开启 | 65 | 60 | 5 | 134.32 | 155.05 |

同步事件检测曾使 P95 超过 250 毫秒的动作时效。现在实时 [EventSampler](../../src/wzry_ai/detection/event_sampler.py) 单独接收最新画面，输入和结果各保留一份。相同输入下取回 20 份结果，其中 19 份有效，1 份在初始加载阶段超过 500 毫秒，正确丢弃。暂停恢复、代次、英雄和界面变化会丢弃旧上下文。连败三次停用此路，其他感知继续。录像仍按视频时钟同步推理。所有模拟观察均未调用输入，未确认释放为 0，退出时 worker 已停止，观测重放严格对比通过。短测没有覆盖长时间运行、真实触控、连续抖动或对局胜率。

## 7. 学习与回退实测

按[示范流程](../LEARNING.md)从空目录生成 10 局模拟人工示范与 10 局规则记录。对一条人工标注写入单独纠错，人工训练可用 110 条，规则记录 160 条其中移动 110 条不进入技能训练。两类样本分区分别为 66/22/22 与 30/10/10，跨分区重复均为 0。

两个候选各训练 2 轮。在同一组 2 局、22 条合成人工留出标签上评估规则、人工模型和规则模仿模型。两者经过动作约束后的宏 F1 均与规则一致，约为 0.578。没有可部署的改进证据。依次旁路登记、回退到上一候选、回退到纯规则，最终历史为空。单独尝试激活 `cast_q` 被拒绝。训练集与调参集内容指纹、分局清单、模型内嵌和外置报告、混淆矩阵和动作范围均参与检查。

## 8. 复现和下一阶段

```sh
python scripts/wz.py check --offline
python scripts/wz.py example -o logs/acceptance
python scripts/wz.py replay logs/acceptance/practice.jsonl --require-match -o logs/acceptance/recomputed.jsonl
python scripts/wz.py compare logs/acceptance/practice.jsonl logs/acceptance/recomputed.jsonl --strict
python scripts/wz.py routes tests/fixtures/route_cases.json --plane minimap -o logs/acceptance/routes.json
python -m pytest -q -m practice
python -m pytest -q
```

- 默认保持观察、规则优先、事件反应关闭。未通过质量检查的模型只能旁路。未提供专用模板的界面、身份不确定或地图失效的路径保留人工接管。
- M5 需要独立测试 Windows + MuMu、Windows + Android、macOS + Android 及跨平台离线 CI。每套设备记录真实首帧、布局、按下与释放、首选和替补、每位英雄完整练习、连续三局换人、故障恢复、30 分钟稳定性及端到端延迟。
- 提交前检查 [发布清单](../RELEASE_CHECKLIST.md)。本地生成物、参考包、额外模型、画面与训练数据不进入源码。未在本轮发布版本，未启动后续强化学习研究。
