# Python 后端接口契约与副作用映射

> 状态：现行验收基线；已逐路由核对输入字段、校验、响应、错误和持久化/队列边界。
> 适用日期：2026-11-17
> 不要据此实施：否

本文记录后端运行入口 `apps/backend-python/baoxian_api/app.py` 及其业务服务。下表的“副作用”写明请求本身的读写边界；后台 Worker 后续副作用另列于后文。

## 公共契约

独立网页与 WorkBuddy 共用的对话、历史、回合错误及持久化见[保险 Agent 对话 HTTP 契约](保险Agent对话HTTP契约.md)。

- `GET /health` 免认证。其他请求使用 `Authorization: Bearer <凭证>`。内部访问令牌 `INTERNAL_API_TOKEN` 支持中台管理和现有业务调用。租户客户端凭证允许身份自查、查询公开产品、读取归属原件正文及直接试算。配置租户运行表后，租户凭证可访问本主体的会话。凭证缺失、无效、过期或已撤销返回 `401 unauthorized`。有效租户凭证访问管理或未向租户开放的入口时返回 `403 forbidden`。
- 租户主体由凭证绑定决定。租户请求的查询参数或身份标头不能指定租户、主体或客户端。试算请求体沿用现有字段校验，包含额外身份字段返回 `400 validation_error`。
- FastAPI/Pydantic 参数错误统一为 `400 {code: "validation_error", message: "请求参数无效", details: [{path, message}]}`。业务错误的专用状态码见路由表。未捕获的数据库、Redis、MinIO 异常保持 HTTP 500，不伪装成业务错误码。
- `not_found` 为统一 404 code；以下使用 `400 code` 等简写表示 HTTP 状态及 JSON `code`。所有数据库时间序列化为 UTC ISO 字符串（毫秒、`Z`）。
- `DATABASE_URL` 是产品库；`CRAWL_DATABASE_URL` 是任务、设置、调度、快照、失败和待确认运行库；队列固定沿用 BullMQ/Redis，默认队列名 `crawl`；文件与 HTML 快照对象沿用 MinIO。接口不改 schema。

### 初始化和管理本机客户端

从后端目录运行以下命令，将 `INSURANCE_IDENTITY_DB` 配置为同一凭证库的绝对路径。数据库的父目录应已存在。首次签发会建立凭证表。未配置时，内部访问令牌仍可调用现有 HTTP 入口。

```powershell
python -m baoxian_api.client_credentials --db PATH issue tenant-a workbuddy --principal person-a
python -m baoxian_api.client_credentials --db PATH issue tenant-a web --principal person-a
python -m baoxian_api.client_credentials --db PATH rotate tenant-a workbuddy
python -m baoxian_api.client_credentials --db PATH revoke tenant-a web
```

`issue` 和 `rotate` 可传 `--expires-in SECONDS`。签发和轮换仅在命令输出中交付新凭证，库内保存摘要及绑定。轮换保留三个主体标识并停用旧凭证。撤销只影响指定租户的指定客户端。API 以只读模式查凭证，管理命令负责写入独立凭证库。

### 协会索引详情证据

`GET /api/products/{id}` 的 `associationRecords[].detailEvidence` 为 `null` 或按 `termsno` 保存的 JSON。`latestAttempt` 含本次详情状态、原因、来源、取证时间、原始详情与尝试次数，以及本次的公司、备案和四类披露结果。`company`、`filing` 和 `disclosures` 供下游读取已有证据；`disclosures` 按类保留最近可证实条目。采集失败和字段未知保留已有证据，新的备案冲突或低可信识别保留其状态，供归属逻辑复核。

产品详情对条款、费率表、现金价值表、说明书分别返回 `materials[].associationDisclosure` 和 `materials[].officialResult`。协会字段给出逐记录状态及原因，状态为 `disclosed`、`not_disclosed` 或 `unknown`，原始披露证据见 `associationRecords[].detailEvidence`。多条记录状态不一致时，汇总为未知。

官网字段提供最近一次逐类查证的 `status`、`reason` 和采集任务 `taskId`，独立的 Hermes 调用可返回空任务 ID。查全未见时按协会证据给出 `disclosed_not_found`（已披露未找到）、`not_provided`（明确未提供）或 `not_found`（协会披露未知）。`not_run` 表示没有查证结果，`search_failed` 表示官网读取失败，`attribution_pending` 表示身份未确认，`download_failed` 表示文件下载失败，`downloaded` 表示成功获取原件。协会明确未披露但官网已获取原件时提供差异说明。当前原件及来源由 `sources[]` 提供，有当前原件时 `materials[].status` 为 `downloaded`。同一任务重试产生的新结果会更新 `officialResult`，下载失败明细仍可在任务报告中核查。

真实模式 Worker 为选中的有 `termsno` 的记录取证。网络、超时和 HTTP 失败按记录使用任务的重试配置；详情失败原因留在 `latestAttempt`，列表分页进度继续计算。协会要求人工验证时记录 `manual_required`。调用 `IndexTaskProcessor.refresh_detail(termsno, verification=...)` 可对已索引记录使用本次人工验证信息，直接刷新产品库该条记录的证据；该入口不存验证输入，不读取索引列表或调整共享游标。操作员提供的验证信息每次调用只使用一次。

## HTTP 路由逐项核对

