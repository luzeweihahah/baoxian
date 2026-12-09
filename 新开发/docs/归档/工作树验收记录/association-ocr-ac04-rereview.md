# 协会资料 OCR AC-04 独立复审

候选 `5332fcd19760d4a8056e44461f9b3f0e8c8c69be`，基线 `8583a6f832b10cf933666efab58c360ef1c2edc6`。基线是候选祖先。差异只涉及 `documents.py`、`test_saved_layouts.py` 和 `test_storage.py`。按 Coordinator 工作区现行《协会资料OCR规格》复审，尤其是「错误或部分重跑不得覆盖已有可用成果」。 [批准规格](<C:/Users/zx/orca/workspaces/保险项目/新书接入/新开发/docs/1.信息接入与资料获取/协会资料OCR规格.md>)

## Spec

**普通非强制竞争修复通过。AC-04 的覆盖规则仍需保留多实例强制重跑缺口。** 同桶两个独立服务与 MinIO 客户端，普通请求先判空、协会随后发布、普通最后提交。单份和批量各测试 `completed`、`failed`，基线四个断言失败，候选四个通过。候选单份返回协会胜出字节，批量返回 `reused / completed_with_warnings`。正式对象、独立 layout 与来源读回一致，协会重试复用相同键。测试同时校验一次解析、真实 MinIO 条件写单胜者。 [MinIO 日志](review-minio.log)

隔离桶补充测试在两个服务之间确认普通首写的三种状态 `completed / partial / failed` 可由单份按字节复用及批量按状态复用，三种情况均只调用一次普通解析。显式成功强制重跑替换正式字节。已观察到完整正式结果时，部分或失败强制重跑抛出 `TextLayoutError`，正式字节保留。另有 HTTP 回归核对 422，并覆盖完整、带警告和已有部分结果的保护。对已绑定的协会结果，明确成功的普通强制重跑依现有契约可更新正式键，旧来源证据遇到不同正式字节时报告冲突。 [MinIO 契约日志](review-minio-contracts.log) · [定向回归](review-unit-with-models.log)

四类隔离桶读回使用真实条款 3/11、真实费率 1/1、真实说明书 3/8 及受控现金价值 3/3。绑定费率经原 saved-layout HTTP GET 返回与正式键和来源绑定相同的字节，SHA-256 为 `8dba5a17151f53c589458041beb47917b5239b37e36fa2977f0c21a35051590e`。校验来源页序、PDF 与页图哈希、layout 哈希、同键复用，并复跑证据及正式键写失败后的恢复、来源 PDF/页图缺失和哈希失配。AC-02 仍缺可人工辨读的真实协会现金价值页，当前三个真实尝试页返回 `ocr_grid_missing`，覆盖 0/8。AC-01 跑了受影响的原生和接口回归，AC-03 的相邻失效路径随读回回归验证。AC-05 本轮复验了固定页图哈希和相关评估单测，OCR 引擎选型和人工真值沿用上轮证据。 [MinIO 日志](review-minio.log) · [固定页图校验](review-verify-images.log)

## Standards

**P2 · 两实例间失败或部分强制写可覆盖刚保存的完整结果，基线与候选均可复现。** `DocumentService` 的正式键锁仅在实例内共享。强制分支在解析后查询是否存在与读取状态，然后另行无条件写入。测试精准暂停在读取 MinIO 的 `exists=False` 之后，或拿到原 `failed` 字节之后。另一实例提交完整结果并读回，再恢复先前调用。两条窗口各复现 `partial` 和 `failed`。 [保存逻辑](<C:/Users/zx/orca/workspaces/保险项目/association-ocr-review-ac04/新开发/apps/backend-python/baoxian_api/documents.py:185>) · [基线保存逻辑](<C:/Users/zx/orca/workspaces/保险项目/association-ocr-rereview/新开发/apps/backend-python/baoxian_api/documents.py:182>) · [服务锁](<C:/Users/zx/orca/workspaces/保险项目/association-ocr-review-ac04/新开发/apps/backend-python/baoxian_api/documents.py:156>)

| 暂停点 | 第二实例提交 | 恢复后的正式结果 | 来源影响 |
| --- | --- | --- | --- |
| 正式键缺失 | 协会发布并成功读回 `completed` | 原调用正常返回 `partial` 或 `failed` 字节，正式对象被覆盖 | 独立 layout 字节仍在，来源读回报 `existing_saved_layout_conflict`，同键重试返回 `failed / existing_saved_layout_conflict` |
| 已读旧 `failed` | 显式成功强制重跑写入 `completed` | 原调用正常返回 `partial` 或 `failed` 字节，正式对象被覆盖 | 普通保存路径的完整结果被覆盖，无协会绑定用于这一组 |

