# 保险产品数据与智能体平台：整体能力介绍与分支差异总览

> 状态：现行
> 适用分支：`zxx060204/新书接入`（业务基线 `5b02f04`，合入远端 `main`）
> 比对基线：`origin/main`（`2b1a1ef`）及本地历史 `main`（`c07c172`）
> 不要据此实施：具体待决业务边界与验收范围以根目录 [PROJECT_STATE.md](../../../PROJECT_STATE.md) 为准。

本文档汇总 `zxx060204/新书接入` 分支相对于 `main` 分支的全部演进差异，介绍当前平台围绕 **Data → Knowledge → Tool → Agent** 构建的整体技术架构与业务能力，并提供各新增能力专项文档的阅读导航。

---

## 一、分支差异全景对比

### 1.1 Git 分支拓扑与变更规模

```mermaid
flowchart LR
    Base["2b1a1ef (原 origin/main)<br/>P1/P2 基础采集与原生解析基线"]
    Main["c07c172 (旧本地 main 归档)<br/>+2 提交：RAG 第一阶段试验<br/>（已按要求回退，未合入当前主线）"]
    Branch["5b02f04 + 本套文档 (新 main)<br/>+126 业务提交：全链路数据、公式、精算与双入口 Agent"]

    Base --> Main
    Base --> Branch
```

| 比对维度 | 原 `origin/main` (`2b1a1ef`) | 旧本地 `main` (`c07c172`) | `zxx060204/新书接入` 业务基线 (`5b02f04`) |
| --- | --- | --- | --- |
| 与共同基线提交差 | 基线（0） | 领先基线 2 个提交（`b777af7`、`c07c172`） | 领先基线 **126 个业务提交**（另含本套能力介绍文档提交） |
| 相对基线文件变更 | — | 14 个文件（新增 `rag*.py` 等 5 个文件） | **327 个文件变更**（`+89,443` / `-968` 行，不含本套文档） |
| 相对旧本地 `main` 差异 | — | — | **334 个文件差异**（`+89,451` / `-1,977` 行，不含本套文档） |
| 新增后端业务模块 | 0 | 4 个 RAG 模块（已明确回退） | **60+ 个 Python 模块/包**（含 `agent_runtime/`、`dividend/`、十家适配器、公式与精算引擎、MCP 等） |
| 新增前端核心视图 | 0 | 0 | **2 个核心业务组件**（独立对话页 `/insurance`、产品详情利益演示面板 `IllustrationPanel`）及多处中台增强 |
| 新增自动化测试 | 基线测试集 | `test_rag.py` | **50+ 个专项测试文件**与真实/受控回归夹具 |

> [!NOTE]
> 本地旧 `main` 分支比原 `origin/main` 多出的 2 个提交（`b777af7`、`c07c172`）为原生 PDF 向量召回（RAG 第一阶段）试验，已按用户决策在当前开发主线回退并保留归档标签 `archive/local-main-20261203`，详见 [PROJECT_STATE.md](../../../PROJECT_STATE.md)。`zxx060204/新书接入` 的全部业务演进均建立在 `2b1a1ef` 基线之上，并快进升格为新的远端 `main`。

### 1.2 从 `main` 基线到当前平台的能力跃迁

