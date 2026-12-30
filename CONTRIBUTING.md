# 贡献指南

感谢你愿意改进这个项目。提交代码前请确认改动范围清晰、测试可运行、不引入本地隐私数据。

---

## 开发环境

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install --upgrade pip
python -m pip install -r requirements-dev.txt
python -m pip install --no-deps scrcpy-client==0.4.1
```

---

基础回归只需安装 `requirements-test.txt`。完整版本的可选依赖与客户端兼容限制见[安装说明](docs/INSTALLATION.md)。

## 分支与提交

- 一个分支只做一类改动
- 仅跟踪 `models/` 下登记的三份视觉权重。不要混入日志、其他模型、训练数据、截图和本地配置
- 修改运行逻辑时同步更新文档和测试
- 修改 GUI 文案时确认中文正常显示

---

## 测试要求

提交前在可用环境运行全量测试和固定场景，并记录跳过原因。

```powershell
python -m pytest -q
python -m pytest -q -m practice
python scripts/wz.py check --offline
python -m compileall -q src scripts tests GUI.py Master_Auto.py
```

涉及训练、GUI、坐标或策略模型质量门的改动还需要以下定向回归。

```powershell
python -m pytest tests/test_gui_launcher.py tests/test_human_demo.py tests/test_human_policy_training.py tests/test_self_policy_training.py tests/test_human_policy_runtime.py -q
```

---

涉及控制和决策时，按[评审复跑说明](docs/upgrade/P0-P2.md)检查误认、断流、过期、错误选中与未知反馈。变更跟随特征时同时更新版本、分区测试、回放资源校验和[指标定义](docs/LEARNING.md)。演示数据、私有战场模板、名单和跟随模型保存在忽略的 `logs/` 下。

## 代码规范

- 设备输入走 `control/dispatch.py` 和 `control/permissions.py`。新建议需要覆盖拒绝、撤销、过期和释放路径
- 新英雄通过 `battle/hero_registry.py` 登记并使用 v2/base 接口。按键由 `config/keys.py` 维护
- 业务逻辑放在 `src/wzry_ai/` 内，根目录入口保持薄封装
- 不在运行时代码中写死个人绝对路径
- 坐标、分辨率、触摸变换相关改动**必须**有测试
- 训练脚本**必须**输出训练报告
- 新增环境变量时更新 [docs/CONFIGURATION.md](docs/CONFIGURATION.md) 和 [.env.example](.env.example)

---

## 文档规范

- 用户文档放在 `README.md` 或 `docs/`
- 内部计划、个人设备信息和调试记录不提交
- 保持文档与代码同步

---

## 合规要求

- 不提交无权公开分发的模型、游戏截图、素材、账号信息或第三方二进制文件
- 提交贡献即表示同意将贡献内容按本项目的 GPL-3.0-only 许可证发布
