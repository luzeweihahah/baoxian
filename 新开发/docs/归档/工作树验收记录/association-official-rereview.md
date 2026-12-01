# 协会索引与官网原件衔接复审

> 状态：固定候选复审记录

候选 `184a33430e25d80395a5898575dffccf98241262`。原复审候选 `0e3b555f2e45870a0d89d1d81abf962fc2f0dc84`。同时以批准批次的 `7f2b9697e2fe56f9a4e091d2d1b4ac072b301d04` 核对整体改动范围。

**结论：Spec 轴和 Standards 轴仍有发现，暂缓切换。** 五项既有发现的原场景均通过。三项相邻场景在隔离库复现。AC-05 仍缺同一友邦产品的实时协会详情与官网原件联验。

## 五项既有发现复跑

下表的代码和测试路径均相对于 `新开发/apps/backend-python`，页面测试位于 `新开发/apps/web/test/pages.test.tsx`。

| 原发现 | 固定候选复跑证据及结果 |
| --- | --- |
| Spec 1 · 法人冲突证据丢失 | 通过。首次冲突、先确认后冲突、后续缺失或失败、再次确认归属均复跑。生效公司保持冲突，先前证据可读，共用归属判断拒绝生效或最近尝试中的冲突。见 `test_first_detail_company_conflict_is_effective_and_missing_is_distinct`、`test_detail_company_conflict_stays_effective_until_owner_is_confirmed`、`test_catalog_rejects_explicit_effective_and_latest_company_conflicts`。 |
| Spec 2 · 条款哈希变化后仍收同行附件 | 通过。Worker 条款变版后停止同行附件保存，Hermes 条款先取、附件先取及重试均拦截。并发获取复用同一已核验条款，待确认回执保留预期与实际哈希。见 `test_worker_process_blocks_attachment_after_a_clause_has_changed`、`test_changed_terms_block_row_in_either_acquisition_order_and_on_retry`、`test_concurrent_document_acquisitions_reuse_the_same_verified_row_terms`。 |
| Spec 3 · 当前原件遮蔽最近结果 | 通过。产品 API 读回最新目录失败、身份待确认、下载失败和同任务重试，原件来源保留。Hermes 工具入口和 Web 组件均验证这两类数据可并列读取。见 `test_latest_directory_failure_and_same_task_retry_preserve_current_source`、`test_latest_unconfirmed_identity_preserves_current_source`、`test_latest_download_failure_and_success_on_same_task`、`test_hermes_tools_write_and_read_latest_official_result_with_current_source`。 |
| Spec 4 · 非空异常附件被当作无附件 | 通过。对象形态的费率字段触发该类 `search_failed`，其字段名、原值、行标识和网页地址可从 Worker 任务和 Hermes 回执复核，同一行条款仍可取得。见 `test_nonempty_unreadable_attachments_keep_row_and_type_evidence`、`test_bad_attachment_is_a_typed_failure_with_preserved_field_evidence`、`test_catalog_tool_reports_typed_attachment_failure_and_rechecks_current_company`。 |
| Standards 1 · 同一编号跨保司改挂和旧任务写入 | 原场景通过，仍有异常路径。相同 `termsno` 报告跨公司冲突，保留原产品 ID、保司、文档和快照，回滚临时公司插入。旧任务在启动前或下载期间失去当前所有权时停止获取，下载场景无新增 PDF 或快照。见 `test_same_termsno_company_change_only_enters_identity_review`、`test_old_task_does_not_search_or_update_a_reassigned_product`、`test_company_changes_during_download_prevent_any_new_document_or_snapshot`。 |

## Spec 轴发现

**中 · AC-04，身份未确认时仍得出“明确未提供”。** `official_identity.py:67` 将候选条款标为歧义，归属只随实际存在的附件进入候选。Worker 在 `company_worker.py:383` 将同一产品其余类型记为 `not_found`。受控样本中，协会费率表明确未披露，同名官网行备案号不同且费率字段显式为空。两目录读毕后条款为 `attribution_pending`，费率表却返回 `not_provided`，任务为 `completed`。由于官网行身份未确认，其空字段无法证明这个协会产品未提供费率表。建议以已完成的归属结论为逐类负面状态的前提，并验证 Worker 与 Hermes 对仅有错备案同名行的行为。当前复现覆盖 Worker、产品详情 API 和隔离 MySQL。 [用例](rereview-edge-probes.py) · [结果](rereview-edge-probes.log)

