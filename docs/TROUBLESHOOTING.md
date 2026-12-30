# 排错指南

先在仓库根目录运行 `python scripts/wz.py check --offline`。再用 [README 的示例](../README.md) 重算规则。要查录像检测时去掉 `--offline`，确认模型和布局。仅在确实需要读设备时指定 `--device SERIAL`。

| 症状或拒绝原因 | 检查与恢复 |
|---|---|
| GUI 导入失败或没有显示 | 确认当前 Python 能导入 tkinter、PIL.ImageTk，有可用显示服务。无显示的机器先走命令行 |
| 模型缺失、未登记或角色错误 | 按[模型清单](../src/wzry_ai/config/model_manifest.py)核对内容哈希和角色，确认配置在启动前生效。387、369、80 类文件不可混用。不使用事件时关掉事件选项 |
| 找不到 adb，设备列表为空 | 检查 adb 路径、USB 调试授权和 `adb devices -l`。多设备不能猜选。MuMu 要核对本地端口、窗口与目标实例，无法唯一绑定时停止 |
| 无法导入 scrcpy 或 av | 按[安装说明](INSTALLATION.md)分开安装 Android 支撑包与客户端。若提示 pkg_resources，核对 setuptools 版本。用 ADB 截图观察可分离解码故障 |
| scrcpy 黑屏、首帧超时 | 检查授权、服务端与客户端版本、设备画面方向。强制源会报错，auto 可回退 ADB 观察。回退后需重新检查画面、布局和授权 |
| 调试窗口或日志乱码 | 关闭调试窗口选项。PowerShell 可设置 `$env:PYTHONUTF8 = "1"` 和 `$env:PYTHONIOENCODING = "utf-8:replace"` 后重启 |
| unknown_ui、manual_intervention、ambiguous_continue | 遮挡、弹窗、缺专用模板或无结算上下文。人工处理后恢复观察，先核对小地图和界面裁切。避免盲点通用确认按钮 |
| confirming_identity、no_identity、unsupported_hero | 等待连续两帧确认自身。检查自己所在绿色类别、英雄选择与技能图标。不支持的英雄不创建技能实例 |
| practice_unconfirmed、scope_denied | 检查是否确为受控人机练习、模式和本次授权范围。观察与示范只产生建议。未在受控练习时继续保持观察 |
| revoked、expired、identity_changed | 身份冲突与动作超时会松手挂起，持续 30 秒会提示检查画面。检查恢复进度、帧龄与误认。已撤销时先核实触点释放和阻断原因，重新开始会话才能再次授权 |
| recovering、perception_error | 需要连续三帧健康观测。查看 ui、health、minimap 和已启用的 arena 状态，排除输入断流、重复帧或旧布局。不要扩大动作有效期 |
| rider_occluded、unverified_overlap | 先确认瑶的形态图标、中心队友血条与原宿主头像。遮挡期间无足够证据就松手。此前若已挂起，需重新识别自身 |
| arena_mismatch、tower_blocked | 核对地图指纹、四角标定与塔半径。塔状态不明时默认保留危险圈。检查预检中的摧毁、兵线模板警告以及轨迹中的 temporary_crossings。缺少可达安全点时保持停止 |
| 多人未发出拖动 | 检查 scrcpy、拖动半径、射程、形态、技能就绪和头像与血条的关联。队友方向重合时放弃。敌人扎堆时可以朝目标拖动，贴身改点按。形态确认和选中反馈分开统计 |
| 跟随报告无样本、版本不一致 | 输入要用 demo 模式的原始 v3 示范。检查摇杆方向、时钟、候选数和分区。复评要用相同纠错表、模型和拆分清单，回放或脱敏片段不能替代人工示范 |
| 触点偏移、layout_changed | 分开核对原始画面与触控尺寸、黑边、旋转和 getevent 轴范围。以校准预览复核，另存布局后再观察 |
| map_unavailable、unreachable、stuck_stop | 恢复整套内置图或按[地图说明](RESOURCES.md)重建，核对锚点、旋转、半径和端点，不要只覆盖单个图层 |
| 训练没有有效行 | 确认来源为人工或已发送规则、英雄为瑶、同局状态有效。用 `audit --samples` 看排除原因，核对时钟和坐标。纯观察轨迹不能充当示范 |
| 模型已训练但只能旁路 | 对照 `_report.json` 中的 `eligible` 和 `exclusions`。合成、无局号、无人工留出、缺少独立事件和质量未达标均不能接管。检查权重与报告配对 |
| 输出已存在或复核指纹不符 | 使用新版本名。原始输入变化后重新审核和冻结拆分，保留原版本用于追溯 |
| 同一轨迹重算不同 | 先用 `--require-match` 核对决策资源，再用 `compare --strict` 检查感知和决策差异、缺帧与代次。录像重跑还需一致的视觉模型、布局和采样频率 |

## 提交诊断

建议记录版本、平台、帧源、画面与触控尺寸、布局和地图指纹、首个异常帧、期望行为、实际拒绝原因和最短复现命令。分享时先输出新的脱敏片段并复核内容。

```sh
python scripts/wz.py export logs/observe.jsonl --first 20 --last 50 -o logs/diagnostic.jsonl
```

不要上传原始日志、设备序列号、路径、完整屏幕、账号、聊天、触摸流或权重。若停止时显示未确认释放，先检查设备实际状态，再开始下一次会话。
