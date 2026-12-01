# R08 取消后官网结果发布 · 实施报告

候选 `9fd385690514e67159d211f7b38ad3c0415d5b42`，直接父提交 `903f29d7d5eaf6ddf3394086af2ef0887aac22da`。

## 改动

- Worker 和绑定 Hermes 共用的自动状态写入先以 `SELECT ... FOR UPDATE` 锁任务行，再锁产品并沿用逐类状态更新。取消先提交时，跳过近期状态写入。下载失败仍提供原失败回执，已取得的 PDF、快照和原件版本仍可按原路径留存，人工复核仍可关联原件。逐类结果与接入状态两处均受保护。
- Worker 目录整体异常与同行条款哈希失效已经先锁任务并检查取消，本次沿用。任务 ID 顺序、同 ID 重试及无绑定任务的写入通过回归。

## 复现与回归

- 在固定基线上运行 `python -u r07-independent-extra-probe.py test_cancel_between_catalog_validation_and_status_write`。实际任务为 `cancelled`，产品详情错误地出现其 `search_failed`。候选上同一探针返回 `not_run`、`taskId: null`，脚本中的子任务和同任务重试也通过。 [RED](r08-original-red.log) · [GREEN](r08-original-green.log)
- 三条额外用例在基线上分别复现 Worker 取消后继续发布其他类型、绑定 Hermes 取消后发布异常附件，以及成功回执覆盖既有近期状态。候选增加同行条款哈希失效与人工复核用例，两者均通过。实际取消由 `MySQLTaskService.cancel` 提交。 [基线结果](r08-coverage-red.log) · [候选回归](r08-regression-final.log)
- 串行回归命令 `python -u -m unittest -v test_company_worker_coverage test_company_worker test_document_ingestion test_upstream_runtime test_product_api test_worker_recovery test_aia_adapter test_aia_official_matching test_task_api`。使用隔离 MySQL 43448 两套测试库、Redis 46448 库 1、MinIO 49048 临时桶，使用本机 Python 虚拟环境并显式从候选工作树导入。 [回归日志](r08-regression-final.log) · [独立探针](r08-independent-probes-final.log) · [资源清理](r08-isolation.log)
- `git diff --check 903f29d7d5eaf6ddf3394086af2ef0887aac22da HEAD` 通过。差异仅含三个后端模块与一个测试文件，未发现独立文档检查脚本。固定 Hermes 完整冒烟、同一友邦记录的真实协会和官网联验留给后续验收。

最终结果为 169 项隔离回归，167 项通过，2 项固定 Hermes 完整冒烟跳过。10 条独立探针全部通过。隔离实例中非测试库产品及任务计数均为 0，临时 Docker 项目的容器与卷已清理。全程仅使用隔离测试资源。
