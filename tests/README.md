# 测试说明

测试覆盖项目的核心纯逻辑和可离线验证的运行路径。默认测试不要求连接真实设备或准备完整模型权重。

---

## 运行全部测试

```powershell
python -m pytest -q
```

---

## 固定场景与分层回归

`python -m pytest -q -m practice` 直接运行 30 个固定逻辑场景，编号与实现见[验收记录](../docs/upgrade/IMPLEMENTATION.md)。输入使用合成观测、网格或模拟设备。真实录像、实机输入和平台验收单独记录。

| 阶段 | 重点测试文件 |
|---|---|
| M0 | test_control_permissions、test_feature_parity、test_model_manifest、test_operator_docs |
| M1 | test_session_runtime、test_live_session、test_dual_replay、test_cli |
| M2 | test_resource_pipeline、test_observation_fusion、test_vision_session |
| M3 | test_practice_flow、test_episode_engine、test_action_writer、test_practice_cases、test_runtime_safeguards |
| M4 | test_learning_timeline、test_policy_candidates、test_console_flow |

装 `requirements-test.txt` 可运行基础套件。额外安装 Torch、scrcpy-client 及适配依赖可以验证训练和传输模拟。显示服务可用时测试会创建隐藏 Tk 窗口，Linux 可用 `xvfb-run -a python -m pytest -q`。所有构造的演示和模型请放临时目录。回放与训练的端到端命令见[学习流程](../docs/LEARNING.md)。

## 手机训练的走 A 和遮挡回归

`python -m pytest -q tests/test_basic_attack.py tests/test_camera_support.py tests/test_movement_continuity.py` 覆盖普攻与摇杆并发、队友闪现、头像重叠、长时间附身和落地撤退。

如有对应的本机采集目录，可把 `WZRY_PHONE_CAPTURE_005645` 设为第十局 D 段目录，复核普攻键明暗。把 `WZRY_PHONE_CAPTURE_021843` 设为第十一局 F 段目录，可用原始检测框及小地图、技能和普攻键图片复核第 3284 至 3337 帧。回归测试使用测试用地图和模拟写入端，不会向手机发出操作。该测试只能证明输入序列符合预期，实际发送和命中须在手机上另行验收。

## P0–P2 干扰和证据

```sh
python -m pytest -q tests/test_recovery.py tests/test_battle_memory.py tests/test_offline_matches.py
python -m pytest -q tests/test_arena_reader.py tests/test_field_tactics.py tests/test_directed_support.py
python -m pytest -q tests/test_portrait_reader.py tests/test_follow_learning.py
```

八项回归与内置地图计时可运行 `python -m tests.test_match_regressions`。从仓库根目录运行 `python -m tests.test_offline_matches --replicates 100 --bursts 40` 可生成完整 JSON。将次数改为 20 可复现前 20 局。先把 `src` 加入 `PYTHONPATH`，例如在 macOS 或 Linux 使用 `export PYTHONPATH=src`，在 PowerShell 使用 `$env:PYTHONPATH="src"`。一次模拟为 6750 帧，时钟为 7.5 Hz，仅使用内存中的模拟设备。省略 `--replicates` 仍会跑固定故障、回城和多人反馈。`--bursts` 增加成串误认、死亡复活、附身遮挡与敌人进出视野的组合场景。更多命令见[本轮复核](../docs/upgrade/REVIEW-2.md)。

## 定向测试

| 测试范围 | 命令 |
|----------|------|
| GUI 和环境变量 | `python -m pytest tests/test_gui_launcher.py -q` |
| 训练逻辑 | `python -m pytest tests/test_human_policy_training.py tests/test_self_policy_training.py -q` |
| 人工示范和触摸坐标 | `python -m pytest tests/test_human_demo.py -q` |
| 瑶技能运行时 | `python -m pytest tests/test_yao_skill_runtime.py tests/test_yao_decision_brain.py -q` |

---

## 编写规范

- 单元测试优先覆盖**纯函数和边界条件**
- 真实设备相关测试**必须** mock 或 skip
- 新增训练逻辑必须覆盖数据读取、过滤、报告和质量门
- 新增 GUI 行为优先测试 helper，不直接依赖 Tk 主循环
- 修改坐标、分辨率或 ADB 输入逻辑时，必须补充回归测试

---

## 跳过项

用 `python -m pytest -q -rs` 核对当前跳过原因。未安装 Torch、scrcpy、缺少本地工具目录、Windows adb 二进制或 Tk 显示服务时，相应测试会跳过。应记录实际环境，不将跳过计为通过。