响应字段缩写按以下完整目录理解：产品行含 `id,companyId,companyName,name,identityGroup,sameNameCount,salesStatus,salesStatusRaw,saleDateRaw,previousSalesStatusRaw,statusFetchedAt,sourceUrl,officialProductUrl,categoryCode,categoryName,officialProductCode,filingNumber,confirmedName,confirmedSalesStatus,correctionNote,confirmedAt,confirmedBy,integrationStatus,integrationStatusReason,integrationLastTaskId,integrationStatusUpdatedAt`；产品详情另含 `associationRecords[{associationRecordId,salesStatus,salesStatusRaw,saleDateRaw,statusFetchedAt,sourceUrl,categoryCode,categoryName,officialProductCode,filingNumber}]`、`materials[{type,label,status}]`、当前 `sources[]` 和历史 `history[]`（来源项含 `id,documentId,type,sourceUrl,downloadUrl,snapshotKey,fetchedAt,linkStatus,mimeType,size`）。任务行含 `id,type,status,scope,config,reportedTotal,readCount,uniqueCount,parentTaskId,createdAt,updatedAt,startedAt,finishedAt`；单元含 `id,taskId,unitKey,page,state,cursor,attempts,lastError,updatedAt`。任务响应中的内部 `_` 前缀 scope 字段会剔除。快照项字段为 `id,documentId,taskId,snapshotKind,sourceUrl,downloadUrl,snapshotKey,pageTitle,supportingText,fetchedAt`。待确认行含 `id,type,status,taskId,payload,resolution,resolvedProductId,resolvedBy,createdAt,updatedAt,resolvedAt`；计划行含 `id,categoryCode,categoryName,everyMinutes,enabled,createdAt,updatedAt`；失败行含 `id,taskId,companyId,productId,type,title,downloadUrl,sourcePageUrl,reason,message,createdAt,companyName,productName`。列表接口返回 `{items}` 或表中标出的分页/报告外层字段。

