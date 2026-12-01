# 协会索引与官网原件衔接 · R04 验证

固定基线 `184a33430e25d80395a5898575dffccf98241262`，候选 `6db2aee790d7646de801441f5885a7af34f28d1d`。

- 官网归属判定为同名候选保留未决行的备案证据。公司 Worker 和 Hermes 据此将无附件类型写为 `attribution_pending`。在售与停售两目录的同名对照以唯一完整备案匹配确认产品，协会明确未披露且官网无费率附件时读回 `not_provided`。
- 目录异常和外层异常在锁定原任务及产品接入状态后收尾。已转出产品仅在旧任务仍持有 `running` 时恢复此前接入状态，新任务留下的接入或逐类结果得到保留。原任务单元保留异常原因，取消仍保留取消状态。

## 实测

- `python -m unittest -v` 按 `test_company_worker_coverage.CompanyWorkerCoverageTests` 下四个定向用例运行。用固定基线源码和同一组现行测试取得 RED，4 项运行，5 个目标断言失败（含两个子场景）。候选 GREEN 4 项通过。 [RED](r04-red.log) · [GREEN](r04-green.log)
- `python rereview-edge-probes.py` 原复审两条探针均通过。 [原探针复跑](r04-review-probes-green.log)
- `python -m unittest -v test_company_worker_coverage test_company_worker test_aia_official_matching test_company_adapter test_company_pagination_failure test_upstream_runtime test_product_api test_document_ingestion test_worker_recovery` 共 127 项，125 项通过，2 项跳过（固定 Hermes 全流程冒烟）。Hermes 定向用例实际调工具入口、MySQL 及读回，模型应答和网站响应使用受控替身。 [最终回归](r04-regression.log)
- `git diff --check 184a33430e25d80395a5898575dffccf98241262 HEAD` 通过，工作树干净。本票未改项目文档，仓库没有独立文档检查脚本。

测试使用本票创建的 Docker 项目 `baoxian-r04-43414`，MySQL 43414 仅用两套 `_test` 库，Redis 46414 使用库 1 和随机测试队列，MinIO 49014 使用随机测试桶。隔离实例内同名非测试产品库及运行库最终计数均为 0。本票未使用 DSH 或开发库，隔离容器和卷已清理。真实协会详情与同一产品官网原件联验不属于本次返修验证。
