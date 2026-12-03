# 新增能力介绍：保险 Agent 双入口、原生 Hermes Gateway 与多租户 MCP 服务

> 状态：现行
> 所属层级：Agent 与应用交互层（多租户认证、原生会话网关、试算方案管理、独立网页与 WorkBuddy MCP）
> 相关现行契约：[保险 Agent 对话 HTTP 契约](../0.项目整体/保险Agent对话HTTP契约.md) · [MCP 能力与租户解耦方案](../0.项目整体/MCP能力与租户解耦方案.md) · [保险助手 SOUL 模板](../../config/hermes-insurance/SOUL.md)

---

## 一、相对 `main` 分支的演进背景

在 `main` 基线中，系统仅提供面向内部采集运维人员的单一管理中台（使用单一环境变量 `INTERNAL_API_TOKEN` 鉴权），既没有面向保险咨询与精算试算的对话服务，也没有供桌面智能体客户端（如 WorkBuddy）接入的 MCP 协议层或多租户数据隔离机制。

`zxx060204/新书接入` 分支完整构建了**“业务能力解耦 + 租户身份隔离 + 独立网页与本机 MCP 双入口协同”**的应用服务体系：
1. 实现**本机多租户客户端凭证签发与轮换体系**，按 `(tenant_id, principal_id)` 隔离会话、方案、结果与采集回执；
2. 实现**版本化试算方案（Quote Case）与原精度结果存档服务**，支持同一主体跨客户端（如 WorkBuddy 与浏览器）读写协同；
3. 将在线保险对话执行切换至**固定版原生 Hermes Gateway**，通过 `baoxian-insurance` 插件注入 10 项保险会话工具并装配专用版本化 `SOUL.md`；
4. 提供 **WorkBuddy 双模式 stdio MCP 连接器**（默认业务连接器 15+2 工具 + 可选助手连接器 3 工具）与 **React 独立保险对话工作台 `/insurance`**。

---

## 二、核心模块与代码入口

| 模块文件 | 核心职责 |
| --- | --- |
| [identity.py](../../apps/backend-python/baoxian_api/identity.py) / [client_credentials.py](../../apps/backend-python/baoxian_api/client_credentials.py) | 租户主体模型 `TenantPrincipal`、令牌摘要校验及 `issue` / `rotate` / `revoke` 凭证管理 CLI |
| [insurance_profiles.py](../../apps/backend-python/baoxian_api/insurance_profiles.py) | 解析 `INSURANCE_HERMES_PROFILES` 运行表，将不同租户路由至各自隔离的运行目录、`hermes-home/` 与 Gateway 端口 |
| [insurance_service.py](../../apps/backend-python/baoxian_api/insurance_service.py) | 供 HTTP、会话插件与 MCP 共用的产品搜索、资料诊断、正文分页读取与确定性试算门面服务 |
| [quote_cases.py](../../apps/backend-python/baoxian_api/quote_cases.py) / [quote_case_routes.py](../../apps/backend-python/baoxian_api/quote_case_routes.py) | 基于业务 SQLite 的试算方案乐观锁多版本管理、按版本试算及带原精度现价归档的结果持久化 |
| [insurance_gateway.py](../../apps/backend-python/baoxian_api/insurance_gateway.py) / [agent_runtime/gateway_client.py](../../apps/backend-python/baoxian_api/agent_runtime/gateway_client.py) / [agent_runtime/insurance_plugin.py](../../apps/backend-python/baoxian_api/agent_runtime/insurance_plugin.py) | 原生 Hermes Gateway `/v1/runs` 调用、admission 权属核验、10 项会话工具插件挂载、SSE 转发与回合取消 |
| [insurance_conversation.py](../../apps/backend-python/baoxian_api/insurance_conversation.py) / [conversation_materials.py](../../apps/backend-python/baoxian_api/conversation_materials.py) / [conversation_crawl.py](../../apps/backend-python/baoxian_api/conversation_crawl.py) | 会话业务存储 `conversations.sqlite3`、进程内会话兼容恢复、正文取证与受控租户采集提交（含同回合未确认恢复） |
| [insurance_conversation_migrate.py](../../apps/backend-python/baoxian_api/insurance_conversation_migrate.py) | 将旧单用户会话安全备份并显式迁移至指定租户与主体，隔离各租户 Hermes 工件目录 |
| [insurance_mcp.py](../../apps/backend-python/baoxian_api/insurance_mcp.py) | 官方 `mcp` SDK 实现的本机双模式 stdio MCP Server（默认业务模式 + `--assistant` 对话助手模式） |
| [hermes-insurance-gateway.py](../../scripts/hermes-insurance-gateway.py) / [SOUL.md](../../config/hermes-insurance/SOUL.md) | 专用 Gateway 启动器、插件自动安装及保险助手人格与回答深度设定 |
| [InsuranceConversationPage.tsx](../../apps/web/src/InsuranceConversationPage.tsx) | 独立网页对话工作台 `/insurance`（客户端令牌输入、方案加载、保存结果读回、流式对话与原生会话续接） |