| 方法与路径 | 请求字段及校验 | 成功响应 | 错误响应 | 数据库 / 队列 / 对象存储副作用 | 行为测试 |
| --- | --- | --- | --- | --- | --- |
| `GET /api/insurance/companies` | 按名称或标识查找公司 | 200，按业务状态区分缺项 | 401/403，参数错误或未命中按接口契约返回 | 只读 | test_api.py、test_insurance_mcp.py |
| `GET /api/insurance/companies/{company_id}/materials` | 查询资料覆盖、档案或原件清单 | 200，按业务状态区分缺项 | 401/403，参数错误或未命中按接口契约返回 | 只读 | test_api.py、test_insurance_mcp.py |
| `GET /api/insurance/companies/{company_id}/dividends/series` | 历史红利序列 | 200，按业务状态区分缺项 | 401/403，参数错误或未命中按接口契约返回 | 只读 | test_api.py、test_insurance_mcp.py |
| `GET /api/insurance/companies/{company_id}/dividends/summary` | 历史红利统计 | 200，按业务状态区分缺项 | 401/403，参数错误或未命中按接口契约返回 | 只读 | test_api.py、test_insurance_mcp.py |
| `GET /api/insurance/products/{product_id}/dividends/history` | 产品历史红利 | 200，按业务状态区分缺项 | 401/403，参数错误或未命中按接口契约返回 | 只读 | test_api.py、test_insurance_mcp.py |
| `GET /api/insurance/products/distribution` | 产品分布 | 200，按业务状态区分缺项 | 401/403，参数错误或未命中按接口契约返回 | 只读 | test_api.py、test_insurance_mcp.py |
| `GET /api/insurance/companies/{company_id}/materials/originals/{document_id}` | 按公司归属读取来源原件 | 200，按业务状态区分缺项 | 401/403，参数错误或未命中按接口契约返回 | 只读 | test_api.py、test_insurance_mcp.py |
| `GET /api/insurance/companies/{company_id}/materials/dividend-originals/{snapshot_id}` | 按公司归属读取来源原件 | 200，按业务状态区分缺项 | 401/403，参数错误或未命中按接口契约返回 | 只读 | test_api.py、test_insurance_mcp.py |
| `GET /api/insurance/companies/{company_id}/materials/profile-originals/{fact_id}` | 按公司归属读取来源原件 | 200，按业务状态区分缺项 | 401/403，参数错误或未命中按接口契约返回 | 只读 | test_api.py、test_insurance_mcp.py |
| `GET /api/insurance/companies/{company_id}/materials/solvency-originals/{digest}` | 按公司归属读取来源原件 | 200，按业务状态区分缺项 | 401/403，参数错误或未命中按接口契约返回 | 只读 | test_api.py、test_insurance_mcp.py |
| `GET /api/insurance/companies/{company_id}/materials/securities-originals/{digest}` | 按公司归属读取来源原件 | 200，按业务状态区分缺项 | 401/403，参数错误或未命中按接口契约返回 | 只读 | test_api.py、test_insurance_mcp.py |
| `GET /api/insurance/companies/{company_id}/materials/upstream-originals/{version_id}` | 按公司归属读取来源原件 | 200，按业务状态区分缺项 | 401/403，参数错误或未命中按接口契约返回 | 只读 | test_api.py、test_insurance_mcp.py |
| `POST /api/insurance/scripts/search` | 按查询文本检索已发布话术 | 200，按业务状态区分缺项 | 401/403，参数错误或未命中按接口契约返回 | 只读 | test_api.py、test_insurance_mcp.py |
| `GET /health` | 无；唯一免认证路由 | `200`：`status, service, version, timestamp` | 无业务错误；不受令牌约束 | 无；仅进程内生成 UTC 时间 | `test_api.py::test_health_is_public`; `test_api_process.py` |
| `GET /api/insurance/identity` | Bearer 凭证 | `200`：`kind, tenant_id, principal_id, client_id, scopes` | `401 unauthorized`；`403 forbidden` | 只读凭证库；不返回凭证及摘要 | `test_tenant_identity.py` |
| `GET /api/insurance/products` | 关键字 `query`，可选 `limit`、`offset`、`company_id`、`status` | `200` 返回候选产品 ID、名称、公司、备案号及销售状态 | `400 validation_error`，`401 unauthorized`，`403 forbidden` | 只读产品索引 | `test_insurance_mcp.py` |
| `GET /api/insurance/products/:id` | 产品 ID | `200` 返回产品身份、分类、公司及资料接入状态 | `400 validation_error`，`404 not_found` | 只读产品资料 | `test_insurance_mcp.py` |
| `GET /api/insurance/products/:id/materials` | 产品 ID | `200` 返回披露与获取状态、当前及历史原件引用 | `400 validation_error`，`404 not_found` | 只读已记录的资料信息 | `test_insurance_mcp.py` |
| `POST /api/insurance/products/:id/materials/read` | 产品 ID 和正文 JSON 参数 `document_id`、可选 `page`、`section`、`offset` | `200` 返回原件版本与摘要、解析状态、正文引用或章节目录及游标 | `400 validation_error` 或页码/章节无效，`404` 为产品不存在或文档不可读或越出归属，`422 document_parse_failed`，`503 document_storage_unavailable` | 校验产品及文档归属，复用正式解析布局或按需解析，无持久写入 | `test_insurance_mcp.py`、`test_conversation_materials.py` |
| `GET /api/system` | 无 | `200`：`service, version, python, uptimeSeconds` | 无业务错误 | 无 | `test_api.py::test_system_is_accessible_with_valid_token` |
| `GET /api/categories` | 无 | `200 {source, items:[{code,name}]}`；5 个协会类别编码 | 无业务错误 | 无 | `test_api.py::test_categories_return_association_codes` |
| `GET /api/companies` | 无 | `200 {items}`；公司含 `id,name,officialSiteUrl,documentEntryUrl,notes,createdAt,updatedAt` | 数据库异常为 500 | 产品库 `company` 只读，按 `id` 升序 | `test_company_api.py` 列表断言 |
| `POST /api/companies` | JSON：`name` 必填 1–255 且非空白；`officialSiteUrl`、`documentEntryUrl` 可空、各≤1024、非空值须以 http(s) 开头；`notes` 可空且≤2000 | `201`：完整公司行 | `400 validation_error`; `409 duplicate_company` | 产品库插入 `company`；不碰队列 | `test_company_api.py::test_create_company_then_list_it`, `test_duplicate_company_is_rejected_after_whitespace_cleanup`, `test_invalid_company_inputs_are_rejected` |
| `PATCH /api/companies/:id` | 路径 `id>0`；body 与创建相同且 `name` 仍必填。省略 `documentEntryUrl` 保留原值；省略 `officialSiteUrl`/`notes` 会清空 | `200`：更新后的完整公司行 | `400 validation_error`; `404 not_found`; `409 duplicate_company` | 产品库更新 `company`；无队列副作用 | `test_company_api.py::test_update_preserves_document_entry_when_omitted`, `test_update_missing_company_returns_not_found`, `test_update_to_existing_name_keeps_original_company` |
| `POST /api/companies/:id/document-tasks` | 路径 `id>0`；无 body | `202`：新 `company_documents` 任务与 units | `400 company_site_missing`; `404 not_found`; `503 company_service_unavailable` / `queue_unavailable` | 校验公司及产品库官网、读取其所有产品；任务 scope 快照保留每个产品的有效名称和销售状态；运行库事务写 `crawl_task`/`crawl_task_unit`，再以确定 task ID 入 BullMQ | `test_task_api.py::test_create_company_document_task_and_convenience_route`, `test_company_task_scope_keeps_effective_product_status`, `test_company_worker.py::test_api_to_worker_company_document_flow_for_aia_and_chinalife` |
| `GET /api/products` | Query：`companyId>0`；`status∈{on_sale,off_sale,disabled,unknown}`；`q≤255`；`integrationStatus∈{not_started,running,completed,partial_failed,failed,not_found}`；`limit 1..200`；`offset≥0`；`materialType∈{clause,rate_table,cash_value_table,prospectus}`；`materialStatus∈{not_run,not_found,downloaded,search_failed,download_failed,attribution_pending}` | `200 {items:[产品行完整字段]}`；不返回 total | 无效参数 `400 validation_error` | 读取产品库公司/产品/当前资料，并按需读取运行库资料状态；无写入、无入队 | `test_product_api.py::test_filters_use_confirmed_values_and_pagination`, `test_material_status_filter_reads_crawl_database` |
| `POST /api/products/:id/illustration` | 年龄、性别、交费年数、预算或保额、可选现价表及退出条件 | `200` 返回补问、可算年度行、证据、容差与缺口 | 无效条件 400，产品不存在 404 | 读 MySQL、MinIO | `test_illustration.py`、`test_illustration_live.py` |
| `POST /api/products/:id/illustration/premium` | 投保年龄、性别、交费年数、保额或保费、有发布费率依据时的最长护理给付期 `care_max_years` | `200` 返回保费、计划总保费、基本保额、适用费率及状态 | `400 validation_error`、`404 not_found` | 读产品及归一费率，无写入 | `test_insurance_mcp.py`、`test_insurance_conversation.py` |
| `POST /api/products/:id/illustration/years` | 试算条件（含适用的 care_max_years）、必填年度数组、可选指标数组 | `200` 返回指定年度的指标、适用退出给付和相关换算 | `400 validation_error`、`404 not_found` | 读产品及试算资料，按指定年度计算，无写入 | `test_insurance_mcp.py`、`test_insurance_conversation.py` |
| `POST /api/products/:id/illustration/full` | 试算条件与可选退出时点 | `200` 返回逐年演示、演示假设与适用退出给付 | `400 validation_error`、`404 not_found` | 读产品及试算资料，生成完整年度表，无写入 | `test_insurance_mcp.py` |
| `GET /api/products/:id/illustration/benefits/schema` | 产品 ID，可重复传入 `group_keys` | `200` 返回责任、分支事实、正常情景假设、估值与来源状态 | `400 validation_error`、`401 unauthorized`、`403 forbidden`、`404 not_found` | 读产品及当前公式证据，无写入 | `test_benefits.py`、`test_insurance_mcp.py` |
| `POST /api/products/:id/illustration/benefits` | 责任组、可选 `mode`、合同事实及估值输入 | `200` 返回计算情景、所用假设、正式公式、命中分支、给付金额或缺项及其证据 | 请求校验错误 400，产品不存在 404 | 读产品及同版试算资料，无写入 | `test_benefits.py` |
| `POST /api/products/:id/illustration/chat` | 问题及当前条件 | `200` 返回 Hermes 答复及此次试算 | 未配置提供方 503 | 读取同一资料快照，调用配置的模型服务 | `test_illustration_hermes.py` |
| `GET /api/dividends/disclosures` | 内部令牌 | `200 {items}` 返回本批官网公告键、来源、公司和报告期类型 | `401 unauthorized`，`403 forbidden` | 读取随应用发布的来源目录 | `test_api.py`、`test_dividends.py` |
| `GET /api/dividends/disclosures/{key}` | 来源键，可选 `source_mode=auto/live/snapshot` 和精确的 `product_name` | `200` 返回公告行、批次、周年日区间、分类实现率和来源哈希 | `404 disclosure_source_unknown`，`503` 附原站或快照不可读原因 | 只读登记官网或本机已留存的 HTML | `test_api.py`、`test_dividends.py` |
| `POST /api/products/:id/dividends/preview` | 单个正式产品、保单年度、红利类别，按需指定同版说明书案例、原件、公告组、账户、日期和已确认分母 | `200` 返回说明书情景、历史公告和独立的历史情景金额或缺项 | `400 validation_error`、`400 disclosure_source_unknown`、`404 not_found` | 只读产品、MinIO 原件/解析结果、官网或本机快照，无持久写入和入队 | `test_api.py`、`test_dividends.py` |
| `POST /api/insurance/chat` | 消息、请求键、可选会话 ID，以及可选的产品 ID 或方案 ID 与修订。可用 `Accept: text/event-stream` 请求流式响应 | `200` 完成回执，`202` 执行中回执。流式响应包含回合结果 | 400、404、409、503，见对话 HTTP 契约 | 保存本地 Hermes 历史和应用回执，按需读取目录、公式、费率与证据 | `test_insurance_conversation.py`、`test_insurance_conversation_hermes.py` |
| `GET /api/insurance/conversations` | `limit`、`offset` | `200` 本主体的会话列表 | 400、503 | 读取已归属会话，租户会话使用对应运行目录 | `test_insurance_conversation.py`、`test_insurance_gateway.py` |
| `GET /api/insurance/conversations/:id` | 会话 ID | `200` 会话与回合历史 | 404 会话不存在或不归属当前主体，503 | 读取本地回执及原生历史。同步 Gateway 回合状态或恢复已中断的嵌入式回合 | `test_insurance_conversation.py`、`test_insurance_conversation_hermes.py`、`test_insurance_gateway.py` |
| `GET /api/insurance/conversations/{conversation_id}/turns/{turn_id}/events` | 会话 ID、应用回执中的回合 ID、可选 `Last-Event-ID` | `200 text/event-stream` 转发原生回合事件，可按序号续订 | `400 validation_error`、`404 turn_not_found`、尚未绑定原生回合时 `409 events_unavailable`、`503 conversation_unavailable` | 校验会话和回合归属，订阅对应 Gateway 的原生事件 | `test_insurance_gateway_native.py`、`test_insurance_gateway.py` |
| `POST /api/insurance/conversations/{conversation_id}/turns/{turn_id}/cancel` | 会话 ID、应用回执中的回合 ID | `200` 回合已结算，`202` 等待结算。返回 `turn_id` 与当前 `status` | `404 turn_not_found`、`503 conversation_unavailable` | 校验会话和回合归属，为执行中的回合保存取消请求并转发至对应 Gateway | `test_insurance_gateway_native.py`、`test_insurance_gateway.py` |
| `GET /api/products/:id` | 路径 `id>0` | `200`：产品完整字段及四类 `materials`、当前 `sources`、历史 `history` | `400 validation_error`; `404 not_found` | 读取产品库产品/文档和运行库资料状态/快照；无写入 | `test_product_api.py::test_product_detail_combines_materials_and_missing_returns_404`, `test_detail_exposes_current_and_historical_sources_with_snapshot` |
| `PATCH /api/products/:id` | 路径 `id>0`；body 至少一个非 null：`name`（trim 后 1–255）、`salesStatus`（同列表枚举）、`correctionNote`（trim 后≤2000） | `200`：更新后的产品详情 | `400 validation_error`; `404 not_found` | 仅写产品库确认字段 `confirmed_name/confirmed_sales_status/correction_note/confirmed_*`；不改采集来源值，不入队 | `test_product_api.py::test_correction_preserves_collected_values_and_filters_confirmed_values`, `test_correction_rejects_invalid_or_empty_input` |
| `GET /api/index-overview` | 无 | `200 {items}`；5 类的 `code,name,status,productCount,cycle,nextPage,completedPages,completedAt,updatedAt,latestCompletedAt,reportedTotal,latestTask` | 产品服务未装配时 `503`（生产工厂会装配） | 读运行库进度/任务和产品库分类计数；无写入 | `test_api.py::test_index_overview_combines_progress_tasks_and_counts`, `test_product_api.py::test_index_overview_reads_actual_product_and_progress_tables` |
| `POST /api/index-refresh/check` | 无 body | `200 {created:[taskId...]}` | 参数无；设置/数据库异常为 500；任务入队不可用时 `503 queue_unavailable` | 读取运行库设置/进度；对到期且无活动任务类别加行锁，创建任务/单元并入 BullMQ；确定性入队失败把任务置 failed，确认结果不明则留 queued 供恢复器处理；不开关或未到期不写 | `test_api.py::test_manual_refresh_requires_auth_and_returns_created_task_ids`, `test_index_refresh.py` |
| `POST /api/crawl-tasks` | 按 `type` 联合体。`association_index`：必填 `category`；`maxPages` 严格整数 1..1000；`saleAfter` 有效 `YYYY-MM-DD`；后两项省略可，显式 null 不可。`company_documents`：`companyId>0`，可省略 `productIds`，非空正整数数组。`company_site_discovery`：可省略 `companyIds`，若提供须非空正整数数组；显式 null 不可 | `202`：任务详情，含 scope/config/units | `400 validation_error`, `unknown_category`, `unknown_product`, `unknown_company`, `company_site_exists`, `no_company_to_discover`, `company_site_missing`; `404 not_found`; `409 association_crawl_disabled`; `503 company_service_unavailable` / `queue_unavailable` | 按类型校验产品库对象；运行库事务插任务和单元；BullMQ 入队。确定性入队失败会把仍排队任务置 failed；写入结果无法确认时返回 503 但保留 queued 以供恢复器核验/重排 | `test_task_api.py`, `test_task_input_contract.py`, `test_company_worker.py::test_api_to_worker_company_document_flow_for_aia_and_chinalife`, `test_queue.py::test_enqueue_confirmation_loss_checks_existing_job`, `test_task_api.py::test_unconfirmed_queue_write_stays_queued_for_worker_recovery` |
| `GET /api/crawl-tasks` | Query：`status∈{queued,running,completed,partial_failed,failed,cancelled}`；`type∈{association_index,company_documents,company_site_discovery}`；`companyId/productId>0`；`limit 1..100`；`offset≥0` 默认 0 | `200 {items:[任务行字段],total,hasMore}` | 无效参数 `400 validation_error` | 读运行库任务并按 scope 过滤；无写入 | `test_task_api.py::test_list_filters_and_detail`, `test_task_list_offset_returns_disjoint_pages_and_has_more` |
| `GET /api/crawl-tasks/:id` | 路径 `id>0` | `200`：任务完整字段、公开 scope/config、units；索引任务可附 `{id,name,companyName,salesStatus}` 产品，官网发现任务可附 `{companyId,companyName,currentSiteUrl,state,reason}` | `400 validation_error`; `404 not_found` | 读运行库任务/单元/任务产品；按类型可读产品库公司/产品；隐藏 `_` 开头内部恢复字段；无写入 | `test_task_api.py::test_list_filters_and_detail`, `test_association_detail_includes_confirmed_product_values`, `test_company_discovery_detail_includes_current_site_and_unit` |
| `POST /api/crawl-tasks/:id/cancel` | 路径 `id>0`；无 body | `200`：取消后的任务详情 | `400 validation_error`; `404 not_found`; `409 task_not_controllable`（仅完成或已取消状态不能再取消） | 运行库事务将任务标 cancelled；同事务恢复仍归该任务的运行中产品快照；不删除 BullMQ 活动作业，Worker 检查取消状态后停止 | `test_task_api.py::test_cancel_queued_task_and_reject_completed_or_cancelled`, `test_company_worker.py::test_cancel_after_worker_exit_restores_persisted_previous_status`, `test_index_worker.py` |
| `POST /api/crawl-tasks/:id/retry` | 路径 `id>0`；无 body；queued/running/completed 状态不允许重试 | `200`：原任务详情 | `400 validation_error`; `404 not_found`; `409 task_not_controllable`; `503 queue_unavailable` | 运行库单事务锁定任务、重置失败/运行单元、设 queued；之后入 BullMQ。确定性队列失败会改 failed；不确定结果保留 queued | `test_task_api.py::test_retry_and_resume_roll_back_unit_reset_when_task_update_fails`, `test_concurrent_retries_enqueue_only_once`, queue failure tests |
| `POST /api/crawl-tasks/:id/retry-failed` | 路径 `id>0`；无 body；须至少有 failed unit | `200`：新子任务详情 | `400 validation_error`; `404 not_found`; `409 task_not_controllable`; `503 queue_unavailable` | 运行库事务复制原任务配置/失败单元并只保留失败公司或产品范围，创建 parent task；新任务入 BullMQ | `test_task_api.py::test_retry_failed_creates_child_with_only_failed_company_products`, `test_retry_failed_rejects_tasks_without_failed_units`, `test_retry_failed_site_discovery_includes_only_failed_companies` |
| `POST /api/crawl-tasks/:id/resume` | 路径 `id>0`；无 body；completed/queued 状态不允许续跑 | `200`：续跑后的任务详情 | `400 validation_error`; `404 not_found`; `409 task_not_controllable`; `503 queue_unavailable` | 运行库事务将 failed/running units 重置 pending、保留 completed units，任务 queued 后入 BullMQ | `test_task_api.py::test_resume_cancelled_task_preserves_completed_units`, `test_resume_queue_failure_does_not_leave_task_queued`, `test_index_worker.py::test_failure_after_first_page_preserves_progress_and_retry_resumes` |
| `GET /api/crawl-tasks/:id/events` | 路径 `id>0`；无 body | `200 text/event-stream`；先发 `task`，状态变更再发 `task`，终态发 `done` 后结束；约每秒读取 | `400 validation_error`; `404 not_found`（建立流前） | 仅轮询读取运行库任务；断线停止该连接的读取；无写入/排队 | `test_task_api.py` SSE cases, `test_sse_network.py::test_disconnect_stops_polling_and_reconnect_delivers_terminal_state`, `test_web_proxy.py` |
| `GET /api/crawl-tasks/:id/document-snapshots` | 路径 `id>0` | `200 {items}`：快照 id/document/task/kind/source/download/key/title/text/fetchedAt；无记录返回空数组 | `400 validation_error` | 读运行库 `document_snapshot`；不先检查任务是否存在；无写入 | `test_document_ingestion.py::test_document_file_and_snapshot_http_endpoints` |
| `GET /api/reports/coverage` | 无 | `200 {items}`；索引类别、页范围、来源数量、重复数量及失败原因分类 | 数据库异常 500 | 只读运行库任务/单元 | `test_task_api.py::test_coverage_reports_index_pages_and_failure_categories` |
| `GET /api/reports/p2` | Query：可选 `companyId>0`、`productId>0` | `200 {companies,totals}`：产品、文档、关联、失败和四类资料状态计数 | `400 validation_error` | 只读产品库产品/公司/文档与运行库状态/失败 | `test_document_ingestion.py::test_p2_report_counts_current_documents_and_material_status` |
| `GET /api/reports/failures` | Query：可选 `taskId/companyId/productId>0`；`limit` 默认 100，范围 1..500 | `200 {items}`；失败行附公司名、产品名 | `400 validation_error` | 读运行库失败记录及产品库名称；无写入 | `test_document_ingestion.py::test_failure_report_filters_and_enriches_results` |
| `GET /api/documents/:id/file` | 路径 `id>0` | `200`：二进制文件，数据库 MIME，`Content-Disposition: inline` | `400 validation_error`; `404 not_found` | 读产品库文档元数据，再读 MinIO 对象；无数据库写入 | `test_document_ingestion.py::test_document_file_and_snapshot_http_endpoints`, `test_real_minio_ingestion_and_http_file_snapshot` |
| `GET /api/documents/:id/sources` | 路径 `id>0` | `200 {items}`：该文档的来源快照；无来源或无对应文档返回空数组 | `400 validation_error` | 只读运行库 `document_snapshot`；无对象读取、无写入 | `test_document_ingestion.py::test_document_file_and_snapshot_http_endpoints` |
| `GET /api/documents/:id/layout` | 路径 `id>0`，资料类型为费率表或现金价值表，已存原件为 PDF | `200`：`mapping-input-v1`，包含页面、上下文和带续表关系的二维网格 | `400 validation_error`；`404 not_found`；`415 unsupported_numeric_document`；`422 numeric_layout_failed`（附 `reason`） | 读产品库元数据与 MinIO 原件，按需解析；无数据库、对象存储或任务队列写入 | `test_numeric_pdf_layout.py` |
| `GET /api/documents/:id/parsed-content` | 路径 `id>0`，资料类型为产品条款或说明书，已存原件为 PDF | `200`：`document-content-v1`，含页面状态、章节、正文、带源位置的分块和二维表格。按文档及页面状态区分未读完和待复核 | `400 validation_error`；`404 not_found`；`415 unsupported_text_document`；`422 text_layout_failed`（附 `reason`） | 读产品库元数据与 MinIO 原件，按需解析并分块；无数据库、对象存储或队列写入 | `test_text_pdf_layout.py` |
| `GET /api/products/:id/parsed-layouts` | 产品 ID | 已保存 layout 的当前四类 PDF 文档 ID 与类型 | `404 not_found`；`503 layout_storage_unavailable` | 读产品库及 MinIO 对象状态 | `test_saved_layouts.py` |
| `POST /api/products/:id/parsed-layouts` | 产品 ID | 逐份返回 `saved`、`reused` 或 `failed`，附解析状态或失败原因 | `404 not_found`；单份失败保留在结果中 | 依次解析当前版本四类 PDF，并保存 JSON 对象，无数据库写入 | `test_saved_layouts.py` |
| `GET /api/documents/:id/saved-layout` | 文档 ID | 校验已存 layout 的来源哈希、文档版本和 JSON 后返回原字节 | `404 not_found` 或 `layout_not_found`；存储故障、结果损坏或版本不符为 `503 layout_storage_unavailable` | 读取文档元数据及 MinIO 对象 | `test_saved_layouts.py`、`test_layout_readback.py` |
| `POST /api/documents/:id/saved-layout` | 文档 ID，可选 `force=true` | 返回写入或复用的 layout JSON | `404 not_found`；`415 unsupported_document`；`422 layout_failed`；`503 layout_storage_unavailable` | 按文档 ID、资料类型、原件 SHA-256 与版本写 MinIO JSON | `test_saved_layouts.py` |
| `GET /api/document-sources/:id/snapshot` | 路径 `id>0` | `200 text/html`：从 MinIO 读取快照 HTML | `400 validation_error`; `404 not_found` | 读运行库来源快照，再读 MinIO 对象 | `test_document_ingestion.py::test_document_file_and_snapshot_http_endpoints` |
| `GET /api/review-items` | Query：`status∈{pending,resolved,dismissed}`；`type∈{product_identity,document_attribution,sales_status_diff,correction_diff,source_value_diff,company_site}` | `200 {items}`；payload 解码为对象 | `400 validation_error` | 只读运行库待确认表 | `test_review_reporter.py::test_review_list_filters_and_returns_payload` |
| `POST /api/review-items/:id/resolve` | 路径 `id>0`；JSON `action∈{merge,new,assign,ignore,adopt,keep,select_site}`；`merge/assign` 要正 `productId`；`select_site` 要 http(s) `siteUrl`，且须匹配候选 | `200 {item}`，身份/资料操作可附 `product` | `400 validation_error` 或 `invalid_resolution`; `404 not_found`; `409 review_resolved` | 运行库锁定待确认行；按动作同事务更新产品库公司/产品/资料/来源快照及运行库待确认状态。要求两库同 MySQL 实例、相同用户 | `test_review_reporter.py`, `test_product_api.py` review cases, `test_document_ingestion.py` review cases |
| `GET /api/settings/runtime` | 无 | `200`：`globalConcurrency,domainIntervalMs,requestTimeoutMs,retryAttempts,indexRefreshMinutes,associationCrawlEnabled`；无记录返回默认值 | 数据库异常 500 | 只读运行库设置 | `test_settings_api.py::test_defaults_and_partial_update_persist` |
| `PUT /api/settings/runtime` | JSON 至少一项且非 null：并发 1..10；域间隔 100..60000ms；超时 1000..120000ms；重试 0..10；复查 1..525600min；采集开关严格 bool | `200`：合并后的六项设置 | `400 validation_error` | 运行库 `app_setting` upsert；不立即入队或同步正在运行的 Worker concurrency | `test_settings_api.py::test_defaults_and_partial_update_persist`, `test_invalid_settings_are_rejected_without_persisting` |
| `GET /api/schedules` | 无 | `200 {items:[计划行字段]}` | 数据库异常 500 | 只读运行库 `crawl_schedule` | `test_schedules.py::ScheduleApiTests` |
| `POST /api/schedules` | JSON：`category` 必填并 trim，须为五类之一；`everyMinutes` 严格整数 1..1440；`enabled` 严格 bool，默认 true | `201`：新计划行 | `400 validation_error` / `unknown_category`; `409 duplicate_schedule`; `503 queue_unavailable` | 先插入运行库计划；启用时再 upsert BullMQ scheduler。若队列同步失败，数据库计划行仍保留，API 返回 503；API 启动时重同步 | `test_schedules.py::ScheduleApiTests::test_create_list_update_and_validation`, `ScheduleServiceTests::test_create_update_sync_and_duplicate`, `test_queue.py` |
| `PATCH /api/schedules/:id` | 路径 `id>0`；JSON 至少一项：`everyMinutes` 严格整数 1..1440、`enabled` 严格 bool；显式 null 不接受 | `200`：更新后的计划行 | `400 validation_error`; `404 not_found`; `503 queue_unavailable` | 先更新运行库计划，再按 enabled 状态 upsert/remove BullMQ scheduler。队列失败时 DB 更新已提交；下次 API 启动会重同步 | `test_schedules.py::ScheduleApiTests::test_create_list_update_and_validation`, `ScheduleServiceTests::test_create_update_sync_and_duplicate`, `test_queue.py` |

