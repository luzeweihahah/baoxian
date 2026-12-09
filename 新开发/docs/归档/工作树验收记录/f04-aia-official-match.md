# F04 友邦官网归属实施回执

候选 `bf9fd091f38f9a19919b2e2d5cf15f015491e6f5`，基线 `d715cf959755c99b679e4842d187e28647f01a28`。

- Worker 与 Hermes 复用友邦目录发现和备案归属决策。任务范围之外的同名产品参与消歧，写入限定在任务范围内。按同一保司、规范名称及完整备案号比对，在售和停售目录均需查证。歧义、证据不完整、冲突及不完整的目录留待确认。官网条款比对保留来源、首页页号和 SHA-256。
- 现行采集 Core 保留 PDF、版本及来源，条款取得时核验发现阶段的原件哈希。条款变化记录下载失败和待确认，双哈希留在复核证据中。
- RED 和 GREEN 均使用工作树后端目录和 F04 隔离 MySQL。执行 `python -B -X utf8 -c "import sys,unittest; sys.path.insert(0,'tests'); unittest.main(module=None)" test_company_worker.CompanyWorkerTests.test_changed_verified_terms_never_link_and_enter_review -v`。RED 在 `result['attributionStatus']` 缺失处失败。GREEN 该测试通过，核对隔离库待确认记录、双哈希及零对象写入。
- 官网真实样本使用友邦传世颐年养老年金保险（分红型）及现有样本的产品 ID 24942、25851。每个目录仅请求关键词首页，在售 1 行，停售 0 行。另下载 1 份条款并读取第 1 页，原生文字为 `友邦人寿[2026]养老年金保险021号`，SHA-256 为 `e9bc7f712efa3fef2057dbea6c27cbc272ab83237415874b574898dc6a3ad9da`。四类真实官网候选因缺少可核对的协会备案证据保持 `filing_evidence_incomplete`。执行入口为后端目录下 `python -B -X utf8 ../../.runtime/f04-live.py`。本次实测没有写入开发业务库。
- 最终隔离回归使用 F04 MySQL `43378` 测试库、Redis `46378/1` 和 MinIO 随机测试桶。后端目录执行 `python -B -X utf8 -c "import sys,unittest; sys.path.insert(0,'tests'); unittest.main(module=None)" test_aia_official_matching test_aia_adapter test_upstream_runtime test_company_worker_coverage test_company_worker test_document_ingestion test_company_pagination_failure test_association_detail test_company_gateway test_company_registry test_product_api -q`。共 119 项，116 通过，3 跳过，48.452 秒。通过项包括实际 BullMQ Worker、隔离 MySQL、MinIO PDF 与来源快照读回。跳过为 2 个固定 Hermes 冒烟及 1 个固定 RapidOCR 权重测试。
- 项目未配置单独 Markdown 检查脚本，运行 `git diff --check` 及提交前的 `git diff --cached --check`。

真实协会备案联查与该记录使用 MinIO 的端到端验收留给后续联验。受控回归覆盖精确绑定、重码、证据缺失及已知冲突。没有运行 DSH。
