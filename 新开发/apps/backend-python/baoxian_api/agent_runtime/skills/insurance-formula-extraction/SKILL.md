---
name: insurance-formula-extraction
description: Extract product benefit formulas and their amount-changing conditions, compare same-version illustrations, and verify cash-value lookups or fits.
---

# 保险产品公式提取

## 从原件到草稿

1. 用 `list_formula_sources` 核对产品、版本、可读页和缺页。正式文档 ID 沿用 JSON 数字，留存附件沿用原始字符串。用 `read_formula_layout` 浏览条款目录后逐节阅读，追到跨页规则结束、交叉引用、释义和例外。对条款、说明书或现价的 OCR 疑点、缺字和不清晰的符号，用 `read_formula_original` 核对原页文字或图像。
2. **盘点产品责任。** 找出条款明确规定金额、比例、分段算法或查表方式的核心给付。逐项记上结果、原文位置、单位和会改变金额的时点、输入及跨条依赖。以本产品的责任和任务明确指定的计算场景确定覆盖分母。
3. **先适配通用公式，再提取产品差异。** 按[通用条款公式目录 v1](references/common-term-formulas-v1.md)查找金额依赖、给付分支和退保等结算。对已匹配的条款只绑定公式 ID、版本、变体、来源和参数，附本产品证据。累计保费、累计已领、起领日、现价组成与红利优先随使用它们的责任绑定。退保或贷款作为任务要求的独立结果时设一个结果键，仍引用通用算式。产品特有的触发、组成、状态和分支优先级逐一提取，即使其中的取大、累计或查表运算可复用。目录缺少适用变体时，在产品公式中保留有原件支持的差异。
   **把产品责任成组。** 相同结果的年龄、等待期、交费及领取频次写成分支。共享触发与计算依赖的结果共用 `definition.group_key`。可另付的保证和增额各保留结果键，对身故／全残等择一结算写清互斥与首次事件，核对可相加的范围。原件有特殊减保、状态变化和附加险依赖时随受影响的责任成组保留。
4. **按条款提交。** 提取通常适用的给付规则，按条款明示的条件、时点、例外和直接交叉引用保留必要分支。省略原文未规定的假想边界、同刻竞合和特殊核赔情形。条款所需的保费、保额、已领金额、指定时点现价和实际红利等实值写为变量及 `policy_input`，注明口径和时点。规则和所需输入的口径明确时标 `supported`。仅当条款规则有实质歧义、证据冲突或必需的规则、附表缺失，且影响适用或计算时，附原文并在受影响分支写 `unresolved` 和 `needs_review`。适用规则本身无从证明时，在覆盖回执说明。
5. **逐责任核对。** 核对主公式、条款明示分支、取大取小与扣减顺序、单位和原文位置。按条款核对红利、账户及保证与非保证的组成。同版说明书用于验证演示口径或条款引用的资料。若 `compare_brochure: true`，逐项对照用 `terms_covered`、`supplemental`、`conflict` 或 `unknown`，演示标 `kind: illustration`，冲突引用双方。

## 条款核对方向

- **给付与领取。** 核对实际存在的年金、生存、满期、身故、全残、护理、疾病和医疗责任。保留基数、时点、年龄或年度档位、比例、共享免赔、限额及会改变金额的限制。
- **红利、有效保额与现价。** 核对保证与非保证给付、保额递推及现金价值依赖。不同现价组成保留各自计价基准、原表引用与时点，并记录合计和归零条件。年度演示和条款时点按各自口径核对。
- **通用合同业务。** 理赔申请、受益人分配、先付后补、迟延给付、通用退费、贷款、自动垫交和保费调差保留原件供查询。只有任务明确验收相关业务计算，或该条文直接定义选定的产品利益金额时，才纳入计算范围。直接影响某项核心给付金额的条件随该项保存。产品特有的减保或万能账户计算按任务场景纳入。

对每个分支做一次原件反查：

- 条文若以某一事件为起点计数，记录原文给出的起算事件、计数单位、终点及包含关系。以该事件为锚点定义派生日期并供相关分支复用。
- 阅读与责任有关的免责条文，逐字带入免责的主体、期间、但书和例外。对改变是否给付的但书，在该给付的 evidence 单列含但书原文的块引用；一句被切成数块时连续引用至句末。条款标题、导语及后果段各自只证明其本句。将会取消或改变给付的事件及法律效果挂在受影响的给付或其被引用的前置条件上，附原页定位。派生给付是否同时为零，按原文处理。基本给付与另行增加的给付各自挂接免责并各有主结果，分别计量，保留独立触发及金额。
- 条款要求取事件当日现价时，将对应时点、组成和保司核定金额记为输入。年度末表按原表时点查值。按条款明示的归零条件处理。只有取值时点、组成或必需的查表规则无法确定时，才记录对应规则待核。
- 对每张所需附表核对已发布分段，按原件表头区分数值对象、每百元分母和适用条件。条款称谓与表名有别时，用条文、表头和同条件数值交叉核对，写明支持的对应范围及仍缺的证据。未取得折算表时，引用它的分支保留符号表达式，写明该分支当前无法求值，在直接依赖中声明 missing，并将本项及受其影响的结果标为 needs_review。条文仅指向附表时将未知函数写作查表，折算率的维度和乘算关系需有原件依据。另列可以凭已取表、保单输入或明确条文求值的分支。