| 能力层级 | 原 `main` 基线能力（`2b1a1ef`） | 当前主线能力（`zxx060204/新书接入` → 新 `main`） |
| --- | --- | --- |
| **信息接入与官网采集（Data）** | 协会五类列表采集（停售同名合并）；仅友邦、国寿两家在售目录基础适配；单文件 20 MiB PDF 限制，不支持 ZIP | 协会按 `termsno` 独立建档并采集详情备案号与四类披露清单；共用目录遍历与完整备案号消歧；**十家寿险官网「产品基本信息」专用适配器**（在售+停售+行内历史）；现价 100 MiB / 费率 32 MiB 分级限额与 ZIP 解压验签；友邦公司公开披露采集 |
| **文档解析与数值归一（Data → Knowledge）** | 原生文字 PDF 输出 `mapping-input-v1` 与 `document-content-v1`；旧版 OCR 依赖未锁定扫描数值格网 | 升级固定 RapidOCR 3.10 + ONNX Runtime 1.32，支持扫描页数值格网提取、说明书标题恢复与协会留存页图布局发布；建立 **`numeric-table-v1` 本地数值表统一模型**与 `numeric_table_artifact` 归一产物发布/读回工作流，支持新书现价外部对账 |
| **Agent 运行时底座（Agent Runtime）** | 仅停留在早期概念文档（Pi Agent 设想），无代码实现 | 落地固定快照 **Hermes Agent**（`04be1bc0`）与 Python 业务宿主 `agent_runtime/`，实现隔离 `HERMES_HOME`、版本化修订工件及**本地数值表、上游资料获取、产品公式提取**三大任务工作流 |
| **条款公式与现价模型（Knowledge）** | 无公式存储、无条款结构化规则、无现金价值参数模型 | 新增 `product_formula` 表与不可变证据校验工作流；建立 **`common-term-formulas-v1` 版本化通用条款公式目录**；完成十家代表产品 **61 项条款公式（26 个责任组）** 与 **共用年度末现价模型 `cash_value_model`**（含原格回退零超差）入库发布 |
| **确定性精算与红利服务（Tool）** | 无保费换算、无利益演示、无给付计算、无分红接口 | 实现**产品利益演示引擎**（保费换算 `/premium`、指定年度查询 `/years`、完整逐年演示 `/full`、详情单轮问答 `/chat`）、**合同责任给付执行器**（`/benefits` 双摘要核验与拓扑求值）及**分红公告与同版说明书情景接口**（`/api/dividends/*`） |
| **双入口交互与多租户服务（Agent & App）** | 仅单一内部令牌管理中台 `/`，无外部 Agent 协议与会话服务 | 建立**独立网页 `/insurance` + 本机 WorkBuddy 双模式 MCP** 双入口架构；对话默认切至原生 **Hermes Gateway**（原生排队、幂等、压缩、SSE 续订与取消）；支持**本机多租户客户端凭证**、跨端共享**版本化试算方案（Case）**与原精度结果存档 |

---

## 二、平台整体架构（Data → Knowledge → Tool → Agent）

当前平台采用 **Python（FastAPI + BullMQ Worker + Hermes Runtime/Plugin + FastMCP）** 与 **TypeScript（React 数据中台 + 独立保险对话工作台）** 构建，将**确定性业务数据与计算**和**Agent 自主编排与自然语言交互**解耦：

```mermaid
flowchart TD
    subgraph Sources["外部公开数据源"]
        IAC["中国保险行业协会<br/>人身险产品索引 / 详情备案 / 官网名录"]
        Sites["十家寿险公司官网<br/>产品基本信息目录 / 在售与停售附件 / 分红公告"]
    end

    subgraph DataLayer["1. Data 层：采集、归属、解析与原始存储"]
        Worker["BullMQ 异步采集 Worker<br/>& Hermes 上游采集工具"]
        Catalog["共用目录遍历与备案消歧<br/>official_catalog / official_identity"]
        Storage[("MySQL (baoxian_product / baoxian_crawl)<br/>+ MinIO (原件 PDF / 快照 / Layouts)<br/>+ Redis (BullMQ 队列)")]
        Parser["PDF 与扫描件 OCR 解析<br/>document-content-v1 / mapping-input-v1"]
    end

    subgraph KnowledgeLayer["2. Knowledge 层：数值表归一、条款公式与现价模型"]
        Norm["本地数值表统一模型<br/>numeric-table-v1 / numeric_table_artifact"]
        Formula["通用条款公式与产品绑定<br/>common-term-formulas-v1 / product_formula"]
        CashModel["外部与共用年度末现价模型<br/>cash_value_model (切片多项式 + 原格回退)"]
    end

    subgraph ToolLayer["3. Tool 层：确定性精算、给付与业务管理服务"]
        Illus["产品利益演示引擎<br/>保费换算 / 指定年度 / 逐年演示"]
        Benefit["合同责任给付执行器<br/>双摘要锁定 / 责任组拓扑结算"]
        Dividend["分红信息只读服务<br/>官网实现率公告 / 同版说明书情景"]
        CaseSvc["多租户试算方案与结果服务<br/>SQLite 乐观锁修订 / 原精度归档"]
    end

    subgraph AgentLayer["4. Agent 与双入口交互层"]
        Gateway["原生 Hermes Gateway (租户隔离 Profile)<br/>baoxian-insurance 插件 + SOUL 设定"]
        WebAdmin["React 数据中台 (/)<br/>任务调度 / 资料解析 / 人工复核 / 详情试算"]
        WebChat["独立保险对话页 (/insurance)<br/>SSE 流式问答 / 方案加载 / 原生会话恢复"]
        MCP["本机 stdio MCP 连接器 (WorkBuddy)<br/>默认业务 MCP (15+2 工具) / 可选助手 MCP (3 工具)"]
    end

    IAC --> Worker
    Sites --> Worker
    Worker --> Catalog --> Storage
    Storage --> Parser --> Norm
    Parser --> Formula
    Norm --> Formula
    Norm --> CashModel
    Norm --> Illus
    Formula --> Illus
    Formula --> Benefit
    CashModel --> Illus
    CashModel --> Benefit
    Sites --> Dividend
    Parser --> Dividend

    Illus --> CaseSvc
    Illus --> Gateway
    Benefit --> MCP
    Illus --> MCP
    CaseSvc --> MCP
    CaseSvc --> WebChat
    Gateway --> WebChat
    Gateway --> MCP
    Storage --> WebAdmin
    Illus --> WebAdmin
```