**中 · AC-03，跨法人冲突待确认项缺少可成功的中台动作。** `ingestion.py:187` 生成同一 `termsno` 的法人冲突，`index_worker.py:146` 将其加入产品身份待确认。中台 `ReviewPage.tsx:533` 提供合并和新建，`review_reporter.py:84` 在两种动作写入前正确拒绝已有的 `termsno`。受控复现中，合并、新建、忽略、保留均被拒，状态仍为 `pending`。现有归属和原件受保护，但操作员无法记录“保留当前归属并关闭本次冲突”。建议为该冲突提供记录保留决定的动作，继续维持编号与原件归属约束。当前复现直接调用中台使用的服务，页面操作通过源码核对。 [用例](rereview-identity-action-probe.py) · [结果](rereview-identity-action-probe.log)

## Standards 轴发现

**中 · 旧公司任务在目录异常分支写入已转出产品的运行状态。** `company_worker.py:300` 使用初始 `products` 写四类 `search_failed`，随后外层异常处理在 `:428` 写入 `integrationStatus=failed`，两处均早于或绕过正常结果路径的当前归属复核。受控探针在目录请求期间直接改变隔离测试产品的保司，再令适配器抛异常。新保司详情读回旧任务 ID 的四条失败和失败的接入状态，原件来源保持一致。国寿目录首页失败有实际抛异常的既有路径，本次产品转出事件由隔离 SQL 注入。建议异常处理同样复核当前所有权，对转出产品恢复本任务开始前的接入状态，在旧任务内记录异常。 [用例](rereview-edge-probes.py) · [结果](rereview-edge-probes.log)

## 真实源和留存资料

- **实时友邦官网。** 传世颐年养老年金保险（分红型）关键词，在售和停售各一页，分别返回 1 行和 0 行，找到四类真实链接。条款 PDF 第 1 页原生文字为 `友邦人寿[2026]养老年金保险021号`，SHA-256 为 `e9bc7f712efa3fef2057dbea6c27cbc272ab83237415874b574898dc6a3ad9da`。同名候选欠缺协会备案对照，四类均为待确认。这次实时采样只读，未将文件入库。 [结果](rereview-aia-live.log)
- **实时协会入口。** 公共会话返回 `font` 人工验证图。本票未提交人工验证，实时详情四类字段、备案号和同一友邦产品的联合归属仍待验收。 [结果](rereview-pdf-replay.log)
- **留存协会源与实际 OCR。** 太平详情及真实条款首页以固定样本回放，RapidOCR 使用固定本地权重实际识别 `太平人寿[2026]终身寿险100号`。受控传输覆盖真实详情结构、四类披露和首页证据，大家现金价值表的缺项保持未知。 [测试结果](rereview-controlled-final.log)
- **留存友邦官网文件与真实存储、解析。** 另一产品优享年年（2025）A款年金保险的四份真实留存 PDF，以受控协会身份及已匹配候选进入共享保存路径。四份均从隔离 MinIO 和 API 读回并核对 SHA-256。条款和说明书产出 `document-content-v1`（7、6 页），费率表和现金价值表产出 `mapping-input-v1`（1、32 页）。这段回放覆盖保存与解析，协会身份归属使用受控输入。 [结果](rereview-pdf-replay.log)

## 受控回归和副作用

- 隔离 Docker 项目 `baoxian-rereview-43407` 从候选 SQL 初始化。MySQL 43407 的产品测试库 4 表、运行测试库 10 表，`product_index_record.detail_evidence` 存在。Redis 使用 46407 的库 1 和随机测试队列，MinIO 使用 49087 和随机桶。本票创建的容器、测试桶和卷已清理，日志和探针保留在本机。复审未使用 DSH、开发库、既有桶或正式消费队列。
- 回归覆盖 AC-01 编号幂等、同名停售分离、空库读回；AC-02 的身份识别、缺失、冲突和失败恢复；Worker 与 Hermes 的归属、项目现行友邦和国寿任务链、通用适配器分发、队列互通和重新接管、已授权现金价值文件 100 MiB 全重试上限。Web 23 项、类型检查和构建通过。后端最终回归 195 项，192 项通过，3 项跳过（两项固定 Hermes 全流程冒烟、一项留存协会图片存储）。首次运行的 Worker Node 启动用例因工作树缺少启动器所需的 `.venv-python` 退出，补上指向现成测试环境的临时连接后单例和最终整组均通过。 [后端日志](rereview-controlled-final.log) · [启动器复跑](rereview-worker-launcher.log)
- 批次基线至候选仅产品初始化 schema 有变化，四个返修提交未追加 schema 或重置操作。现有卷的初始化脚本不会补齐新列。保留现行运行库状态表和快照写入，业务数据切换仍需按批准规格核对目标消费者和资源。隔离实例内同名非测试产品库、运行库分别确认产品数和采集任务数均为 0。
- `git diff --check 7f2b969..HEAD` 和 Node 启动器语法检查通过。项目无独立文档检查脚本，实查此次改动的 4 份 Markdown 中 15 条相对文件链接均可解析。工作树 Git 状态干净。
