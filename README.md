# WZ-Agent

用于研究王者荣耀 5v5 人机练习中的画面识别、辅助英雄决策与模仿学习。请在获得授权、符合平台规则且不会影响其他玩家的环境中使用。默认只观察。没有手机、检测权重或显卡也能回放规则、审阅样本、验证导航。

[P0–P2 修复与离线验收](docs/upgrade/P0-P2.md) · [M0–M4 初版验收](docs/upgrade/IMPLEMENTATION.md) · [架构](ARCHITECTURE.md) · [安装](docs/INSTALLATION.md) · [中文控制台](docs/GUI.md) · [文档索引](docs/README.md)

## 先跑一次三英雄回放

在项目根目录，用 Python 3.12 新建并激活虚拟环境。安装和激活命令见[安装说明](docs/INSTALLATION.md)。

```sh
python -m pip install -r requirements-base.txt
python scripts/wz.py check --offline
python scripts/wz.py example -o logs/tutorial
python scripts/wz.py replay logs/tutorial/practice.jsonl --require-match -o logs/recomputed.jsonl
python scripts/wz.py compare logs/tutorial/practice.jsonl logs/recomputed.jsonl --strict
python scripts/wz.py match-report logs/recomputed.jsonl -o logs/tutorial/matches.json
```

示例生成 167 帧合成轨迹、一份布局和两组各 10 局的教学数据。比较报告应显示 `changed=0`、`perception_changed=0`。再次运行请更换输出名。示例仅用于验证流程，不能作为产品质量或模型接管的依据。

有 Tk 图形环境时运行 `python scripts/wz.py gui` 或 `python GUI.py`。在「回放」选择「生成离线示例」或打开上面的轨迹，单步查看界面、目标、技能建议和拦截原因。图形界面支持校准、实时、资源审核、纠错、训练和版本回退。命令行可用 `python scripts/wz.py -h` 查看全部子命令。

## 当前能力与证据

| 使用场景 | 实现 | 仍需验证 |
|---|---|---|
| 会话与回放 | ADB / scrcpy 共用单帧源，显式选设备。录像重跑检测，v3 JSONL 重跑决策，逐帧比较和脱敏导出 | Windows、Android、MuMu 连接、长运行、真实触点释放 |
| 感知与资源 | 387 类小地图、3 类血条、可选 8 类事件。头像审核、数据集生成、地图版本校验、跟踪融合 | 未见过的对局、皮肤、照明、分辨率和真实标注集 |
| 练习规则 | 28 个界面状态登记。瑶、蔡文姬、明世隐按局切换。跟随与保护分开评分，导航、施法和维护统一仲裁 | 仍缺 3 个界面的专用模板。未知界面暂停操作。完整三局设备验证待做 |
| 学习与版本 | 人工示范和规则日志分开训练，按局拆分，冻结清单，在人工保留集比较。默认旁路，仅瑶的三个进攻动作可申请重排 | 缺合格人工保留集，未启用任何学习模型 |

### 评审后的变化

连续误认、关键感知失败或动作过期时先松手挂起，满足原授权和同局条件后须连续三帧通过检查。主动暂停、停止和断流仍会永久撤销本次权限。附身后可用可信宿主位置估算距离。回城会核对血量趋势、近期敌情和塔风险。

多人定向需要已校准的 scrcpy 双触点。拖动、[战场标定与阵容补检](docs/RESOURCES.md)默认关闭。[跟随模型](docs/LEARNING.md)只做对照。复现步骤、模拟对局和手机训练回放见[本轮 8 项复核](docs/upgrade/REVIEW-2.md)，上一轮结果见 [17 项复核](docs/upgrade/P0-P2.md)。尚未测量整局自主执行、实机选中率或胜率。

## 接入本地画面

普通克隆已包含 [models/](models/) 下的三份视觉权重，合计约 50.4 MiB，无需 Git LFS。默认加载小地图 `best_perfect.pt` 和血条 `WZRY-health.pt`，启用事件检测时再加载 `wzry.pt`。安装视觉依赖后可核对三份文件的哈希，实际加载时还会检查标签次序。详见[模型指纹与来源](docs/upgrade/IMPLEMENTATION.md#模型身份)。设备工具、录像和训练样本需自行准备。

```sh
python -m pip install -r requirements-vision.txt
python scripts/wz.py check --events
python scripts/wz.py calibrate --video 1920x1080 --touch 1920x1080 -o logs/layout.json
python scripts/wz.py replay logs/local.mp4 --layout logs/layout.json --events -o logs/detected.jsonl
```

将画面尺寸换成自己的实际值。设备观察另需可用的 adb、已选设备和校准布局，详见[安装说明](docs/INSTALLATION.md)。观察和示范禁止自动操作。执行模式还要明确授权范围和设备，局内需识别人机入口或手动确认受控人机练习。断流、暂停和撤销后需重新启动才能再次授权。观察会使用采集通道，scrcpy 可能向设备临时目录传送服务端，完全离线请选择文件回放。

## 开发

- 阅读[贡献指南](CONTRIBUTING.md)、[测试说明](tests/README.md)和[发布检查清单](docs/RELEASE_CHECKLIST.md)。
- 所有运行代码在 `src/wzry_ai/`。根目录和 `scripts/` 只承担启动、兼容及参数转换。
- 不提交个人设备标识、截图、个人训练权重、日志、训练数据、第三方安装包或本地配置。示例输出放在忽略的 `logs/`。
- 查看[配置](docs/CONFIGURATION.md)、[学习流程](docs/LEARNING.md)和[排错指南](docs/TROUBLESHOOTING.md)。

## 许可证

本项目采用 [GNU General Public License v3.0](LICENSE)（GPL-3.0-only）发布。

## 鸣谢

- 感谢 [LING71671](https://github.com/LING71671) 对本项目的支持。
