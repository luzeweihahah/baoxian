# Hermes 上游资料获取实施计划

> 状态：现行（用户已批准实施票据及依赖）
> 不要据此实施：否

## 目标与入口

按 [上游资料获取规格](Hermes上游资料获取规格.md) 改造现有上游能力。现行公司资料任务经 `worker_runtime.create_runtime` 装配 `CompanyRegistry`、`CompanyDocumentProcessor` 和 `DocumentIngestionService`。本期先从这些现行模块拆出可复用的按范围发现与按候选获取操作，再由保险 runtime 通过 `run_hermes(..., tools=...)` 调用。现有 HTTP API 和 BullMQ Worker 继续沿用原契约，并通过同一采集服务验证兼容性。保司主档和披露先走本地交付。 [后端接口契约](../0.项目整体/后端Python接口与测试行为映射.md)

## 共享接口、状态与副作用

| 接口 | 输入与输出 | 状态和副作用 |
| --- | --- | --- |
| 查产品索引 | 公司、产品范围或协会类别和游标。返回来源标识、公司与产品 ID（已建档时）、原始名称、销售状态及来源。复用 `AssociationAdapter.read_page` 或 `MySQLProductService`。 | 查已有索引或只读来源页。Agent 的查询与现有批量索引任务分别持有游标，Agent 查询不推进运行库共享游标。 |
| 查产品目录 | 已有公司及产品范围，指定在售或停售入口、页／继续标识或来源支持的关键词。返回实际查询范围、来源页、下一页标识、官网行、已有产品候选及四类附件候选。 | 友邦适配器提供有界查询。现有整目录入口复用该操作并保持其调用契约。保留未匹配的官网行；目录请求失败或范围未完成时保留原因及影响范围。只有足以覆盖本次查询范围的完成回执才能支持无匹配。 |
| 获取产品原件 | 本次任务发现的候选引用和既有任务上下文。内部沿用 `productIds`、资料类型、下载地址、来源页、快照和已知版本证据。返回下载或归属状态、文档 ID、来源 ID 和哈希，或明确失败原因。 | 把当前 Worker 内逐候选处理抽为双方复用的采集操作。原件由 MinIO 按哈希复用，关联、快照、失败及人工待确认沿用现有存储职责。已有产品资料状态受后续失败覆盖保护，隔离回归核对取消与重试行为。 |
| 查保司披露、获取原件 | 本地公司 ID 和披露类别或报告期。保留来源、披露日期、报告期及原件版本，回执包含可读取的原文或引用。 | 复用通用请求、限流、格式校验及哈希能力。区分企业概况页面和报告 PDF，原件及结构化结果留在本地任务目录。 |
| 运行 Hermes 上游任务 | 接收任务目标、任务范围、采集服务和交付目录。按任务装配工具并返回调用记录、已取得资料、待确认项和可解释的缺口。 | 复用同步 Hermes host 的工具注册与回执。runtime 负责同步 handler 到异步采集服务的调度及资源关闭。写入范围由调用方及已注入服务决定。数值表归一化使用已匹配的 PDF、文档 ID、SHA-256、资料版本和 layout。 |

任务回执保存可核验的范围、候选或文档引用及失败原因。产品级任务终态、目录的查询范围和资料级结果独立表达。验证所需的原件和来源按哈希识别；真实测试不触发现行采集计划及默认队列消费。

## 本地票据与 Orca 依赖

下列依赖指向上游票据的**集成节点**。每张代码票建实现和集成两节点，集成由 Coordinator 核对测试及落地 SHA 后结算。T01、T02、T03 在上表接口下可并行。T04 统一负责 runtime 接缝和跨票联验。

