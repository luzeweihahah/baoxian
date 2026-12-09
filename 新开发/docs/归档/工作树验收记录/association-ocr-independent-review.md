# 协会资料 OCR 独立审查

- Run `run_25a44fde9832`，Task `task_0d4034ff6316`，Dispatch `ctx_c9105a7d88b6`
- 固定基线 `269a609f1ff697da2d41ae5ef971943b0c8c6332`
- 固定候选 `36dde3b95fce4994eed1d4be6a319dc81f8bc74e`
- 读取 `PROJECT_STATE.md`、`新开发/README.md`、Coordinator 工作区的《协会资料OCR规格》《协会资料OCR实施计划》和派工副本。实际读取的技能为 `C:/Users/zx/.agents/skills/dev-review/SKILL.md`、`C:/Users/zx/.agents/skills/orchestration/SKILL.md` 及 `orca skills get orchestration` 返回的版本匹配指南。
- 仓库代码、配置和业务数据保持只读，复现脚本及新生成证据均在 Orca chat scratch。独立审查不建议将该候选按五项全部通过验收。

## Spec

| 验收 | 结论 | 实证 |
| --- | --- | --- |
| AC-01 | 通过定向回归 | 原生费率、现金价值、条款及说明书公开入口通过。检查 schema、格网及合并单元、坐标、原件哈希、错误和 API 状态。现有归一化 8 项通过。另用三页受控 OCR 现金价值 layout 与同哈希 PDF 调用现有 `normalize_numeric_tables`，得到 `numeric-table-v1`，金额依次为 0、缺失、312.5、315、424、缺失。第 2 页值保留自己的坐标和第 1 页表头证据。 |
| AC-02 | 部分通过，P1 | 真实条款留存 3/11 页，有 34 个章节候选、145 段、49 块。真实说明书留存 3/8 页，有 128 段、22 块及页坐标，章节为 0。真实费率 1/1 页有两张格网（76×5、78×5），34/34 金标数值同时匹配原图像素区域、表及行列，双表的表头和单位共差 6 项。真实现金价值留存 3/8 页均 `ocr_grid_missing`，可用格网 0/3。受控现金价值的 10 个金额均命中，第 2 页绑定第 1 页，第 3 页重复表头未自动绑定。 |
| AC-03 | 部分通过，P1 | 页图 SHA、原件 SHA、像素错配、缺页、无文字、无表、缺模型及写入失败有不同诊断，记录尝试范围。已绑定附件的发布失败和文字 partial 重跑有下述缺口。 |
| AC-04 | 部分通过，P1/P2 | 复核隔离 MinIO 两项实测日志及 31 个对象字节哈希清单。条款、说明书部分结果，真实费率及受控现金价值按对应 schema 读回。ID 401 经既有 HTTP saved-layout 读回，失败注入和同键重试已实测。读回运行时来源完整性和已绑定附件的发布故障仍有缺口。 |
| AC-05 | 量化报告可重放，P2 | 相同 14 张图，真实 10 张、受控 4 张，协会另有 18 页未留存。RapidOCR 与 PaddleOCR 的引擎 CER 分别为 116/427、124/427，数值各 52/52，现行 Python 3.14 的 Paddle 不可用对照为 0/14 与 0/52 覆盖。引擎轨道结构标为不支持。端到端 52/52 由真实费率 34、受控费率及现金价值 18 组成。真实现金价值数值真值分母为零。留出 44/44，端到端结构全量 37/44、真实 10/16、留出 30/37，非数值槽 0/9，端到端 14/14 页要求复核。四份保存评分可逐字节重放，自动确认业务金额的范围尚未验证。 |

### S1 · P1 · AC-03/04 · 正式 saved-layout 先于证据提交暴露

`新开发/apps/backend-python/baoxian_api/association_layouts.py:253` 写既有正式键，随后第 261 行写独立 layout，第 268 行才提交证据。通过内存存储在最后一步注入失败后，回执为 `failed/storage_error`，证据对象缺失，`DocumentService.get_saved_layout(401)` 已能取到新产物。因此调用方可通过现有正式入口消费一次报告为失败、缺少协会来源证据的发布。旧实测在无文档 ID 的受控现金价值上注入故障，未穿过正式键这条路径。建议将关联证据与正式读回纳入同一发布顺序，使现有正式键仅在依赖对象提交成功后可见，并为已绑定路径加故障及同键重试测试。

