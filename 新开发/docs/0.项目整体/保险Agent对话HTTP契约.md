# 保险 Agent 对话 HTTP 契约

> 状态：现行。供独立网页与本机 WorkBuddy 适配使用。

默认 MCP 连接器提供保险业务工具。租户身份、试算方案和结果由业务 API 持久化，可选助手连接器按租户使用专用 Hermes Gateway。实施方向见 [MCP 能力与租户解耦方案](MCP能力与租户解耦方案.md)，双入口联验见[项目状态](../../../PROJECT_STATE.md#保险-agent-双入口方向)。

## 启用与身份

本机双入口使用[租户 Gateway 配置](#本机租户-gateway)和签发的客户端凭证。旧单用户对话可设置可写的 `INSURANCE_CONVERSATION_DIR` 并使用 `Authorization: Bearer <INTERNAL_API_TOKEN>`。各配置在重启后指向原目录。进程内对话和产品详情对话由 `ILLUSTRATION_PROVIDER_CONFIG` 启用，其 Python 环境需能导入[固定 Hermes 源码及依赖](Hermes-Agent接入规格.md)。服务默认监听 `127.0.0.1:3001`。客户端保存会话与请求 ID。

Hermes 的原生会话 ID 与原生历史供网页和 MCP 共用。项目库保存产品、条件、结构化结果、证据、请求指纹和回合状态。目录包含应用 `conversations.sqlite3`、应用会话锁及隔离的 `hermes-home/state.db`。首次启动写入专用 Hermes 配置，使业务工具直接可见，并关闭额外的自动标题模型调用。回合可读取业务数据，也可按用户要求提交指定产品的采集任务。重启后按最后一次完成回合的原生消息边界续接，保持助手调用及工具结果配对。模型失败或进程中止的原生后缀会在下一次调用前归档退出活动历史。首轮固定活动历史并关闭压缩，超出模型可用上下文时可开启独立新会话。这些活动历史边界适用于进程内对话。

### Gateway 执行

保险助手身份与回答风格由 [SOUL 模板](../../config/hermes-insurance/SOUL.md) 提供。启动脚本在专用 profile 缺失 SOUL 或使用 Hermes 默认模板时安装项目版本，已有自定义内容保持原样。更新已运行 profile 的 `hermes-home/SOUL.md` 后，设置对应的 `HERMES_HOME`，使用固定 Hermes 的 `hermes sessions refresh-prompts --json` 请求下一轮重建提示词。原生刷新保留会话标识与消息历史，单独重启进程不能替代这一步。更新模板时需同时同步已经定制过的目标 profile。

配置 `INSURANCE_CONVERSATION_DIR` 后，新会话默认走 Gateway 原生 `/v1/runs`。API 需要 `INSURANCE_GATEWAY_API_KEY`，地址默认是 `http://127.0.0.1:8642`。已建立的进程内会话继续通过原入口读回和续接，请保留 `ILLUSTRATION_PROVIDER_CONFIG`。已有进程内会话可能是 Hermes `cli` 来源，固定版 Gateway 拒绝直接向该来源提交原生 run。两种会话使用同一 API、项目库及原生会话 ID。

为 `INSURANCE_CONVERSATION_DIR/hermes-home` 准备专用 `config.yaml`，使用已授权的模型及网关环境。启动脚本会校验固定 Hermes 源码和以下必需配置。试算插件直接复用后端的目录、公式和现价读取服务。向 Gateway 进程提供与 API 相同的 `INSURANCE_CONVERSATION_DIR`、产品及采集库连接、MinIO 读取配置和 `INSURANCE_GATEWAY_API_KEY`。数据库和 MinIO 配置参见 [项目运行说明](../../README.md#运行与测试)。

```yaml
platform_toolsets:
  api_server: [insurance_read]
plugins:
  enabled: [baoxian-insurance]
memory:
  memory_enabled: false
  user_profile_enabled: false
tools:
  tool_search:
    enabled: 'off'
auxiliary:
  title_generation:
    enabled: false
  background_review:
    enabled: false
compression:
  enabled: true
```

使用可导入后端依赖与固定 Hermes 依赖的 Python，从仓库根目录启动 Gateway。脚本在专用 profile 内安装业务插件入口，Gateway 默认绑定 `127.0.0.1:8642`。API 进程设置 `INSURANCE_GATEWAY_URL=http://127.0.0.1:8642` 及相同的 `INSURANCE_GATEWAY_API_KEY` 后按原方式启动。网页和 MCP 继续使用原业务 API 令牌。

```powershell
& $hermesPython -B -X utf8 '新开发/scripts/hermes-insurance-gateway.py' --source $hermesSource
```

Gateway 对同会话的不同请求按原生队列顺序执行。后端暂时失联或回合超出等待时间时返回 HTTP 202。读回会话可检查状态。未取得原生 run ID 时，在首次提交后 24 小时内按原输入及同一个请求键重试。收到明确的已排队回执时等待原生回合重新绑定。取消由当前网页连接触发并交给原生 stop，强杀后由原生 admission ID 和执行代数处理 `unknown`。失败和中断回执仍以原有 HTTP 状态返回。Gateway 回执另带最终的 `gateway_status`，只有原生 run 完成时可发布已绑定的业务结果。

### 采集任务工具

为 API 和需要采集的租户 Gateway 设置 `INSURANCE_CRAWL_ENABLED=1`，并指向同一 `INSURANCE_IDENTITY_DB`、运行库及 Redis 队列。`INSURANCE_CRAWL_WRITERS` 使用租户到可写客户端 ID 列表的 JSON，例如 `{"local":["web"]}`。仅名单内的有效客户端可提交。同租户、同主体的其他有效客户端可以读取任务回执。租户 Gateway 在执行工具时会再次核对发起回合的客户端状态。

| 工具 | 输入与回执 |
| --- | --- |
| `submit_company_document_task` | 可选 `product_ids`，默认使用当前产品。显式列表须为同一保司的一个或多个正整数 ID。公司由主库产品记录确定。返回 `task_id`、状态及实际提交范围 |
| `get_crawl_task` | 必填 `task_id`，返回任务状态、已处理数、各状态单元计数和最多十条单元失败摘要 |

Worker 处理原任务队列中的作业。回合产生提交回执时填充 `crawl_tasks`。租户采集工具返回 `submission_unconfirmed` 后，可在同一回合再次提交同一产品范围。工具复用稳定请求键，用原任务 ID 确认已有作业或补入队，并以成功回执替换该范围的未确认回执。回合失败或中断后，已记录的提交回执仍可读。旧单用户会话启用同一开关后，继续通过本机 API 的管理端 `/api/crawl-tasks` 提交和查询，需要设置相同的 `INTERNAL_API_TOKEN`。旧入口遇到 `submission_unconfirmed` 时，同一回合内重复调用只返回已记录的未确认回执，可先在中台核对任务。

### 合同给付工具

用户可以直接提出给付演示、真实合同核算或明确要求严格核算。Hermes 按当前选定的产品发现责任并调用同一业务服务。

| 工具 | 输入与回执 |
| --- | --- |
| `get_insurance_benefit_requirements` | 可选 `group_keys`。返回现行责任、分支事实、适用假设、依赖和估值证据要求 |
| `calculate_insurance_benefits` | 必填 `group_keys`，可选 `mode`、`facts`、`valuations`。字段和结果沿用 [HTTP 与业务 MCP 给付契约](后端Python接口与测试行为映射.md#合同给付情景与计算回执) |

省略模式时使用正常情景，并明确说明实际采用的假设和待核事项。用户明确要求按已核事实或不用假设时使用 `strict`。显式输入优先，显式 `null` 保留未知。工具读取选定产品及同版资料，已完成回合在 `benefit_result` 中返回最后一次给付试算的结构化回执，历史读回使用同一字段。普通利益演示仍在 `result` 中返回。

### 产品资料核查工具

两个只读工具使用当前所选产品，供原生 Gateway 和进程内会话调用。WorkBuddy 从 `insurance_chat` 使用。

| 工具 | 输入与回执 |
| --- | --- |
| `diagnose_product_materials` | 读取当前产品。返回协会记录、备案证据、最近详情查询尝试、各资料类型的协会披露和官网查证状态，以及现行、历史原件清单。各来源状态独立返回 |
| `read_product_document` | 必填当前产品的 `document_id`，可选物理页 `page`、章节名/编号/ID `section` 和 `offset`。只给文档 ID 时列章节。页码与章节同时提供时取交集。通过 `next_offset` 续读 |

原文回执包含文档版本、原件 SHA-256、布局哈希、解析状态、快照引用和原文分块。原页链接为带 `#page=N` 的正式 PDF 读取地址，继续使用现有 API 鉴权。有效的同版布局可直接读回，缺失或版本不符时尝试按同一 PDF 解析。输出以条款与说明书正文为主，说明书内表格保留表引用。跨产品文档、越界页码及解析缺口返回对应状态。读取正文后，文档与页码引用随会话的 `evidence` 一起保存。

压缩和历史归档由 Hermes 负责。原生 `GET /api/sessions/{id}/messages?include_compacted=true` 随 lineage 读回旧消息和工具结果。网页和 MCP 从同一份 Hermes 原生历史读回完成回合的问答。项目库按原生消息时间和回复摘要关联业务回执，完成后清除待提交输入。新提交的确认丢失时，系统短期保留请求输入以按原键接回同一 run。插件按原生 run、回合及工具调用保存引用，模型重复使用工具调用 ID 时仍可区分。

隔离测试从 `新开发/apps/backend-python` 运行。设置固定源码与依赖路径，测试会自行创建临时 Hermes profile 和业务 SQLite，调用回环合成模型。若后端与 Hermes 依赖位于不同目录，通过 `BAOXIAN_TEST_INSURANCE_DEPS` 指定后端依赖目录。测试覆盖公共 HTTP 和原生 Gateway，GW-03 的环境和结果见[双入口验收记录](保险Agent双入口开发规划.md#gateway-执行迁移)。 [原生探针](Hermes-Gateway原生执行探针.md)

```powershell
$env:BAOXIAN_TEST_HERMES_SOURCE = $hermesSource
$env:BAOXIAN_TEST_HERMES_DEPS = $hermesSitePackages
& $hermesPython -B -X utf8 -m unittest discover -s tests -p 'test_insurance_gateway*.py' -v
```

### 保司资料查询

`GET /api/insurance/companies/{company_id}/materials` 使用既有 `insurance:calculate` 授权。业务 MCP 和 Hermes 会话使用 `get_insurance_company_materials`，入参为 `company_id` 和可选的 `query` 对象。HTTP 将 `query` 字段作为查询参数，数组通过重复参数名传递。

| 参数 | 查询范围 |
| --- | --- |
| `categories` | 可重复指定 `product_catalog`、`clause`、`prospectus`、`rate_table`、`cash_value_table`、`dividend`、`solvency`、`securities_quarterly_report`、`legal_entity`、`shareholding`、`institution`、`institution_event`。省略时读取全部适用资料 |
| `product_id` | 法人名下的产品 ID，返回该产品版本。与 `series_name` 二选一。产品目录包含版本及留存的各类附件 |
| `series_name`、`report_year`、`dividend_snapshot_id` | 精确官网红利系列、报告年度或指定快照。省略快照时读取当前版本。有上述任一条件时覆盖范围限定为红利 |
| `report_period` | `YYYY-Qn` 格式的偿付或证券财务报告期，返回该期留存修订版本及现行标记。可与补采任务 ID 一起提供 |
| `receipt_id` | 读取同一法人下的任务回执，返回状态、范围、来源、执行单元和失败记录。租户读取自己经 HTTP 或 MCP 提交的补采回执，指定产品须在原任务范围内。管理入口可读取统一上游任务回执 |

响应包含 `company`、`coverage`、`product_archive`、`receipt` 和 `citations`。覆盖按来源保留计数单位、发现数、可证分母和条目状态。未获取、待核归属、有证据的未披露以及覆盖未知保持各自状态。红利保留快照、报告年度和原始单元定位，偿付报告保留报告期、版本、指标口径及原页证据。Agent 的引用随回合保存，可在会话详情读回。

Hermes 会话查询单季偿付时，在 `query` 中传 `categories=["solvency"]` 和 `report_period`。定向偿付查询及含偿付报告的大档案优先返回 `current_solvency`，其中包括现行报告版次、比率和原页定位、认证原件链接。首屏摘要及续读页的字符预算为 8,000。沿用原 `company_id` 和 `query`，在工具顶层传 `detail=solvency_history` 查看其他版次及原件，或传 `detail=coverage` 查看覆盖状态、分母和覆盖缺口。根据 `page.next_offset` 继续传同一个 `detail` 和 `offset`，直到 `next_offset` 为 `null`。`full_result_url` 按原查询和凭证取回完整档案。HTTP 和业务 MCP 均提供完整档案。

跟随 `original_url` 可经同一凭证读取已留存的文档、红利快照 JSON 或偿付报告 PDF。读取按法人及具体文档 ID、快照 ID 或 SHA-256 定位，并校验原件完整性。条款及说明书的章节与页码正文继续用 `read_product_document` 查阅。资料查询和原件回读只访问本地留存数据。

如需纳入离线官网目录或偿付报告，将 API 与 Hermes Gateway 的 `BAOXIAN_CATALOG_RECEIPT_DIRS` 或 `BAOXIAN_SOLVENCY_RECEIPT_DIRS` 指向留存目录。目录清单读取已校验的 `manifest.json`，偿付读取采集回执目录下的 `a/` 与原件 `s/`。多个目录用系统路径分隔符分开，Windows 使用分号，Linux 和 macOS 使用冒号。服务按法人全名匹配目录清单，按本地法人 ID 匹配偿付回执。缺少留存证据时返回覆盖未知。

官网产品资料 Worker 记录的目录覆盖可在同一入口读回。定向目录的分母未知，来源证据包含任务 ID、页面计数及已知失败。统一任务保存的事实在 `upstream_versions` 中返回法人、来源范围、披露期、原始获取时间、单位、归属、事实和来源 URL。按同一业务记录串联 `previous_id`，`current` 标明当前版本。来源失败出现在 `coverage.scopes` 与任务回执，上一次有效事实继续可查。原件通过 `upstream-originals/{version_id}` 按法人取回并核验 SHA-256。 [入队、数据库迁移与留存导入](../1.信息接入与资料获取/统一保司资料任务.md)

租户可通过 `GET /api/insurance/companies` 发现法人 ID，或按 `name` 查询名称、别名和曾用名，按字符串 `code` 确认外部编码候选。业务 MCP 和 Hermes 会话使用 `find_insurance_companies`，MCP 将筛选字段包装在 `query` 内。请求使用 `insurance:calculate` 授权。 [保司查找及证据时点](../1.信息接入与资料获取/保司主档与机构沿革.md#租户只读查询)

#### 保司全景

同一 HTTP 路由传 `view=dossier`。业务 MCP 和 Hermes 在同一工具的 `query` 中传入该参数。可组合以下条件。

| 参数 | 全景范围 |
| --- | --- |
| `as_of` | 主档、股东及机构沿革时点，使用 `YYYY-MM-DD`。省略时返回留存事实。已生效区间、已终止区间、未来生效事实、历史观测、较早事件、日期未决与更正前事实各自保留 |
| `institution_key` | 仅按法人内机构键限定主档的机构及沿革。同一响应的季报、红利和产品资料沿用已有筛选条件 |
| `start_period`、`end_period` | 季度闭区间，格式为 `YYYY-Qn`。两端同时给出。省略时按该法人最早和最晚有留存发现或报告的季度取区间 |
| `start_year`、`end_year` | 红利年度闭区间。两端同时给出。省略时按当前快照中最早和最晚有年度观测的年份取区间 |
| `product_id` | 精确本地产品版本，同时限定产品覆盖和档案。股东、机构、季报和红利统计仍属于同一法人 |

全景增加 `profile`、`quarters`、`dividend_statistics` 和 `dossier_coverage`。季度保留偿付报告修订、发现回执、证券季报及对应缺字段。红利统计保留分组口径、分母、样本和快照。覆盖未知表示现有证据不足。产品档案保留备案证据、在售或停售、待核归属和来源快照。`citations` 同时包含原件引用，下载仍由同一法人范围和原件摘要约束。

API 与 Hermes Gateway 从产品库读取主档及 MinIO 原件，已有库使用 `006_company_profile.sql`。偿付发现回执从上述偿付目录的 `d/` 读取。证券季报使用可选 `BAOXIAN_SECURITIES_FILINGS_MANIFEST`，指向本地 JSON 数组，单项形如 `{"company_id":71,"period":"2026-Q3","original":{"path":"reports/Q3.pdf","sha256":"<原件 SHA-256>","url":"<公开原件 URL>"}}`。PDF 路径相对于清单，读取时复核哈希，解析时核对封面法人全名与报告期。`profile-originals/{fact_id}` 和 `securities-originals/{sha256}` 均位于同一 `/materials` 路由下并使用相同凭证。全景使用现有留存资料，可与 `receipt_id` 一起查询既有回执。

## 提交回合

`POST /api/insurance/chat`

```json
{
  "request_id": "a-client-generated-uuid",
  "message": "男，0 岁，趸交 2000 元，第 0 年末退保有多少？",
  "conversation_id": null,
  "product_id": 4
}
```

- `message` 是 1–4000 字符的用户消息。`request_id` 是客户端生成的 1–128 字符请求键，每个新输入使用一个新键。
- 省略或传入 `null` 的 `conversation_id` 由 Hermes 生成新 ID。首轮请求键关联该 ID，供响应丢失时重试。需要续接时传入服务返回的 ID。接口只接受 Hermes 原生 ID。已有会话可从列表选取其原生 ID，旧业务 ID 和未知 ID 返回 404。
- `product_id` 可省略，服务会沿用会话产品，或让 Agent 查找候选并确认。传入库内正整数产品 ID 会明确选择该版本。产品切换清除此前的条件，当前回合成功后发布新状态。
- 首个请求收不到响应时要按原输入重试，包括相同请求键。服务已响应后也可用该会话 ID 重试同一请求。服务对比同一会话内请求键对应的消息与产品 ID，复用完全相同的回执。同键改输入返回 409。Gateway 会话中的新请求由原生队列接纳。进程内会话忙时返回 409，可在回合结束后重试。

成功返回 HTTP 200 和一个回合对象。回执字段如下。

| 字段 | 类型或含义 |
| --- | --- |
| `conversation_id`, `turn_id`, `request_id` | 会话、单次执行及客户端请求键，均为字符串 |
| `message`, `answer` | 完成回合的原用户消息及 Agent 文本答复，均从 Hermes 原生历史读回。数值答复结合所问产品、条件、适用基数和必要换算，按问题展开。未完成回合返回空 `message` 和 `null` 答复，保留状态与错误 |
| `status` | `running`、`completed`、`failed`、`interrupted` |
| `product_id`, `conditions` | 当前选择的产品 ID（可为 `null`）和确定性试算接口接受的条件对象 |
| `candidates` | 本轮目录搜索候选。每项有 `product_id`、`name`、`company`、`filing_number`、`sales_status` |
| `result` | 本轮试算结果。保费换算和年度查询标为 `display: focused`，年度查询的 `rows` 只含目标年度。显式完整演示标为 `display: full`。未试算为 `null` |
| `benefit_result` | 可选。完成回合的合同给付回执，包括情景和假设版本、责任组结算、组成及依赖、命中分支、金额或缺项和来源。网页从此字段展示给付 |
| `evidence` | 回合读回的证据和试算来源。可包含公式与原件引用、现价表及计价基数、费率产物与格坐标、给付事件摘要。先前回合的证据可随历史读取 |
| `missing`, `gaps` | 缺失输入字段及业务缺项说明，均为字符串数组 |
| `started_at`, `finished_at`, `error` | UTC ISO 时间，未结束时 `finished_at` 为 `null`。失败或中断时 `error` 含 `code` 和 `message`。原生完成历史暂不可读时，接口返回 503 `history_unavailable` |

| HTTP | 含义 |
| --- | --- |
| 202 | 相同请求仍在执行，返回 `running` 回执。可查历史或重试同一请求 |
| 400 | `validation_error`，参数有误 |
| 401 | `unauthorized`，缺少令牌或令牌错误 |
| 404 | `conversation_not_found`，或显式选择的产品不存在（`not_found`） |
| 409 | `conversation_busy`，或同一请求键的输入发生变化（`request_conflict`） |
| 503 | `conversation_unavailable` 表示未配置服务。其余为终态回合对象，`error.code` 为 `turn_failed` 或 `turn_interrupted`。提交新请求键可再次尝试 |

## 历史和直接试算

- `GET /api/insurance/conversations?limit=50&offset=0` 返回 `{items: [...]}`。每项含 `conversation_id`、`updated_at`、`product_id`、`conditions`。按 Hermes 原生会话活跃顺序分页，`limit` 范围 1–200。
- `GET /api/insurance/conversations/{conversation_id}` 返回同一会话对象及按提交顺序排列的 `turns` 回执数组。中断或失败的回合仍可见。Gateway 模式下，API 重启后仍可查询 Gateway 正在执行的回合。Gateway 在途退出时通过原生运行状态恢复。
- 直接试算继续使用 `POST /api/products/{product_id}/illustration`。产品详情单轮对话继续使用 `POST /api/products/{product_id}/illustration/chat`，输入仍为 `{question, conditions}`。

### 独立计算工具

下列三个只读入口均使用 `POST /api/products/{product_id}/illustration` 加表中的后缀。请求体直接放业务参数，MCP 根据工具签名将 `conditions` 或 `query` 转发为请求体。Hermes 在已选产品上使用相同的业务参数和结构化结果，可沿用对话中已确认的投保条件。直接 HTTP 和 MCP 试算调用无需会话 ID。

| HTTP 后缀 | 参数 | 主要返回值 |
| --- | --- | --- |
| `/premium` | `sex`、`age`、`payment_years` 及 `basic_amount` 或 `annual_premium`。趸交的 `payment_years` 为 `1` | `annual_premium`、`basic_amount`、`total_premium`、用到的 `rate_conversion` 和缺少的条件。保费按给定年限计算计划总额 |
| `/years` | 试算条件、必填 `years`、可选 `metrics`。单个年度的退保或身故可用 `scenario` 指定情景，由该年度确定退出时点 | `years`、`metrics`、`rows`、相关 `calculation`、适用的 `exit`。每个指定年度都有一行，缺少的值为 `null`。现价字段按一位小数返回 |
| `/full` | 试算条件。使用退保或身故情景时指定 `exit_year` | `display: full`、从保单年度 1 开始的 `rows`、`assumptions` 和适用的 `exit`。现价字段按一位小数返回 |

年度指标为 `premium`（当年保费）、`cumulative_premium`（累计保费）、`benefit`（当年保证领取）、`cumulative_benefit`（累计保证领取）、`cash_value`（现金价值）和 `death_benefit`（身故给付）。例如，查询第 0 年末退保用 `{"sex":"male","age":0,"payment_years":1,"annual_premium":"2000","years":[0],"metrics":["cash_value"],"scenario":"surrender"}`。查询各年分别退保时可以在 `survival` 情景查询各年度现价。工具返回 `status` 和 `missing`，数值金额为十进制字符串或 `null`。

## 网页流式回合

网页为同一个 POST 对话接口发送 Accept: text/event-stream。Hermes 模型文本增量由 delta 事件返回，字段为 text。result 事件承载 status 与 body，其中 status 是等价 JSON 请求的 HTTP 状态，body 是已保存回执或错误。连接存活期间发送 SSE 注释作为心跳。网页停止生成或连接断开后，服务用 Hermes 原生硬中断尝试结束该回合。回合最终状态以历史或相同请求键读回为准。

## 本机租户 Gateway

API 与 Gateway 启动进程读取同一份本机 JSON，由 `INSURANCE_HERMES_PROFILES` 指定路径。业务 API 还需要已初始化的 `INSURANCE_IDENTITY_DB`。JSON 的键是已签发客户端凭证关联的租户。每个租户使用独立运行目录、运行标识和回环端口。相对目录按 JSON 文件位置解析，Hermes home 为该目录的 `hermes-home/`。

```json
{
  "tenant-a": {
    "runtime_id": "insurance-a",
    "directory": "profiles/a",
    "gateway_url": "http://127.0.0.1:18642",
    "key_env": "INSURANCE_A_GATEWAY_KEY"
  },
  "tenant-b": {
    "runtime_id": "insurance-b",
    "directory": "profiles/b",
    "gateway_url": "http://127.0.0.1:18643",
    "key_env": "INSURANCE_B_GATEWAY_KEY"
  }
}
```

各 home 安装本契约中的专用 Gateway `config.yaml`，各自进程和 API 配置对应的 Gateway 密钥。在 `新开发/` 运行 `python scripts/hermes-insurance-gateway.py --source HERMES_SOURCE --tenant tenant-a`，同样方式启动另一租户。进程绑定的端口、状态目录和密钥由运行表确定。首轮按本机可信进程部署。已有管理端单用户会话支持用独立的 `INSURANCE_CONVERSATION_DIR` 配置。

网页对话请求和可选助手 MCP 使用已签发的租户客户端凭证。会话绑定租户、主体、运行标识与原生 ID。同租户同主体的不同客户端可继续会话。同租户的其他主体也无法读取、继续、订阅或取消该会话。配置租户助手时，给 `--assistant` 设置 `INSURANCE_ASSISTANT_MCP_CLIENT_TOKEN` 和 `INSURANCE_ASSISTANT_MCP_BASE_URL`。

在 `POST /api/insurance/chat` 提供 `case_id` 可选择本人创建的方案。省略 `revision` 时获取受理时实际最新版本，也可明确指定已保存的修订。选择方案时省略 `product_id`。回合完成后返回实际 `case_id` 和 `revision`，下一回合从本会话已保存的业务状态续接。聊天中的条件调整只写会话业务状态。显式切换产品会清除旧方案及条件关联。

- `GET /api/insurance/conversations/{conversation_id}/turns/{turn_id}/events` 订阅已绑定的原生 run SSE。可用 `Last-Event-ID` 恢复。原生 run 尚未绑定时返回 409。
- `POST /api/insurance/conversations/{conversation_id}/turns/{turn_id}/cancel` 请求取消已登记的回合。正在结算时返回 202，回合已结算时返回 200 及当前状态。
- 对外部主体的会话或回合返回 404。回合事件地址使用保险回执中的 `turn_id`。聊天 POST 的已有流式响应与断开时取消行为继续可用。

### 迁移旧会话

先停止旧 API 与 Gateway，将原运行目录完整复制到隔离目录，并把运行表的指定租户指向该副本。旧回合应已结算。迁移命令在后端环境运行，`--owner` 使用目标凭证的 `principal_id`。

```powershell
python -m baoxian_api.insurance_conversation_migrate --profiles profiles.json --tenant tenant-a --owner alice
python -m baoxian_api.insurance_conversation_migrate --profiles profiles.json --tenant tenant-a --owner alice --backup-dir verify/backup-a
```

第一条命令只读核对 `owner=local` 的原生 ID、原生会话数和消息摘要。第二条命令在新建的外部备份目录核对 SQLite 备份，再事务性回填归属和首轮幂等索引。两个备份分别为 `conversations.sqlite3` 和 `state.db`。恢复完整运行目录使用停机复制的目录。原生数据库继续留在原 home，既有文件及 ID 保留。对同一目标重跑返回已有迁移回执。使用租户凭证重启 API 与 Gateway，验证原会话读回和续接。旧嵌入式会话继续使用原检查点和进程内运行器，需要 `ILLUSTRATION_PROVIDER_CONFIG` 以及可导入固定 Hermes 的 API 环境。原生 run 的订阅和取消适用于 Gateway 回合。

## 本机 MCP 与 WorkBuddy

从 `新开发/` 用将供 WorkBuddy 启动的 Python 安装官方 SDK 可选依赖。

```powershell
& .\.venv-python\Scripts\python.exe -m pip install './apps/backend-python[mcp]'
```

### 默认业务连接器

签发本机客户端凭证，并将同一 SQLite 文件路径设为本机 API 的 `INSURANCE_IDENTITY_DB`。API 启动后即可使用业务连接器，Hermes Gateway 可按对话需求独立启停。

```powershell
& .\.venv-python\Scripts\python.exe -m baoxian_api.client_credentials --db C:/path/to/clients.sqlite3 issue local workbuddy --principal local-user
```

替换 `command` 为已安装可选依赖的 Python 绝对路径。在 WorkBuddy 自定义连接器的凭据配置里为子进程注入签发的 `INSURANCE_MCP_CLIENT_TOKEN`。采用连接器包 token 模式时，在 `token-schema.json` 中声明该字段。 [WorkBuddy 连接器规范](https://open.workbuddy.cn/docs/connector)

```json
{
  "mcpServers": {
    "insurance-business": {
      "type": "stdio",
      "command": "C:/path/to/新开发/.venv-python/Scripts/python.exe",
      "args": ["-m", "baoxian_api.insurance_mcp"],
      "env": {
        "INSURANCE_MCP_BASE_URL": "http://127.0.0.1:3001",
        "INSURANCE_MCP_CLIENT_TOKEN": "${INSURANCE_MCP_CLIENT_TOKEN}"
      },
      "timeout": 300000
    }
  }
}
```

`INSURANCE_MCP_BASE_URL` 默认是 `http://127.0.0.1:3001`。两个连接器都使用回环 IP、固定 HTTP API 路径和 MCP 标准输出，禁用代理和重定向。

业务连接器需要采集工具时，在其进程环境中额外设置 `INSURANCE_CRAWL_ENABLED=1`，同时启用 API 的[采集配置](#采集任务工具)。两个工具直接经租户 HTTP 入口调用任务服务，无需创建 Hermes 会话。

| 可选 MCP 工具 | 输入与结构化输出 | HTTP 入口 |
| --- | --- | --- |
| `submit_company_document_task` | 必填 `product_ids`、`request_id`。接纳后返回 `task_id`、状态及范围。同一客户端用原请求号重试可读回原任务，更换产品范围返回 `409 request_conflict`。队列状态不能确认时返回 `503 submission_unconfirmed` |
| `get_crawl_task` | 必填 `task_id`。同租户、同主体可读回状态、计数和失败摘要。其他主体与不存在的任务统一返回 `404 task_not_found` |

采集提交对应 `POST /api/insurance/crawl-tasks`，回执查询对应 `GET /api/insurance/crawl-tasks/{task_id}`。缺少采集写权限的租户客户端提交时返回 `403 crawl_write_forbidden`。

| MCP 工具 | 输入与结构化输出 | HTTP 入口 |
| --- | --- | --- |
| `get_insurance_identity` | 空参数，读回 tenant、principal、client 与 scopes | `GET /api/insurance/identity` |
| `search_insurance_products` | `query` 和可选 `limit`、`offset`、`company_id`、`status`，返回产品候选及备案和销售状态 | `GET /api/insurance/products` |
| `get_insurance_product` | `product_id`，返回名称、备案、分类、公司及销售与资料接入状态 | `GET /api/insurance/products/{product_id}` |
| `get_insurance_product_distribution` | 必填 `company_id`，可选 `sales_status`，返回本地险种与销售状态分布和每格产品明细 | `GET /api/insurance/products/distribution` |
| `get_insurance_product_dividend_history` | 必填 `product_id`，可选 `report_year`、`snapshot_id`，返回已核归属的公开历史红利 | `GET /api/insurance/products/{product_id}/dividends/history` |
| `get_insurance_series_dividend_history` | 必填 `company_id` 和精确的 `series_name`，可选 `report_year`、`snapshot_id`，返回官网系列披露 | `GET /api/insurance/companies/{company_id}/dividends/series` |
| `find_insurance_companies` | 可选 `query`，按法人名称、别名或外部编码读取候选及证据时点 | `GET /api/insurance/companies` |
| `get_insurance_company_materials` | `company_id` 和可选 `query`，返回同版档案、披露、覆盖、回执和证据链接。全景视图支持 `institution_key` | `GET /api/insurance/companies/{company_id}/materials` |
| `get_insurance_company_dividend_summary` | 必填 `company_id`、`report_year`，返回按口径拆分的有效样本数、均值和出处 | `GET /api/insurance/companies/{company_id}/dividends/summary` |
| `diagnose_product_materials` | `product_id`，返回披露和资料状态、当前及历史原件引用 | `GET /api/insurance/products/{product_id}/materials` |
| `read_product_document` | `product_id` 和 `request`，内含 `document_id` 及可选 `page`、`section`、`offset`。返回版本、哈希、解析状态、原页引文和正文或目录，用 `next_offset` 翻页 | `POST /api/insurance/products/{product_id}/materials/read` |
| `calculate_insurance_premium` | `product_id`、`conditions`，返回保费、总保费、基本保额及费率换算 | `POST /api/products/{product_id}/illustration/premium` |
| `query_insurance_years` | `product_id`、`query`，按 `years` 和 `metrics` 返回年度值与计算口径 | `POST /api/products/{product_id}/illustration/years` |
| `insurance_illustration` | `product_id`、`conditions`，返回完整逐年演示及演示假设 | `POST /api/products/{product_id}/illustration/full` |
| `create_insurance_case` | `product_id`、`conditions`、`request_id`，创建第 1 版 | `POST /api/insurance/cases` |
| `list_insurance_cases` | 可选 `limit`、`offset`，列出当前主体的各方案最新版本 | `GET /api/insurance/cases` |
| `read_insurance_case` | `case_id` 和可选 `revision`，省略版本时读取最新版本 | `GET /api/insurance/cases/{case_id}` |
| `update_insurance_case` | `case_id`、`expected_revision`、`product_id`、`conditions`、`request_id`，生成新版本 | `PUT /api/insurance/cases/{case_id}` |
| `save_insurance_result` | `case_id`、`revision`、`calculation`、`request_id`，返回已保存的 `result_id` 及计算回执 | `POST /api/insurance/results` |
| `read_insurance_result` | `result_id`，读回存档的输入、方案版本、演示数据版本及输出 | `GET /api/insurance/results/{result_id}` |

除身份自查使用 `identity:read`，其余业务工具沿用本机凭证的 `insurance:calculate` 权限。正文读取优先复用已保存且核验通过的解析布局。缓存未命中时按需解析并随响应返回，不写入解析缓存。查阅资料、试算和保存方案均独立于 Hermes 对话。金额为十进制字符串或 `null`，现价显示一位小数。完整演示从第 1 保单年度起，源表有实值的第 0 年可单独查询。试算中的缺项通过 `status` 和 `missing` 返回。

保费与年度试算沿用 `missing` 返回待补输入。已发布费率格可以证明当前条件还需要填写保险期间或最长护理给付期时，返回对应字段。年度试算按现价模型绑定的费率版本判定缺项。原表明确标为不适用的组合返回 `issue: rate_not_applicable`，其他无唯一可用格的情况返回 `issue: rate_unavailable`。需要同版费率的现价，在费率未命中时保留 `calculation.cash_value.values_per_unit`，对应年度金额留空。

#### 本地产品险种与销售状态分布

分布查询使用正整数法人 `company_id`，沿用产品查询的 `insurance:calculate` 权限。`observed_at` 是本次读取的 UTC 时点。每格返回 `category_code`、`category_name`、归并后的 `sales_status`、`count` 和 `products`。明细包含 `product_id`、名称、备案号、主库的有效销售状态、来源状态采集时间 `status_fetched_at` 和人工更正时间 `confirmed_at`。可用同一产品 ID 读取详情。

同一法人的主库产品以稳定的 `product.id` 为计数单位。关联的协会记录、条款修订和历史原件不增加计数。主库中同名不同 ID 各计一次，备案号为空仍沿用产品 ID。人工更正的销售状态优先。在售归 `on_sale`，停售、停用和合并状态 `stopped` 归 `off_sale`，其余归 `unknown`。分类沿用 `/api/categories` 的协会代码和名称，缺失或未识别代码归未归类（`category_code: null`）。可单选 `on_sale`、`off_sale` 或 `unknown`，省略时包含全部状态。只返回有明细的统计格，格子计数之和等于所选范围的 `total_products`。该范围无产品时返回空明细和零计数。

`source` 为 `product_master`，`catalog_coverage` 为 `not_assessed`。分母覆盖当前库内该法人的产品，官网目录、互联网样本和新书留存的 478 条对照样本均在此范围之外。`pending_identity_review_count` 是采集库中显式绑定该法人的待处理产品身份复核回执数，同一候选的多次回执可各计一次。该计数独立读取、适用于整个法人、无需随销售状态筛选，且不增加产品分母。复核服务未配置时该字段为 `null`。

#### 方案版本和结果

三个试算工具也接受 `case_id` 和 `revision`，此时省略显式产品和条件。指定年度工具另传 `years` 与可选 `metrics`。HTTP 使用 `POST /api/insurance/case-calculations`，请求包含 `case_id`、`revision` 和 `calculation`。其中 `calculation.kind` 可取 `premium`、`years` 或 `full`。使用 `years` 时在同一对象内传 `years` 与可选 `metrics`。两种试算方式都是只读调用。

更新请求提供完整的产品与条件快照。省略的条件使用默认值，切换产品时按本次提交的条件创建修订。旧版本保留，提交过期版本返回 HTTP 409 `revision_conflict` 和 `current_revision`。创建、更新和保存按已认证租户、主体、客户端及操作划分 `request_id` 作用域。同一作用域内以相同参数重试会读回原回执，用于不同参数则返回 HTTP 409 `request_conflict`。

保存使用相同的 `calculation` 结构。服务端读取指定版本并计算，保存方案条件、计算参数、结构化结果、引擎和本次实际读取的数据快照摘要，以及适用的费率与现价来源。原始保存结果在条件或数据更新后仍可用 `result_id` 读回。

新保存的年度现价和退保金额以原精度十进制字符串归档在 SQLite，公开响应按一位小数展示。此前仅保存展示值的记录继续按原回执读回。

配置 `INSURANCE_IDENTITY_DB` 后，API 会初始化业务 SQLite。默认将凭证库文件的扩展名换成 `.quotes.sqlite3` 并放在同一目录，可用 `INSURANCE_BUSINESS_DB` 指定路径。重启时使用同一文件。同租户同主体的客户端共享方案和结果，其他主体与租户读取时返回 HTTP 404。以上方案与结果接口均要求租户客户端凭证。

### 可选助手连接器

需要延续本机网页对话时，添加下列 stdio 配置并注入对应主体的客户端凭证。已有明确配置的旧对话入口仍可使用原 `INTERNAL_API_TOKEN` 配置。

```json
{
  "mcpServers": {
    "insurance-assistant": {
      "type": "stdio",
      "command": "C:/path/to/新开发/.venv-python/Scripts/python.exe",
      "args": ["-m", "baoxian_api.insurance_mcp", "--assistant"],
      "env": {
        "INSURANCE_ASSISTANT_MCP_BASE_URL": "http://127.0.0.1:3001",
        "INSURANCE_ASSISTANT_MCP_CLIENT_TOKEN": "${INSURANCE_ASSISTANT_MCP_CLIENT_TOKEN}"
      },
      "timeout": 300000
    }
  }
}
```

| MCP 工具 | 输入与用途 |
| --- | --- |
| `insurance_chat` | `request_id`、`message`，可选 `conversation_id`、`product_id` 或 `case_id` 与 `revision`。提交新回合或按原输入重试 |
| `list_insurance_conversations` | 可选 `limit`、`offset`。列出最近会话及当前产品和条件 |
| `read_insurance_conversation` | `conversation_id`。读回会话回合与证据 |

两种入口的工具均在 `structuredContent` 返回 HTTP JSON 对象，并同时提供 JSON 文本。助手对话的 `answer` 为本轮答复，数值和年度行在 `result` 中读取。HTTP 202 以正常工具结果携带 `running` 回执。HTTP 错误标记为 MCP `isError` 并保留错误对象或失败回合回执。连接失败或超时使用 `service_unreachable` 或 `service_timeout`。

从网页复制会话 ID，在 `insurance_chat` 输入该 ID、新请求 ID 和追问。原请求响应丢失时，用同一请求 ID 和原输入重试。断开 MCP 连接或重新启动子进程后，仍可使用同一会话 ID 续接，并在网页读回追加回合。

从 `新开发/apps/backend-python/` 运行官方 SDK 客户端测试。测试使用独立 HTTP 服务、临时客户端凭证、隔离会话目录及受控产品和原件。配置 `BAOXIAN_TEST_HERMES_SOURCE` 和 `BAOXIAN_TEST_HERMES_DEPS` 可同时运行启动并停止固定版 Gateway 的用例。Gateway 使用另一套 Python 时设置 `BAOXIAN_TEST_HERMES_PYTHON`。

```powershell
& ..\..\.venv-python\Scripts\python.exe -m unittest discover -s tests -p test_insurance_mcp.py -v
```