| 票据 | 交付与文件边界 | 依赖 | 验收与完成证据 |
| --- | --- | --- | --- |
| T01 友邦目录发现改造 | 改造 `aia_adapter.py` 与需要的 `company_registry.py` 入口。有界查询供 Hermes 使用，现有整目录发现复用。核对公开在售与停售入口，保留各页状态、官网原始行、未匹配项和候选。 | 无 | AC-02。`test_aia_adapter.py`、`test_company_pagination_failure.py`、registry 回归。交付真实小样本查询日志及来源范围，复现部分分页失败和同名歧义。真实入口仍受限时输出证据和可合法使用的已核实替代入口情况。 |
| T02 Core 原件获取与失败处理改造 | 改造 `company_worker.py`、`document_ingestion.py` 和需要的下载代码。抽出可复用逐候选操作，沿用归属、版本、限流和去重，改善可读回的失败证据。核对已知超限样本的真实大小与现有阈值，评估有界获取；尺寸信息不可得时保留明确失败。 | 无 | AC-03、AC-05。`test_document_ingestion.py`、`test_document_downloader.py`、`test_company_worker.py`、恢复测试。交付隔离资源上的 PDF 与来源读回、重复调用、歧义及超限回执。 |
| T03 友邦保司公开披露获取 | 在独立保司资料模块复用现有 HTTP 请求与 PDF 校验，提供公司概况和季度披露的发现与获取。固化公开样本预期和披露版本，输出本地事实及证据。 | 无 | AC-04。现有 `unittest discover` 入口下的模块用例及官方原件复核。交付法人和前身日期、两期指标、风险评级所属期和更正记录。 |
| T04 Hermes 上游 runtime 与交接 | 在 `agent_runtime` 的独立上游模块装配索引、目录、原件和保司披露工具。复用现有 `hermes_host.py`，提供受控端到端入口与交付清单。协调同源 PDF 与 layout 读回。 | T01、T02、T03 | AC-01 至 AC-05。受控模型驱动实际 Hermes 循环，两类任务工具可见性、响应驱动的补查和部分交付、持久化与现行 API／Worker 兼容回归。记录实际工具清单、配置、调用和样本哈希。 |

两条独立审查分别核对规格覆盖及工程实现，均依赖 T01–T04 集成。最终验证依赖两条审查，Coordinator 核对未解决问题以及真实官网检查、隔离环境验收和受控结果的覆盖。真实模型及其资源可用时复核 Agent 的补查决策；涉及计费试点时按项目已定流程确认。结论按实际运行证据报告。

## 集成基线与并行边界

- 编制时基线为 `f82cc6ba248600b9d1122fc75678b99842653eaa`。派工时确认包含所需上游集成的实际 SHA，再为每票建立独立 worktree。待确认文档和归一化会话中正在修改的文件由 Coordinator 保留。派工说明附获批规格与必要上下文。
- T01 负责适配器及其测试，T02 负责 Core、Worker 与对应测试，T03 负责保司资料及独立测试，T04 负责上游 runtime 与端到端测试。共用 `hermes_host.py`、数值表模块、归一化测试样本和兼容契约有变更需要时由 Coordinator 与归一化会话协调。当前计划通过已有接口和样本哈希衔接。
- Worker 使用独立测试库、随机 Redis 队列、独立 MinIO 测试桶或临时目录。Coordinator 记录每张代码票的候选 SHA、特性测试和落地 SHA。最终验证汇总真实与受控样本，正式存储方案、全量批跑和发布按各自授权执行。

## Orca 登记

Orca Run `run_98efb5f6ab80` 已登记，当前执行状态以 Orca 为准。

| 节点 | 实现 Task | 集成 Task |
| --- | --- | --- |
| T01 | `task_336c26234865` | `task_fd824c740521` |
| T02 | `task_8ee27a1b6154` | `task_93166f580345` |
| T03 | `task_105c58641041` | `task_8559a3b86a19` |
| T04 | `task_ab9f222be2df` | `task_28ad8f2be3fe` |
| 规格独立审查 | `task_85e750399ef8` | |
| 工程独立审查 | `task_5220f1f99454` | |
| Coordinator 最终验证 | `task_c61d039ed0d6` | |

首批派工为 T01 `ctx_546dd3621e24`、T02 `ctx_76784bf415ba`、T03 `ctx_606a9d09cf59`，各自使用独立 worktree。

### 集成记录