### S2 · P1 · AC-03/04 · 已绑定文字 layout 可被 partial 强制重跑覆盖

`新开发/apps/backend-python/baoxian_api/documents.py:179` 的 partial 保护限定为数值，第 187 行的文字保护仅处理 failed。一份实际混合文字 PDF 以第一层原生文字、第二页图片构造。已存可读 layout 后，用缺模型故障触发既有强制重跑，页面为 `completed`、`needs_ocr`，生成的 `partial` 覆盖了已存键。文字路径的旧行为随正式 saved-layout 复用进入本票交付，违反已批准的部分重跑保护。建议将相同的已存可读成果保护覆盖到条款、说明书，并覆盖已有完整结果和部分结果两种情形。

### S3 · P1 · AC-02 · 真实说明书章节缺失，真实现金价值没有格网

候选的真实说明书只满足分块和坐标，章节为空。真实现金价值三页的产物和 MinIO 回执均确认 `ocr_grid_missing`。受控现金价值已证明格网、数值、坐标和无重复表头续表链路，未覆盖真实页。规格要求真实说明书的可读章节，并要求现金价值至少有一页可核验；如试点允许现金价值数值仅由受控例覆盖，应明确仍未获得真实可用格网。建议在已获授权的留存范围找到可辨认原页，或由 Coordinator 与用户确认缩减验收。当前表头、单位、重复表头继续列为人工复核。

### S4 · P2 · AC-04 · 读回和复用信任来源哈希声明

`新开发/apps/backend-python/baoxian_api/association_layouts.py:223` 复用时只调用 `read_layout`。第 303–333 行验证 layout 字节及双方 source SHA 字段，未读取来源 PDF 和页图字节。复现中原图、PDF 对象均替换成错误字节，产物读回仍成功，重复提交仍返回原回执 `reused`。隔离 MinIO 测试把对象验证作为服务外检查，正常路径的真实验证仍有效。建议在需要可验证的来源读回或复用时校验引用的源对象，并区分来源缺失和 SHA 不符。

### S5 · P2 · AC-05 · 真实现金价值的生产失败被评分记录统计为 partial

`新开发/apps/backend-python/tests/measure_numeric_pdf_ocr.py:145` 只把 `needs_ocr` 和 `failed` 页面分类为不可读，第 149–153 行将 `needs_review` 一律投影为 `partial`。三张 `ocr_grid_missing` 页保留了 OCR 框，生产文档明确 `failed`、格网和可用页均为零。评分汇总呈现 7 ok / 7 partial、零失败，其中三页现金价值是完全无业务产物的失败。页级 error 与另存的文档记录仍能追查，52 个金标分母也未被改变。建议单列可读 OCR 与可用业务产物状态，在汇总保留这 3 个业务失败，同时继续统计其真实 OCR 耗时。

## Standards

- **P1 · 共用正式对象的锁与发布语义分岔。** `documents.py:162` 用正式键加锁并执行覆盖策略，`association_layouts.py:220` 用证据键加锁，却也写正式键（第 253 行）。同一服务实例内，两条业务路径可同时操作同一正式键。条件写保护协会创建请求，普通路径第 191 行仍可直接覆盖。S1 和 S2 体现了生命周期分岔，原有测试和真实 MinIO 实测各只验证一条写入路径。按仓库的工具职责和可重试状态一致性约束，建议复用同一正式键发布及重跑保护并验证交错调用。
- **P2 · 现行入口文档描述已经过时。** `新开发/README.md:27` 仍称数值入口仅支持原生 PDF。候选的扫描数值入口已返回 `mapping-input-v1` 并带 OCR 诊断、坐标和复核状态。建议同步入口文档与现行状态，注明部分和失败布局的读写行为。检查 `PROJECT_STATE.md:53` 段落也仍主要描述原生阶段。
- 候选差异限定在新开发的四票文件，未见修改业务 SQL、存储配置、生产桶、停售组或归一化共享模块。MinIO 的私有客户端调用限定在固定依赖版本，隔离测试实证了条件创建。未发现其他明确标准违规。

## 复现与证据

