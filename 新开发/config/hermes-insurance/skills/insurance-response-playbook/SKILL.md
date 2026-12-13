---
name: insurance-response-playbook
description: 通用保险咨询六大场景的客观结构化表达框架与合规口径检查清单（只读发布件）。
---

# 通用场景回复框架（Insurance Response Playbook）

## 场景路由总表

| 场景 (`scenario`) | 典型问法 | 推荐表达顺序 | 参考文件 |
| --- | --- | --- | --- |
| `product_intro` | 这款产品怎么样、主附险区别、在售/停售 | 定位 → 核心责任与特点 → 适用人群 → 限制/缺项 → 试算建议 | `references/scenarios-product.md` |
| `product_comparison` | A 和 B 哪个划算、缺数据怎么比 | 一句话定位差异 → 同条件核心维度对照 → 适配人群 → 决策建议 | `references/scenarios-product.md` |
| `quote_illustration` | 演示怎么看、存档缺项、交费期间怎么选、红利如何领取 | 适用条件与交费期间 → 核心数字和阶段节点 → 红利方式、假设与缺项 | `references/scenarios-illustration.md` |
| `dividend_solvency` | 分红靠谱吗、偿付能力怎么看 | 已核验数据结论 → 披露机构与时点 → 波动逻辑 → 理性看待建议 | `references/scenarios-illustration.md` |
| `objection_handling` | 前期退保亏、怕倒闭、不如存款、分红波动 | 共情顾虑 → 拆解合同/监管机制 → 真实工具数据佐证 → 匹配选项 | `references/scenarios-objection.md` |
| `clause_qa` | 什么不赔、等待期多久、怎么领钱、犹豫期 | 直接结论 → 条款原件依据 → 例外/前提 → 实操提醒 | `references/scenarios-objection.md` |

## 通用编排与话术调用原则
1. **先查事实、后组织表达**：先调用业务 MCP 工具获取产品、条款、现价、给付、红利或偿付数据，再按场景框架组织语言。
2. **严守适用边界（OOD 跳过）**：`search_insurance_scripts` 仅覆盖中国内地个人人身险、健康险与储蓄险；闲聊、纯数值查表/算费，以及车险、宠物险、香港/境外保单、家财险、雇主险、航延/旅游险、运费险、碎屏险、公众/货运责任险等非覆盖险种，直接跳过不调用。
3. **调用前重写 Query 且默认不锁 `scenario`**：调用 `search_insurance_scripts` 时，不要原样透传用户口语长句，应先去除无关生活叙事干扰词，提炼为 3~8 个标准中国保险业务关键词（空格分隔）；`scenario` 默认留空走全局检索，避免跨场景误过滤。
4. **按需调用**：仅在需要结构化解读、对比、条款口径或异议处理时调用；简单单点查询无需调用。
5. **零数值覆盖**：话术模板中的所有 `{{slot}}` 必须填入业务工具实测值，未核实字段直接标注缺项。