- T02 已合入 `zxx060204/新书接入`，落地 SHA 为 `454fcc98a2748f41da58b3fbd91ad6b4ab5f6e90`。Worker 隔离验证 62 项通过，合入后 Coordinator 下载器验证 4 项通过。实测友邦一份现金价值表声明 80,428,913 字节，超过现行 20 MiB 上限，下载器读取响应头后停止并返回超限证据。T04 可复用 `CompanyDocumentProcessor.acquire_candidate`，范围与结果见该接口和测试。
- T01 落地 SHA 为 `3c835164044fcc2eaf41ebfb5000196d4c66ceef`。`AiaAdapter.query_catalog` 支持单页及关键词查询，原有整目录入口复用。Worker 验证 33 项通过，真实在售及停售首页均返回有效结果。同名关键词在售返回四类资料，停售完成无匹配；真实后续页、停售同名命中及全目录覆盖仍待验证。
- T03 落地 SHA 为 `e2898c9f158c0862b6852b86cebfd1590bcbc180`。真实取样覆盖友邦公司概况、两期偿付能力及三季度更正版，Coordinator 复核两份 HTML 和三份 PDF 的留存哈希。T01–T03 集成后的定向回归共 43 项通过。Windows 复测使用全局 Python、现行项目依赖及较短的 `.runtime/upstream-test` 临时根目录；深层输出路径在本机触发 Windows 路径长度限制，列入工程审查。 [T03 接口与官方取样](T03友邦保司公开披露.md)

T04 已在独立 worktree 派工，Dispatch 为 `ctx_44fb54ea8491`，基线 `e2898c9f158c0862b6852b86cebfd1590bcbc180` 包含前三票集成。产品资料交付保留 T01 候选里的 `sourceRef` 和可用的 `versionEvidence`，并附 T02 的文档、来源和哈希回执。保司披露入口用已确认的友邦主体 ID 装配，按 T03 回执的 `resultPath` 读回。真实样本可从 Coordinator 的本地 Run 证据目录 `upstream-run_98efb5f6ab80` 下的 `t01-aia` 和 `t03-official` 复核。

- T04 已落地 `3a6e91e1bdd546a4b57900c21782a13f428b5cab`。Worker 验证实际 Hermes 的两条受控模型回合、友邦真实小范围目录和现价表取样、官网披露回放及同源交接。隔离兼容回归 132 项通过。Coordinator 在集成分支复跑定向用例 23 项通过，两项 Hermes 冒烟由 Worker 在固定快照和隔离依赖下执行。独立审查以该落地提交为候选。完整官网目录、真实停售同名命中与真实模型自主补查仍待验证。
- 两项独立只读审查已派工，规格 Dispatch 为 `ctx_8cce7907810a`，工程 Dispatch 为 `ctx_44a9428a8b75`，均以 `3a6e91e1bdd546a4b57900c21782a13f428b5cab` 为候选。

### 审查与返修

两项独立审查已回报。复现的问题包括跨页总数冲突被当作已搜完、关键词失败范围过宽、友邦主体未校验、任务范围收窄造成同名误关联、无关任务上下文写入、同 URL 新版资料沿用旧待确认、取消后仍查询、披露复采失败覆盖已交付结果，以及 Windows 深层输出路径写入失败。最终验证节点 `task_c61d039ed0d6` 已暂停，等待返修集成与复审。

| 节点 | 实现 Task | 集成 Task | 首次 Dispatch |
| --- | --- | --- | --- |
| R01 | `task_c967eb7bdaac` | `task_819b36abbdcb` | `ctx_01c3d2d2d121` |
| R02 | `task_7ae56f9de72f` | `task_f7b3f80177fd` | `ctx_9a3b96a8afd3` |
| R03 | `task_72ec1b121c05` | `task_333d0652c314` | `ctx_e143bbb1ff7d` |
| R04 | `task_55ce5a1ce79c` | `task_3842dc1f0767` | 等待 R01–R03 集成 |
| 规格复审 | `task_00e57452893b` | | |
| 工程复审 | `task_cf941a7f374b` | | |

Codex 用量恢复后，R01 至 R03 已在原任务和工作树重新启动。当前 Dispatch 分别为 `ctx_7154c8a7c687`、`ctx_43be51785e47`、`ctx_4432582ff905`。此前停止的启动尝试未产生返修提交。

