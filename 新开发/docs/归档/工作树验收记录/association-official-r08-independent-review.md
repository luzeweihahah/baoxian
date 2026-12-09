# 协会索引与官网原件衔接 · R08 独立复审

候选 `9fd385690514e67159d211f7b38ad3c0415d5b42`，固定基线 `903f29d7d5eaf6ddf3394086af2ef0887aac22da`。候选为基线的直接后继。按 Coordinator「新书接入」工作树的《协会索引与官网原件衔接规格》核对 AC-04 及 R08 验证边界。固定差异涉及三个后端模块和一个测试模块。

## Spec

- 原 R07 取消探针在候选上两次通过。最终复跑在目录范围核验后暂停写入，通过实际任务服务提交取消，再放行写入。任务 #136 为 `cancelled`，产品条款的近期官网结果仍为 `not_run`、`taskId: null`。 [独立探针日志](r08-review-probes-final.log)
- 五项 R08 用例覆盖 Worker 取消前已完成的状态及取消后的逐类写入、绑定 Hermes 的异常附件和同行条款哈希失效、原件留存后取消及迟到收尾，以及取消后的人工归属。失败回执、原件与来源读回及人工复核均保留。 [受影响模块回归](r08-review-regression-final.log)
- 既有探针覆盖任务 ID 顺序、同任务重试及失败单元子任务、Worker 和 Hermes 的同行缺口回收、保司变动后的目录异常、身份冲突加空字段、人工保留原归属。AC-04 在本次范围内无新增发现。 [独立探针日志](r08-review-probes-final.log)

## Standards

- 普通逐类结果、自动成功和接入状态收尾通过任务行锁与真实取消事务排序，并沿任务行到产品行的顺序获取锁（`document_ingestion.py:62,194,225`，`document_status.py:6`，`tasks.py:230`）。下载失败回执与近期状态判断同事务，回执表没有指向任务行的外键。Worker 的归属失效与目录整体异常已有同序保护（`company_worker.py:154,371`）。人工归属继续使用既有补录规则（`review_reporter.py:107`，`document_versions.py:113`）。固定差异无明确违规，无 schema 改动。
- `git diff --check` 通过，候选工作树清洁。差异无文档改动，项目无独立文档检查脚本。

## 验证结果与边界

- 9 个受影响模块共 169 项，167 项通过，2 项固定 Hermes 全流程冒烟因缺少该隔离 Hermes 环境跳过。10 条独立探针全部通过。首次回归使用现有 venv 启动器遇到 Windows 临时目录写权限问题，串行复跑使用本机 Python 加载同一套依赖并显式指向候选源码和独立临时目录。 [回归日志](r08-review-regression-final.log) · [独立探针](r08-review-probes-final.log)
- 使用独立 Docker 项目 baoxian-r08-independent，MySQL 43458 两套测试库、Redis 46458 库 1、MinIO 49058 临时桶。隔离实例非测试库内产品和任务计数均为 0，容器和卷已清理。开发库与 DSH 均未使用。 [隔离记录](r08-review-isolation.log)
- AC-05 同一友邦记录的真实协会详情和官网原件联验仍属后续验收。
