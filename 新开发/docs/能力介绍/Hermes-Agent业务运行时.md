# 新增能力介绍：Hermes Agent 业务运行时底座与任务工作流

> 状态：现行
> 所属层级：Agent Runtime 层（任务级智能体宿主、版本化修订工件与业务工具注入）
> 相关现行契约：[Hermes-Agent 接入规格](../0.项目整体/Hermes-Agent接入规格.md) · [Hermes 上游资料获取规格](../1.信息接入与资料获取/Hermes上游资料获取规格.md) · [Hermes 公式提取接入方案](../0.项目整体/Hermes公式提取接入方案.md)

---

## 一、相对 `main` 分支的演进背景

在 `main` 基线中，平台仅有早期的《总体架构（Pi Agent 与 Skill 产品方向）》概念设想文档，仓库内尚无任何 Agent 运行时代码实现。

在 `zxx060204/新书接入` 分支中，经技术选型与跨进程持久化验证，项目正式确立以 **Hermes Agent**（锁定官方快照 `04be1bc06ba9fb3a7326679b0036bb65daaeda85`）作为全项目统一 Agent 底座，并在后端构建了 `baoxian_api/agent_runtime/` 保险业务运行时层。该底座不仅支撑在线双入口保险对话（详见 [保险 Agent 双入口与多租户 MCP 服务](保险Agent双入口与多租户MCP服务.md)），还封装了面向复杂离线/后台数据加工的**三大任务型 Agent 工作流**：
1. **本地数值表核对、布局修订与归一化任务**；
2. **上游协会查证、官网目录检索与资料/披露获取任务**；
3. **产品条款公式与大现金价值表提取任务**。

---

## 二、核心模块与代码入口

| 模块文件 | 核心职责 |
| --- | --- |
| [agent_runtime/hermes_host.py](../../apps/backend-python/baoxian_api/agent_runtime/hermes_host.py) | 隔离 `HERMES_HOME` 装配、模型 Provider 注入、任务专用工具与原生工具集并存注册、迭代/时间预算控制与调用回执记录 |
| [agent_runtime/artifacts.py](../../apps/backend-python/baoxian_api/agent_runtime/artifacts.py) | 任务本地目录管理、Windows 扩展长路径（`\\?\`）兼容、串行化布局修订树 `revisions/`、`run.json` 与 `result.json` 读写 |
| [agent_runtime/runtime.py](../../apps/backend-python/baoxian_api/agent_runtime/runtime.py) | 本地数值表归一化任务入口 `run_numeric_table_task` 与 `read_numeric_table_task` |
| [agent_runtime/upstream.py](../../apps/backend-python/baoxian_api/agent_runtime/upstream.py) | 上游产品资料与保司公开披露采集任务入口 `run_upstream` |
| [agent_runtime/formula_extraction.py](../../apps/backend-python/baoxian_api/agent_runtime/formula_extraction.py) | 产品公式与现价提取任务入口 `run_formula_extraction` |
| [skills/insurance-formula-extraction/SKILL.md](../../apps/backend-python/baoxian_api/agent_runtime/skills/insurance-formula-extraction/SKILL.md) | 随包分发的保险公式提取专用 Skill、现价边界诊断指南、通用条款公式目录与输出参考模板 |
| [hermes-smoke.py](../../scripts/hermes-smoke.py) | 基于固定 Hermes 源码与本地受控/真实样本的冒烟回放脚本 |

---

## 三、架构设计与三大任务工作流

### 3.1 隔离宿主与工件安全机制（`hermes_host` + `artifacts`）

```mermaid
flowchart TD
    Caller["上层工作流 / CLI<br/>传入任务范围、资料引用与 Provider 配置"] --> Host["hermes_host.run_hermes()<br/>隔离 HERMES_HOME + 预算门控"]
    Host --> NativeTools["Hermes 原生工具集与 Skill 加载"]
    Host --> TaskTools["按任务作用域动态生成的业务工具<br/>（严格绑定当前任务目录/公司/文档 ID）"]
    TaskTools --> Artifacts["TaskArtifacts 本地工件库<br/>run.json / revisions/* / result.json / progress.jsonl"]
    Artifacts --> Verify["确定性引用与哈希校验<br/>通过后方可由上层事务写库或发布"]
