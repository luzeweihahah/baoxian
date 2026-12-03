# MCP 能力与租户解耦方案

> 状态：现行调研与待实施方案
> 更新日期：2026-12-03
> 用户已确认方向为默认 MCP 提供业务能力、租户持久化、Hermes 会话解耦并按需复用。本轮已实施 SOUL 更新。下列租户存储、接口及部署方案尚未实施，具体方案待确认。
> 依据为当前工作树、固定 Hermes 04be1bc、新书 v1.1 交付包及本次读取的官方公开说明。工作树另有并行开发改动，本报告以实际读取的代码为准。

## 结论

推荐形成三个清楚的边界。

1. 保险业务服务负责产品、资料、条件校验、费率换算、年度结果、完整演示和业务方案持久化。MCP 与网页都调用这层。
2. 租户访问层验证客户端凭证，并约束业务方案、私人材料、任务、结果及会话的归属。一个租户可以有多个客户端、业务方案和 Hermes 会话。
3. Hermes Gateway 是按需使用的对话执行层。网页以它组织对话，外部 Agent 默认直接使用 MCP 业务工具。外部 Agent 需要委托完整分析或续接保险助手时，可另外启用独立的助手入口。

默认 MCP 不需要 `conversation_id`，也不要求服务端生成一段 `answer`。它返回与工具职责对应的结构化数据、计算过程及必要状态，外部 Agent 自行组织回复。计算结果里的口径解释属于业务数据，可以保留；角色口吻、回答长度、必须展示哪些段落不应放进业务结果。

客户端绑定租户解决身份与归属，持久化还需要明确的业务对象。不能在租户下只存一份“当前产品与条件”，否则两个聊天或两个客户端会互相覆盖。建议用 `case_id` 表示一份可继续编辑的试算方案，用 `revision` 识别版本，保存的结果绑定当次条件及数据版本。简单查询仍允许一次传齐参数直接计算。

## 新书交付包与现行接口

### 材料及可确认范围

本轮只读 `C:/Users/zx/Desktop/新书逆向交付包_v1.1.zip`，SHA-256 为 `c03b556a987d795f63332333816b14e2d0a0fa25c59290dbb56f87ca2e4397cc`，与既有调研一致。原 Documents 路径本轮不存在，采用桌面副本。阅读包内 `docs/00`、`08`、`09`、`21`、`22` 及选定正常响应，检查 `workspace/engine_twin.py` 和 `engine_repro.py` 的入口，未执行包内脚本、未使用历史凭据。

包内是历史黑盒响应、复算与逻辑重建，不含新书生产后端源码或数据库迁移。尤其 `docs/21_证据分级.md` 和 `docs/22_本版修订说明.md` 明确将物理表、存储引擎、票据算法列为推断或假设。`engine_twin.py` 的 `quote`、`premium`、`reduce_plan` 是交付包作者的仿真入口，不能认定为新书内部函数。