---

## 三、双入口协同架构

```mermaid
flowchart LR
    subgraph Clients["双入口客户端（同一租户 & 同一主体共享数据）"]
        WB_Biz["WorkBuddy 桌面端<br/>默认业务 MCP (stdio)"]
        WB_Ast["WorkBuddy 桌面端<br/>可选助手 MCP (--assistant)"]
        Browser["独立网页工作台<br/>GET /insurance (SSE / JSON)"]
    end

    subgraph APIServer["FastAPI 业务后端 (127.0.0.1:3001)"]
        Auth["租户客户端凭证鉴权<br/>INSURANCE_IDENTITY_DB"]
        BizRoutes["产品 / 资料 / 精算 / 给付路由<br/>& 方案/结果 SQLite (INSURANCE_BUSINESS_DB)"]
        ConvRoutes["保险会话与租户采集路由<br/>/api/insurance/chat & /conversations"]
    end

    subgraph TenantGateways["按租户隔离的原生 Hermes Gateway 群"]
        GW_A["Tenant A Gateway (:18642)<br/>hermes-home/state.db + conversations.sqlite3<br/>baoxian-insurance 插件 + SOUL.md"]
        GW_B["Tenant B Gateway (:18643)<br/>独立目录、队列、压缩与工件隔离"]
    end

    WB_Biz -->|"Bearer Client Token"| Auth
    WB_Ast -->|"Bearer Client Token"| Auth
    Browser -->|"Bearer Client Token"| Auth

    Auth --> BizRoutes
    Auth --> ConvRoutes
    ConvRoutes --> GW_A
    ConvRoutes --> GW_B
    GW_A -->|"共用只读数据与队列服务"| BizRoutes
```

---

## 四、能力详解

### 4.1 本机多租户客户端凭证与权限隔离

- **签发、轮换与撤销**：通过 `python -m baoxian_api.client_credentials --db <clients.sqlite3> issue <tenant> <client> --principal <principal>` 管理凭证。明文令牌仅在签发或轮换输出时展示一次，SQLite 库内仅存储哈希摘要、租户、主体、客户端标识、权限范围（`identity:read`、`insurance:calculate`）与可选过期时间；API 进程以只读方式查验凭证库。
- **严格主体边界**：所有租户接口直接从已认证凭证推导 `(tenant_id, principal_id, client_id)`，拒绝请求参数或报文体伪造身份字段；跨租户或同租户不同主体访问方案、结果、会话及采集任务时统一返回 `404`，防止越权枚举。

### 4.2 试算方案（Case）多版本管理与原精度结果存档

为了支持外部 Agent（如 WorkBuddy）先创建/调整方案并保存计算结果，再在网页 `/insurance` 打开核对或围绕该方案展开深度对话，平台提供独立的业务持久化层（默认位于 `<identity_db>.quotes.sqlite3`）：

1. **乐观锁方案修订**：
   - `POST /api/insurance/cases` 创建第 `1` 版方案快照；
   - `PUT /api/insurance/cases/{case_id}` 携带 `expected_revision` 提交完整产品与条件快照生成新修订，历史修订完整保留，并发版本过旧时返回 `409 revision_conflict` 及 `current_revision`；
   - 所有写操作按 `(tenant, principal, client, operation, request_id)` 保证幂等，同键同参重试返回原回执，同键异参返回 `409 request_conflict`。
2. **服务端权威重算与原精度归档**：
   - `POST /api/insurance/results` 接收 `case_id`、`revision` 与计算指令（`premium` / `years` / `full`），由服务端读取该版本条件与当前正式精算数据执行计算，持久化输入快照、所用费率/现价数据版本摘要及输出结果，返回不可变的 `result_id`。
   - 年度现价与退保金额在 SQLite 中同时归档**原精度十进制字符串**，对外公开响应统一格式化为一位小数，兼顾精算审计与界面一致性。

