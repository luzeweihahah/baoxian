---
name: insurance-formula-extraction
description: Extract evidence-backed insurance product formulas in a verified task, compare terms and brochure, and check cash-value fits against original cells.
---

# 保险产品公式提取

## 阅读和覆盖

1. 用 `list_formula_sources` 核对产品范围、资料类型、layout 版本、可读页及缺页。沿用返回的 `document_id`，正式文档用 JSON 数字，留存附件用原始字符串。先用 `read_formula_layout(document_id)` 看条款章节及表格概况，再读责任页、交叉引用、释义和例外。逐责任提取结果量、表达式、变量、单位、条件、时点和例外。跨页要读到规则结束；缺页、OCR 疑点或无法证明适用版本时，记录未决点。
2. 完整条款可独立支持已闭合的规则。条款引用费率或现金价值时，补读有关的同版费率/现价 layout，识别坐标轴、适用条件、计价基准和表注，保留查表关系。按页浏览 layout 后，用 `read_formula_layout` 的 `table_id`、`rows`、`columns` 读取需要的网格；区间用零基半开范围。
3. 涉及分红、万能账户、总利益演示或条款仍有口径歧义时，补读同版说明书相应章节、表格和表注。核对规则、变量、分支、年度时点、表注和只在说明书中出现的计算口径。演示假设、情景数值与合同确定性规则分别标明，红利可为零时保留该条件。两处有冲突时引用双方证据并标记 `needs_review`。
4. 任务标明 `compare_brochure: true` 时，逐项记录该产品的同版覆盖对照。区分 `terms_covered`、`supplemental`、`conflict` 和 `unknown`，演示资料标 `kind: illustration`。缺文档、缺页、歧义、无公式均在覆盖回执中说明。用证据说明条款公式已闭合时，允许只用条款提交该项公式。
5. 遇到错列、OCR 疑字、布局截断或公式符号不清时，调用 `read_formula_original` 核对原页文字或返回的图像路径。有图像路径时可使用可用的图像查看工具。留存附件使用字符串标识，可以写入覆盖报告，正式公式只引用已归属的产品文档。

## 现金价值的拟合及原表回验

- 确认保险年度与时点、保额或保费基准、币种、固定条件（如性别、投保年龄和交费期）、不同保证口径及适用范围。原表空格、破折号和零各按实际含义处理。先记录查表和未决项，再根据观测选择拟合或保留查表。
- 调用 `normalize_formula_table`。例如 `segments: [{"id":"segment-1","conditions":{"sex":"女","entry_age":35},"measure":{"quantity":"cash_value","denominator":"sum_assured","basis":"1000","unit":"元"},"regions":[{"table_id":"实际表ID","mode":"enumerated","rows":[1,11],"columns":[1,2],"row_axes":{"policy_year":{"column":0,"integer":true}}}]}]`。交叉表用 `mode: cross`，用 `column_axes` 绑定表头行；合并或续表依据可在 region 通过 `header` 指明已读的表头 `table_id` 和 `column_start`。无法确定解释时在 `unresolved` 给出表格区域、原因和证据。
- 先选保留点，再拟合。尽量覆盖首尾段、交费结束、给付切换和曲线突变附近；段端点单独核对原表，插值的保留点需有两侧训练点。一种候选是按固定条件的一维分段线性插值。调用 `validate_cash_value_fit`，提供 `normalization_id`、`segment`、`axis`、其余全部固定 `conditions`、`holdout` 和按原表舍入或验证目标确定的 `absolute_tolerance`。其回执含拟合点、保留点原值、预测、残差、相对误差、坐标和拟合范围。
- 其他拟合方式也可提交。给出可复算表示并核对同版原表的独立保留点。将拟合参数、适用边界、单位和基准、误差、表格位置及未决点纳入定义；超误差、未验证的条件或证据不足时保留查表并标记待核实。已测试范围内的近似关系也须标明是观测近似。

## 提交

`submit_formula_draft` 接受 `formulas`、`coverage` 和可选的 `complete_document_ids`。重复提交用完整草稿替换前次草稿。只有确实穷尽公式范围、读取该文档每页的 layout 并核对表格时才报告文档完整。仅浏览目录、只读原件或按需补读时省略该文档的 ID。无可提交公式时仍提交覆盖回执。

每项公式使用以下字段：

- `document_id`、`topic`、`title`、`source_text`。主题使用产品本身的用语。独立给付责任可分别提交，单个计算规则的适用分支同列。
- `definition` 是含正整数 `version` 的对象。按原文填 `result`、`unit`、可读 `expression`、`variables`、`branches`、`lookups`、`exceptions`、`unresolved` 等。可选结构取决于证据。待补读的费率/现价留明确查表变量。
- `review_status` 为 `supported` 或 `needs_review`。
- `source_position` 含 1 基 `page`、对象 `location` 和对象 `result_location`。用主规则原件位置及结果量的原文定位（原页坐标或稳定的原件文字区间）。避免用主题、layout 块 ID 或表 ID 当作稳定位置。定位应区分同一段中的多个结果量。
- `evidence` 每项含 `document_id`、`page`、`reference`、`quote`、`role`。主引用用 `primary`，与主文档和锚点同页。用正文、上下文或表格位置说明变量定义、查表、限制和演示。runtime 补入可信版本与哈希。
- `coverage` 按规则写 `topic`、`status`、原因、需要补读的材料以及 `references`。每处位置含 `document_id`、`page`、`reference`。

在提交前用 `read_formula_layout` 读到每个引用所在的页。引用表格时再调用该工具读取所需行列。原件复核可补充解释，引用使用 layout 返回的实际 ID。`reference` 是 JSON 对象。按实际工具结果替换下列示例中的 ID 和坐标。

- 正文 `{"block_id": "block-123"}`，上下文 `{"context_id": "c4"}`。
- 单元格 `{"table_id": "table-123", "row": 2, "column": 4}`，表格区间 `{"table_id": "table-123", "rows": [2, 5], "columns": [4, 6]}`。

提交失败时按回执的 `next_read` 补读并改正第一处引用，再提交。证据缺失的规则可保留在覆盖回执中，说明缺口。

## 已核对的参考模板

模板提供组织方式。结合输入独立识别新业务主题、运算及分支。

- [模板索引](references/templates/index.md)
- [三项取最大值、可选附加给付和说明书覆盖](references/templates/benefit-and-brochure-coverage.md)
