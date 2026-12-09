# 协会资料 OCR AC-04 强制保存复验

固定基线 `5332fcd19760d4a8056e44461f9b3f0e8c8c69be`。候选提交 `7f2b9697e2fe56f9a4e091d2d1b4ac072b301d04`，工作区 `association-ocr-fix-force-race`。按 dev-tdd 先复现后修复，派工与回执使用 Orca orchestration。

## 保存行为

- 强制结果为 `partial` 或文本 `failed` 时，读取正式键。缺键使用现有 `If-None-Match: *`。旧值为 `failed` 时，使用同一次 GET 返回的 ETag 通过 `If-Match` 原子替换。条件拒绝后重读，发现可用结果即沿用对应 422 错误。读回缺键或另一失败对象时按最新状态重新执行条件写，解析只运行一次。
- 获取对象内容及类型使用同一个 GET 响应。常规 `get` 保持 `body` 与 `contentType` 字段。原有单份、批量非强制保存和复用，以及成功强制重跑覆盖均已验证。
- 变更限于 `documents.py`、`storage.py` 及相邻定向测试。测试使用两个独立服务和客户端，资料查询及交错用的解析结果使用替身。MinIO 使用本机镜像 `sha256:b6bfe7239bfc83fb90d31612d9704d86039dd714f7904b3f1ad68f211e602372`、随机凭据和桶、临时内存卷及随机回环端口。未使用 DSH，未接触生产库或桶。

## 交错复现

基线阶段运行 `run-force-minio.ps1 red`。直接存储探针先证实匹配写成功、过期 ETag 返回 412 `PreconditionFailed`、删除后返回 404 `NoSuchKey`。此前复审的 `force-race-probe.py` 再现四个窗口，缺键组的来源读回与重复处理均报告 `existing_saved_layout_conflict`。最后使用新增回归 `python -X utf8 -u -m unittest -v test_storage.StorageTests.test_cross_instance_force_save_preserves_usable_winner`，五个子用例因正式字节被覆盖而失败，符合 RED 预期。下表记录同一回归用例的候选结果。 [RED 日志](force-red.log) · [GREEN 日志](force-green.log)

| 第一服务读到 | 强制结果 | 第二服务写入 | 基线最终状态 | 候选最终状态 |
| --- | --- | --- | --- | --- |
| 缺键 | 条款 partial | 协会 completed | partial | completed |
| 缺键 | 条款 failed | 协会 completed | failed | completed |
| failed | 条款 partial | 成功强制重跑 | partial | completed |
| failed | 条款 failed | 成功强制重跑 | failed | completed |
| failed | 费率 partial | 成功强制重跑 | partial | completed |

四个条款子用例的胜出和候选最终 SHA-256 均为 `c4b2d5a2a369e6710335b07e041bb11ce8cb5ec5be67ac988da754205934bf3e`。基线被覆盖后的 partial 与 failed 分别为 `a8566e26975bdca127e605fdb518876fda628c39ea23ccfcf7a9569764b72b0c` 和 `33223330a13a3a99486e70ff923b6e20df01b4dbb90d74598c7be27949cfc30c`。费率子用例胜出和候选最终 SHA-256 均为 `d6832cb8dae8ba09f8e0f3df114ca1e4d3abbcf716fcc83fbe358cb6fd0cc518`，基线最终 SHA-256 为 `3435851ac655d6fbb69bb62fb2322940bd74bc38396c0093dbb3a0ba72ee5bb7`。候选缺键组从正式键和独立 layout 读回相同字节，协会证据可读取，重试返回 `reused` 及原键。 [RED 日志](force-red.log) · [GREEN 日志](force-green.log)

## 回归与边界

- `run-force-minio.ps1 green` 执行 `python -X utf8 -u -m unittest -v test_storage test_saved_layouts`，17 项通过，四类留存样本测试单独运行。覆盖普通四个交错、弱结果首写和替换旧失败、并发删除与失败对象变化、GET 与条件写兼容性、HTTP 422 及既有错误原因。随后运行 `ordinary-contract-probe.py`，3 种普通首写状态、逐份与批量复用、成功强制覆盖、弱结果拒绝均通过。 [GREEN 日志](force-green.log)
- `run-force-minio.ps1 full` 执行 `python -X utf8 -u -m unittest -v test_storage.StorageTests.test_association_ocr_retained_inputs_write_and_read_in_isolated_bucket`，215.507 秒，1 项通过。真实条款 3/11 页、费率 1/1 页、说明书 3/8 页及受控现金价值 3/3 页按源页、PDF、页图和 layout 哈希读回。绑定费率通过 saved-layout HTTP GET、正式键和协会来源读回相同字节，SHA-256 为 `c5face6294f82e375ba70a5143abadd3cd6d61bfe73d2f24553b3749f828d468`，重试复用原键。对象清单含 32 个对象，文件 SHA-256 为 `b2a9e8514c4a8aa7df15d558d6c885e11f5110181dcfa91ad9e3ed9cc46a3b9c`。该次进程在最终辅助函数重命名和补充定向测试前启动。 [留存样本日志](force-full.log) · [对象清单](force-minio-objects.json)
- `python -X utf8 -u -m unittest -v test_numeric_pdf_layout test_text_pdf_layout test_numeric_pdf_ocr test_association_ocr_eval test_numeric_agent_eval test_agent_artifacts test_agent_numeric_tables`，38 项通过。历史数值 Agent 真实 PDF/layout 输入目录未配置，跳过 1 项。 [解析回归](force-regression.log)
- `python -X utf8 新开发/scripts/association-ocr-eval.py verify-images --retained-root <留存根>` 核对 14 个页图哈希。仓库无独立文档检查入口，`check-doc-links.py` 验证规格、开发入口、评估 README 和引擎报告的 21 个本地文件链接。候选通过 `git diff --check`。 [页图校验](force-verify-images.log) · [文档检查](force-doc-links.log)
- 验证范围为已留存样本、受控交错及本机 MinIO 镜像，未量化生产竞争频率，未测其他兼容对象存储实现。

## 真实现金价值样本

现有真实协会现金价值原件的 3 个留存页仍返回 `ocr_grid_missing`，覆盖 0/8 页。AC-04 的现金价值产物读回使用受控样本。AC-02 仍缺至少一页可人工辨读并核对格网、数值及坐标的真实协会现金价值样本。 [对象清单](force-minio-objects.json)
