# 同版接入与列绑定

## 辨认来源

已有产品从 `build.PRODUCTS` 找存档，从 `live.TARGETS` 找隔离产品、发布号和登记号。引擎取 `live.PINNED_ENGINE` 对应的 `新开发/.runtime/illustration-review/engine-<提交>/baoxian_api/`。冻结引擎和当前演示补充代码分别核对。外部接入、独立核验及正式发布见 [外部 Codex 资料接入](../../../docs/0.项目整体/外部Codex资料接入.md)。本机 Hermes 只消费已发布资料。

同一产品核对当前发布的条款、说明书、费率和现价。PDF 相同也可能更新了解析布局。先比较文档版次、原件摘要和布局身份，按变化范围处理。已有登记的批量换版走 [换版与影响评估](refresh.md)。

- 表头或行列坐标变化，程序对账原文、相关公式块和数值。内容相同时更新引文与坐标，保留可复用的同版数值资产。
- 金额、单位、责任或选项变化，追到受影响的公式、计价分母、交费选项和红利场景，更新对应绑定与对照样例。
- 仅页面存档滞后，直接走 [存档复验](test-record.md)，不用重提所有说明书。旧回执及已发布登记保留。

核验批次首接按 [worker 入口](worker.md) 取证。已有独立冻结 manifest 的其他任务可用 `offline_intake.py` 的 `--manifest <已有清单> card` 或 `handoff`，再用 `evidence --asset-id <资产ID> --filter 'page=6' --limit 5 --budget 6000`。按 cursor 翻页。两种入口选一种。矩阵本地全量核对，只展开差异位置。

## 从来源到业务入口

1. 选同版 `premium_rate`、基础现价、增额现价、交清净费率等真实角色。区别保费、基本保额、年度流量、累计余额与给付金额。按 [交费与保障条件](conditions.md) 取目标坐标，按 [红利方法](dividends.md) 分开参考案和目标案。年度末和事件当日现价分别处理。
2. 按 `table_key + case_id` 定表，`region` 定原文与坐标，`headers` 保留多重表头，`column_key` 关联叶列。已有结果用 `metric/path`，新给付用 `benefit_result/result_key + facts`，加总用 `sum`，逐年累计用 `cumulative`。累计列不再二次累计。缺依据用 `unavailable/reason`。
3. 提取正常演示时，只引用说明书中决定该公式的分支条件和算法，必要时补同版条款。不要把复效、减保或理赔流程带入无关的普通演示。保存页、块或原格及版次供追溯，原文与解释分开。年龄、年度、常规保费等通用列复用已有字段。无须为每列重复写相同单位、场景和证据。
4. 固定演示引擎用 `ExternalFormulaPublication` 读取同版数值与公式发布，`IllustrationRegistration` 定义展示登记。`full_illustration_cli schema/validate` 可离线看结构。审阅后的独立登记走 `FullIllustrationPublication.publish`，修订布局用 `save_reviewed_layout`，读取走 `read/wrap_reader`。只读任务跳过写入。
5. 接入后同步产品目录、交费规则和必要的红利方式。用产品搜索和 `live.run_trial` 验证真实选表，再对受影响场景做 [出表验收](demo.md)。报价、单年查询、完整演示分别使用当前环境实际提供的工具。报价不能证明整表已接通。

首次接入也可先用 [#266 的独立预览流程](intake-example.md)，将费率选项随候选包交付，单独进程叠加到现有只读目录。离线登记号只在本候选中使用。若表跨页，检查续页首行实际内容，首行已是数值时按原业务键接回。先在原案投保条件下核整表，再用不同交费期间、年龄及变化金额检测分支，特别留意按保额和按保费两种输入。

## 一列如何落到产品

#23 第二张表，按年初年龄判断未满 18 周岁。基础身故取累计已交保费与基础现价较大值。说明书第 4 页第（1）项说明该分支的增额身故取累积交清增额现价。合计取同年度两项之和，保证列增额为零。参考 `normal_display.py` 和 `test_normal_display.py`。固定年龄、性别和交费期，只改保费，检查依赖列是否一同变化。
