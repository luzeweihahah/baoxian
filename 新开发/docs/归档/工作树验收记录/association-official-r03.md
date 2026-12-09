# R03 最近官网查证与当前原件

基线 `5f2ed53877bc1c93a0755f5734fe19dd52623016`，候选 `184a33430e25d80395a5898575dffccf98241262`。

公司 Worker 与 Hermes 写现有运行库 `product_document_status`，产品 API 与 Hermes 读 `officialResult` 和独立的当前 `sources`。中台逐类显示当前原件、最近查证、原因和任务号。已有文档可在目录或附件查证失败时继续读取；自动获取的历史版本也可产出成功查证，当前原件仍按文档链接决定。无需迁移，隔离 MySQL 8.4 空实例以仓库现行 SQL 装载两个测试库（产品 4 表、运行 10 表）。Redis 与 MinIO 同样使用本票临时实例。无开发库连接和 DSH 操作。

## RED / GREEN

从 `新开发/apps/backend-python/tests` 用测试虚拟环境运行下列用例：

- `python -m unittest test_company_worker_coverage.CompanyWorkerCoverageTests.test_latest_directory_failure_and_same_task_retry_preserve_current_source test_company_worker_coverage.CompanyWorkerCoverageTests.test_latest_unconfirmed_identity_preserves_current_source test_company_worker_coverage.CompanyWorkerCoverageTests.test_latest_download_failure_and_success_on_same_task`。RED 三个读回均错误地返回 `downloaded` 和空任务。GREEN 三个通过，回读验证目录失败、同任务查全未见、身份待确认、下载失败、同任务重试成功及原件来源留存。
- `python -m unittest test_upstream_runtime.RealUpstreamRuntimeTests.test_hermes_tools_write_and_read_latest_official_result_with_current_source`。RED 时 `lookup_product_index` 缺少 `materials`。GREEN 经真实运行库和 Hermes runtime 工具入口通过；模型响应、目录及 PDF 下载使用受控样本。最终回归还验证两目录读全后的分类型无附件结果。
- 从 `新开发` 运行 `corepack pnpm exec vitest run apps/web/test/pages.test.tsx -t '产品详情并列显示' --pool=threads`。RED 缺少当前原件标记。修复后中台用例通过，说明书同时显示已留存、下载失败原因和任务号。

## 回归

- `python -m unittest test_company_worker_coverage test_company_worker test_document_ingestion test_product_api test_upstream_runtime test_review_reporter test_aia_official_matching test_aia_adapter test_worker_recovery`，123 项中 121 项通过，2 项固定 Hermes 冒烟跳过。
- `corepack pnpm test` 23 项通过，`corepack pnpm typecheck` 及 `corepack pnpm build:web` 通过。
- `git diff --check` 通过。仓库无独立 Markdown 检查脚本，本地检查两个修改文档中的 14 个相对链接均可解析。

真实同一友邦产品从协会详情到官网下载的联验，以及开发库切换，由后续验收执行。
