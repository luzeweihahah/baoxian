---
name: insurance-formula-extraction
description: Extract product benefit formulas and their amount-changing conditions, compare same-version illustrations, and verify cash-value lookups or fits.
---

# 保险产品公式提取

外部 Codex 通过 formula_workflow extract 的 JSON 行会话或 --plan 读取同版布局、已核验数值表及来源回执，输出公式草稿、覆盖清单和验算回执。接入过程不调用本机 Hermes。

涉及说明书利益演示时，先看[演示条件与覆盖](references/templates/benefit-and-brochure-coverage.md)。区分交费期间与保险期间，分别提取红利分配形式和正文允许的全部实现方式。只交接正常演示列时，引用直接影响目标公式的分支及算法。完整条款提取仍按委托的责任范围执行。

1. **责任与结果清单。** 用 `list_formula_sources` 确认产品和版次，用 `read_formula_layout` 逐节读条款直至交叉引用、释义和跨页规则结束。列出任务内每个独立金额结果、主证据、分支与共享依赖；以实际责任确定覆盖分母。按[责任清单示例](references/templates/result-inventory.md)检查遗漏。原页符号或 OCR 有疑点时用 `read_formula_original` 补核，原件核读服务于业务证据，不另设独立 raw PDF 核验门禁。
2. **识别公式族与变体。** 读取[13 族目录](references/common-term-formulas-v1.md)，逐结果识别时点、年龄、累计保费、现价、已付、红利、周期给付、给付分支、满期、退保、净结算、减保及贷款算子。保留目录的 ID、版本和变体，产品差异进入参数与分支。覆盖自查逐一检查适用算子是否有 `common_formula_bindings`；未绑定时在定义的 `unresolved` 或覆盖原因说明不适用、证据不足或目录无变体。身故写了 max 表达式仍须检查 `payout_branch` 绑定；满期写了基本保额仍须检查 `maturity_amount` 绑定。程序仅核字段和引用，业务适用性由 Agent 自查及审阅确认。
3. **绑定参数与逐分支证据。** 每个绑定填写 `id/version/variant/target/inputs`，并在责任 `evidence` 引用参数、条件与规则的原文。核对 180 天从生效、复效或事件何者起算；周年日前后开闭及周岁口径；免责主体、期间、但书全文；状态改变后的资格、保费与现价；先扣再取大或先取大再扣的顺序。保证与增额可另付时各设结果，择一给付声明互斥。事件当日现价按合同输入，年度末现价按同版表，归零按条款。通用保全只在任务范围内或直接影响选定金额时纳入。完成标准是每个金额分支可追至原文与输入口径。
4. **显式依赖。** 为独立结果设置稳定 `result_key`，共享触发用 `group_key`。逐操作数列 `dependencies`：另一结果用 formula，保单实值用 policy_input，引擎换算用 engine，缺附表或规则用 missing 并填 `missing_inputs`。规则明确而实值尚未提供仍可 supported；规则歧义或必要证据缺失标 needs_review。直接查表的 `lookups` 记录时点、组成、维度、单位、分母及已读 normalization ID。费率换算交引擎。现金价值归一、拟合或补读时读取[现价流程](references/cash-value-workflow.md)，避免将局部拟合外推为全表结论。
5. **核验与任务范围。** 逐责任反查主规则、全部明示分支、单位、扣减和状态联动。要求说明书对照时区分 terms_covered、supplemental、conflict、unknown；演示标 illustration。覆盖回执区分已完成、待补读和待审理由。全页 layout 读取及表格核对完毕才声明文档完整。发布物的身份、字段和引用验证不替代公式业务审核。
6. **一次提交。** 按[提交 API 与证据字段](references/submission-api.md)组织完整草稿，调用 `submit_formula_draft`；失败按回执补读并修正，再完整替换。结束前提交已闭合公式及未决覆盖。外部 Agent 负责阅读、解释、绑定与业务自查；本地工具负责归一、数值核验和回执，兼容 CLI 负责装载已接收输入及提交，不重复推断条款。单项入库仅进入候选区。独立核验及产品级发布成功后，本机演示工具才能读取本版结果。

使用样例：条款身故责任先登记 death 结果，按原文绑定 payout_branch 的候选及扣减顺序，再将累计保费绑定 premium_paid、事件当日现价绑定 cash_value_at；已知保单实值写 policy_input，提交前逐分支反查免责但书。仅要求现价时，从现价流程读取同版表、归一和核验，提交 lookup 或已核验拟合及准确范围。复杂跨页或演示参照[模板索引](references/templates/index.md)。
