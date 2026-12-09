# 协会索引与官网原件衔接 · R07 独立复审

候选 `903f29d7d5eaf6ddf3394086af2ef0887aac22da`，固定基线 `054e2f121833d990dbb38702732a9e046c26ebbe`。批准规格取自「新书接入」主工作树。候选是基线的直接后继，固定差异含五个后端实现文件及三个测试文件。

## Spec

- **R07 三项任务顺序修复通过。** Worker 旧任务晚启动保留较新任务的接入状态，Worker 下载后收尾及绑定 Hermes 目录查询／获取保留较新任务的同类附件结果。旧任务的错误回执仍可读取。同一任务重试可把目录失败更新为查全未找到，或把下载失败更新为已下载。同任务重试和失败单元子任务按实际 API 语义执行，子任务写入接入状态、逐类结果和来源后，原任务同 ID 重试仍保留子任务的三项结果。 [三个原探针](r07-independent-original-probes.log) · [子任务与重试](r07-independent-extra-candidate.log)
- **原件和证据读回通过。** 目录失败、下载失败和归属待确认保留当前来源；旧任务仍可保存已验证原件和失败回执，人工复核仍可关联原件，既有结果按任务顺序或补录规则保留。当前与历史原件、来源快照及隔离 MinIO 的 PDF 和快照 HTTP 读回均通过。 [串行回归](r07-independent-regression.log)
- **中 · AC-04 相邻既有问题，取消已提交后仍可发布近期官网结果。** 绑定任务的目录路径在 `agent_runtime/upstream.py:198–203` 进入 `company_worker.py:107–124`，先核验任务范围，后逐类调用写入。`document_ingestion.py:191–206` 的事务锁产品并核对保司和任务 ID，事务内未核对任务取消状态。追加探针在范围核验通过后暂停，使用实际任务服务提交取消，再恢复写入。候选任务 129 已为 `cancelled`，产品详情仍新增该任务的 `search_failed`。固定基线任务 132 同样复现。Worker 的普通逐类收尾也调用同一写入入口，实际复现覆盖的是目录发布入口。建议在绑定任务的状态写入事务中，按现有任务行再产品行的顺序核验取消状态，保留旧任务自身回执和人工复核的授权语义。 [追加探针](r07-independent-extra-probe.py) · [候选结果](r07-independent-extra-candidate.log) · [基线对照](r07-independent-extra-baseline.log)

## Standards

核查入口覆盖产品接入启动、正常收尾、取消与恢复、孤儿对账、目录整体异常，以及逐类目录结果、附件字段异常、下载失败、归属待确认、同行条款哈希失效、自动成功与人工复核补录。任务 ID 与保司归属核验使用产品锁，逐类覆盖保护在同一 upsert 内生效。同任务更新和无任务普通写入的既有约定通过。取消发布窗口见 Spec，固定差异未发现其余明确违规，无 schema 改动。

## 验证范围

- 9 个受影响测试模块串行运行 164 项，162 项通过，2 项固定 Hermes 全流程冒烟跳过。三个目标探针、五个旧探针和一个追加重试探针共 9 项通过。取消追加探针分别在候选和固定基线上复现。 [回归](r07-independent-regression.log) · [两入口哈希探针](r07-independent-edge-rereview-hash-gap-probe.log) · [旧边界探针](r07-independent-rereview-edge-probes.log) · [保留原归属](r07-independent-rereview-identity-action-probe.log)
- 使用独立 Docker 项目 `baoxian-r07-independent`，MySQL 43441 的两套测试库、Redis 46441 库 1 和 MinIO 49041 的临时桶均已清理。隔离实例非测试数据库中产品数和任务数均为 0。测试全程未连接 DSH 或开发库。 [隔离及清理](r07-independent-isolation.log)
- `git diff --check` 通过，基线和候选工作树均无修改。差异未修改仓库文档，未发现独立文档检查脚本。固定 Hermes 全流程与 AC-05 同一真实友邦记录的协会和官网联验仍待后续验收。
