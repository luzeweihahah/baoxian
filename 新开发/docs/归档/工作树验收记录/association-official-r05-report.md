# R05 法人冲突人工复核

基线 `184a33430e25d80395a5898575dffccf98241262`，候选 `23be0ac53ada809c01c5b7d8ccffad2c861221a5`。

- API 复用 `POST /api/review-items/{id}/resolve` 的 `keep`，在事务内核对实时协会编号、产品和法人，写入复核状态、动作、原产品 ID、操作人及时间。该冲突拒绝合并、新建、忽略以及指定其他产品。
- Review 页面展示冲突编号与双方归属，只提供「保留原归属并关闭」。普通身份待确认项继续提供合并及新建。
- 隔离 MySQL 使用 Docker 项目 `baoxian-r05-review` 的 43455 端口和 `baoxian_product_test`、`baoxian_crawl_test`，从候选所用初始化 SQL 建库。使用 `PYTHONPATH=tests` 从 `新开发/apps/backend-python` 运行以下 Python 命令。

| 阶段 | 命令与实际结果 |
| --- | --- |
| 后端 RED → GREEN | `python -m unittest test_ingestion.ProductIngestionTests.test_same_termsno_company_change_only_enters_identity_review -v`。RED 为首次 POST `keep` 返回 400 `invalid_resolution`，GREEN 为 200 留痕、第二次 POST 409 `review_resolved`，列表读回与首次回执一致。 |
| 原复审探针 | `python rereview-identity-action-probe.py` 使用原始探针路径，1 项通过。`companyIdOnIncoming=null`，状态 `resolved`，`merge`、`new`、`ignore` 均被拒。 |
| 后端回归 | `python -m unittest test_review_reporter test_ingestion test_product_api test_api -v` 39 项通过，`python -m unittest test_document_ingestion -k review -v` 8 项通过。 |
| Web RED → GREEN | `corepack pnpm exec vitest run apps/web/test/pages.test.tsx -t '法人冲突显示双方归属'`。RED 缺少冲突证据展示且仍出现合并/新建，GREEN 核对唯一冲突按钮、请求体、成功回执和待办移除。 |
| Web 回归 | `corepack pnpm test` 24 项通过，`corepack pnpm typecheck` 和 `corepack pnpm build:web` 通过。 |

隔离用例核对原产品读回、文档与快照原始行以及官网目录读取的协会冲突证据。来源重报仍产生独立的 pending 待办。隔离实例的非测试产品库和运行库各抽查 0 行，容器、卷及专用网络已清理。工作树干净，`git diff --check` 通过。本票无 Markdown 改动，项目无独立文档检查脚本。

真实协会与友邦源联验及批次集成复审属于后续节点。本票未使用 DSH、开发库、真实源或既有对象桶。
