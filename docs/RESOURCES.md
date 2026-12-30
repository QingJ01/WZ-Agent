# 头像、检测基线与导航地图

原始包请保留在工作区外。以下命令从项目根目录运行，路径换成自己的本地副本。生成目录和报告使用新名称。参考资料中 A01–A12 的含义见[逐包评审](upgrade/REFERENCE_AUDIT.md)。

## 审核旧头像

```sh
python scripts/wz.py audit-assets logs/source/portraits.zip logs/source/backgrounds -o logs/portraits-audit.json
python scripts/wz.py dataset logs/source/portraits.zip logs/source/backgrounds --reviews logs/reviewed-portraits.json --seed 2026 --count 200 -o logs/dataset-v1
python scripts/wz.py benchmark logs/dataset-v1 -o logs/benchmark.json
```

1. 输入可为 ZIP、图片或目录。小地图背景可放在 `backgrounds/`。仅读取图像条目，不运行包内程序。旧版数字文件名根据[参考指纹索引](upgrade/reference-index.json)列出待核对候选，不按数字直接映射当前类别。
2. 检查 `statuses`、`missing_keys` 和 `records`。在「资源」逐张确认英雄，或用审核表把图片 SHA-256 映射到英雄键或 JSON 的 `null`。未做任何复核时省略 `--reviews`，未判定归属的图保持隔离。禁止仅凭近似拼写合并瑶和曜、梦奇和蒙犽。
3. 当前 129 个英雄和变体分三组。0–128 为红色敌人，129–257 为蓝色队友，258–386 为绿色自己。模型类名与顺序以 `data/name_with_chinese.txt` 和模型清单为准。头像变体、中文名和旧拼写在资源侧解析。
4. 先按头像与背景内容分组，再做拥挤、边缘、遮挡、空背景等合成。输出包含 `dataset.yaml`、`images/`、`labels/`、`manifest.json`、`preview/` 和 `audit.json`。来源不足时只建训练集，不能用同背景增强副本冒充保留集。查看实际 `partitions` 和 `missing_classes`，类别表齐全不代表每类都有样本。
5. `benchmark` 需要视觉组件和登记的小地图权重，可用 `--weights` 对照其他已登记版本。指定 `--confidence 0.60` 可单独测算阈值变化，不改变正式会话的检测阈值。固定同一份清单、阈值与输入，先按框的 IoU 匹配，再检查英雄和阵营。按合成类型和错误类别复核失败项。合成结果只用于诊断。

## 构建与检验地图

```sh
python scripts/wz.py routes tests/fixtures/route_cases.json --plane minimap -o logs/routes-builtin.json
python scripts/wz.py map data/map_grid.txt --compare data/map_binary_grid.npy --anchors 0,0,349,349 --radius 3 -o logs/map-text
python scripts/wz.py routes tests/fixtures/route_cases.json --plane minimap --map-dir logs/map-text -o logs/routes-text.json
python scripts/wz.py check --offline --map-dir logs/map-text
```

- `map` 接受二值 TXT、数值 NPY、工具导出的 `map_annotations.json`，以及只含一份匹配标注的 ZIP 或目录。1 为障碍，0 为可走。拒绝空图、越界多边形和不明确的多文件组合。NPY 仅读取数值数组。
- A06 是标注工具。自行导出的 JSON 需包括 `image_size.width`、`image_size.height`、`grid_size`、`obstacle_polygons` 和建议的 `walkable_polygons`。每个多边形由多个 `[x,y]` 构成。没有可玩区时仅在人工确认整幅图都可作为底图后使用 `--reviewed`。
- `--anchors` 为 360×380 小地图上的左上、右下端点。`--rotation` 设定网格方向，`--radius` 和 `--clearance` 按网格单位计。不同分辨率要独立标定。上面的默认矩形只用于复现固定用例。
- 新版本包括二值、膨胀、净空、骨架、图和 `manifest.json`。加载会复核各层摘要、派生关系与版本。`--map-id` 可指定预期 ID，`--map-dir` 选择整套目录。不要将旧版单层文件拷入内置图。
- 路线输入是点对列表。默认按网格读取，`--plane minimap` 用于跨图对照。无效端点、不可达、路段碰撞和补充搜索分别核查。具体地图的锚点、角色半径及画面与地图的配准仍需在真实片段验证。


## 战场标定

`arena-build` 只认两张已经登记摘要的参考底图。它给出可检查的初稿。底图中图标的位置、半径和战场上的实际攻击范围需要分别校验。命令仅读取本机图像，生成的裁片和名单不随仓库发布。

```sh
python scripts/wz.py arena-build logs/source/数据集生成文项目.zip --playfield 10,10,324,307 --tower-radius 24 -o logs/field
python scripts/wz.py check --offline --arena logs/field/arena.json
python scripts/wz.py replay logs/local.mp4 --layout logs/layout.json --arena logs/field/arena.json --events -o logs/field-run.jsonl
```

`--playfield` 是 360×380 小地图内的左、上、右、下，含末端像素。省略时用地图锚点边界。参考图要求未旋转，两个跨度均至少 260。上面的边界和 24 像素塔半径仅用于复现离线试验。其他底图须另行标定。`review.json` 标出参考图匹配数、塔和基地周围无可走点的区域、探测起点和通向己方的路线。`reachable` 只计逐段通过网格和敌塔检查的路线。校准时核对实际小地图的底图边界、阵营、图标大小、塔半径和四角坐标，换地图后重新生成。