### 核心架构原则

1. **证据链全流程不可变追溯**：从原件 `source_sha256`、来源 HTML 快照、解析布局 `layout_sha256`、归一表 `payload_sha256` 到公式 `definition/evidence` 双摘要校验，任何上游文档或规则变更均触发明确的版本隔离或待复核标记，杜绝静默错配。
2. **通用契约优先，拒绝产品硬编码提取**：官网接入共用分页、备案消歧和 ZIP/PDF 获取内核；资料解析、数值表归一（`numeric-table-v1`）与条款公式（`common-term-formulas-v1`）均采用版本化通用结构，原件无证据支撑的字段显式保留 `unresolved` 或 `missing_inputs`。
3. **Agent 推理与确定性计算严格分层**：Hermes Agent 与外部客户端（如 WorkBuddy）负责理解用户意图、检索候选、核查条款原文及补问缺失条件；保费换算、现价查算、合同责任给付求值与红利情景对账全部由后端 Python 确定性服务以 `Decimal` 精确执行。
4. **双入口同源共享**：独立网页 `/insurance` 与桌面客户端 MCP 共享同一套租户凭证体系（`INSURANCE_IDENTITY_DB`）、业务方案库（`INSURANCE_BUSINESS_DB`）以及原生 Hermes 会话历史（`state.db`），支持跨端创建方案、读取结果和无缝续聊。

---

## 三、新增能力专项文档导航

当前分支的全部新增能力按业务域拆分为以下 6 份专项介绍文档：

| 序号 | 新增能力域 | 专项介绍文档 | 核心覆盖范围 |
| :---: | --- | --- | --- |
| 1 | **信息接入与十家官网适配** | [信息接入与十家官网适配](信息接入与十家官网适配.md) | 协会 `termsno` 独立索引与详情取证、人工刷新 CLI、共用官网目录遍历与备案消歧、十家寿险专用适配器、分级限额与 ZIP 解压验签、保司公开披露 |
| 2 | **扫描件 OCR 与数值表统一归一化** | [扫描件OCR与数值表统一归一化](扫描件OCR与数值表统一归一化.md) | 本地 RapidOCR 3.10 扫描表格/标题恢复、协会附件布局持久化、`numeric-table-v1` 统一观测模型、`numeric_table_artifact` 发布读回与新书对账适配 |
| 3 | **Hermes Agent 业务运行时底座** | [Hermes-Agent业务运行时](Hermes-Agent业务运行时.md) | 固定版 Hermes 宿主封装、隔离 Profile 与版本化工件修订、本地数值表/上游资料获取/产品公式提取三大任务级 Runtime 与专用提取 Skill |
| 4 | **条款公式体系与现金价值模型** | [条款公式体系与现金价值模型](条款公式体系与现金价值模型.md) | `product_formula` 存储与依赖树、`common-term-formulas-v1` 通用目录、十款产品 61 项正式绑定、`cash_value_model` 共用年度末现价模型与原格回退 |
| 5 | **精算演示、给付执行器与分红服务** | [精算演示与给付红利计算服务](精算演示与给付红利计算服务.md) | 保费换算/指定年度/完整演示 API 与前端面板、合同责任给付确定性执行器（`/benefits`）、分红实现率公告与同版说明书历史情景预览 |
| 6 | **保险 Agent 双入口与多租户 MCP 服务** | [保险Agent双入口与多租户MCP服务](保险Agent双入口与多租户MCP服务.md) | 租户客户端凭证管理、原生 Hermes Gateway 集成与会话迁移、试算方案乐观锁修订与结果存档、双模式本机 MCP（15+2 业务工具 / 3 助手工具）与 `/insurance` 网页 |

