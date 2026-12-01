# F03 协会详情人工刷新复验

## 候选与范围

- 派工基线 `d715cf959755c99b679e4842d187e28647f01a28`，续派保留的候选 `9f4f7076f7e26541eb68ecb7e1a0f5fb4dec33de` 正好以基线为父提交。复验无需追加代码改动，工作树干净。
- CLI 输入一条已索引的 `termsno`，使用项目配置、协会开关、请求超时、Redis 域名限速及原有 `IndexTaskProcessor.refresh_detail`。官方挑战在 Tk 窗口中展示，由操作者填入。CLI 输出 `verified` / `partial` / `manual_required` / `failed` 并关闭 HTTP、Redis 客户端。拒绝后的再次尝试需重新调用并填写新挑战。
- 客户端只能对目标记录执行一次证据刷新。没有启动队列消费者或计划任务。未连接业务 MySQL、Redis 或 MinIO，未执行 DSH。仅使用已有隔离 F03 容器的 MySQL 43376（`baoxian_product_test`、`baoxian_crawl_test`）与 Redis 46376 DB 1。复验后停止这两个容器，保留隔离卷。

## 执行记录

命令从 `新开发/apps/backend-python` 执行，使用 `association-ocr-02/新开发/.runtime/ocr02/backend-env/Scripts/python.exe` 和同目录固定权重。将 `TEST_ASSOCIATION_OPERATOR=1`，测试连接使用上文隔离端口。

- RED：在 `git archive d715cf959755c99b679e4842d187e28647f01a28` 解包的后端目录，拷入同一候选的 `test_association_operator.py`，运行 `python -m unittest discover -s tests -p test_association_operator.py -v`。退出 1，原因是基线无 `baoxian_api.association_operator` 入口。
- GREEN：候选上同命令通过 2 项。模拟人工输入及协会传输，回放真实太平详情及条款首页字节并运行实际 RapidOCR。核验未索引拒绝、取消、拒绝后新挑战与新人工输入、有效及部分证据、保留上次可证清单、相邻记录未写、客户端关闭、限速调用，以及挑战标识和答案未进入命令输出与证据。
- 回归：`python -m unittest discover -s tests -p "test_association*.py" -v` 通过 21 项，无跳过，含 GREEN 的 2 项。配置 `PYTHONPATH=tests` 后运行 `python -m unittest -v test_index_worker.IndexWorkerTests.test_detail_failure_is_local_and_record_refresh_preserves_previous_evidence test_ingestion test_product_api`，通过 25 项。
- 从候选归档的 `新开发/` 运行 `node --env-file-if-exists=.env scripts/python-service.mjs association-detail f03-operator-smoke-not-indexed`，使用隔离连接变量，返回 `failed reason=termsno_not_indexed`，Node 传递退出码 1。另验证 Python 模块帮助、`node --check 新开发/scripts/python-service.mjs` 和 `git diff --check d715cf9 HEAD`；未发现独立文档检查脚本，另检查操作说明的相对路径及锚点。
- 只读线上检查：通过 `AssociationGateway(client, timeout=15).request_challenge()` 发起一次挑战，外层 20 秒超时。Pillow `Image.verify()` 确认收到可解码的 JPEG（396×100）；只输出格式和尺寸。未提交验证、未读取实时受保护详情、未写入业务数据。

## 现场验收

由 Coordinator 和操作者在批准的目标环境选择一条已索引 `termsno`，执行 `node --env-file-if-exists=.env scripts/python-service.mjs association-detail <termsno>`，在官方挑战窗口亲自填写并提交，再核对输出和详情证据读回。实时人工输入、验证后响应及持久化读回仍待验收。
