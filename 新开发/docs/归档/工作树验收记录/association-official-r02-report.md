# R02 官网归属返修

基线 `0e3b555f2e45870a0d89d1d81abf962fc2f0dc84`。核对了 R01 实际字段 `detailEvidence.company.status`、`company.raw`、`company.evidence[].raw` 和 `latestAttempt.company`。兼容已有冲突候选与 R01 保留已确认名称的证据形式。

- 产品目录使用当前保司下的产品及身份资料。旧任务的产品 ID 只限定范围，所有权失效的产品停止检索或写入。文件保存入口在下载后重查产品归属，文档插入及自动版本关联在 MySQL 产品行锁下核对公司。R02 对 `document_ingestion.py` 的改动限于 Worker 的文件保存检查与已验下载结果复用。
- 由备案号匹配的官网行以条款 SHA-256 校验首次获取，其附件及条款共用该次核验。条款先取和附件先取都能拦截已变版的同一行，保留预期及实得哈希。附件先取时，后来获取条款复用同一份字节。Worker 的单行处理与 Hermes 工具共用获取入口。
- 友邦非空不可读附件按类型记录 `search_failed`，保留字段、原值、官网 URL、行索引及行标识。Worker 写入任务范围与逐类状态，Hermes 在目录与交付回执中返回相同证据。

## 验证

- RED 使用基线的独立 `git archive` 源码及新增测试。基线接受显式或最新法人冲突、复用失效产品、缺失附件证据字段，条款先取和附件先取时同行附件均无 `identity_changed`。隔离库验证还观察到旧 Worker 任务尝试搜索当前已转出的产品，下载期间转出后仍保存原件，条款变版后继续下载附件。
- GREEN 在 `新开发/apps/backend-python` 从临时虚拟环境执行 `python -m unittest test_aia_official_matching test_aia_adapter test_upstream_runtime test_company_worker test_company_worker_coverage test_document_ingestion test_company_api test_product_api test_association_detail test_company_registry test_storage -v`。共运行 139 项，135 项通过，4 项跳过。跳过为两项固定 Hermes 环境联验、固定 RapidOCR 权重与留存协会图片。已通过重复内容归并、并发复用条款、实际 MinIO 文件和快照读回。
- `git diff --check` 通过。项目没有单独文档检查脚本。MySQL 8.4 使用 `127.0.0.1:43402` 的两套 `_test` 数据库、Redis `127.0.0.1:46402/1`、MinIO `127.0.0.1:49082` 的随机测试桶。全程使用受控官网响应，没有使用 DSH 或连接开发库。真实官网及协会同一记录联合验收归总票。

临时目录保留 `association-official-r02-red.log`、`association-official-r02-db-red.log` 和 `association-official-r02-green.log`。

候选提交 `5a172e8f443d21225ff18f3811ecf8a39e4a4fc9`。旧任务失效用例最后一次调整只使基线的模拟 Adapter 返回有效的空目录，随后该用例在候选上重跑通过。