---

## 四、新增存储结构、接口与命令行入口总表

### 4.1 数据存储扩展概览

| 存储实例 | 新增/变更结构 | 用途说明 |
| --- | --- | --- |
| **MySQL 产品库** (`DATABASE_URL`) | `product_index_record.detail_evidence`（新增 JSON 列）及 `source_key` 唯一键调整 | 按 `termsno` 独立保存协会详情最近尝试、备案编码证据与四类资料披露清单；取消停售同名归并 |
| **MySQL 产品库** (`DATABASE_URL`) | `product_formula`（[002_product_formula.sql](../../apps/backend-python/sql/002_product_formula.sql)） | 存储产品条款公式、通用绑定定义、依赖边、不可变布局引文证据及审核状态 |
| **MySQL 产品库** (`DATABASE_URL`) | `numeric_table_artifact`（[003_numeric_table_artifact.sql](../../apps/backend-python/sql/003_numeric_table_artifact.sql)） | 登记已核验发布的费率表/现价表 `numeric-table-v1` 产物元数据、布局快照键与观测计数 |
| **MinIO 对象存储** (`MINIO_BUCKET`) | `association-layouts/v1/...` 及归一产物内容寻址对象 | 在既有 `documents/`、`snapshots/`、`layouts/v1/` 基础上新增协会留存附件布局与归一整表不可变快照 |
| **本机身份 SQLite** (`INSURANCE_IDENTITY_DB`) | 客户端凭证表（`client_credentials.py`） | 保存租户（`tenant_id`）、主体（`principal_id`）、客户端（`client_id`）、权限范围与令牌摘要 |
| **本机业务 SQLite** (`INSURANCE_BUSINESS_DB`) | 试算方案修订表与保存结果表（`quote_cases.py`） | 保存多版本试算方案（`case_id` + `revision`）及带原精度现价与数据源摘要的计算回执（`result_id`） |
| **租户对话目录** (`INSURANCE_CONVERSATION_DIR` / Profiles) | `conversations.sqlite3` + `hermes-home/state.db` | 原生 `state.db` 维护会话 ID、完整对话轨迹、运行队列与压缩；应用库维护租户归属、当前产品/方案及结构化回合回执 |

### 4.2 新增 HTTP 路由概览

在 `main` 原有中台管理路由基础上，`zxx060204/新书接入` 新增了精算试算、分红信息、公开保险业务、试算方案及多租户对话路由群（完整参数与错误码见 [Python 后端接口契约](../0.项目整体/后端Python接口与测试行为映射.md) 与 [保险 Agent 对话 HTTP 契约](../0.项目整体/保险Agent对话HTTP契约.md)）：

