# 工具提交与证据字段

## 提交

`submit_formula_draft` 接受 `formulas`、`coverage` 和可选的 `complete_document_ids`。重复提交用完整草稿替换前次草稿。只有确实穷尽公式范围、读取该文档每页的 layout 并核对表格时才报告文档完整。仅浏览目录、只读原件或按需补读时省略该文档的 ID。已发布费率表仅作为证据使用，省略其 ID。无可提交公式时仍提交覆盖回执。

每项公式使用以下字段：

- `document_id`、`topic`、`title`、`source_text`。主题使用产品本身的用语。独立给付责任可分别提交，单个计算规则的适用分支同列。
- `definition` 是含正整数 `version` 的对象。按原文填 `result`、`unit`、可读 `expression`、`variables`、`branches`、`lookups`、`exceptions`、`unresolved` 等。可选结构取决于证据。待补读的费率/现价留明确查表变量。
- 收束时为每条独立结果写稳定的 `definition.result_key`，在本产品内唯一，同一结果重提沿用。逐个核对表达式与分支的操作数，在 `definition.dependencies` 列出直接依赖；已核对且无依赖时填空数组。引用另一结果用 `{"kind":"formula","result_key":"…","name":"…"}`，引用保单实值用 `{"kind":"policy_input","name":"…"}`，明确交给精算引擎的换算用 `{"kind":"engine","name":"…"}`。按实际来源选取，已知年交保费可直接取自保单。缺附表或缺规则用 `{"kind":"missing","name":"…"}` 并标 needs_review。
- 必需的附表或计算规则缺证时，在 `definition.missing_inputs` 写 {"name":"缺失的证据","branch":"条款分支"}，提交入口绑定为树上的 missing 叶。仅有原文释义歧义，或同一缺口已通过直接公式依赖传递时，填空数组。
- 已发布表的直接依赖写在对应的 `definition.lookups[]`，注明输入量、适用分支、选段维度、单位和分母，并把实际读过的 `numeric_normalization_ids` 放在该 lookup 内。runtime 回填正式表引用。共享的现价规则只提交一次，多个条款结果可引用同一 result_key。费率表作为叶节点，换算留给引擎。
- 通用公式绑定使用 `definition.common_formula_bindings`。每项保存 `id`、`version`、`variant`、`target`、`inputs`。`target` 定位结果量或具体分支，`inputs` 绑定实际参数、公式输入和原件条件。原文依据放在该责任的 `evidence`。
- `definition.group_key` 在本产品内稳定。组内各独立结果沿用自己的 `result_key` 和主证据，声明结果之间的互斥、同付、共享依赖或状态联动。只被内部使用的量可记录在相应分支和变量中。
- `review_status` 为 `supported` 或 `needs_review`。
- `source_position` 含 1 基 `page`、对象 `location` 和对象 `result_location`。用主规则原件位置及结果量的原文定位（原页坐标或稳定的原件文字区间）。避免用主题、layout 块 ID 或表 ID 当作稳定位置。定位应区分同一段中的多个结果量。
- `evidence` 每项含 `document_id`、`page`、`reference`、`quote`、`role`。主引用用 `primary`，与主文档和锚点同页。用正文、上下文或表格位置说明变量定义、查表、限制和演示。runtime 补入可信版本与哈希。
- `cash_value_fit_ids` 可选，和 `evidence`、`definition` 同级。例如 `"cash_value_fit_ids": [1, 2]`。runtime 根据这些 ID 把已验证的回执写入 `definition.cash_value_checks`。
- `coverage` 按规则写 `topic`、`status`、原因、需要补读的材料以及 `references`。每处位置含 `document_id`、`page`、`reference`。

条款、说明书和现价引用用 `read_formula_layout` 读取对应正文、上下文或表格行列，原件复核可补充解释。已发布费率原格引用使用该观测回执的坐标。`reference` 是 JSON 对象。按实际工具结果替换下列示例中的 ID 和坐标。

- 正文 `{"block_id": "block-123"}`，上下文 `{"context_id": "c4"}`。
- 单元格 `{"table_id": "table-123", "row": 2, "column": 4}`，表格区间 `{"table_id": "table-123", "rows": [2, 5], "columns": [4, 6]}`。

提交失败时按回执的 `next_read` 补读并修正引用。费率引用未读时，用已发布接口补读相应分段，再选实际返回的原格。
