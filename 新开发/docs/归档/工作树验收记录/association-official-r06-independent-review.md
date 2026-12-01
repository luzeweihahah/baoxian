# 协会索引与官网原件衔接 · R06 独立复审

> 状态：固定候选复审记录

候选 `054e2f121833d990dbb38702732a9e046c26ebbe`，基线 `fc65d8a89c10f56c016912d4e931f3078108c361`。从派发工作树运行候选，从上一轮复审工作树运行基线对照。两个工作树在执行时均核对了提交与 Git 状态。批准规格取自 Coordinator 的「新书接入」工作树中的《协会索引与官网原件衔接规格》。

## Spec

原 AC-04 哈希变化问题通过。原 Worker 与 Hermes 两个探针都读回四类 `attribution_pending`，理由均为条款哈希变化，来源列表为空。受影响的旧用例覆盖当前原件与历史来源、归属转出后的目录异常、同名错备案的空附件、跨法人保留原归属、已发布缺口与独立缺口、复核失败及取消。 [两入口](r06-independent-two-entry.log) · [旧边界探针](r06-independent-previous-edge.log) · [保留原归属](r06-independent-identity-action.log)

**中 · AC-04，部分旧任务路径仍覆盖较新任务结果。** 三条追加受控场景在固定候选和基线均复现。候选保护带有行证明的缺口写入、直接哈希失效写入和 Worker 正常收尾。启动、目录字段失败等相邻路径还会使产品详情的最近官网结果回退。

- Worker 晚启动旧任务时，`company_worker.py:442` 调用 `document_ingestion.py:229` 的启动事务。该事务锁住产品后直接覆盖 `integration_last_task_id`。探针先让任务 62 接管，再启动任务 61，最终产品为 `partial_failed` 且归到任务 61，同一产品的费率仍来自任务 62。建议在启动事务内核对当前所有权及任务新旧，保留已接管的产品状态。
- Worker 在旧任务下载期间让较新任务接管并记录现金价值表结果。新任务 64 的产品接入状态保留，现金价值表却被旧任务 63 的异常附件字段结果覆盖。写入由 `company_worker.py:545–546` 走到 `document_ingestion.py:203` 的无任务顺序保护调用。
- Hermes 绑定旧任务 66 查询兼含已核验条款与异常现金价值字段的目录。任务 67 已保存的同类结果被查询或获取链路中的旧字段错误覆盖。路径为 `agent_runtime/upstream.py:290–295,312–315` 与 `company_worker.py:120–123`。建议让任务绑定的目录失败写入复用原子任务顺序判断，并为 Worker 和 Hermes 保留旧任务自身的错误回执。

追加场景通过受控目录和下载替身驱动两个真实入口，在独立 MySQL 读回状态。基线也失败，说明这些是 R06 相邻范围的既有问题。 [追加探针](r06-independent-newer-probe.py) · [候选结果](r06-independent-newer-candidate.log) · [基线结果](r06-independent-newer-baseline.log)

## Standards

原件版本及来源保留、行失效时的产品当前归属锁、任务取消检查和获锁后的较新任务检查均通过本次范围核对。固定差异无 schema 变更。上面的状态发现同时涉及写入约束，`document_status.py:1` 的顺序判断仅用于部分调用；旧任务启动事务在已持有产品锁时缺少相同约束。未发现 R06 引入的其他明确问题。

## 验证范围

串行回归 125 项中 123 项通过、2 项固定 Hermes 冒烟跳过，含当前原件与历史版本、MinIO 原件与快照 HTTP 读回、较新任务的直接哈希和已证实缺口保护。首轮回归与追加探针在同一隔离库执行期间有 1 项并发复核用例报缺少已保存文件。停止交叠后完整串行复跑通过该用例。两入口原探针另计 2 项通过，旧边界另计 3 项通过，追加较新任务探针 3 项在候选和基线均复现。隔离实例的非测试产品数、非测试任务数均为 0，测试容器和卷已清理。 [串行回归](r06-independent-regression-sequential.log) · [首轮日志](r06-independent-regression.log) · [隔离清理](r06-independent-isolation.log)

固定差异的 `git diff --check` 通过，审查工作树无修改。仓库未改 Markdown，未发现独立文档检查脚本。测试使用单独 Docker 项目 `baoxian-r06-independent`、MySQL 43431 的两套测试库、Redis 46431 的库 1、MinIO 49031 的测试桶。验证未使用 DSH 或开发库。固定 Hermes 全流程冒烟和 AC-05 同一真实友邦记录的协会与官网联验留待后续验收。
