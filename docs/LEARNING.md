# 从示范到候选策略

本项目有两种独立的学习任务。第 1–4 节讲瑶的技能分类，需 `requirements-training.txt`。第 5–6 节讲跟随对象的排序对照和逐局评估，基础依赖即可运行。蔡文姬和明世隐仍按独立规则施法。离线训练和评估无需视觉权重，实际采集另需设备和视觉组件。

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


## 5. 跟随排序与重算

`follow-v3` 是 151 维的队友排序模型，和旧版瑶 42 维技能模型独立。旧模型不能给方向、改变目标或控制下车。新模型仅输出 `world.follow_shadow`，没有登记为可执行模型的入口。即使评分很高也只显示对照结果。

```sh
python scripts/wz.py follow-example --games 15 --seed 3969 -o logs/follow-data
python scripts/wz.py follow-audit logs/follow-data --samples -o logs/follow-audit.json
python scripts/wz.py follow-train logs/follow-data -o logs/follow-v1
python scripts/wz.py follow-evaluate logs/follow-data --model logs/follow-v1/model.json --manifest logs/follow-v1/split.json -o logs/follow-test.json
python scripts/wz.py check --offline --follow-model logs/follow-v1/model.json
python scripts/wz.py replay logs/follow-data/follow-000.jsonl --follow-model logs/follow-v1/model.json -o logs/shadow.jsonl
python scripts/wz.py replay logs/shadow.jsonl --follow-model logs/follow-v1/model.json --require-match -o logs/shadow-second.jsonl
python scripts/wz.py compare logs/shadow.jsonl logs/shadow-second.jsonl --strict
python scripts/wz.py match-report logs/shadow.jsonl -o logs/shadow-report.json
```

- 仅取原始 `demo` 记录的人工移动输入。匹配同局、同代次、同英雄、动作前不超过 250 毫秒的观测。排除时钟不可靠、摇杆幅度不足、危险或撤退、附身及鹿灵、候选不够、方向不明确和重复输入。默认余弦至少 0.88，与次选相差至少 0.18。走位只能提供弱标签。
- 特征包含血量及是否已知、英雄键、距离、压力、相对位移和过去的选择。零血和未知分开。历史只向前读，换局或间隔超过 0.6 秒重置。
- `follow-audit --samples` 输出的 `examples` 包含样本 `id`、候选、方向目标和规则对象。使用单独 JSON 纠错，键为完整的 64 位样本 ID，值例如 `{"target":"当帧候选ID","reason":"人工标注的保护对象"}`。剔除用 `"target":"exclude"`。审核、训练和复评均传同一 `--reviews`。不要复用技能纠错文件。
- 至少三局，按整局划分训练、验证和留出集。禁止跨分区重复局面或把合成示范与真实示范混训。用候选两两差值训练逻辑回归，验证集选轮次，留出局只用于最终评估。`report.json` 包含首选命中、规则首选命中、平均倒数排名、覆盖和分区。`split.json` 固定局号和样本摘要。`model.json` 记录特征顺序、权重、分区摘要及只读对照标记。变更特征或复核结果后需重训到新目录。
- 运行时只有两名以上候选、首选分差至少 0.08 且可比时才报告选择。可在「版本」指定跟随文件，清空后恢复纯规则显示。旧轨迹可以读取。严格复算还需相同决策版本和模型指纹，轨迹不会加载文件内指定的模型路径。

## 6. 逐局指标怎么读

`match-report` 只读取结构化轨迹。报告注明是否合成、记录模式、时钟来源、帧数和证据缺口。只有已进入局内并分配局号的帧参与。没有分母的比例为 `null`。跨代次或超过 0.5 秒的间隔不累加时长。回放中的已发回执来自原始轨迹，回放设备写入总是 0。

| 项目 | 口径 |
|---|---|
| 自身生命与阵亡 | 仅计新鲜、唯一且置信度至少 0.9 的自身血条。已存活后连续两帧为零才计一次观测下界，另报覆盖率 |
| 附身 | 形态累计秒数与宿主身份、存活均有证据的秒数分列。指定对象反馈分正确、错误和未知。`known_accuracy` 的分母仅含正确与错误，另看未知占比 |
| 跟随 | 跟随状态下目标可见且未附身的可评估帧中，距离不超过英雄跟随间距 1.5 倍的比例。另列排序可比较数与同意率 |
| 技能 | 就绪时间与同一观测间隔未发相应动作的时长分开。只在执行或人工示范时统计闲置，不代表每次都应施放 |
| 控制 | `online_rate` 是原执行会话有授权遥测的局内帧中，仍有战斗权限、已确认练习且未挂起的比例。另列实际发送帧、挂起帧和过期请求。跳帧和无动作帧不能等同于撤权 |
| 回城 | 已发次数、请求时安全证据、见过读条、明确完成、取消、未知及明确结果出现前 8 秒内发移动的次数。提前移动可能是遇袭后的正确中断。见[结果模板要求](RESOURCES.md#标定文件的字段)，无明确结果记为未知 |
| 延迟 | `decision_age_ms` 报 P50、P95、P99。ADB 从截图请求起算，scrcpy 从解码回调起算。后者不包含设备编码和传输时间，二者都不等于按键到达设备的时间 |