- 友邦目录返修落地 `f5633ff4672091a8974d498dd8aeb29f4e78c5fa`。整目录核对跨页总数。单页回执和失败的 `queryScope.productIds` 表达关键词查询覆盖，实际匹配仍由 `matchedProductIds` 表达。
- 采集任务与待确认返修落地 `a0d73be4d6c22d38a4f67919c50a01d219acc977`。runtime 可在联网查询前调用 `await processor.validate_acquisition_scope(company_id, product_ids, task_id=task_id)`。`matchStatus='ambiguous'` 保留待确认，`productIds` 是允许写入的产品范围，`identityCandidateProductIds` 可保留完整身份候选。`sourceId` 指本次采集快照，`reviewSourceId` 指待确认项实际引用的快照。
- Windows 披露回执路径返修落地 `355120a82a405436dd66d0e2f56b78e1b24ca78a`。`resultPath` 继续相对任务目录。145 字符任务目录中，保司概况、两期原版与三季度更正版均可从官方留存样本读回。

前三项返修已完成 Orca 集成。集成分支隔离回归 87 项通过，两项 Hermes 冒烟待在返修后的 runtime 上运行。R04 已以 `355120a82a405436dd66d0e2f56b78e1b24ca78a` 为基线启动，Dispatch 为 `ctx_d66e36fd7d8e`。

- Hermes runtime 返修落地 `dc03894174f0566ea902987d4a8922b061483b38`，树内容与 Worker 测试候选一致。调用方用 `company_service` 提供产品主库的公司记录。跨范围同名候选保留待确认，已取消或不匹配的采集任务停止联网工具，披露清单保留成功结果与复采回执。Worker 验证 117 项通过，包含两条实际 Hermes 受控回合。Coordinator 合入后定向回归 34 项通过，两项固定 Hermes 冒烟沿用 Worker 证据。两项独立复审以该落地提交为候选。
- 规格复审已派工，Dispatch 为 `ctx_b7e06581794c`。工程复审已派工，Dispatch 为 `ctx_c9446014a67c`。

两项复审回报后追加三项返修。复审覆盖旧 Worker 单选同名归属、先确认新版再确认旧版、Hermes 额外页与首页总数冲突、Windows 深层目录和中台人工确认选项。最终验收继续等待返修集成与复审。

| 节点 | 实现 Task | 集成 Task | Dispatch |
| --- | --- | --- | --- |
| Worker 与中台同名候选 | `task_8bfeaf4c0191` | `task_3187db44abf2` | `ctx_131b270c0f40` |
| 同源资料确认顺序 | `task_cb24414f084b` | `task_8f0cdd15b33c` | `ctx_77de45b07b45` |
| 分页冲突与披露深路径 | `task_4aa5bf9e4e7d` | `task_88be55a07d1b` | `ctx_9a6a3584f0a1` |
| 剩余问题规格复审 | `task_756126c46157` | | |
| 剩余问题工程复审 | `task_46aa56699142` | | |

Orca 重启后核对到三项初次派工已退出，未产生返修提交。超过 Codex 报告的用量重置时间后，已在原任务与工作树分别恢复三项返修。当前 Dispatch 分别为 `ctx_6574354ca9e8`、`ctx_26af5d5624be`、`ctx_80bf97417c94`。

按用户要求暂停。Orca 已确认上述三项派工停止且退出，Run 内无活动派工。`upstream-r05` 和 `upstream-r06` 的未提交返修保留原处，`upstream-r07` 的提交 `28d5234a9b463e1cf26337852c5f0f50f78e3450` 保留待核对。集成分支仍在 `dc03894174f0566ea902987d4a8922b061483b38`，最终验收仍等待返修集成和复审。

用户恢复任务后，R05 和 R06 在原工作树接续未提交的返修，Dispatch 分别为 `ctx_168bd7662a11` 和 `ctx_63cb61364e34`。R07 由 Coordinator 接续核对暂停前的候选，定向测试 36 项通过，两项固定 Hermes 冒烟跳过。194 字符 Windows 任务目录下，四份官方留存原件和回执均可读回并通过哈希校验。R07 落地 `388a1735aa8b783b00ca572ce6037c0d506ed363`，与受验证候选树一致，Orca 实现与集成节点均已结算。