```

- **职责边界清晰**：Hermes 主导多步推理、原页回查、异常诊断与结构组装；Python Runtime 仅对**参数合法性、作用域归属、原件/布局 SHA-256 存在性与数学拟合残差**执行确定性校验，不用僵化程序规则替代模型的语义理解。
- **状态隔离与可续跑**：每次任务绑定独立 `HERMES_HOME` 与任务目录，工具写入加锁串行化并自动处理 Windows 长路径。若模型回合超预算中断或未完成提交，已产生的 `revisions/`、`progress.jsonl` 与工具回执完整保留，后续运行可在同一任务目录基于最新修订继续。

---

### 3.2 工作流一：本地数值表任务（`runtime.py`）

用于让 Hermes 核对费率表或现金价值表 PDF 原页，修复复杂跨页或表头识别偏差，并输出 `numeric-table-v1` 归一结果。

- **Python 入口**：`run_numeric_table_task(task_id, goal, provider_config, pdf, layout, task_dir)` 与 `read_numeric_table_task(...)`
- **注入的任务工具（6 项）**：
  1. `describe_numeric_layout`：查看当前或指定 `version_id` 布局的物理表尺寸、结构状态、续表关系与页内上下文；
  2. `read_numeric_table`：按行列区间读取物理表二维网格切片；
  3. `read_numeric_pdf_region`：按页码与 PDF 坐标框 `[x0, top, x1, bottom]` 直接回查原件文字层或局部区域，核实可疑单元格；
  4. `revise_numeric_layout`：附带原页证据提交局部网格修订，生成不可变子版本 `revisions/<version_id>.json`；
  5. `convert_numeric_tables`：基于指定布局版本与显式 `segments` / `unresolved` 试运行转换为 `numeric-table-v1`，返回观测统计；
  6. `submit_numeric_table_result`：持久化最终选定的转换结果至 `result.json`。
- **终态分类**：按实际提交覆盖情况返回 `completed`、`partial` 或 `incomplete`，并标记 `submitted_this_run`。

---

### 3.3 工作流二：上游资料与保司披露获取（`upstream.py`）

将协会索引核查、官网目录查询和原件获取封装为作用域受限工具，由 Hermes 根据目标自主完成查询、补查、同名消歧与交接导出。

- **Python 入口**：`run_upstream(...)`（校验调用方传入的可信公司记录与任务范围 `ProductScope` / `DisclosureScope`）
- **产品资料任务工具（5 项）**：
  1. `lookup_product_index`：读取任务范围内本地产品主库记录、备案证据与最近资料状态；
  2. `read_association_index`：在授权类别内补查协会公开列表与详情证据；
  3. `query_product_catalog`：通过 `company_registry` 选择对应保司适配器查询官网目录（支持关键词与父行关联子目录跟进），写回逐类目录查证状态；
  4. `acquire_product_document`：复用与 BullMQ Worker 完全一致的备案归属核验与下载 Core，将原件保存至 MinIO 并登记 MySQL 文档版本与快照；
  5. `prepare_numeric_handoff`：为已归属的费率表/现金价值表导出同源 PDF、正式解析布局与交接清单 `handoff.json`，无缝衔接下游归一化。
- **保司公开披露任务工具（2 项）**：
  1. `query_company_disclosures`：查询目标期次的公司基本概况与偿付能力报告目录；
  2. `acquire_company_disclosure`：下载并校验披露 PDF 原件（含更正版识别），在任务目录生成结构化回执。

---

### 3.4 工作流三：产品公式与大现价表提取（`formula_extraction.py`）

结合专用业务 Skill `insurance-formula-extraction`，驱动 Hermes 对同版条款、说明书、已发布费率表和大型现金价值表完成规则提取与拟合验证。

- **命令行入口**：`python -m baoxian_api.formula_workflow extract TERMSNO --hermes-source ... --provider-config ... --output-dir ... [--compare-brochure] [--numeric-artifact-id ...]`
- **默认运行预算**：支持大表多批次读取，默认上限 `160` 轮迭代、`1200` 秒墙钟时间（可通过 CLI 或 Provider JSON 覆盖），实时写入 `progress.jsonl`。
- **注入的任务工具（按材料范围动态开放，最多 7 项）**：
  1. `list_formula_sources`：列出当前产品已验证同版文档、哈希、页数及已传入的发布数值表产物；
  2. `read_formula_layout`：分页/分块读取条款与说明书 `document-content-v1` 章节分块，或分批读取现价表 `mapping-input-v1` 目录与网格切片（单次受格数与字节上限保护）；
  3. `read_formula_original`：直接回查原件 PDF 指定物理页文本，核对临界时点、免责但书与脚注；
  4. `read_published_numeric_table`：仅在传入通过核验的 `--numeric-artifact-id` 时开放，按分段分页读取已发布的正式费率或现价观测；
  5. `normalize_formula_table`：对任务内分批读取的现价网格校验表头、轴、表注与格值并生成任务内归一批次；
  6. `validate_cash_value_fit`：合并同文档同条件的不同批次，对候选现价公式或查表规则执行独立留点残差回验，生成 `cash_value_fit_ids` 机器核验回执；
  7. `submit_formula_draft`：校验所有公式的不可变文档/布局引文存在性、通用公式绑定格式以及 `needs_review` 分支的显式 `missing_inputs` 声明，返回受信草稿交由上层事务写入 `product_formula`。预算耗尽未提交时跳过写库，确保数据库零脏写。
- **内置指引性 Skill（`insurance-formula-extraction`）概要**：
  - 任务启动时自动在隔离 `HERMES_HOME` 加载 [SKILL.md](../../apps/backend-python/baoxian_api/agent_runtime/skills/insurance-formula-extraction/SKILL.md)、[通用条款公式目录 v1](../../apps/backend-python/baoxian_api/agent_runtime/skills/insurance-formula-extraction/references/common-term-formulas-v1.md)、[现价边界修正指南](../../apps/backend-python/baoxian_api/agent_runtime/skills/insurance-formula-extraction/references/cash-value-boundaries.md) 与标准参考模板；
  - **条款侧**指导模型按“全量目录与原页巡检 → 核心给付责任盘点收束 → 优先绑定 `common-term-formulas-v1` 算子并按 `group_key` 组织互斥/累加关系 → 保单实值转 `policy_input`、实质缺证挂接 `missing_inputs` → 免责但书与同版说明书交叉反查”五步生成草稿；
  - **现价侧**指导模型分批读取网格与跨页继承表头、区分计价基数与零/空白语义，针对首尾 3 年及交费期满/起领拐点执行边界局部修正，强制在独立保留点（Holdout）调用 `validate_cash_value_fit` 获取机器回验回执，对超差或未测域保留同版原格回退（完整指引细则见 [条款公式体系与现金价值模型 §四](条款公式体系与现金价值模型.md#四现价与条款公式提取指引-skillinsurance-formula-extraction核心内容)）。

