# 新开发

> 状态：现行
> 适用日期：2026-11-19
> 不要据此实施：否

现行后端 API 和 Worker 使用 Python，前端使用 TypeScript。项目范围、验收边界及未决问题见 [PROJECT_STATE.md](../PROJECT_STATE.md)。业务契约与验收记录见[开发文档](docs/README.md)。

## 运行与测试

从仓库根目录进入 `新开发/`，准备 Node.js 24、pnpm（版本见 `package.json`）、Python 3.11 及以上和 Docker。

1. 按 [Docker 说明](infrastructure/docker/README.md)启动 MySQL、Redis 和 MinIO。空卷会初始化两套业务库和两套隔离测试库。
2. 将工作区的 `.env.example` 复制为 `.env`。如只想试用本地协会样本，将 `ASSOCIATION_SOURCE` 设为 `fixture`。
3. 运行 `pnpm install --frozen-lockfile` 和 `python -m venv .venv-python`。Windows 使用 `.venv-python\Scripts\python.exe -m pip install ./apps/backend-python`，Linux 或 macOS 使用 `.venv-python/bin/python -m pip install ./apps/backend-python`。
4. 在三个终端分别运行 `pnpm dev:api`、`pnpm dev:worker` 与 `pnpm dev:web`。浏览器打开 `http://127.0.0.1:5173`，前端默认代理到 `127.0.0.1:3001`。

- 前端测试：`pnpm test`；类型检查：`pnpm typecheck`；构建：`pnpm build:web`。
- 后端完整测试：进入 `apps/backend-python`，运行 `..\..\.venv-python\Scripts\python.exe -m unittest discover -s tests -v`。集成测试需要隔离 MySQL、Redis 和 MinIO；运行前核对目标资源。
- Worker 会消费配置队列并注册周期任务；启动前核对 `.env`、在途任务和计划。`ASSOCIATION_SOURCE=fixture` 使用本地样本，默认 `real` 访问协会来源。
- API 契约见[接口与副作用映射](docs/0.项目整体/后端Python接口与测试行为映射.md)。友邦和国寿的试点结果及剩余覆盖缺口见[产品接入与会话联验](docs/1.信息接入与资料获取/产品接入与会话联验.md)。

协会详情用于补齐备案号和四类披露清单，保司官网负责原件获取。范围和归属规则见[协会索引与官网原件衔接](docs/1.信息接入与资料获取/协会索引与官网原件衔接规格.md)。下文的协会 OCR 试点记录可用于条款身份取证及解析能力参考。

## 保险 Agent 对话

在中台点击「保险 Agent 对话」，或直接打开 `/insurance`。启用租户 Gateway 后，在「保险客户端令牌」中输入已绑定到该租户及主体的客户端令牌。候选重名时可明确选择产品 ID。

点击「加载试算方案」可以选择与网页同租户、同主体的试算方案。手头有保存结果 ID 时，可以在网页读回该方案修订对应的试算结果。第一条消息创建 Hermes 会话。可从「加载原生会话」选择会话，也可输入会话 ID 直接恢复，再用「刷新会话」读回当前历史。

启动配置及会话接口见[保险 Agent 对话 HTTP 契约](docs/0.项目整体/保险Agent对话HTTP契约.md)。

## 保险 Agent 的本机 MCP 入口

