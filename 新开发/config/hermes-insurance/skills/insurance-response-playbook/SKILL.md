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
| `quote_illustration` | 演示怎么看、回本节点、交费期权衡 | 核心数字结论 → 投保条件与基数 → 阶段节点 → 流动性与非保证提示 | `references/scenarios-illustration.md` |
| `dividend_solvency` | 分红靠谱吗、偿付能力怎么看 | 已核验数据结论 → 披露机构与时点 → 波动逻辑 → 理性看待建议 | `references/scenarios-illustration.md` |
| `objection_handling` | 前期退保亏、怕倒闭、不如存款、分红波动 | 共情顾虑 → 拆解合同/监管机制 → 真实工具数据佐证 → 匹配选项 | `references/scenarios-objection.md` |
| `clause_qa` | 什么不赔、等待期多久、怎么领钱、犹豫期 | 直接结论 → 条款原件依据 → 例外/前提 → 实操提醒 | `references/scenarios-objection.md` |

## 通用编排与话术调用原则
1. **先查事实、后组织表达**：先调用业务 MCP 工具获取产品、条款、现价、给付、红利或偿付数据，再按场景框架组织语言。
2. **按需调用 `search_insurance_scripts`**：仅在复杂解读、对比或异议处理时调用；简单单点查询无需调用。
3. **零数值覆盖**：话术模板中的所有 `{{slot}}` 必须填入业务工具实测值，未核实字段直接标注缺项。
