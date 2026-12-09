# Hermes 多租户公开方案调研

> 状态：现行调研，建议待确认，不是实施批准
> 调研日期：2026-12-03（Asia/Shanghai）
> 不要据此实施：是；身份、租户、存储和部署路线须另行确认
> 范围：业务 MCP 直接暴露保险能力、外部 Agent 自行组织回复；独立网页保留 Hermes 对话；客户端与租户绑定以支持持久化。只调研，不修改运行配置、业务代码或数据。

## 结论

推荐复用 Hermes 的 Profiles、原生会话存储和 Gateway run，在保险服务补一层可信的客户端身份、租户绑定和对象授权。MCP 的业务调用不必经过 Hermes；网页对话继续经 Hermes 调用同一业务能力。两者共享的是业务数据与租户授权，不要求共享一段模型对话。

没有查到足以直接替换本项目后端的、已验证成熟的 Hermes 多租户 SaaS 开源底座。本轮审阅三个实际项目：官方 Hermes、社区 hermes-multitenancy、社区 Hermes Workspace；另查两个官方仓库中的多租户提案。官方已发布运行基础；社区插件有实现和作者自报运行证据；Workspace 已发布界面但团队多租户仍在计划；提案不是可用产品。下文区分来源事实与本项目建议。

## 版本与证据边界

| 对象 | 本次固定证据 | 解释 |
| --- | --- | --- |
| 本项目 Hermes | `04be1bc06ba9fb3a7326679b0036bb65daaeda85`，上游提交时间 2026-11-26 09:29:46 UTC | 项目规格固定此版本。本次将本地 `api_server.py`、`profiles.md`、`SECURITY.md` 与上游固定提交的原文比对，换行归一后三者一致；不是整个目录完整性审计。 |
| 官方当前主分支 | `4ca1d3b7596d75d325c14b031b00f17092dfce23`，2026-12-03 03:02:34 UTC | API 读取时的 main；不可自动替代项目固定版。 |
| 官方已发布版 | `v0.23.6`，`a6d60eda2aa6`；说明写 Release Date 2026-12-01，GitHub 页面显示 12-02 发布 | 明确区分 release、main 与项目快照。没有因调研执行升级。 |
| hermes-multitenancy | `90e4ade75d57c96d6aad18d8fa8a8393ee9d0456`，2026-11-03 10:03:08 UTC | 公开仓库页面显示 1 次提交；本次 GitHub Releases API 返回零条。不能据 README 的生产级措辞认定已成熟发布。 |
| Hermes Workspace | `c631425d8baa933f8c61d8447040f4ec8b5f571c`，2026-08-22 05:24:02 UTC；最新 release API 为 `v2.3.0`，2026-05-08 | 界面有发布；这不证明多租户功能发布。 |