| 路由分组 | 新增 HTTP 路径 | 功能摘要 |
| --- | --- | --- |
| **产品精算与给付** | `POST /api/products/{id}/illustration`<br/>`POST /api/products/{id}/illustration/premium`<br/>`POST /api/products/{id}/illustration/years`<br/>`POST /api/products/{id}/illustration/full`<br/>`POST /api/products/{id}/illustration/benefits`<br/>`POST /api/products/{id}/illustration/chat` | 产品详情交互演示、保费正反向换算、指定保单年度指标查询、完整逐年利益演示、基于合同事实的责任组给付执行、详情页单轮问答 |
| **分红信息服务** | `GET /api/dividends/disclosures`<br/>`GET /api/dividends/disclosures/{key}`<br/>`POST /api/products/{id}/dividends/preview` | 已登记保司红利实现率公告目录、官网实取或快照回放、同版说明书红利演示案例回放与单期历史情景预览 |
| **租户身份与产品资料** | `GET /api/insurance/identity`<br/>`GET /api/insurance/products`<br/>`GET /api/insurance/products/{id}`<br/>`GET /api/insurance/products/{id}/materials`<br/>`POST /api/insurance/products/{id}/materials/read` | 客户端凭证自查、公开产品检索与详情、四类资料披露/官网状态诊断、已归属条款与说明书按章节或物理页读取 |
| **试算方案与结果存档** | `POST /api/insurance/cases`<br/>`GET /api/insurance/cases`<br/>`GET /api/insurance/cases/{case_id}`<br/>`PUT /api/insurance/cases/{case_id}`<br/>`POST /api/insurance/case-calculations`<br/>`POST /api/insurance/results`<br/>`GET /api/insurance/results/{result_id}` | 创建与分页列出试算方案、读取指定修订、乐观锁更新方案、基于方案修订只读试算、服务端计算并归档原精度结果回执 |
| **保险对话与租户采集** | `POST /api/insurance/chat`<br/>`GET /api/insurance/conversations`<br/>`GET /api/insurance/conversations/{id}`<br/>`GET /api/insurance/conversations/{id}/turns/{turn_id}/events`<br/>`POST /api/insurance/conversations/{id}/turns/{turn_id}/cancel`<br/>`POST /api/insurance/crawl-tasks`<br/>`GET /api/insurance/crawl-tasks/{task_id}` | JSON/SSE 双模式保险对话、会话列表与回合证据读回、Gateway 原生事件流续订与回合取消、受控写权限下的租户官网资料采集提交与查询 |

### 4.3 新增 CLI 与运维脚本概览

| 命令入口 | 所属模块/脚本 | 主要用途 |
| --- | --- | --- |
| `python -m baoxian_api.association_operator` | [association_operator.py](../../apps/backend-python/baoxian_api/association_operator.py) | 获取协会详情验证码并在操作员单次输入后刷新指定 `termsno` 的详情备案与披露证据 |
| `python -m baoxian_api.catalog_acceptance` | [catalog_acceptance.py](../../apps/backend-python/baoxian_api/catalog_acceptance.py) | 按保司适配器执行可断点续跑的本地目录遍历、有界原件下载与 SHA-256 读回验收 |
| `python -m baoxian_api.numeric_artifact_workflow` | [numeric_artifact_workflow.py](../../apps/backend-python/baoxian_api/numeric_artifact_workflow.py) | `normalize-handoff`、`publish`、`read`：将上游交接与绑定转换为 `numeric-table-v1` 并登记发布至 MySQL/MinIO |
| `python -m baoxian_api.formula_workflow` | [formula_workflow.py](../../apps/backend-python/baoxian_api/formula_workflow.py) | `extract`、`read`、`tree`：驱动 Hermes 提取产品公式写回 MySQL、校验布局引用及查看公式依赖树 |
| `python -m baoxian_api.import_cash_release` | [import_cash_release.py](../../apps/backend-python/baoxian_api/import_cash_release.py) | 验证并导入外部现金价值拟合参数包至开发库 |
| `python -m baoxian_api.dividend` | [dividend/\_\_main\_\_.py](../../apps/backend-python/baoxian_api/dividend/__main__.py) | 采集并留存已登记保司官网的分红实现率公开公告快照 |
| `python -m baoxian_api.client_credentials` | [client_credentials.py](../../apps/backend-python/baoxian_api/client_credentials.py) | `issue`、`rotate`、`revoke`：签发、轮换和撤销本机多租户客户端凭证 |
| `python -m baoxian_api.insurance_mcp` | [insurance_mcp.py](../../apps/backend-python/baoxian_api/insurance_mcp.py) | 启动供 WorkBuddy 等客户端调用的默认业务 stdio MCP，或加 `--assistant` 启动可选对话助手 MCP |
| `python -m baoxian_api.insurance_conversation_migrate` | [insurance_conversation_migrate.py](../../apps/backend-python/baoxian_api/insurance_conversation_migrate.py) | 核对并备份旧单用户会话，将其显式迁移至指定租户与主体名下 |
| `python 新开发/scripts/hermes-insurance-gateway.py` | [hermes-insurance-gateway.py](../../scripts/hermes-insurance-gateway.py) | 安装业务插件与 `SOUL.md`，按单实例或 `--tenant` 启动固定版原生 Hermes Gateway |

