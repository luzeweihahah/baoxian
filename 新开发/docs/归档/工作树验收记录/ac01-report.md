# F02 · AC-01 产品身份与协会索引

基线 `7f2b9697e2fe56f9a4e091d2d1b4ac072b301d04`。候选 `c782c264243e96ab4ce915c2ae0f6c41656eeca6`（分支 `zxx060204/association-official-identity`）。

## 共享契约

- `ProductIngestionService.upsert(record, category, task_id=None, *, detail_evidence=None)` 保留原构造参数和位置参数，原输出仍为 `inserted/updated + productId` 或 `ambiguous + incoming/candidates`。`record.sourceRecordId` 接收协会 `termsno`，去掉两端空白后以区分大小写的全局来源键定位。同一编号重试更新同一数字产品 ID，实际销售状态保存在产品与索引两处。`identityGroup`、`sameNameCount` 和已有销售状态查询参数保留。
- 缺号时可重试相同公司、规范名、原销售状态、销售日期、类别与已有编码字段构成的回退记录。缺号且碰到同名候选时返回待确认。其中已有协会编号的产品也受到人工合并入口保护。取得新编号后按编号建立独立产品。
- F03 可在现有单条入库事务中传入可序列化为 JSON 的 `detail_evidence`。约定 `latestAttempt` 放本次状态、来源、时间和可选失败原因，`filing` 放备案号原值、规范值及来源证据，`disclosures` 按 `clause`、`rate_table`、`cash_value_table`、`prospectus` 存逐类证据。补丁按顶层键合并，披露按类型合并，给定的单项值完全替换旧值。失败时只提交本次尝试及本次可证实项，省略上次已验证但本次未能验证的项。F03 负责把 F01 输出映射到该契约。
- `MySQLProductService.get(product_id)` 和 `GET /api/products/{product_id}` 在现有 `associationRecords[]` 项下增加可空的 `detailEvidence`，按数字产品 ID 读回，旧字段保留。

## 验收证据

- 启动命令为 `docker run --rm -d --name ac01-identity-{red,green} -p 127.0.0.1::3306 ... --mount type=bind,source=<本票工作树>/新开发/infrastructure/docker/mysql/init,target=/docker-entrypoint-initdb.d,readonly mysql:8.4`。两个实例分别挂载当时的基线和候选 SQL，使用新建匿名卷。RED 本地端口 49602，GREEN 本地端口 55160。GREEN 的 MySQL 版本为 8.4.13，UUID 为 `85721bc4-ec6f-11f1-ba0a-e25f49010ef0`。四个库初始化可读，`source_key` 全局唯一和 `detail_evidence` JSON 列可查，隔离实例中的业务产品表为 0 行。
- RED 使用本工作树 Python 环境依赖，从 `新开发/apps/backend-python` 运行 `python -B -m unittest discover -s tests -p test_ingestion.py -v`。9 项中 5 个断言失败、2 个行为错误，覆盖同名停售归并、状态变更换 ID、缺号处理、状态差异、证据键缺失以及并发首次入库公司唯一键冲突。新增人工合并保护在改入口前另取 RED，11 项中仅该断言失败。
- GREEN 使用相同测试入口和独立 Redis（本地 51615，DB 1），设置 `PYTHONPATH=tests`、测试 MySQL URL 指向 `baoxian_product_test` 和 `baoxian_crawl_test`，运行 `python -B -m unittest -v test_ingestion test_company_api test_product_api test_index_worker test_company_worker_coverage`。58 项全部通过，含现有 Node → Python BullMQ、Worker 进程入口和 HTTP 详情证据读回。日志有 Starlette/httpx 弃用提示。未运行完整后端测试套件，也未使用实时协会或官网样本。
- `git diff --check` 与暂存差异检查通过。工作树未发现现行独立文档检查脚本。本票交付说明存放在工作树之外。
- 同目录日志 `ac01-bootstrap.log`、`ac01-red.log`、`ac01-review-red.log`、`ac01-green.log`。

## 已有开发库切换

建议由 F05 在联验后切换到新卷初始化的一对产品库和运行库。先核对实际主机、端口、`@@server_uuid`、数据库名、消费者及队列，暂停原开发 API/Worker 和定时计划，保留原卷与旧配置作为回退。用候选初始化 SQL 创建新实例，复用本次的数据库结构与测试查询验证新目标。为 API 和 Worker 同时配置新的 `DATABASE_URL`、`CRAWL_DATABASE_URL`（同一个 MySQL 主机和用户供跨库事务）、新队列或独立 Redis 及独立对象存储目标。用受控任务验证新产品、证据和任务产品引用后，再安排正式采集。回退时停止新消费者并恢复原配置、队列和版本。

旧归组的一个数字产品 ID 可能关联多条 `termsno`，且旧文件不能仅据同名安全拆分。旧有 `001_product_index_records.sql` 属历史路径，现行空库入口是 Docker 的 `mysql/init`。若改为保留现有行的原地迁移，需要另行设计并验收编号、产品主键、运行库引用和文件归属拆分。候选入库遇到旧多编号归组会拒绝覆盖。

本票仅操作独立测试实例。开发数据库、原队列和原对象存储没有接入；未使用 DSH。
