# 数值表 Agent 离线评测

> 状态：现行，T03 测试样本与评分说明

从 `新开发/apps/backend-python` 运行，评分入口只依赖 Python 3.11+ 标准库。

```powershell
python -m unittest discover -s tests -p test_numeric_agent_eval.py -v
python tests/test_numeric_agent_eval.py --group controlled
```

真实输入按文件的实际位置设置两个变量。两种文件可在同一目录。文件名、原件 SHA-256、layout 文件 SHA-256 和页数见 [真实真值](real.json)。任何一个变量已设置时，测试要求两个变量和全部真实输入都可用。两者均未设置时，默认测试仍跑真实反例的评分，原件绑定测试会跳过。

```powershell
$env:NUMERIC_AGENT_EVAL_PDF_DIR = 'C:/path/to/real-pdfs'
$env:NUMERIC_AGENT_EVAL_LAYOUT_DIR = 'C:/path/to/real-layouts'
python -m unittest discover -s tests -p test_numeric_agent_eval.py -v
python tests/test_numeric_agent_eval.py --group real
python tests/test_numeric_agent_eval.py --group real --case 378-p2-side-by-side --actual C:/path/to/replay.json
```

[受控真值](controlled.json)配有两份小型合成原件及 `mapping-input-v1`。续页样本第 2 页继承年龄列和上下文，第 3 页重复表头且有一个可从原件补回的格和一个在指定范围内无原值可补的缺格。枚举样本包含有明确性别、性别矛盾和不适用三行。两个样本都使用每万元年交保费基准。

真实组依据 RESEARCH-01 原件抽检记录登记。#378 第 17/18 页首个年龄值和 #341 两个起领档再由绑定原件的版面核对。#378 第 2 页真实左表的错误关联出现在基础 layout 的 `c9`，同一物理格的真值与修订证据要求均已记录。#378 第 17/18 页是真实分段反例。真正续页、跨页表头继承及枚举表的正例来自合成原件。

## T05 对接

入口为 [测试评分模块](../../test_numeric_agent_eval.py)中的 `load_cases(group)`、`bind_inputs(case)` 和 `score_case(case, actual)`。可通过测试发现入口导入 `test_numeric_agent_eval`，也可用 `--actual` 对本地 JSON 跑分。[受控回放](controlled-replay.json)及[真实回放](real-replay.json)是依据已核对记录构造的评分基准输出，用来验证评分与证据映射结果。实际模型效果由 T05 从运行产物投影后评分。

- `--actual` 读取以 `case_id` 为键的 JSON 对象。一份候选包括 `source_sha256` 和 `observations`。每条观测的 `source` 包含物理 `table_id`、从 1 起计的 `page`、从 0 起计的 `row` / `column`。适配器应保留产物实际引用并完成基准布局定位。真实组可以先从全量产物按真值中的物理位置选取抽检格。受控组评分使用完整产物，重复表头等多余输出会扣分。
- `conditions` 使用数值年龄、性别、交费年数及真值所列适用范围，趸交的 `payment_years` 为 `0`，年度末字段为 `policy_year`。`measure` 的 `quantity` 是原格输出量，`denominator` 和 `basis` 是分母及其尺度，两者共同确定方向，货币用 `unit: "CNY"`。实际值可用 JSON 数值或十进制字符串。 `raw` 保留原文（含千分位、空串、横线和 `null`）， `status` 使用 `value`、`blank`、`missing`、`not_applicable`、`unresolved`。
- 未决观测应保留已知条件、`candidates`、原文及 `pdf_regions`，值为 `null`。需要修订的观测提供其实际使用的 `layout_revision`，候选的 `base_layout_version` 和 `revisions` 来自实际产物清单。每份修订提供 `base_layout_version`、涉及的 `table_ids` 及 `pdf_regions`。区域引用使用 `{page, bbox}`，PDF 点数和左上角原点。引用需覆盖真值登记的局部文本区域，并处于指定上下文区域内。
- `segment` 沿用候选结果中实际的逻辑表标识。评分只比较指定观测同组或分组的关系，标识文字可由运行决定。

每个观测及分段检查等权。全部必需字段通过才给该项分。错误确认、显式延期、正确保留未决、缺交、重复和范围外输出有各自的计数。CLI 输出分组统计及逐项差异，满分时退出码为 0。评分模块和这些回放不启动 Hermes 或项目服务，不调用模型，不访问数据库、MinIO 或队列。
