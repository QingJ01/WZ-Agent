# 发布检查清单

发布前按顺序逐项检查。

---

## 本地文件清理

- [ ] `logs/` 目录未提交
- [ ] 仅提交 `models/best_perfect.pt`、`models/WZRY-health.pt`、`models/wzry.pt` 三份视觉权重，指纹与[清单](upgrade/IMPLEMENTATION.md#模型身份)一致。无个人策略模型、`*.onnx`、`*.engine` 等产物
- [ ] `scrcpy.zip` 未提交
- [ ] `.env` 未提交
- [ ] 无个人 ADB 路径、设备序列号、真实日志
- [ ] 内部计划文档（如 `docs/superpowers/`）已被 `.gitignore` 排除

---

## 文档完整性

- [ ] `README.md` 覆盖项目定位、安装、运行、训练和声明
- [ ] `ARCHITECTURE.md` 覆盖模块划分和扩展边界
- [ ] `docs/INSTALLATION.md` 可从零安装
- [ ] `docs/GUI.md` 可指导普通用户启动
- [ ] `docs/LEARNING.md` 准确描述当前模型能力和限制
- [ ] `docs/TROUBLESHOOTING.md` 覆盖常见错误
- [ ] `tests/README.md` 包含测试运行说明

---

## 测试通过

```powershell
python -m pytest -q
python -m pytest -q -m practice
python -m compileall -q src scripts tests GUI.py Master_Auto.py
python scripts/wz.py check --offline
```

---

## 评审修复的离线验收

- [ ] 跑[八项回归及连续干扰](upgrade/REVIEW-2.md)和[跨局测试](upgrade/P0-P2.md)，分别记录授权在线率、发送帧占比、过期发送、撤销和恢复次数。确认主动停机、换设备和释放失败后无自动恢复
- [ ] 在实机独立训练中分别记录未遮挡、单头像、双头像丢失、近敌中断、塔击与低盾证据。分开统计建议、设备回执和画面实际结果
- [ ] 区分拖动方向、指定对象反馈和未知结果。附身锚点不会把宿主生命值写给自身。塔风险和撤退路线在标定图上逐段通过检查
- [ ] `match-report` 区分读条、取消、完成和未知。`follow-evaluate` 用冻结留出局复评，模拟示范不能用作接管证明
- [ ] 新旧观测兼容，严格模式拒绝决策资源错配。删除或禁用可选模型后仍可离线跑规则示例

## 练习版额外验收

- [ ] 完整克隆安装视觉依赖后运行 `check --events`，核对三份权重。另用不含权重与历史日志的副本验证基础依赖下的 `check --offline` 和固定场景
- [ ] 用 `example` 生成三英雄轨迹，重复三次 `replay --require-match` 与 `compare --strict` 无差异
- [ ] 三个模型、标签顺序、布局、地图和候选策略均能核对指纹。缺失、错版和损坏路径符合预期
- [ ] 观察、示范与回放均无自动输入。错设备、错身份、旧代次、过期和禁止动作均被拒绝
- [ ] 新版本按局拆分。保留候选、报告、纠错表、拆分清单及上一版归档。验证降级和回退
- [ ] 列出每个平台、帧源和控制后端的实际通过证据。按[验收计划](upgrade/DELIVERY.md)补足设备、三局切换、停止释放和长时间延迟数据
- [ ] 核对远端 CI、发布物清单、第三方许可及回滚流程。未签收的平台明确标为待验证

## 法务与合规

- [ ] `LICENSE` 为 GPL-3.0-only 且随仓库发布
- [ ] 项目明确声明仅用于研究和学习
- [ ] 未上传无权分发的模型权重、截图或素材
- [ ] 未声称与游戏官方存在关系

---

## GitHub 仓库配置

| 项目 | 建议值 |
|------|--------|
| Description | `Computer vision and policy-learning automation research for Honor of Kings on Windows/ADB` |
| Topics | `computer-vision`, `adb`, `game-ai`, `pytorch`, `tkinter` |
| Release 附件 | 不附带个人日志和模型权重 |