### 标定文件的字段

`arena.json` 的 `version` 为 1，`map` 必须等于 `check --offline` 报告的地图版本。模板是相对于 JSON 目录的 PNG 或 JPEG，拒绝外部路径。可单独配置以下部分。

| 字段 | 结构与含义 |
|---|---|
| `sites` | 数组。`kind` 可为 tower、base、camp、tyrant、overlord、bush。`team` 为 ally、enemy 或 neutral。`x/y` 为小地图整数坐标。塔必须有非中立阵营和 `radius`（2–80）。`visible` 为出现时的图标，塔还可配独立的 `gone` 图标。缺少摧毁证据时保留风险。无图标的基地或草丛用已标定位置 |
| `markers` | 数组，每项含 `kind`（minion 或 recall）、`team`（ally 或 enemy）与 `template`。在小地图搜索移动兵线或回城标记 |
| `hud` | 可选 `tower_self`、`shield_intact`、`shield_low`、`recall_casting`、`recall_finished`、`recall_cancelled`，各含 `roi`（左、上、宽、高，1920×1080）和 `template`。塔击需与 150 毫秒内、置信度至少 0.95 的塔攻击事件共同出现。低盾与完整盾同时命中时视为未知。只有独立低盾证据持续至少 0.18 秒、同一已确认宿主血量至少 80%、无危险时才可主动下车一次。完整盾和未标定均不会触发 |
| `portraits` | 含 `library` 和 `roster` 或 `slots`，可设置 `mode`。见下节 |

`arena-build` 生成 2 个基地、18 座塔、16 处营地和 2 处大型资源。移动兵线、回城、草丛、摧毁、塔归属和护盾需要单独提供可靠标定。没有这些模板时相关信号保持未知。模板变更会更新感知指纹。事件反应仍需显式启用。

构建时可加 `--arena-evidence 本地图标目录`。先从初稿的 `sites` 确认每座敌塔的文件名，例如 `enemy-tower-11.png`，再将同一位置已摧毁的独立图案命名为 `enemy-tower-11-gone.png`。己方小兵图标命名为 `ally-minion.png`。按标准小地图比例取样，倒塔图最长边 96 像素，小兵图最长边 40 像素。输出到新目录。运行 `check --offline --arena 输出目录/arena.json` 核对 `without_gone`、`ally_minion` 和警告。缺失图标会在构建报告及预检中逐类提示。

永久去掉塔圈要求连续两帧明确的摧毁证据。曾确认存在的塔随后持续未知时，若同一队友在圈内连续 3 秒有可靠头像和血条、血量稳定且没有塔击等反证，允许暂时通行。轨迹在 `temporary_crossings` 中单列。证据消失、队友明显掉血或塔图标重现时恢复风险。

回城读条可以用 `hud.recall_casting` 匹配画面上单独的进度条，已有的 `WZRY_RECALL_TEMPLATE` 继续匹配按钮附近的读条。完成或取消必须使用各自可区分的结果图案。以最近读条为起点，10 秒内同一英雄、画面代次和布局连续两次识别到同一结果，间隔大于 0 且不超过 0.5 秒，才会输出 `finished` 或 `cancelled`。读条仍在时优先保持保护，结果互相冲突、证据过期或缺失时不确认。没有专属结果图案的界面应留空，不能用通用按钮代替。

### 按本局阵容补检头像

构建时同时提供已审核头像包和 `--roster logs/lineup.json`，也可改用 `--slots logs/slots.json`。固定阵容仅适用于这十个位置确实已知的场次。下面是名单文件示例，英雄键沿用当前词表。

```json
{"self":["yao"],"ally":["houyi","liubei","zhouyv","aoyin"],"enemy":["daji","lubanqihao","libai","mingshiyin","caiwenji"]}
```

加载页文件含 10 个对象，按顺序列出 `team` 和 `roi`。例如单个槽为 `{"team":"ally","roi":[120,40,48,48]}`。自己 1 个、队友 4 个、敌人 5 个，每块边长 12–300。在加载界面要连续两次得到一致名单。识别冲突或遮挡时不强行分配。

`library` 用英文小写键映射 1–4 张本地头像模板。允许新键补充其他英雄的识别，不改变 387 类权重、三位可操作英雄或技能权限。默认 `supplement` 保留已有结果，不补自身，只补空位且不重复同队同名。`roster` 只用色环和阵容匹配，适合离线对照。未能认定自己时禁止局内动作。

```sh
python scripts/wz.py portrait-benchmark logs/source/数据集生成文项目.zip logs/source/头像生成.zip logs/source/英雄头像2026.2.2.zip --games 60 --seed 71671 -o logs/portrait-comparison.json
```

同一组合成画面上比较 387 类模型、本局头像匹配、两者补检。`--no-baseline` 只测头像匹配。验证与留出按英雄键分开，包括拥挤、边缘、遮挡、其他文件变体、名单外头像与空图。常规画面复用了模板，额外框和误认应与召回一起看。详见[结果和限制](upgrade/P0-P2.md)。