WorkBuddy 默认使用业务 MCP 查询产品、试算和保存方案。需要用 WorkBuddy 续接网页的 Hermes 会话时，可另配可选助手连接器。依赖与 stdio 配置见[保险对话 HTTP 契约](docs/0.项目整体/保险Agent对话HTTP契约.md#本机-mcp-与-workbuddy)。

## 数值表 PDF 解析

经项目 API 鉴权后，请求 `GET /api/documents/{document_id}/layout`，按需将已存的费率表或现金价值表 PDF 转成 `mapping-input-v1`。数据库的 `rate_table` 和 `cash_value_table` 在此 layout 中分别为 `premium_rate` 和 `cash_value`。输入文件通过数据库记录的 SHA-256 校验。

表格内容为 `tables[].grid` 二维数组。位置上的 `[原文, 跨行数, 跨列数]` 记录合并锚点及普通格，`-1` 表示被合并覆盖，`null` 表示未记录的位置。空字符串和文本形式的零继续区分。页面、坐标轴、上下文和续表关系沿用旧版 layout。结构为 `partial` 或 `fragment` 的表仍需复核，片段可保留原始文字和位置。配置本地 OCR 后，扫描及混合页可尝试识别格网，结果保留该页识别证据与复核状态。无可用格网的文档有失败诊断。

本地归一器用 Agent 提交的业务绑定把选定 layout 转成可按条件查询的观测，同时保留分段、行列范围和原件坐标。参见 [本地数值表统一模型](docs/0.项目整体/本地数值表统一模型.md)。

## Hermes 本地数值表任务

在配置了独立 `HERMES_HOME` 的 Python 进程中，使项目后端及其依赖、[固定 Hermes 源码](docs/0.项目整体/Hermes-Agent接入规格.md)及上游锁定依赖可导入。由调用方传入已获授权的模型配置，字段沿用 Hermes `AIAgent` 参数。一个任务目录绑定同一任务 ID 和同一份 PDF/layout，按顺序运行该目录的后续任务可使用已保存的修订。

Windows 下可直接传入普通绝对或相对路径，任务产物使用系统的扩展路径读写。

Hermes 默认发现原生工具与项目工具。项目工具按引用读取布局和原页，在任务目录写入修订及提交结果。受控冒烟只启用项目工具。

```python
from baoxian_api.agent_runtime.runtime import read_numeric_table_task, run_numeric_table_task

inputs = {"pdf": "table.pdf", "layout": "table.layout.json", "task_dir": ".runtime/numeric-task-1"}
report = run_numeric_table_task(
    task_id="numeric-task-1",
    goal="核对原页，将可确认的数值表归一化，记录未决区域。",
    provider_config=provider_config,  # 调用方配置的 model、provider 等参数
    **inputs,
)
if report["submitted_this_run"]:
    saved = read_numeric_table_task(**inputs)
```

`run.json` 保存任务状态和 Hermes 工具回执。`result.json` 保存已提交表、所用 layout 版本及证据，修订位于 `revisions/`。回读结果包含 `submission`、对应的 `versions` 及当前版本。Hermes 正常结束时，有完整或部分提交分别返回 `completed` 或 `partial`，无提交返回 `incomplete`。失败或中断后可查看 `hermes` 诊断与已有产物，`submitted_this_run` 标记本轮是否保存提交。

在仓库根目录运行以下 PowerShell 命令，可通过固定版本的 Hermes 和本地假模型重放受控样本。提供 `--real-samples` 可同时验证指定样本的原页回查及修订。

```powershell
& $hermesPython -I -X utf8 '新开发/scripts/hermes-smoke.py' --runtime --source $hermesSource `
  --backend-deps $backendSitePackages --run-dir $newRunDirectory
```

## 条款与说明书 PDF 解析

经同一 API 鉴权后，请求 `GET /api/documents/{document_id}/parsed-content`。接口按原件哈希校验后返回 `document-content-v1`，包括页面状态、章节、正文段落、分块和表格。分块保留原页、坐标和原文字符区间。说明书利益演示表走表格识别，按上述二维网格格式返回，分块中的 `table_reference` 通过 `table_id` 指向表格。原页文字仍可用于溯源。结果通过接口返回，不新增写库路径。

含扫描页的文档会尝试本地 RapidOCR。安装 `apps/backend-python[ocr]` 并通过 `BAOXIAN_OCR_MODEL_DIR` 指定权重目录，已在 Windows Python 3.14 上验证。扫描页会保留 OCR 坐标、识别置信度和模型哈希。依赖或模型不可用时，扫描页标为 `needs_ocr`，页面诊断记录原因。解析结构及来源可供核查，业务表头含义和跨页归属仍需复核。 [OCR 安装、权重与评估](apps/backend-python/tests/fixtures/association_ocr_eval/engine-measurement.md)

## 红利资料

红利说明书场景和官网公告的只读联查见[红利信息接口](docs/0.项目整体/红利信息接口.md)。

## 产品资料一键解析

「产品 → 详情 → 资料解析」支持一键处理该产品当前已下载的四类 PDF。发起后逐份解析并将 layout JSON 保存到 MinIO 原有桶的 `layouts/v1/{documentId}/{type}/{sourceSha256}.json`。单份失败后继续处理其余资料，重复执行复用已保存结果，单份重解析可更新结果。关闭并重新打开详情后可直接查看已保存的 layout。接口见[后端接口契约](docs/0.项目整体/后端Python接口与测试行为映射.md)。

协会 OCR 试点接收已留存的有序页图和来源清单。绑定已授权文档 ID 和原件哈希后，可用结果沿用上述正式键与读回入口，发布前先保存来源和证据清单。缺页或解析失败保留独立回执，部分或失败的强制重跑保护已有可读 layout。金标、覆盖与真实现金价值表待验收项见[协会资料 OCR 实施计划](docs/1.信息接入与资料获取/协会资料OCR实施计划.md)。

## 产品公式提取

从后端目录运行下列命令，使用已入索引的协会记录号和已归属的文档。设置产品库、运行库与 MinIO 连接。已有产品库需先应用增量迁移。Hermes 的模型连接参数由本地 provider JSON 提供。

```powershell
python -m baoxian_api.formula_workflow extract TERMSNO --hermes-source HERMES_SOURCE --provider-config PROVIDER.json --output-dir RUNS --compare-brochure
python -m baoxian_api.formula_workflow read PRODUCT_ID
```

提取命令在任务目录留存回执和实际复核的原页。查询返回 MySQL 的公式记录和已校验的 layout 引用。指定 `--document-id` 可限定提取范围，也可查询指定文档的历史记录。 [接入规格](docs/0.项目整体/Hermes公式提取接入方案.md) · [产品库增量迁移](apps/backend-python/sql/002_product_formula.sql)

## 工作区目录

- `apps/backend-python/`：现行 Python API、Worker、测试和测试样本。
- `apps/web/`：React 中台。
- `infrastructure/docker/`：本地依赖服务及说明。

目前没有通用数据库迁移工具。新建数据库使用 Docker 初始结构，其中已包含产品身份与协会记录归组。


业务方向与约束见 [总体架构](docs/0.项目整体/总体架构.md)、[P1/P2 实现规格](docs/1.信息接入与资料获取/P1-P2-Spec.md) 和根目录项目状态。
