# R06 官网行哈希冲突撤销附件缺口

候选提交 `054e2f121833d990dbb38702732a9e046c26ebbe`，基线 `fc65d8a89c10f56c016912d4e931f3078108c361`。对照 Coordinator 工作树《协会索引与官网原件衔接规格》AC-04。

Worker 和 Hermes 将仅依赖一个已验证官网行的空附件结论绑定到该行和已证实的条款哈希。发现条款哈希冲突后立即写入 `attribution_pending`。Worker 任务范围保留受影响的资料类型和归属证据，Hermes 获取回执及最终 manifest 记录同一证据。Hermes 即使只尝试首份候选或者复核写入失败，也可读回此次修正。新版查询可重新提供独立证据，同一旧哈希的重复查询不会恢复已撤销的结论。

## 验证

- 相同原探针在基线两条 RED，Worker 和 Hermes 的费率均错误保留 `not_provided`。候选两条 GREEN，测试记录的四类均为待归属，来源为空。 [RED](r06-probe-red.log) · [GREEN](r06-probe-green.log)
- 定向回归共 125 项，123 项通过，2 项固定 Hermes 全流程冒烟按运行条件跳过。用例覆盖确定缺失正对照、多行及独立字段异常、当前原件和历史来源、较新任务提前或并发写入、独立 Hermes 查全结果及 Worker 复核写入失败后取消重试。 [回归日志](r06-regression-final.log)
- 测试以受控官网目录和下载替身驱动真实 Worker、Hermes 工具入口及产品读回，并使用单独 Docker 项目 `baoxian-r06-43429` 的 MySQL 43429 两套测试库、Redis 46429 库 1、MinIO 49029 临时桶。非测试产品库与运行库最终计数均为 0，已清理本票的容器和卷。
- `git diff --check fc65d8a89c10f56c016912d4e931f3078108c361 HEAD` 通过，工作树干净。改动限后端归属、状态、Worker、Hermes 与测试。没有数据库 schema 改动，没有使用 DSH 或开发库。没有改动仓库文档，未发现新项目的独立文档检查脚本。

从 `新开发/apps/backend-python` 运行，`PYTHONPATH` 包含当前目录及 `tests`，并指定上述隔离服务的测试环境变量。解释器来自相邻复审工作树的 `.venv-python/Scripts/python.exe`，基线 RED 从相邻固定基线工作树运行。

```powershell
python -B "<复审证据目录>/edge-rereview-hash-gap-probe.py"
python -B -m unittest -v test_company_worker_coverage test_upstream_runtime test_company_worker test_document_ingestion test_aia_adapter test_aia_official_matching test_product_api
```

固定 Hermes 端到端冒烟、同一真实产品的协会与官网线上联验留给后续验收。本票交付范围为 AC-04 受控返修。