---

## 五、当前验收基线与已知边界

1. **官网适配器通过标准与多格式待开发边界**：
   - **适配器通过标准**：统一限定从官网公开披露「产品基本信息」进入，须同时满足**完整遍历公开目录（核对源站总量/终点与历史子表）**、**代表性附件有界试点下载及全字节 `SHA-256` 读回成功**（无需盲目全量下载）、**共用目录与备案归属契约接入**以及**隔离 Worker + Hermes 双通道联验通过**。十家注册寿险适配器均已按此标准完成验收（离线适配器回归 112 项、专用 Worker 集成 39 项通过）。
   - **非 PDF 格式仍需开发**：当前正式存储与解析管线仅面向 `.pdf`；**`.zip`** 仅支持下载解压并持久化其中的 PDF 成员（原 ZIP 包归档、同包多产品/多历史版本自动归属及包内非 PDF 成员分流仍需开发）；源站实际存在的 **`.docx`/`.doc`（Word 条款/说明）、`.xlsx`/`.xls`（电子表格费率表，如工银安盛）、`.htm`/`.html`（网页框架现价表，如人保 108 条引用）** 的下载留存与结构化解析均尚未接入，详见 [适配器标准与格式边界](信息接入与十家官网适配.md#四适配器开发通过标准与非-pdf-格式待开发边界)。
2. **保司公开披露对标《新书逆向交付包 v1.1》的能力缺口**：
   - 对照 `新书逆向交付包_v1.1.zip` 中保司域的 **131 家保司覆盖、6 个逻辑实体（101 个字段）与 6 类对外工具**，当前分支的保司级公开披露仅在友邦 1 家完成了公司概况（6 项字段）与偿付能力摘要（3 项指标）的任务目录级离线试点，分红公告仅支持工银安盛、新华 2 家单页只读回放；在**保司覆盖广度、主档扩展字段入库、股东股权（`company_shareholder`）、分支机构网络（`company_org`）、连续多季度 20+ 项偿付能力与财务收益率指标（`company_risk`）、保司年度分红统计视图及 HTTP/MCP/对话工具暴露**上仍待系统建设，逐项对标见 [保司情况披露与新书 v1.1 对标缺口](信息接入与十家官网适配.md#五保司情况披露采集能力与新书逆向交付包-v11对标缺口)。
3. **公式、现价提取指引 Skill 与精算试算基线**：
   - 内置 `insurance-formula-extraction` 指引性 Skill，规范了条款核心责任收束、`common-term-formulas-v1` 通用算子绑定、免责但书反查、`missing_inputs` 缺证挂接，以及大现价表分批归一、交费/起领临界边界修正与独立留点（Holdout）拟合回验流程（详见 [提取指引 Skill 核心内容](条款公式体系与现金价值模型.md#四现价与条款公式提取指引-skillinsurance-formula-extraction核心内容)）。
   - 十家保司各一款同版代表产品已完成 **61 项常规条款公式（26 个责任组）** 与 **年度末现价模型（含同版原格回退零超差）** 入库发布，通过真实 MySQL/MinIO/FastAPI/MCP 的 2,040 项只读试算检查及给付执行器 63 组请求（217 条断言）对账；尚未发布对应产物的其余产品在试算时显式返回 `unavailable` 或具体缺项。
4. **双入口与多租户联验**：
   - 已完成本机多租户凭证、跨入口试算方案乐观锁读写、原生 Hermes Gateway 会话续接、桌面 WorkBuddy 连接器及 DeepSeek 真实模型合成样本联验；当前定位为本机可信环境多租户隔离，周期性自主整理记忆及未登记保司的扩展仍按授权推进。