本次另读取 [官方 MCP 指引](https://user.xinshu.co/skill.md)，文档版本为 `2026.12.01`，以及 [官方技术说明](https://xinshu.co/tech)。前者的工具参数仍以实际 `tools/list` 为准。本轮未重新授权、未执行付费业务调用，不把历史工具数量或历史返回当作本轮线上验收。

### 新书怎样暴露能力

| 能力 | 输入和结果 | 对本项目的启发 |
| --- | --- | --- |
| 连接与身份 | `mcp_health` 返回调用者身份摘要、平台与版本；身份由 OAuth 访问凭证建立 | 提供不泄露凭证的身份自查入口，便于客户端确认绑定的租户和权限 |
| 储蓄险搜索 | `search_invest_insurance` 接收关键词或筛选条件，返回产品条目与 `tcvf` | 产品发现可独立调用，不要求开始一段服务端聊天 |
| 条件准备 | `prepare_invest_insurance` 接收产品票据、年龄、性别、缴费期；返回候选或已收拢条件及 `tcd` | 条件合法性与缺项由业务服务表达，客户端 Agent 根据用户意图补齐 |
| 概览和明细 | `brief_invest_insurance`、`detail_invest_insurance` 接收确认条件、票据、保费及可选情景；分别输出概览和年度数据 | 业务返回允许包含说明文案，但无需服务端另维护一个聊天 Agent。我们的指定年度工具应继续只投影所需年度 |
| 健康险条件草稿 | `prepare/update/get_*_selection` 用 `session_id` 定位草稿、`revision` 防止旧版本覆盖 | 这里的 session 是业务草稿，不是 Hermes 或客户端聊天历史 |
| 确认快照及报价 | `confirm_*_selection` 生成 `selection_id`；保费、保障、病种等工具读取该快照 | 多种业务能力共享同一条件快照，避免从聊天文本反推条件 |

上表的现行公开调用约定来自 [新书官方 MCP 指引](https://user.xinshu.co/skill.md) §3–5；返回字段另在交付包中核对。`workspace/body_med_prep_101.json` 有 `session_id/revision/conditions/options/status`，`body_med_conf_101.json` 增加 `selection_id/confirmed_at`，`body_med_prem_102.json` 有 `items/total_premium/conditions_applied/rule_version`。`body_detail_1_101.json` 则有年度 `results[].data` 与附加责任 `extra`。这些字段证明可观察的业务状态与数值契约。

新书公开指南要求储蓄险按其票据流程调用，还在概览、资料时效等方面约束客户端展示。这些是该平台的产品选择。本项目可以复用“条件与结果解耦、业务状态可恢复”的设计，而保留直接报价、指定年度查询等已经明确的自主调用方式。无需照搬全套确认步骤、积分、禁止缓存或每次强制概览。

### 新书如何体现多用户

可确认的是 OAuth 请求身份、按账号使用的产品和条件票据、业务草稿与确认结果、用户级积分及授权管理。可以据此推断其业务请求具有账号上下文。公开资料不足以证明组织级 tenant 表、每账号独立数据库、RLS、容器隔离、票据 AEAD 算法或内部 Agent 编排。

交付包还有证据冲突。`docs/08` 对相同票据是否编码账号提出疑问，`docs/09` 与 `docs/21` 又归纳账号绑定；本轮读取的 `body_tok_cross_102.json` 只返回积分不足，不能独立证明跨账号隔离。`body_bind_age_101.json` 能证明该历史样本拒绝与条件票据不一致的年龄。本项目可依照官方现行契约实施对象归属校验，但不能声称已完整验证新书所有越权防护。

新书官网自述多源资料归一、统一计算和前后端共用口径，并把给付与分红差异配置化。能够借鉴的是公共业务引擎与多种入口分离的结构；内部计算顺序和物理实现仍不可见。[官方技术说明](https://xinshu.co/tech)

## Hermes 可复用范围及成熟度

详细版本与项目比较见 [Hermes 多租户公开方案调研](Hermes多租户公开方案调研.md)。本轮没有找到可直接替换本项目、已证实成熟的完整 Hermes 多租户开源底座。

| 对象 | 已有内容 | 采用判断 |
| --- | --- | --- |
| 官方 Hermes 固定 04be1bc | Profiles、profile 级 API key、multiplex 路由、原生 session/run、历史、幂等、并发队列及压缩 | 复用这些基础。终端用户鉴权授权仍由保险服务负责 |
| `eggyrooch-blip/hermes-multitenancy` | 飞书身份映射、profile、子进程、凭证 broker 与隔离实现；本轮仅见一次公开提交和零 release | 参考身份路由及生命周期，暂不作为项目依赖。作者 QA、锁文件版本及运行时 patch 仍需验证 |
| `outsourc-e/hermes-workspace` | 已发布多会话 UI；团队多租户仍为 roadmap，Gateway pool 文档为提案 | 可以借鉴界面与流式结果，不据多 Agent UI 认定租户隔离成熟 |
| 官方多租户议题 | OIDC、每用户容器等提案仍待决策 | 跟踪，不当作已交付能力 |

固定版 multiplex 文档明确不负责终端用户鉴权授权，部分工具注册和环境变量仍为进程级。官方安全策略也把 Hermes 定义为个人单租户 Agent。独立 profile 可以隔离正常的状态路径，但任意代码在同一 OS 用户下仍可能跨目录访问。[固定版 multiplex](https://github.com/NousResearch/hermes-agent/blob/04be1bc06ba9fb3a7326679b0036bb65daaeda85/website/docs/developer-guide/multiplexing-gateway.md) · [固定版安全策略](https://github.com/NousResearch/hermes-agent/blob/04be1bc06ba9fb3a7326679b0036bb65daaeda85/SECURITY.md)

## 当前项目需要改什么

| 现行模块 | 本轮源码事实 | 建议改造 |
| --- | --- | --- |
| `insurance_mcp.py` | 三个会话工具与三个直接试算工具同服；server instructions 仍优先指导会话续接 | 默认目录只提供业务能力，移除依赖 `answer` 的展示指令；可选助手 MCP 单独启用 |
| `illustration_tools.py` | 已独立提供保费、指定年度、完整演示；HTTP 和 Hermes 都可消费 | 保留算法，补统一输入输出契约及访问上下文，无需重写计算引擎 |
| `ConversationTools` | 保存当前产品、条件及结果，并把搜索、选择、资料核查、正文读取、采集提交等操作绑定到会话 | 抽出显式产品/方案参数的业务服务；会话适配器只负责填入已确认条件和记录本轮结果 |
| `InsurancePlugin` | 绑定原生 run 后读写会话回执，当前直接持有产品库和资料服务 | 保留原生运行关联；多租户时用受限业务服务入口，不给不互信租户通用 runtime 提供共享主库管理员凭证 |
| `app.py` 与 `insurance_conversation.py` | 单个内部 bearer，`_OWNER='local'` | 请求鉴权解析 `Principal`，所有私人对象按 tenant 与 owner 授权读取 |
| `insurance_gateway.py` | 一个业务目录与 Gateway 连接，结构化状态和原生会话关联 | 由已鉴权身份选择 runtime；会话绑定带 tenant/runtime/native conversation，读回和取消都查归属 |
| 资料及采集能力 | 当前工作树新增资料诊断、正文读取和采集任务工具；MCP 尚须走 chat 使用 | 读能力直接暴露；采集独立写权限和任务幂等，结果返回任务 ID，不强制产生聊天 |

源码入口为 [MCP](../../apps/backend-python/baoxian_api/insurance_mcp.py)、[计算工具](../../apps/backend-python/baoxian_api/illustration_tools.py)、[会话适配](../../apps/backend-python/baoxian_api/insurance_conversation.py)、[原生插件](../../apps/backend-python/baoxian_api/agent_runtime/insurance_plugin.py)、[Gateway 服务](../../apps/backend-python/baoxian_api/insurance_gateway.py)。本表不把尚未实现的建议计入现行工具目录。

## 推荐架构

```mermaid
flowchart LR
    A[WorkBuddy 等外部 Agent] --> M[业务 MCP]
    W[独立网页] --> C[对话 API]
    M --> P[租户鉴权与业务服务]
    C --> R[租户 runtime 路由]
    R --> H[Hermes Gateway]
    H --> P
    H --> S[原生会话与记忆]
    P --> D[共享公开产品与计算引擎]
    P --> B[租户方案与结果]
```

MCP 与 Hermes 工具适配复用同一业务服务和模型，不要求互相调用。代码可以共享内部服务函数；不互信 runtime 用带租户范围凭证的 HTTP 调用同一服务。这样关闭 Gateway 后，产品查询和直接试算依然可用。

### 身份和对象各自负责什么

| 标识 | 意义及边界 |
| --- | --- |
| `tenant_id` | 账户或工作区归属，首轮个人账户即一个租户。由服务端验证凭证后解析，不接受模型自行指定身份 |
| `principal_id` / `client_id` | 使用者及客户端安装或连接器；同一租户可绑定网页、WorkBuddy 和其他客户端，凭证可独立撤销 |
| `case_id` / `revision` | 一份试算方案与版本，显式选择后跨入口续用；同租户可有多份方案 |
| `result_id` | 显式保存的计算结果，绑定产品版本、已应用条件、引擎/数据版本及方案版本 |
| `conversation_id` | Hermes 原生会话 ID，仅对话能力需要。仍由 Hermes 唯一生成，不复制另一套聊天历史 |
| `run_id` / `request_id` | 原生执行与调用重试键，作用域须包含已验证的租户/客户端或原生会话 |
| `MCP-Session-Id` | MCP 传输层会话，可因重连改变，不能用作租户、业务方案或 Hermes 会话 ID |

MCP 协议支持结构化工具结果，HTTP 的传输 session 只描述客户端与服务器的协议交互。stdio 可以从环境获取凭证；远程 HTTP 授权适用 MCP 的 OAuth 发现与资源服务器约定。[工具结果规范](https://modelcontextprotocol.io/specification/2025-11-25/server/tools) · [传输规范](https://modelcontextprotocol.io/specification/2025-11-25/basic/transports) · [授权规范](https://modelcontextprotocol.io/specification/2025-11-25/basic/authorization)

本机首轮建议继续 stdio，配置服务端签发的独立随机凭证，服务端保存安全摘要、状态及 tenant/client 绑定。可配置租户选择，但服务端必须验证身份是否属于它。令牌轮换保持相同主体和业务对象归属，`tenant_id` 本身不是密码。新增多租户不要求立即搭建 OAuth 登录平台；远程多人连接阶段再采用成熟身份服务并实现 MCP 授权发现。

### 业务持久化

公开产品、公式和原件继续共享。私人上传资料、方案、客户条件、结果、任务访问权和会话绑定按租户隔离。已有公共采集任务不能因增加 tenant 列就自动成为全部客户端可见的私有任务。

首版建议在现有应用 SQLite 内增加客户端身份、方案、保存结果和会话绑定表，以明确的复合键及仓储查询约束落实归属。产品 MySQL 与 MinIO 原件布局保持当前路线。新增私人材料时使用 tenant 范围的对象键与授权读取。多人写入规模超过单实例承载后再迁移业务存储，不先引入分库平台。此存储建议待批准。

方案不保存聊天文本。它保存产品和输入条件，更新带 `expected_revision`，冲突时返回当前版本供客户端重新合并。两个客户端分别编辑不同 case 互不影响，编辑同一 case 的陈旧版本被拒绝。缺字段保持未设置，清空与不修改使用明确语义。产品切换后不默默复用旧产品条件。

直接计算是无持久业务副作用的读能力。需要跨客户端复用时显式创建或更新 case，并保存计算结果。保存结果由服务端用实际输入和正式数据生成，不接受客户端上传任意金额作为已核验计算。计算期间固定 case revision，条件变化后旧结果仍可读但不会被当作新条件的答案。

租户内的多用户私有范围预留 `owner_principal_id`；首轮只有一位个人用户。后续团队共享以显式授予为准，避免把同租户所有用户历史自动合并。

### Hermes 的按需复用

网页创建会话时可以绑定一个 case。Hermes 从该 case 的明确版本获取条件，调用同一计算服务，结果按工具事实解释。切换到 WorkBuddy 时只需读这个 case 或保存结果，通常无需读取 Hermes 问答。WorkBuddy 也可以先建 case，网页再选择它并开启新对话。

若外部 Agent 确实需要保险助手继续推理，可单独启用 `insurance-assistant` MCP，提供现有 chat/list/read 及必要执行控制。调用前明确它是委托一个有状态助手，返回的 `answer` 由调用方消费。默认业务 MCP 不自动注册或调用这个入口。复杂离线分析未来也可提供提交任务、查询状态、读取产物的委托接口，但简单报价不经过模型或任务队列。

可信本机试点采用一租户一 `HERMES_HOME` 和 Gateway 进程，由配置登记路由，只有需要对话的租户才启动 runtime。多个对话复用该租户 runtime，继续用原生队列、持久幂等、取消、SSE 和压缩。初期不引入动态容器编排。

若接入互不信任客户并开放终端、文件、代码执行或 MCP 子进程，应把完整 Hermes 进程树放入独立容器或等价 OS 隔离环境，只挂载该租户目录和受限凭证。仅切换 `HERMES_HOME` 或仅隔离 terminal 工具不足以覆盖其他执行路径。

原生记忆可在对应 profile 内按需启用。当前仍保持自动长期记忆和周期整理关闭；跨入口持久业务状态先由 case 提供。模板创建新租户时不 clone 现有个人记忆、私有会话或凭证。原生 session lineage 负责压缩后的历史，业务绑定负责 tenant/runtime 归属，两者互不替代。

## 默认 MCP 建议契约

以下是开发目标。保留三个现有独立计算工具名，新增能力从已有服务抽取，不机械复制全部内部工具。

| 工具组 | 建议输入 | 建议输出及副作用 |
| --- | --- | --- |
| 身份自查 | 无业务参数 | `tenant_id/client_id/principal_id/scopes/capabilities`，不返回密钥 |
| 搜索及产品说明 | query、筛选、分页；详情传 product_id | 候选、产品版本、支持条件与可用能力，读取后不设置租户全局“当前产品” |
| `calculate_insurance_premium` | 显式 product_id 和 conditions，或 case_id 与 revision | 已应用条件、保费、基本保额、总保费、换算因子及单位，缺项明确返回 |
| `query_insurance_years` | 产品/条件或 case 引用，years、metrics、可选 scenario | 对应年度和指标、必要计算过程和时点口径；不生成额外完整演示 |
| `insurance_illustration` | 产品/条件或 case 引用、演示情景 | 完整年度 rows、assumptions、指标语义；保留当前年度 1 起表、现价展示一位小数的规则 |
| 资料诊断与读取 | product_id；读取时加 document_id、页/章节与游标 | 资料状态或正文分块，来源按需读取；正文读取有解析缓存副作用须在工具说明中体现 |
| case 创建/读取/更新/列表 | product_id、conditions、case_id、expected_revision | 可恢复方案及 revision，写操作支持稳定 request_id；不存 assistant answer |
| 保存/读取计算结果 | case_id、revision、计算种类及参数；读取传 result_id | 固定条件和数据版本的结果；保存为显式写操作，由服务端计算 |
| 可选资料采集 | product_ids、request_id；查询传 task_id | 任务状态和处理范围；独立写权限，禁止无权用户读取其他租户任务 |

对于“直接参数”和“case 引用”，采用互斥输入形式。需要修改已保存条件时先显式更新 case，避免计算工具偷偷修改方案。字段类型沿用已有 Pydantic 模型，逐工具发布 inputSchema 与 outputSchema。共同部分为状态、已应用条件、版本和错误码，数据主体保持工具自身语义，不要求每个结果都塞入候选、全表和依据回执。

金额保存十进制字符串和精度语义。现价的一位小数是展示约定，后续计算沿用原精度。错误区分参数不合法、缺条件、能力尚未支持、数据不可用、版本冲突及执行失败，避免模型把空值当成零。业务不足作为有类型的结果，真正调用失败使用 MCP `isError`。只读提示与副作用契约保持一致，不能把修改 case、保存结果或发起采集标为只读。

## 分期实施与验收

本机首轮的验收编号、票据和 Orca 依赖已登记，见 [保险能力与多租户分票](保险能力与多租户分票.md)。

| 阶段 | 工作与入口 | 完成标准 |
| --- | --- | --- |
| A 业务 MCP 解耦 | 抽出检索、资料和计算公共服务；默认 MCP 去除会话入口与 answer 指令，助手入口可选 | 关闭 Gateway 仍能通过官方 MCP SDK 与 WorkBuddy 搜索、报价、查年度、完整演示；无 Hermes 会话或模型调用产生 |
| B 租户身份与方案 | Principal、client 凭证、case/revision、保存结果和对象授权；更新 HTTP/MCP 契约 | A/B 两租户跨对象访问被拒，同租户两客户端可恢复同一 case；并发修订冲突可处理；轮换和撤销生效 |
| C Hermes 接入租户 | runtime 路由、home 分离、原生会话绑定与 case 适配；插件调用受限业务服务 | 同租户多会话正常恢复，跨租户列表、历史、SSE、取消、工具数据均不可见；压缩及重启后归属不变 |
| D 双入口联验 | WorkBuddy 只调能力，网页 Hermes 对话；可选助手 MCP 单独开启 | 同条件两入口结果一致；跨入口恢复业务方案；问单年只返回相关数值及上下文，要求完整演示时才生成全表；显式委托助手可复用原生历史 |
| E 按部署需求扩展 | 互不信任租户的完整 runtime 隔离、远程 Streamable HTTP、成熟 OAuth/OIDC | 实测跨租户文件与凭证不可达、HTTP 身份和对象授权正确；远程 WorkBuddy 连接器可发现并使用能力 |

A–D 构成本机首轮闭环，B 与 C 的身份边界完成后才能宣布多租户可用。E 不阻塞可信本机试点。MCP 重连、WorkBuddy 新聊天或重启不改变 tenant/case，且不会自动创建 Hermes 会话。

无需另写 Hermes 调度器、压缩器、模型消息存储或原生 run 幂等系统。case 更新、保存结果和采集提交属于业务操作，需要自身的修订或幂等控制，不能借原生聊天队列替代。读计算可安全重试，有副作用调用的幂等键以 tenant、client、操作类型及 request_id 确定。

已有 `owner=local` 数据建议迁到明确的本机个人 tenant，保留 Hermes 原生 ID 和历史。做一次迁移预演与备份后按归属回填，未能确定归属的对象不对其他租户开放。不要删历史来制造“已隔离”的假象。正式迁移属于后续实施，不在本轮执行。

## 本轮已完成及验证边界

已新增 [保险 SOUL 模板](../../config/hermes-insurance/SOUL.md)，调整 [Gateway 启动脚本](../../scripts/hermes-insurance-gateway.py)，在缺失或默认 SOUL 时安装项目身份，保留用户定制。当前测试 profile 的 SOUL 已同步，旧文件留备份。内容取消按问题字数压缩回答，保留相关条件、换算过程和条款上下文，按需求选择单项查询或完整演示。

三种安装场景与固定 Hermes 原生 SOUL loader 已验证。当前 profile 通过原生 `sessions refresh-prompts --json` 登记 epoch 1，11 个会话将在后续回合重建提示词，更新前后 147 条消息及会话标识的指纹一致。本轮未向真实外部模型发送验收对话，故不把提示词加载验证当作模型语义表现验收。

现有 `test_insurance_gateway_native.py` 本轮 4 项全部通过，用时 113.419 秒，覆盖重启、压缩、队列、失败及强杀恢复、资料正文和采集任务。首次尝试因 Python 3.11 优先加载 3.14 的原生扩展而在导入阶段失败，调整为 Hermes 依赖优先后完整通过。该测试使用临时 profile 与回环模型，不是 WorkBuddy 桌面或真实模型的语义验收。

已有 Gateway 三文档链接检查通过，新增报告及关联现行文档共核对 73 个本地链接，启动脚本语法和 `git diff --check` 通过。未修改 MCP 目录、租户存储、现有用户权限或模型配置；没有升级 Hermes，也未安装第三方多租户项目。