两个版本的完整结果 SHA-256 均为 `063c26a8dd5ded1ab2dd6d17c0a7efef551ea431743d34c9c5346b89de170389`，最终部分与失败分别为 `2910cf44f3d9a3a0426601f3978867bb501b9e3083fbbfcd12e153e988338e2e` 和 `d68c401e28b08ab0b06b4b8b29aff227eae3e35de7eac630d2b6bcdfe047a892`。公开 POST 将服务正常返回的字节作为 JSON 响应，GET 同样返回正式键字节。实际探针使用两个服务实例和两个真实客户端，未量化生产流量中的发生频率。数值 `failed` 在写入前抛出错误，数值 `partial` 共享弱结果的检查和写入分支，本次竞争样本是条款。建议在存储层为弱强制结果使用缺键条件创建，或比较所读取失败版本的对象标识后替换。条件不符时按最新状态处理，保留显式成功强制覆盖语义，并将四个受控交错加入回归。 [入口](<C:/Users/zx/orca/workspaces/保险项目/association-ocr-review-ac04/新开发/apps/backend-python/baoxian_api/app.py:363>) · [交错脚本](force-race-probe.py) · [两版本对象证据](review-minio.log)

上轮已登记的入口文档范围问题继续开放，README 仍称数值 OCR 不支持，项目状态仍写原生 PDF。普通条件写复用仓库现有 MinIO 方法及正式键，批量从实存对象推导状态。固定差异中未发现新增 Standards 违规、业务库迁移、回填或解析器及归一化改动。 [入口 README](<C:/Users/zx/orca/workspaces/保险项目/association-ocr-review-ac04/新开发/README.md:27>) · [项目状态](<C:/Users/zx/orca/workspaces/保险项目/association-ocr-review-ac04/PROJECT_STATE.md:55>)

## 实际命令和证据

- `git rev-parse HEAD`、`git merge-base --is-ancestor <baseline> <candidate>`、`git diff --stat <baseline> <candidate>`、`git diff --check <baseline> <candidate>`、`git status --short`。工作区源代码无修改，未使用 DSH。
- `& (Join-Path $env:ORCA_CHAT_SCRATCH_DIR 'run-review-minio.ps1')` 和同脚本 `-ContractsOnly`。使用现有本机镜像 SHA-256 `b6bfe7239bfc83fb90d31612d9704d86039dd714f7904b3f1ad68f211e602372`，Docker 参数为 `--rm --pull never --tmpfs /data -p 127.0.0.1::9000`，随机桶、端口和临时凭据。基线与候选分别从已核验 SHA 的现有工作区导入。探针用替身提供资料行与可区分的布局状态，留存 OCR 用固定 RapidOCR CPU 模型与真实 MinIO 服务。未连接正式库或桶。 [运行脚本](run-review-minio.ps1)
- 实际 Python 来自 `../association-ocr-02/新开发/.runtime/ocr02/backend-env/Scripts/python.exe`。运行 `python -X utf8 -u -m unittest -v test_storage.StorageTests.test_cross_instance_nonforce_save_reuses_association_winner`（基线代码与候选测试）、两版本 `python -X utf8 -u force-race-probe.py`，以及候选 `python -X utf8 -u -m unittest -v test_storage` 和 `python -X utf8 -u ordinary-contract-probe.py`。日志保留实际退出码。 [MinIO 实跑](review-minio.log) · [首写与复用](review-minio-contracts.log)
- 候选 `test_storage` 用时 222.427 秒，3/3 通过。留存读回桶为 `python-tdd-0f1747d4fc504e1888c88625191518cc`，包含 32 个对象，对象清单 SHA-256 为 `aaf95ab4dc531cd4718034052a2ce1e7f93e1332a8c2430776d58885da93c9fc`。隔离容器分别绑定 `127.0.0.1:58677` 和 `127.0.0.1:55173`，完成后执行 `docker stop`，再用 `docker ps -a --filter name=…` 核对两容器已移除。 [对象清单](review-minio-objects.json)
- `python -X utf8 -u -m unittest -v test_numeric_pdf_layout test_text_pdf_layout test_numeric_pdf_ocr test_saved_layouts test_association_ocr_eval test_numeric_agent_eval test_agent_artifacts test_agent_numeric_tables`。配置固定模型运行 51 项，50 通过，历史数值 Agent 真实 PDF/layout 目录未配置而跳过 1 项。 [回归日志](review-unit-with-models.log)
- `python -X utf8 新开发/scripts/association-ocr-eval.py verify-images --retained-root <留存根>`，复核 14 个固定页图哈希。用原复审的 `rereview-doc-links.py` 核对规格、新开发 README、评估 README 和引擎说明，21/21 链接有效，仓库未配置独立文档检查命令。 [页图校验](review-verify-images.log) · [文档链接](review-doc-links.log)