## 合同给付责任及事实发现

业务 MCP `get_insurance_benefit_requirements` 调用 `GET /api/products/{product_id}/illustration/benefits/schema`，沿用给付试算的业务鉴权、产品访问和公式快照。MCP 接受正整数 `product_id` 与可选 `group_keys` 数组。HTTP 用重复查询参数指定组，如 `?group_keys=death&group_keys=surrender`，省略时返回全部已登记组。指定时按首次出现顺序去重，至多 30 项。

- `available_group_keys` 列出该产品组件全部通过同版核验的责任组，独立于所选组。产品 `status` 为 `verified`、`partial`、`unverified` 或 `not_bound`，分别表示全部组、部分组、没有组通过同版核验或没有登记任何绑定。组件、依赖及估值各自返回状态。不存在的产品沿用 HTTP 404，存在但无绑定的产品返回 200。
- 每组列出 `components` 和 `settlement`。单组件结算以 `kind=component` 引用其 `result_key`。显式结算按顺序返回分支。未绑定、组件版本未通过或没有净额结算计划时，结算返回 `kind=unavailable` 和原因。单独请求未绑定组时，该组返回 `not_bound`。
- 通过公式定义及证据双摘要、审核和原页校验后，组件返回官方公式来源与分支。核验失败保留该组件的绑定标识、摘要和原因，分支为空。分支的条件与金额分别列出 `*_facts`、`*_results` 和 `*_valuations`。事实使用表达式原有的 `key` 与 `type`。十进制事实可传整数或十进制字符串，日期使用 `YYYY-MM-DD`。
- `required=true` 表示该引用在进入此组件或结算节点时无需先满足其他分支条件即可被检查。后续分支、带条件分支的金额、表达式内的短路位置及 `if` 的结果臂以 `required=false` 表示可能需要。实际所需事实随求值路径确定。同一分支中的重复引用按键和类型合并。引用所选组之外的结果时，`dependencies` 按结果键列出传递依赖的组件，依赖内的 `required` 相对该依赖自身求值。组通过核验表示其自身的组件绑定已通过，跨组依赖和估值的状态仍需按分支读回。
- `default_mode` 和 `assumption_version` 表示执行器采用的默认模式和假设版本。每个分支的 `normal_assumptions` 只列出适用于该分支的值、含义和来源。事实的 `required` 仍描述表达式读取路径，严格模式须按路径提供事实。
- 年末估值按 `target` 填入给付试算的 `valuations`。发现响应提供 `valuation_input_schema`，以及同版模型来源、可用表键、坐标和缩放所需的 `basis_input`。估值要求实际时点与年末等价已核实，使用 `verified_year_end_equivalence=true` 表达。缺少同版模型、摘要变化或结算直接引用估值时保留原因和空表列表。

