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
