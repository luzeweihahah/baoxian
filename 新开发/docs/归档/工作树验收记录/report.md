# F05 资料状态验收

> 状态：实施 Worker 回执

基线 `4b139c392cc654591361ab07fe1a80bfe202d91d`，候选 `0e3b555f2e45870a0d89d1d81abf962fc2f0dc84`。产品详情 API 和中台对条款、费率表、现金价值表、说明书逐类展示协会披露、官网结果和原因。查全无附件时按协会证据读回已披露未找到、明确未提供或官网未找到。目录读取失败、附件下载失败、身份未确认和待查分别读回。官网已取得的原件与来源仍可读，后续失败有独立记录。

## 受控回归

- 隔离服务为 Docker 项目 `baoxian-f05-status`，MySQL `43379` 的 `baoxian_product_test`、`baoxian_crawl_test`，Redis `46379/1`，MinIO `49079` 的测试桶。
- 后端 RED 执行 `python -m unittest test_company_worker.CompanyWorkerTests.test_detail_reads_four_association_and_official_outcomes_after_collection test_company_worker.CompanyWorkerTests.test_page_failure_does_not_mark_unsearched_materials_not_found -v`。旧实现响应缺少 `associationDisclosure` 和 `officialResult`。同任务重试 RED 通过 `test_company_worker.CompanyWorkerTests.test_complete_empty_search_replaces_prior_download_failure_with_not_found` 复现，重复任务的旧失败覆盖了本轮查全结论。
- 定向 GREEN 4 项通过，覆盖四类接口读回、下载失败后原件和来源不变、目录缺口和同任务重试。后端复跑 153 项，150 项通过，3 项跳过（2 个固定 Hermes 冒烟和 1 个固定 RapidOCR 权重用例）。在后端目录以虚拟环境 Python 执行 `python -B -X utf8 -c "import pathlib,tempfile,unittest; temp=pathlib.Path('../../.runtime/f05/temp').resolve(); tempfile.tempdir=str(temp); unittest.main(module=None)" test_company_worker test_company_worker_coverage test_product_api test_document_ingestion test_aia_official_matching test_aia_adapter test_upstream_runtime test_company_registry test_company_pagination_failure test_association_detail test_ingestion test_index_worker -v`。`PYTHONPATH` 为 `.;tests`，日志见 `regression-final.log`。
- Web RED/GREEN 使用 `corepack pnpm test -t '产品详情逐类'`。RED 缺少协会披露列，GREEN 逐类核对中台可见的状态和原因。全量 Web 23 项通过，`corepack pnpm typecheck` 和 `corepack pnpm build:web` 通过。
- 文档使用 `git diff --check` 检查。工作区没有独立文档检查脚本。

## 真实官网与回放范围

- 按友邦传世颐年养老年金保险（分红型）关键词最多请求在售和停售各一页，在售 1 行、停售 0 行。四类真实候选均找到。条款首页原生文字备案号为 `友邦人寿[2026]养老年金保险021号`，PDF SHA-256 为 `e9bc7f712efa3fef2057dbea6c27cbc272ab83237415874b574898dc6a3ad9da`。同名候选缺可对照的协会备案证据，判定为 `filing_evidence_incomplete`。从后端目录执行 `python -B -X utf8 <F04 工作树>/新开发/.runtime/f04-live.py` 复验。
- `replay_real_pdfs.py` 从留存的友邦优享年年（2025）A款年金保险的四份真实官网 PDF，经共用采集入口验 SHA-256、存入隔离 MinIO、从产品资料及原件 API 读回。条款和说明书返回 `document-content-v1`（7 页、6 页），费率表和现金价值表返回 `mapping-input-v1`（1 页、32 页），解析源哈希均与原件一致。执行入口为后端目录 `python -B -X utf8 ../../.runtime/f05/replay_real_pdfs.py`，`F05_PDF_ARCHIVE` 指向 Coordinator 工作树的 `.runtime/aia-coverage-20261128-211805`，依赖上述隔离环境变量。见 `replay.log`。
- 真实协会入口返回人工验证图（`font`），未提交验证。回放的协会详情与候选归属输入是受控证据。真人验证后的协会详情确认、该详情与真实官网同一产品的完整联验、开发库切换留在 Coordinator 阶段。