发现只读取已登记的要求及证据，既不执行分支、求值或估算，也不保存事实或启动采集。

## 合同给付情景与计算回执

`POST /api/products/{product_id}/illustration/benefits` 与业务 MCP `calculate_insurance_benefits` 接受相同的给付请求。省略 `mode` 或传入 `normal` 时计算正常情景。传入 `strict` 时只使用调用方提供的事实和同版核验通过的来源。

- 正常情景 v1 假设合同有效、事件未触发已审免责分支、无可扣欠款。规则按已核公式中的事实键及类型适用。结算直接使用的默认值须得到该组经核验组件的支持。具体值、来源和适用分支可用发现接口读回。 [假设清单](../../apps/backend-python/baoxian_api/benefit_scenarios.py)
- 显式输入优先，`false` 和 `0` 是已提供值。`null` 表示未知，求值需要该事实时返回 `missing_input`。是否发生给付事件、事件时点、实际保费、现金价值、分配红利和年末等价核验仍由提供的事实及可核证据确定。
- 响应回读 `mode` 与 `assumption_version`。组件、结算和已调用的跨组依赖各自带有 `input_facts`（实际读取的显式输入，含未知值）、`used_facts`（求值读取到的非空值）和 `used_assumptions`（在实际分支判断或计算路径上读取的默认值、来源与版本）。严格模式的 `assumption_version` 为 `null`。金额、分支、公式证据、估值和缺项沿现行回执返回。正常情景的金额用于演示。