来源：[项目固定规格](Hermes-Agent接入规格.md)、[固定提交](https://github.com/NousResearch/hermes-agent/commit/04be1bc06ba9fb3a7326679b0036bb65daaeda85)、[官方发布](https://github.com/NousResearch/hermes-agent/releases/tag/v0.23.6)、[插件提交](https://github.com/eggyrooch-blip/hermes-multitenancy/commit/90e4ade75d57c96d6aad18d8fa8a8393ee9d0456)、[插件发布 API](https://api.github.com/repos/eggyrooch-blip/hermes-multitenancy/releases)、[Workspace 提交](https://github.com/outsourc-e/hermes-workspace/commit/c631425d8baa933f8c61d8447040f4ec8b5f571c)、[Workspace 发布](https://github.com/outsourc-e/hermes-workspace/releases/tag/v2.3.0)。

项目当前部署是回环 HTTP、单个内部 bearer 和 SQLite 会话，尚未提供租户身份及隔离。不能把这个部署现状理解成“固定 Hermes 版本没有 Profiles”：固定版源码已经包含 profile 级 API key 和 multiplex 机制。参见[项目状态](../../../PROJECT_STATE.md)、[现行对话契约](保险Agent对话HTTP契约.md)及[固定版 API 鉴权代码](https://github.com/NousResearch/hermes-agent/blob/04be1bc06ba9fb3a7326679b0036bb65daaeda85/gateway/platforms/api_server.py)。

## 官方机制能复用什么

### Profiles 是持久化范围，不是用户账户

每个 profile 使用独立 `HERMES_HOME`，保存配置、密钥文件、记忆、skills、cron、会话和状态库。可以一个 Gateway 进程对应一个 profile，也可以在同一进程 multiplex 多个 profile。固定版已经有这些机制。官方同时明确 profiles 不提供文件系统沙箱；工具工作目录与 `HERMES_HOME` 也不是同一概念。[固定版 Profiles](https://github.com/NousResearch/hermes-agent/blob/04be1bc06ba9fb3a7326679b0036bb65daaeda85/website/docs/user-guide/profiles.md)

不能不检查就用 `profile create` 或 clone 给客户开户：官方默认存在复制 API keys、共享根登录等行为；clone 可能复制 curated memory，外部 memory provider 的 bank 也可能继续共享。租户创建应从无私有数据的模板开始，并明确租户自己的凭证、memory namespace 与 workspace。后一句是基于这些默认行为的本项目建议。[当前 Profiles 的创建与凭证说明](https://github.com/NousResearch/hermes-agent/blob/4ca1d3b7596d75d325c14b031b00f17092dfce23/website/docs/user-guide/profiles.md)

### 单进程 multiplex 有范围管理，但未提供终端用户授权

官方利用 profile home、secret scope、路由与独立 adapter 保存 profile 范围；共享事件循环、HTTP listener 与部分 registry。其文档明确把终端用户鉴权与授权列为非目标；还列出 MCP discovery/tool registration、`TERMINAL_*` 等进程全局限制。它适合同一信任域下管理多 profile，不能单靠 URL 中的 profile 名隔离客户。[固定版 multiplex 内部说明](https://github.com/NousResearch/hermes-agent/blob/04be1bc06ba9fb3a7326679b0036bb65daaeda85/website/docs/developer-guide/multiplexing-gateway.md)

固定版 HTTP API 会读取 URL 所选 profile 的 `API_SERVER_KEY` 并验证完整 bearer；命名 profile 缺 key 时拒绝，不借用默认 profile 的 key。该能力可以作为保险 API 到 Hermes 的内部服务凭证，但没有自动建立本项目的 tenant、client、用户成员关系。[固定版 `_expected_api_key` 与 `_check_auth`](https://github.com/NousResearch/hermes-agent/blob/04be1bc06ba9fb3a7326679b0036bb65daaeda85/gateway/platforms/api_server.py)

### Session、conversation 与 run 不应充当租户身份

| 概念 | Hermes 已有职责 | 本项目需要的对应边界（建议） |
| --- | --- | --- |
| profile / home | 跨会话保存配置、记忆和状态 | 由服务端可信映射选择；初期可一租户一 profile，若同租户成员记忆也需私有则进一步分用户。 |
| session / session key | 会话历史、继续对话和路由关联 | 每次列举、读回、续接都验证会话属于当前租户及授权用户；session ID 只是定位符。 |
| conversation | 业务侧长期对话概念；本项目现行网页使用 Hermes session ID | 可继续复用 ID，但租户所有权不能省略；轮换后的 session 链仍归原租户。 |
| run | 一次执行，具有状态、事件流、取消与幂等行为 | 归属继承会话和已鉴权调用方；轮询、SSE、取消都检查归属。 |
| business operation / artifact | 保险业务回执及产物，不要求是 Hermes run | MCP 返回结构化业务结果与回执；无需制造 Hermes 会话才可持久化。 |

固定版 Runs API 支持 `session_id` 续接、持久幂等、同会话写入串行化及事件流。API surface 与其他 surface 的会话所有权也有专门限制；这类运行时 ownership 不等于保险租户 membership。服务端不能把客户端自报 `conversation_history` 当作可信既有历史，因为原生协议允许它覆盖续接历史。[固定版 API 协议](https://github.com/NousResearch/hermes-agent/blob/04be1bc06ba9fb3a7326679b0036bb65daaeda85/website/docs/user-guide/features/api-server.md)

原生幂等范围由 profile 与已验证凭证派生；固定源码也有 room grant 分支。它解决请求命名空间问题，不替代业务租户注册、凭证撤销和对象归属。凭证轮换可能改变原生幂等范围，业务层需要自行规定稳定业务操作 ID 的重试语义。[固定版 run scope](https://github.com/NousResearch/hermes-agent/blob/04be1bc06ba9fb3a7326679b0036bb65daaeda85/gateway/platforms/api_server_runs.py)

### 记忆与工具的真正边界

官方安全策略将 Hermes 定义为个人单租户 Agent；对不可信模型行为，可靠约束来自操作系统。仅把 terminal backend 放进容器，仍不能约束主 Python 进程、其 MCP 子进程或插件。完整进程树放入容器／沙箱才覆盖这些执行路径。因此“每租户独立进程和 home”可避免状态串用，但同 OS 用户下的独立目录仍不能阻止任意代码读取另一租户目录。[官方安全策略](https://github.com/NousResearch/hermes-agent/blob/04be1bc06ba9fb3a7326679b0036bb65daaeda85/SECURITY.md)

保险业务 MCP 服务本身可以共享；每次工具调用应由其服务端校验租户权限。Hermes 的 toolset 开关用于能力配置，不代替业务数据授权。可共享公开产品主库、公共条款和只读工具实现；客户输入、会话、个人记忆、私有资料、回执与业务结果按租户范围持久化。这是本项目建议，不是上游已提供的保险数据模型。

## 公开方案比较

| 方案与成熟度 | 身份和鉴权 | 执行／记忆／工具范围 | 可复用部分及缺口 |
| --- | --- | --- | --- |
| 官方 Hermes：已发布运行基础 | profile API key、平台入口身份与路由；完整终端用户租户授权不是 multiplex 目标 | home 分开状态；独立进程或共享进程；整进程容器另行部署 | 首选复用 Gateway、session/run、memory/profile 和服务管理。不把它当作现成租户 SaaS。 |
| eggyrooch-blip/hermes-multitenancy：公开社区实现，未见 release | Feishu canonical sender → SQLite route → profile；凭证 vault、按运行的 broker | per-profile AIAgent 子进程；HOME/XDG/TMPDIR/environment 限定；有 bwrap／sandbox-exec 路线 | 可参考可信入口身份绑定、broker、生命周期和独立状态。与本项目 HTTP/MCP 身份不同，不直接移植整套飞书组织基础设施。 |
| outsourc-e/hermes-workspace：已发布社区 UI；多租户未证实发布 | workspace 密码／会话，接 Hermes gateway/dashboard | 多会话与多 Agent 界面；有 memory、terminal、skills 浏览 | 可参考 SSE 和工具结果呈现。README 仍把 team collaboration 列为 pending cloud + multi-tenant work，不能用多 Agent UI 推定客户隔离。 |

官方行依据前节固定版文档；社区行依据[插件 README](https://github.com/eggyrooch-blip/hermes-multitenancy/blob/90e4ade75d57c96d6aad18d8fa8a8393ee9d0456/README.md)、[插件隔离说明](https://github.com/eggyrooch-blip/hermes-multitenancy/blob/90e4ade75d57c96d6aad18d8fa8a8393ee9d0456/docs/profile-isolation.md)、[Workspace README](https://github.com/outsourc-e/hermes-workspace/blob/c631425d8baa933f8c61d8447040f4ec8b5f571c/README.md)、[Workspace 配置](https://github.com/outsourc-e/hermes-workspace/blob/c631425d8baa933f8c61d8447040f4ec8b5f571c/.env.example)。

插件的成熟度应谨慎判断：隔离文档明确其基础档仍允许内核级外部文件读取、同用户 Keychain 等访问；HOME 路径切换本身不是沙箱。其 QA 材料自报在 core 0.21.4 验证，而锁文件仍解析 0.14.0；同份材料还记录了运行时 Gateway patch 及强制关闭 multiplex。README 的“无需修改 core”不等于“没有运行时耦合”。本次未安装或复跑其测试，不能把作者测试数当作本项目验收。[隔离威胁边界](https://github.com/eggyrooch-blip/hermes-multitenancy/blob/90e4ade75d57c96d6aad18d8fa8a8393ee9d0456/docs/profile-isolation.md)、[QA 原始证据](https://github.com/eggyrooch-blip/hermes-multitenancy/blob/90e4ade75d57c96d6aad18d8fa8a8393ee9d0456/QA_EVIDENCE.md)

以下材料是设计提案，不能计入可复用的已发布能力：

- 官方仓库 [#82701](https://github.com/NousResearch/hermes-agent/issues/82701)：2026-08-09 提出的 OIDC／Keycloak + 每用户容器／OpenShell + 共享 MCP 编排；本次读取为 Open、`needs-decision`，列出待实现的鉴权、自动 provision 与生命周期管理。其“共享 MCP”设想不意味着可以跳过 MCP 自己的租户授权。
- 官方仓库 [#70867](https://github.com/NousResearch/hermes-agent/issues/70867)：2026-07-24 的 dashboard per-profile 多租户设计，本次读取仍 Open、`needs-decision`。问题提出日期和现状不构成固定版未修复某个漏洞的证明。
- Workspace 的 [Multi-Gateway Pool](https://github.com/outsourc-e/hermes-workspace/blob/c631425d8baa933f8c61d8447040f4ec8b5f571c/docs/multi-gateway-pool-spec.md) 自标 `Design Document — PR Proposal`。其中启动延迟、单进程内存和最大 profile 数是设计目标，不是本次测量值。

## 对本项目的建议

### 两条入口共享业务能力与授权

推荐调用关系：

```text
外部 Agent → 业务 MCP → 已鉴权的保险业务服务 → 数据／回执／产物
独立网页  → 对话 API → 租户 Hermes Gateway → 同一保险业务服务
                         └→ 租户 profile 的会话与记忆
```

MCP 输出业务事实、证据引用、状态、缺项及持久化对象 ID，由外部 Agent 决定措辞和推理流程。网页 Hermes 负责对话组织。若用户希望外部 Agent 把一段对话存进保险系统，应作为显式的归档能力另定契约；仅调用产品查询或试算不应隐式把完整客户端对话写入 Hermes memory。

### 客户端绑定要由服务端认证后解析

最小实现可使用随机高熵 opaque client credential，服务端保存其安全摘要并绑定 `client_id → tenant_id`，附启用状态与授权范围。网页登录身份由服务端映射 tenant membership；必要时再接成熟 OIDC。租户拥有多个客户端，多个会话；客户端不是租户的同义词。此为建议，尚未实施。

不能把 token 字符串前缀、请求体中的 `tenant_id`、可编辑 profile 名、会话 ID 或浏览器本地存储当作鉴权。客户端提供的租户选择至多是请求，服务端必须依据已验证身份检查 membership。内部 Hermes key 留在服务端，按租户 runtime 映射使用；不把一个共享管理 key 发给所有客户。

所有持久化对象访问都需携带服务端解析的授权上下文：会话列表／读回／继续，run 状态／事件／取消，私有文档／artifact／业务回执，以及幂等记录。公共保险产品资料可按明确共享规则读取，不能因一个公共产品 ID 自动放开关联的私人试算与用户输入。

### 初期部署不需要编排平台

| 部署选择 | 适用与限制 | 本项目建议 |
| --- | --- | --- |
| 同一进程、多个 profile | 状态范围方便；仍有 registry／环境全局项，不提供不互信租户安全边界 | 暂不作为跨客户默认路线。 |
| 每租户 Gateway 进程 + 独立 HERMES_HOME | 简单、可用原生服务管理；同 OS 身份仍可访问其他目录 | 可信本机试点可用；清楚标注非对抗性隔离。 |
| 每租户完整 Hermes 进程树容器 + 独立 home volume/workspace/凭证 | 覆盖 Python、MCP 子进程及工具执行；仍需正确挂载和业务 API 授权 | 接入真实互不信任客户时优先；少量租户可直接 Compose／受控启动器，无需先造 Kubernetes 平台。 |

同一租户内也要明确记忆共享口径：若是个人持久化，按成员分 profile／memory bank；若是团队共享助手，使用明确的团队 profile，不把所有成员私有输入自动写入共享记忆。自动周期整理记忆仍按项目状态等待授权。

### 应先验证的最小闭环

1. 两个客户端凭证由服务端分别绑定两个租户；篡改 `tenant_id`／profile／session ID 无法切换授权身份。
2. 租户 A 创建网页会话，重启 Gateway 后仍可续接；B 无法列举、读回、订阅事件或取消 A 的 run。
3. A 的 memory 和私有业务回执跨会话可用，B 不可见；公开产品查询两方正常使用。
4. MCP 可在没有 Hermes run 的情况下完成业务查询或试算并持久化回执；外部 Agent 自行回复。
5. 若启用通用工具，实际验证跨租户文件、环境凭证和 MCP 数据访问被部署与业务服务拒绝；只检查路径命名不算隔离验收。
6. 凭证撤销与轮换后新请求遵从绑定状态；重试不重复产生业务副作用，轮换不会把旧回执错误归给其他租户。

以上是建议验收范围，不是已经通过的测试。本次仅完成网页一次来源、固定版源码及发布元数据核查，没有运行第三方项目或更改服务。项目未建立独立文档检查脚本；文档交付检查仅包含本地链接存在性、状态头与变更空白检查，不运行与纯调研无关的业务回归。