- R05 落地 `2e4ae9666eeb29fbc0fbfe036050ef72d6f77387`。Worker 与 Hermes 共享友邦身份候选，任务范围约束自动写入。中台展示完整同名候选，并兼容旧待确认载荷。合入时合并了分页和身份候选导入。
- R06 落地 `d524bbfa4ff1f40f980dc662b3be9fdd8dd7522e`。同源人工确认按原件首次收件证据确定版本顺序，倒序确认旧资料时保留新版本为当前，原件和快照仍可读回。
- 在新的隔离 MySQL、Redis、MinIO 测试栈复跑三项返修，后端 101 项通过，2 项固定 Hermes 冒烟留给启用固定快照的运行。Web 22 项通过，TypeScript 检查通过，合入后的 Web 代码与受验证的 R05 树一致。三项集成均已结算。
- 规格与工程独立复审已从 `d524bbfa4ff1f40f980dc662b3be9fdd8dd7522e` 启动，Dispatch 分别为 `ctx_1a4ba46239ff`、`ctx_b4851a4d9b13`。最终验收等待两项复审结果。
- Coordinator 在同一提交上启用固定 Hermes 快照 `04be1bc06ba9fb3a7326679b0036bb65daaeda85`，运行 `test_upstream_runtime` 与 `test_hermes_host`，17 项通过。两类任务各完成四次受控模型请求。产品回合读回原件、快照及 SHA-256 一致的 PDF／layout 交接，保司回合回放官方概况及三份季度披露原件并核对哈希。在 `新开发/.runtime/u-final/` 留存 `hermes-verification-retry.log`、产品清单 `u-v8dps1jp/t/manifest.json` 与保司清单 `u-y_9dqfey/t/manifest.json`。

Coordinator 使用 `dc03894` 对友邦公开在售与停售目录各读取零基第 0 页和第 1 页，每页 5 行、各 20 个附件候选。两页分别一致报告在售 44 页、停售 254 页。另以「友邦鑫友相伴青春版2.0年金保险（分红型）」精确查询停售目录，返回 1 行和四类附件候选。该样例使用取样 ID，验证官网名称检索与分页。证据为本机 `.runtime/upstream-test/aia-live-pages.json`。全目录覆盖及协会产品实际同名关联另待验证。

两项独立复审已完成。新增 R08 处理两个在 `d524bbf` 的独立 MySQL 测试库中复现的问题。旧版 Worker 先留存后关联时可能覆盖人工已确认的新版（AC-03/05，P1）。较旧的待确认记录也可能将产品详情的官网链接退回旧地址（P2，当前友邦官网附件候选不携带该字段）。Coordinator 的两份失败日志为 `.runtime/upstream-test/worker-review-order-probe-r08-red.log` 和 `.runtime/upstream-test/review-official-url-probe-r08-red.log`。

R08 统一自动关联与人工确认的同源收件顺序和产品锁，按最终版本状态处理产品主记录的官网链接。实现 `task_5c88031d811d` 已在独立 Codex 工作树启动，Dispatch 为 `ctx_3fda040b08a8`。合入 `task_b37bd96cabab` 完成后进入定向独立复验 `task_61851f0c9dc0`。最终验收 `task_c61d039ed0d6` 保持等待。

R08 已快进合入 `223b1815dd292c1df0f29acdfe387cc2ecc6eed1`。Coordinator 在原隔离 MySQL 栈重跑两个探针。放行旧版 Worker 前后，旧文档 #232 均为历史，新文档 #233 均为当前。先确认新版再确认旧版，产品官网两次读回均为 `/product/new`，旧文档 #234 保留为历史。两份通过日志位于 `.runtime/upstream-test/`，与以上失败日志同名，将 `-red` 换为 `-green`。