两个计算入口均只读。

## HTTP 到 Worker、恢复和运行时验收

| 风险/链路 | 验收实现与结果 | 边界 |
| --- | --- | --- |
| 友邦披露状态与产品归属 | Adapter 分开查询在售与停售披露目录；仅在对应销售状态组内按规范化名称匹配，同名停售披露行绑定归并后的共享停售产品 ID。空目录无匹配是未找到；读取失败按受影响产品 ID 记录；未支持状态保留为未搜索。Worker 仅将相关状态组标成失败，未搜索产品不标失败/未找到；歧义文件保持未关联并生成资料归属待确认项 | 单元/隔离库回归测试覆盖；本机真实目录 API 请求返回反爬 HTML，因此“停售”请求参数与实时响应尚未真实验证，官方入口页面可见在售与停售两个独立入口 |
| 友邦、国寿 API→队列→Worker→数据库 | `test_company_worker.py::test_api_to_worker_company_document_flow_for_aia_and_chinalife` 通过 FastAPI ASGI 调用 `POST /api/crawl-tasks`，向随机 BullMQ 队列入队，实际 `create_runtime` Worker 消费并写独立产品/运行库；再经 HTTP 任务详情读回完成状态；分别断言友邦/国寿目标主机、快照与产品文档记录 | 源站请求用 MockTransport，PDF 下载与对象存储用测试替身；不是本轮真实联网验收 |
| Windows Worker 优雅关闭 | `test_worker_runtime.py::test_windows_signal_fallback_requests_graceful_close` 验证 Windows 信号注册 fallback；`test_worker_process.py` 对 Python 模块入口及默认 Node 启动器发送真实 `CTRL_BREAK_EVENT`，两个进程均在超时内以 0 退出并关闭 Worker/队列/Redis | 真实验证的是 Windows 控制台 `CTRL_BREAK_EVENT`；未单独向线上服务发送信号 |
| 在途 BullMQ 作业接管 | `test_worker_process.py::test_bullmq_reclaims_job_after_worker_process_is_hard_killed` 启动真实 Python BullMQ 子进程，确认任务已写为 running 后硬杀进程；第二个 Worker 接管 stalled 作业并完成任务、unit 和 BullMQ job | 证明锁过期后的 stalled reclaim；未改变队列版本或格式 |
| Redis 入队已写入但确认丢失 | 先以随机 Redis 队列复现，`enqueue` 抛错后检查确定性 job ID/taskId；存在则不重复创建。若检查本身无法连接，API 返回 `503 queue_unavailable`，但数据库任务保留 queued；恢复器随后检查同一 job ID，无活作业时幂等补入队 | Redis 写与读同时不可用时 API 不能同步确认结果；客户端应按 503 处理，任务由周期恢复器收敛 |
| 硬中断后的孤儿运行状态 | Worker 启动时执行 reconciliation，之后 BullMQ 每分钟调度 `task_state_recovery_check`。运行库 queued 且队列缺作业则补入队；running 且作业仍 active/waiting/delayed 则保留给 BullMQ 接管；running 且 BullMQ 已无可恢复作业（缺失/终态）则把任务及 pending/running units 标 failed。公司产品只在仍是 `running` 且 `integrationLastTaskId` 属于该任务时置 failed | `test_worker_recovery.py` 4 项覆盖 queued 补入队、running 清理/产品归属保护、active 作业保留、周期 job 调用；无新表或数据迁移 |