- `git rev-parse HEAD HEAD~4`、`git diff --check 269a609..36dde3b`、`git status --porcelain=v1`。
- 以 OCR-02 的 Python 3.14 backend-env 为解释器，`PYTHONPATH=新开发/apps/backend-python;新开发/apps/backend-python/tests`，`BAOXIAN_OCR_MODEL_DIR` 指向 OCR-02 固定权重。执行 `python -X utf8 -m unittest -v test_numeric_pdf_layout test_text_pdf_layout test_numeric_pdf_ocr test_saved_layouts test_association_ocr_eval test_numeric_agent_eval test_agent_artifacts`，34 通过、1 跳过。另执行 `python -X utf8 -m unittest -v test_agent_numeric_tables`，8 通过。
- `python -X utf8 新开发/scripts/association-ocr-eval.py verify-images --retained-root C:/Users/zx/Desktop/保险项目/新开发/.runtime/hermes-tool-demo`，14 张 SHA 一致。`render-controlled --output-dir <scratch>/ocr-review-rendered` 用本机系统 Python 和 PyMuPDF 重建 4 张图，哈希一致。复核 RapidOCR 三份 ONNX 权重 SHA 与引擎选型记录。
- `python -X utf8 新开发/scripts/association-ocr-eval.py score --split {all,holdout} --run <记录> --out <scratch>/ocr-review-*.json`。OCR-02 的三份测量记录和 OCR-03 的 `final/parser-run.json` 分别重放，四份输出与相应归档一致。
- `python -X utf8 新开发/apps/backend-python/tests/measure_numeric_pdf_ocr.py --retained-root <上列留存目录> --out-dir <scratch>/ocr-review-parser`，候选独立 CPU 跑完 14 页，六份 PDF 与存档字节一致，14 条逐页业务证据一致。六份 layout 的结构和文本一致，OCR 计时及由此重新计算的文字 layout 和 chunk 标识随实跑变化。复跑热页 p50/p95 为 16.525/47.947 秒，冷页 5.346 秒，峰值工作集 801,570,816 字节。两份新评分和逐页证据在该目录。
- `python -X utf8 <scratch>/ocr-review-probe.py` 和 `python -X utf8 <scratch>/ocr-review-artifacts.py`。前者用内存存储复现三条存储和重跑问题。后者逐项交叉检查 31 个对象清单中的回执引用、6 份解析 PDF 与 layout 的字节哈希、受控现金价值归一化，以及真实解析器路径的混合文字 PDF 部分重跑。两个脚本均无需数据库或网络。
- OCR-04 隔离 MinIO 原始日志及清单位于 `C:/Users/zx/orca/workspaces/保险项目/association-ocr-04/新开发/.runtime/ocr04/final-minio-test.log` 和 `final-minio-evidence.json`。Coordinator 副本位于其工作区 `新开发/.runtime/association-ocr-pilot/ocr04-final-minio-evidence.json`。两份清单 SHA-256 均为 `938d65a8edf98c7876b860689323cd3d313eadae5a1da888a0f5a6fcc49ce485`。对象分布为协会前缀 29、测试原件 1、正式格式测试 layout 1。隔离实例和桶已由实施方清理，本次独立审查只读留存的 S3 实测证据。
- OCR-02 保存的原始引擎 JSON 位于 `C:/Users/zx/orca/workspaces/保险项目/association-ocr-02/新开发/.runtime/ocr02/`。OCR-03 逐页、PDF、layout 及评分位于 `C:/Users/zx/orca/workspaces/保险项目/association-ocr-03/新开发/.runtime/ocr03/final/`。
- 未覆盖历史原生真值双目录，因 `NUMERIC_AGENT_EVAL_PDF_DIR`、`NUMERIC_AGENT_EVAL_LAYOUT_DIR` 未配置跳过 1 项。未重跑 Paddle 引擎、全量后端、生产数据库或 MinIO。候选的半成品或生产业务自动发布未经验证。扫描 PDF 的旧 `TaskArtifacts.read_region` 仍只读 PDF 原生文本，扫描核验依赖实际页图和 OCR 坐标，复核工具自动化不在本票验证范围。仓库未找到独立文档检查入口。独立脚本检查本次 3 份 Markdown 的 18 条相对链接，全部可解析。