## 费率依赖

条款以实付、应付或年交保费计算时，按条款记录对应的 `policy_input`。条款规则明确要求按费率表确定金额时，用 `read_published_numeric_table` 读同版表，引用其实际格值、口径及 `normalization_id`。费率换算仍由引擎处理，公式草稿提交条款或现金价值结果。

## 现金价值的拟合及原表回验

- 依任务目标和条款依赖选择需要核验的条件。现金价值文档的目录按批返回；跟随 `next_reads` 浏览剩余条目，先辨认各页表所属条件和计价基准，再决定要读的区域。页级读取提供表注和上下文。网格调用只登记回执 `rows` / `columns` 实际返回的区域；继续读取 `next_reads` 列出的剩余块，可按任务目标缩小范围。坐标始终是物理表的零基坐标。
- 同一业务分段可以按物理表、续页、交叉列区和行区分批归一化。数值格、轴标签、被合并覆盖的表头及其锚点均先读网格。续表继承表头须单独读取来源页和锚点，以实际条件及表注证明继承关系。带表注的条件和基准引用该页的 `context_id`。保额基准、年交保费基准、币种、每单位尺度和绝对金额分别照录，遇无法证实的换列、声明空格或表头保留未决。

- 确认保险年度与时点、保额或保费基准、币种、固定条件（如性别、投保年龄和交费期）、不同保证口径及适用范围。原表空格、破折号和零各按实际含义处理。先记录查表和未决项，再根据观测选择拟合或保留查表。
- 调用 `normalize_formula_table`。例如 `segments: [{"id":"segment-1","conditions":{"sex":"female","age":35},"measure":{"quantity":"cash_value","denominator":"sum_assured","basis":"1000","unit":"CNY"},"regions":[{"table_id":"实际表ID","mode":"enumerated","rows":[1,11],"columns":[1,2],"row_axes":{"policy_year":{"column":0,"integer":true}}}]}]`。交叉表用 `mode: cross`，用 `column_axes` 绑定表头行；合并或续表依据可在 region 通过 `header` 指明已读的表头 `table_id` 和 `column_start`。无法确定解释时在 `unresolved` 给出表格区域、原因和证据。
- 若任务列出已发布现价产物，用 `read_published_numeric_table` 按 artifact_id、segment 和 offset 读取。拟合使用回执的 `normalization_id`。提交查表结果时，`numeric_normalization_ids` 与 `definition` 同级，引用每个相关分段的已读证据。新条件使用 age、sex（male/female）、payment_years（趸交 0，一年交 1）、policy_year，人民币用 CNY，趸交按原件证据确认。
- 先选保留点，再拟合。对原表首尾、交费结束、给付切换、年龄换档和曲线突变，按固定条件检查边界两侧。有局部偏差、截断或归零时，按[现金价值边界修正](references/cash-value-boundaries.md)辨认适用年度并评估修正。段端点单独核对原表，插值的保留点需有同段两侧训练点。一种候选是按固定条件的一维分段线性插值。调用 `validate_cash_value_fit`，提供 `normalization_id`、`segment`、`axis`、其余全部固定 `conditions`、`holdout` 和按原表舍入或验证目标确定的 `absolute_tolerance`。同一文档内的同一分段若分多批，可附上 `additional_normalization_ids`，保证行列块互不重复。其回执含 `fit_id`、拟合点、保留点原值、夹点、预测、残差、相对误差、坐标和拟合范围。提交该项时可在公式对象放入 `cash_value_fit_ids`，并在 `evidence` 引用该表的已读位置，runtime 会把完整核验回执复制进 `definition.cash_value_checks`。
- 其他拟合方式也可提交。给出可复算表示并核对同版原表的独立保留点。将拟合参数、适用边界、单位和基准、误差、表格位置及未决点纳入定义；超误差、未验证的条件或证据不足时保留查表并标记待核实。已测试范围内的近似关系也须标明是观测近似。将原格出现跳点的年度限定在各自的条件或分段内，主分支按合同事件判断。提交前逐列代入跳点前一个年度，核对不同条件的表值与分支一致。用实际核对的原表起止行限定查表区间，按原值记录零值连续段。给付起始与保费入账等解释需有对应条文或表注。
- 写回 fit 结论时按各 `fit_id` 引用工具回执中的 `absolute_tolerance`、`max_absolute_error` 和 `status`。说明容差来自原表精度、任务目标或探索设定。有限留点复验只说明已测样本误差，整数保单年度按其原始格求值。

提交前按条件、文档、页及区域记录已覆盖范围和待补读范围。对尚未核实的条件保留回到原表的查表方式，避免将邻列、相邻年龄或续页的部分结果外推为整表结论。长任务应预留提交时间，在回合结束前提交已闭合的公式与未决覆盖。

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

## 已核对的参考模板

模板提供组织方式。结合输入独立识别新业务主题、运算及分支。

- [产品责任清单示例](references/templates/result-inventory.md)，用于核对给付分支、依赖和通用业务边界。
- [模板索引](references/templates/index.md)，用于给付跨页、说明书补充或现价拟合回验时。