## 按保司补采官网附件

`baoxian_api.company_material_acquisition.CompanyMaterialAcquisition` 是后端业务入口。构造时传入公司、产品、任务和文档服务。调用 `submit(company_id, product_ids=..., categories=..., request_id=...)` 时显式选择同一法人名下的产品版本和资料类别。来源为 `official_documents`，支持 `clause`、`prospectus`、`cash_value_table` 和 `rate_table`。官网目录和条款身份核对仍沿用既有适配器。

提交在运行库建立原 `company_documents` 任务，并以该任务 ID 入现有 BullMQ 队列。同一请求号及同一范围返回同一回执。请求号已用于其他范围时返回冲突。调用方只需在有意发起新一次采集时更换请求号。

`read(task_id)` 读回任务状态、请求范围、产品单元、目录发现量、声明分母、来源索引和下载失败。来源索引关联原任务、来源快照、原件、候选及实际产品归属、获取时间和 SHA-256。目录分母未由来源声明时为空。目录页、附件字段和归属失败详见任务范围，下载失败另有失败记录。索引的 `linkStatus` 显示读回时的当前或历史状态。通过 `read_original(task_id, source_id)` 从 MinIO 读指定回执中的原件并校验 SHA-256，历史来源仍可读取。来源快照及归属证据可用现有 `DocumentService.get_snapshot(source_id)` 读回。

