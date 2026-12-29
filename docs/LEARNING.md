# 从示范到候选策略

训练目标限定为瑶的技能分类。蔡文姬与明世隐保持独立规则。训练、评估和选择都可离线完成。使用 `requirements-training.txt`，无需视觉权重。实际采集另需设备和视觉组件。

## 1. 复现一次完整比较与回退

下列示例从新目录开始。已运行 README 示例时可跳过首行。全部教学数据带合成标记，只用于验证工具链。

```sh
python scripts/wz.py example -o logs/tutorial
python scripts/wz.py audit logs/tutorial/data/human --samples -o logs/tutorial/audit.json
python scripts/wz.py audit logs/tutorial/data/rule --source rule -o logs/tutorial/rule-audit.json
```

如需体验纠错，把 `SAMPLE_ID` 换成 `audit.json` 中某条 `samples[].id`。选用相应标签或 `exclude`，填写实际原因。下方流程使用同一份纠错表，跳过纠错时请一并去掉后续 `--reviews`。

```sh
python scripts/wz.py review logs/tutorial/data/human --id SAMPLE_ID --reviews logs/tutorial/reviews.json --action cast_e --reason "教学示例中人工标为二技能"
python scripts/wz.py train logs/tutorial/data/human --reviews logs/tutorial/reviews.json --epochs 2 -o logs/tutorial/human.pt
python scripts/wz.py train logs/tutorial/data/rule --source rule --epochs 2 -o logs/tutorial/rule.pt
python scripts/wz.py evaluate logs/tutorial/data/human --reviews logs/tutorial/reviews.json --manifest logs/tutorial/human_split.json --model logs/tutorial/human.pt --model logs/tutorial/rule.pt -o logs/tutorial/comparison.json
python scripts/wz.py select logs/tutorial/human.pt --registry logs/tutorial/versions
python scripts/wz.py select logs/tutorial/rule.pt --registry logs/tutorial/versions
python scripts/wz.py rollback --registry logs/tutorial/versions
python scripts/wz.py rollback --registry logs/tutorial/versions
```

演示中的人工分区按 train/dev/test 为 66/22/22 条。规则记录包括 110 条移动和 50 条可训练技能，技能分区为 30/10/10。登记两次后第一次回退至前一个候选，第二次回到 `rules`。每次训练用新文件名。保留 `human.pt`、`human_report.json` 和 `human_split.json` 三件套。报告内 `ready` 表示训练完成，`eligible` 才表示符合动作参与条件。失败时核对训练报告的 `training.reason` 或 `exclusions`。

## 2. 正式采集

```sh
python scripts/wz.py live --device SERIAL --layout logs/mine.json --mode demo --duration 120 -o logs/human_demos/demo-01.jsonl
python scripts/wz.py audit logs/human_demos --source human --hero yao --samples -o logs/human-audit.json
```

- 选择手机触摸或前台 MuMu 映射键盘。手机需能读取对应触摸屏的 getevent 时间戳和原始坐标。校准设备时间与主机单调时钟后，采用保守时间，取操作前最近、同一局、同一代的有效观测。默认窗口 250 毫秒。无前帧、校时误差超过 100 毫秒、到达偏差超出 −10 至 500 毫秒、坐标越界或无法核实时隔离。切换前台窗口后不从其他应用采集按键。
- v3 文件含会话头、观测、建议、仲裁、请求回执、后续反馈和可选人工事件。执行日志仅取请求号、动作和目标与 `sent` 回执一致的记录。实际发送与视觉确认分开统计。观察建议、未发送和拒绝记录不能冒充示范。模型来源单列为 `model`，常规训练仅选 `human` 或 `rule`。
- 旧 v1 读取 `executed_action` 和来源，旧 v2 读取 `human_action`。缺少可信局号的记录仅进训练分区，未知来源不进入正式训练。旧版 `stop` 归一为 `no_op`。保留原始文件，纠错按样本号、观测指纹和理由单独存放，原件变化会触发复核错误。
- `audit` 输出动作分布、来源、时钟排除、坐标问题、无标签帧、重复和分区摘要。`--samples` 附逐条定位字段，仅在本地保存。分享排错时优先用 `python scripts/wz.py export logs/human_demos/demo-01.jsonl --first 10 --last 30 -o logs/clip.jsonl`。导出的回放片段去掉原始输入，不能作为原始监督样本。

## 3. 特征、数据与评估

1. 输入按同一提取器转成 42 维。v1 的第四个战斗枚举为 push，v2 为 recall。旧检查点仅用于离线兼容检查，版本、维度、特征名顺序、动作顺序必须匹配，不填充也不截断。保留 16 个历史输出索引，其中 9 个可作为技能训练标签，移动、普通触摸、回城、升级和购买独立记录。
2. 先按会话与物理对局分组，再按种子排序出训练、开发和测试集。默认种子 42，开发与测试各约 20%，局数不足时只保留训练。对录制中断或同一对局的重复导入先核对来源。冻结清单保存组归属、数量和内容指纹。修改标签后须生成新版本。任何保留对局或同内容观测曾被候选用于拟合或调参时，比较会被拒绝。
3. `evaluate` 在相同的瑶人工保留局上逐局比较规则、原始分类和经过合法性过滤的有效输出。关注各动作分母、召回及区间、宏 F1、保命遗漏、误释放和拒绝原因。零样本不等于零错误。规则模仿模型的自评使用规则标签，只能用于对照，单独运行比较不会改写训练报告或赋予授权。
4. 训练入口还保留 `scripts/train_human_policy.py` 和 `scripts/train_self_policy.py`。新训练统一调用 `learning/trainer.py`。模型文件只从可信来源打开，加载时核实外部报告、权重 SHA-256、内嵌报告和特征表，拒绝非有限参数。

## 4. 允许参与的范围

默认采用纯规则。使用 `replay --candidate PATH` 可观察候选分歧，无需登记。单纯 `select` 只登记旁路候选。保留旧模型、报告与清单，登记时校验独立副本，最后切换历史指针。运行会话只在启动时读取版本。回退清空被恢复版本的动作授权。

- 仅 `cast_q`、`cast_e`、`basic_attack` 可申请重排。训练时的 `--allowed`、评估阈值、登记时 `--activate` 的动作集合和会话选择必须匹配。直接路径和版本目录都需要显式开启学习，默认动作集为空。置信度默认 0.80。
- 达标需验证集可用、分区无重复、坐标和时钟通过检查、人工留出集有效、未混入合成或无局号数据。每项申请的动作以及附身、召唤师技能、主动装备和恢复均须至少 30 个独立事件，分布在至少 5 局。同局同动作相隔至少 1 秒才再计一次。有效输出的宏 F1 必须优于规则，保命遗漏和误释放不得增加，原有验证质量检查也须通过。
- 规则已提出保护、回城或高优先级建议时不能替换。候选只能提升已有合法进攻建议的顺序，不创建动作、不改变目标和有效期。低置信度、身份不符或不合法时保留规则。模型文件或报告错误时先排查本地文件，勿绕过校验。
- 当前合成示例不符合启用条件。真实示范尚待积累。模型选择与设备授权相互独立，版本登记不会启动控制。