### 4.3 原生 Hermes Gateway 对话编排与 `baoxian-insurance` 插件

配置 `INSURANCE_CONVERSATION_DIR` 或多租户 `INSURANCE_HERMES_PROFILES` 后，新保险会话默认交由固定版原生 Hermes Gateway（`/v1/runs`）执行：

- **双库职责分工**：
  - **Hermes 原生 `hermes-home/state.db`**：作为 `conversation_id`、完整用户/助手/工具消息历史、同会话请求排队、24 小时请求键幂等、上下文自动压缩（`include_compacted=true` 溯源读回）及硬中断停止的唯一权威源；
  - **业务 `conversations.sqlite3`**：保存租户主体归属、当前选定产品或绑定方案修订（`case_id` + `revision`）、投保条件、本轮结构化试算结果 `result`、核验引文 `evidence` 及采集任务回执。
- **插件级安全认领与 10 项会话工具**：`InsurancePlugin` 在每次模型调用前与工具执行时校验原生 Gateway 的 `admission_id`、`execution_generation`、`authority_epoch` 与 `HERMES_HOME`，确保工具仅服务于已登记的活动保险回合。会话内挂载以下工具：
  - **目录与选品**：`search_insurance_products`、`select_insurance_product`（切换产品自动清空旧产品条件与证据）；
  - **公式与正文取证**：`read_insurance_evidence`、`diagnose_product_materials`、`read_product_document`（按章节或物理页读取正式条款/说明书，自动将页码与哈希写入回合 `evidence`）；
  - **确定性精算试算**：`calculate_insurance_premium`、`query_insurance_years`、`insurance_illustration`；
  - **受控官网采集（启用 `INSURANCE_CRAWL_ENABLED=1` 时开放）**：`submit_company_document_task`、`get_crawl_task`。仅 `INSURANCE_CRAWL_WRITERS` 白名单内的客户端允许提交；若入队确认丢失返回 `submission_unconfirmed`，同一回合内重试同一产品范围可按原请求键幂等确认或补入队。
- **流式传输、事件续订与平滑迁移**：
  - `POST /api/insurance/chat` 同时支持 JSON 同步回执（超等待窗口返回 `202 running`）与 `Accept: text/event-stream` 流式增量输出（断连自动触发原生取消）；
  - 额外提供 `GET .../turns/{turn_id}/events`（支持 `Last-Event-ID` 断点续订）与 `POST .../turns/{turn_id}/cancel`；
  - 版本化 [SOUL.md](../../config/hermes-insurance/SOUL.md) 规范保险助手按问题深度自适应回答并保留关键计算基数与换算过程；旧嵌入式会话可通过 `insurance_conversation_migrate` 备份并迁移至指定租户目录。

### 4.4 本机双模式 MCP 连接器与 `/insurance` 网页工作台

安装可选依赖 `pip install './apps/backend-python[mcp]'` 后，`python -m baoxian_api.insurance_mcp` 提供两种职责分明的 stdio 连接器（均锁定回环地址、禁用代理与重定向，同时输出 JSON 文本与 `structuredContent`）：

1. **默认业务 MCP 连接器（推荐外部 Agent 主用，无需启动 Hermes Gateway）**：
   - 开放 **15 项核心业务工具**：身份自查（`get_insurance_identity`）、产品检索与详情（`search_insurance_products`、`get_insurance_product`）、资料诊断与原文查阅（`diagnose_product_materials`、`read_product_document`）、三项利益试算（`calculate_insurance_premium`、`query_insurance_years`、`insurance_illustration`，均支持直接传参或传 `case_id` + `revision`）、合同事实给付计算（`calculate_insurance_benefits`）、四项试算方案管理（`create_insurance_case`、`list_insurance_cases`、`read_insurance_case`、`update_insurance_case`）及两项结果存取（`save_insurance_result`、`read_insurance_result`）；
   - 设置 `INSURANCE_CRAWL_ENABLED=1` 时额外开放 **2 项采集工具**（`submit_company_document_task`、`get_crawl_task`）。
2. **可选对话助手 MCP 连接器（`--assistant` 参数启动）**：
   - 开放 **3 项会话工具**（`insurance_chat`、`list_insurance_conversations`、`read_insurance_conversation`），与独立网页 `/insurance` 共享同一个原生 Hermes `conversation_id`，支持在浏览器发起对话后复制到 WorkBuddy 继续追问，或在 WorkBuddy 创建方案后在 `/insurance` 页面一键加载方案、读回存档结果并围绕该方案继续会话。