`retry_failed(task_id)` 为失败产品生成带 `parentTaskId` 的子任务。并发或重复续跑同一回执返回同一个子任务。子任务仍有失败时，以该子任务 ID 续跑。续跑单位沿用产品，同一失败产品涉及的多个已选类别可重新查询。本轮限定官网附件，红利、偿付能力及面向租户的公开入口由后续票处理。

隔离环境配置见[新开发运行说明](../../README.md#隔离后端验证)。在后端目录运行 `python -X utf8 -m unittest discover -s tests -p "test_company_material_acquisition.py" -v`，验证同请求重放、部分失败、失败产品续跑、修订后读取新旧原件及原件摘要校验。案例使用受控官网响应，实际运行 Redis、Python Worker、MySQL 和 MinIO。

## 尚未覆盖的验收边界

- 接口的输入/响应字段、显式校验、业务错误码和数据库/队列副作用已逐项记录，并有路由测试或服务集成测试支撑。
- 当前没有启动桌面审查服务；本轮通过隔离测试链路验证，不向默认 `crawl` 队列投递/消费任务。真实浏览器页面行为仍待用户审查。
- 友邦/国寿的全量目录、所有资料类型和历史文件仍不由这组受控链路测试证明；其他公司专用适配器未注册，按用户要求不纳入本阶段改造或验收。
- TS 数据库迁移入口仍是现行脚本；本轮未改变数据库路线或 schema，也没有执行迁移。