合入后的隔离后端回归 126 项通过，2 项默认跳过的上游冒烟随后在固定 Hermes 快照上运行。Runtime 和宿主专项 17 项通过。产品和披露回合各四次受控模型请求，重新核对了产品原件、快照、同源 PDF／layout 及四份保司概况与披露原件。证据为 `.runtime/upstream-test/r08-backend.log`、`.runtime/u-final/r08-hermes.log` 以及同目录 `u-rlukbz44/t/manifest.json` 和 `u-ga0xoyy_/t/manifest.json`。R08 集成节点已结算，定向独立复验基于同一提交运行，Dispatch 为 `ctx_680736cf6353`。

定向复验 63 项通过，覆盖 R08 的两个原始问题，另发现旧件在待确认状态留存、新件自动关联、旧件自动重采的组合会倒置当前件并回退产品官网。Coordinator 用同一 PDF 哈希、同一下载地址但不同目录快照复现。收件 #535 为待确认旧件，#536 为已关联新版，#537 为重采旧件。自动重采后与人工确认后，新文档 #443 均被错误标为历史，官网均为旧地址。同秒、同目录快照的对照用例通过。代码与日志位于本地 `.runtime/upstream-test/r09-pending-replay-probe.py` 和 `r09-pending-replay-red.log`。

R09 处理按来源识别首次收件及归属边界，验收在自动重采之后与人工确认之后分别核对版本、官网、原件和快照。实现 `task_a973e68df96c` 已派给独立 Codex 工作树，Dispatch 为 `ctx_1f9a07ca75da`。合入节点 `task_462535e5e3dc` 等待候选。最终验收仍等待返修验证。

R09 已快进合入 `269a609f1ff697da2d41ae5ef971943b0c8c6332`。版本判定按下载地址、资料类型和 PDF 哈希读取首次收件证据，归属仍依赖当前候选和确认记录。Coordinator 在隔离 MySQL 复跑三个原探针，全部通过。待确认旧件 #539、自动新件 #540 和重采旧件 #541 均有收件记录，两个验收时点均读回新版 #446 为当前件、旧版 #447 为历史，官网链接保留新版地址。隔离后端测试 128 项通过，2 项默认跳过的冒烟随后启用。固定 Hermes runtime 和宿主验证 17 项通过，两个场景各四次受控模型请求。

## 首轮最终验收

| 规格 | 通过证据 |
| --- | --- |
| AC-01 | 固定 Hermes 快照完成两类受控回合，按任务注入五项产品工具或两项保司工具。产品回合按目录回执补查，保司回合保留复采失败和已交付结果。 |
| AC-02 | 友邦实网在售和停售各读取两页，另有一次停售名称精确命中。受控回合核对分页冲突、范围失败、完整查询无匹配及同名待确认。 |
| AC-03 | 隔离 API、Worker、MySQL、Redis 和 MinIO 回归，覆盖原件和快照读回、按哈希去重、待确认、限额失败及同源版本顺序。友邦超限样本声明 80,428,913 字节，实测在 20 MiB 阈值下返回 `too_large`。 |
| AC-04 | 回放友邦官方概况及 Q2、Q3 原版、Q3 更正版并核对原件哈希和结构化字段。指标带所属期、来源与页行。 |
| AC-05 | 固定 Hermes 产品回合通过鉴权接口读回 PDF、快照及同源 layout，核对文档版本。另有留存友邦 #378 的原件和 layout 的绑定证据。 |

本机验收日志为 `.runtime/upstream-test/r09-backend.log`、三个 `*-r09-green.log` 和 `.runtime/u-final/r09-hermes.log`。产品交付清单为 `.runtime/u-final/u-tqtsnc4x/t/manifest.json`，保司交付清单为 `.runtime/u-final/u-huqayqx8/t/manifest.json`。此前通过的 22 项 Web 测试与类型检查覆盖同一前端树。真实官网核验使用前述有界取样。全目录覆盖、真实同名归属、国寿实网覆盖、付费真实模型自主补查和数据规模性能属于尚未验收范围。

## 同版数值输入

数值表使用已确权的 PDF、已验收 layout 和 v2 登记身份衔接。业务取值以保司正式原件为证据，按本地数值表契约消费条件、计量基数、格值和坐标；接收后不重新归一。
