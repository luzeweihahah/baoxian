# 现金价值按需流程

## 现金价值的拟合及原表回验

- 依任务目标和条款依赖选择需要核验的条件。现金价值文档的目录按批返回；跟随 `next_reads` 浏览剩余条目，先辨认各页表所属条件和计价基准，再决定要读的区域。页级读取提供表注和上下文。网格调用只登记回执 `rows` / `columns` 实际返回的区域；继续读取 `next_reads` 列出的剩余块，可按任务目标缩小范围。坐标始终是物理表的零基坐标。
- 同一业务分段可以按物理表、续页、交叉列区和行区分批归一化。数值格、轴标签、被合并覆盖的表头及其锚点均先读网格。续表继承表头须单独读取来源页和锚点，以实际条件及表注证明继承关系。带表注的条件和基准引用该页的 `context_id`。保额基准、年交保费基准、币种、每单位尺度和绝对金额分别照录，遇无法证实的换列、声明空格或表头保留未决。

- 确认保险年度与时点、保额或保费基准、币种、固定条件（如性别、投保年龄和交费期）、不同保证口径及适用范围。原表空格、破折号和零各按实际含义处理。先记录查表和未决项，再根据观测选择拟合或保留查表。
- 只有首次绑定且任务没有已接收的数值产物时调用 `normalize_formula_table`。例如 `segments: [{"id":"segment-1","conditions":{"sex":"female","age":35},"measure":{"quantity":"cash_value","denominator":"sum_assured","basis":"1000","unit":"CNY"},"regions":[{"table_id":"实际表ID","mode":"enumerated","rows":[1,11],"columns":[1,2],"row_axes":{"policy_year":{"column":0,"integer":true}}}]}]`。交叉表用 `mode: cross`，用 `column_axes` 绑定表头行；合并或续表依据可在 region 通过 `header` 指明已读的表头 `table_id` 和 `column_start`。无法确定解释时在 `unresolved` 给出表格区域、原因和证据。
- 若任务列出已接收或已登记的 v2 现价产物，优先用 `read_published_numeric_table` 按 artifact_id、segment 和 offset 读取。不得重新归一或先读取原 PDF；同一次读取复用产物与 layout 身份。拟合使用回执的 `normalization_id`。提交查表结果时，`numeric_normalization_ids` 与 `definition` 同级，引用每个相关分段的已读证据。新条件使用 age、sex（male/female）、payment_years（趸交 0，一年交 1）、policy_year，人民币用 CNY，趸交按原件证据确认。
- 先选保留点，再拟合。对原表首尾、交费结束、给付切换、年龄换档和曲线突变，按固定条件检查边界两侧。有局部偏差、截断或归零时，按[现金价值边界修正](cash-value-boundaries.md)辨认适用年度并评估修正。段端点单独核对原表，插值的保留点需有同段两侧训练点。一种候选是按固定条件的一维分段线性插值。调用 `validate_cash_value_fit`，提供 `normalization_id`、`segment`、`axis`、其余全部固定 `conditions`、`holdout` 和按原表舍入或验证目标确定的 `absolute_tolerance`。同一文档内的同一分段若分多批，可附上 `additional_normalization_ids`，保证行列块互不重复。其回执含 `fit_id`、拟合点、保留点原值、夹点、预测、残差、相对误差、坐标和拟合范围。提交该项时可在公式对象放入 `cash_value_fit_ids`，并在 `evidence` 引用该表的已读位置，runtime 会把完整核验回执复制进 `definition.cash_value_checks`。
- 其他拟合方式也可提交。给出可复算表示并核对同版原表的独立保留点。将拟合参数、适用边界、单位和基准、误差、表格位置及未决点纳入定义；超误差、未验证的条件或证据不足时保留查表并标记待核实。已测试范围内的近似关系也须标明是观测近似。将原格出现跳点的年度限定在各自的条件或分段内，主分支按合同事件判断。提交前逐列代入跳点前一个年度，核对不同条件的表值与分支一致。用实际核对的原表起止行限定查表区间，按原值记录零值连续段。给付起始与保费入账等解释需有对应条文或表注。
- 写回 fit 结论时按各 `fit_id` 引用工具回执中的 `absolute_tolerance`、`max_absolute_error` 和 `status`。说明容差来自原表精度、任务目标或探索设定。有限留点复验只说明已测样本误差，整数保单年度按其原始格求值。

提交前按条件、文档、页及区域记录已覆盖范围和待补读范围。对尚未核实的条件保留回到原表的查表方式，避免将邻列、相邻年龄或续页的部分结果外推为整表结论。长任务应预留提交时间，在回合结束前提交已闭合的公式与未决覆盖。
