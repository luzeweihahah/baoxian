# 协会资料 OCR 强制重跑独立复审

固定候选 `7f2b9697e2fe56f9a4e091d2d1b4ac072b301d04`，基线 `5332fcd19760d4a8056e44461f9b3f0e8c8c69be`。基线是候选祖先，代码差异仅涉及 `documents.py`、`storage.py`、`test_saved_layouts.py` 和 `test_storage.py`。以 Coordinator 的「新书接入」工作树现行批准规格、README、PROJECT_STATE 和实施计划为依据。 [批准规格](<C:/Users/zx/orca/workspaces/保险项目/新书接入/新开发/docs/1.信息接入与资料获取/协会资料OCR规格.md>)

## Spec

**AC-04 在已批准的隔离试点范围通过。** 两个独立服务与 MinIO 客户端使用同一随机桶。原独立探针在基线复现四个窗口，缺键两组的协会来源读回及同键重试均进入 `existing_saved_layout_conflict`。用同一套五场景回归对基线与候选实跑，基线五组均覆盖完整结果，候选五组均保留完整结果的原字节并返回既有保护错误。缺键组还确认协会来源和独立 layout 读回一致，重试返回 `reused` 及同一正式键、layout 键和证据键。 [竞争及兼容日志](force-review-contracts.log)

| 首个服务观察 | 强制结果 | 竞争者提交 | 基线最终 | 候选最终 |
| --- | --- | --- | --- | --- |
| 缺键 | 条款 partial | 协会 completed | partial | completed |
| 缺键 | 条款 failed | 协会 completed | failed | completed |
| 旧 failed | 条款 partial | 成功强制重跑 | partial | completed |
| 旧 failed | 条款 failed | 成功强制重跑 | failed | completed |
| 旧 failed | 费率 partial | 成功强制重跑 | partial | completed |

原独立探针另在候选上验证了四个条款窗口。两组观察序列为 `missing → completed` 和 `failed → completed`，均在第二次读后保留完整字节，缺键两组来源读回及同键复用正常。 [独立候选探针日志](force-review-independent-probe.log)

四个候选条款场景的正式对象及胜出 SHA-256 均为 `c4b2d5a2a369e6710335b07e041bb11ce8cb5ec5be67ac988da754205934bf3e`，费率场景为 `d6832cb8dae8ba09f8e0f3df114ca1e4d3abbcf716fcc83fbe358cb6fd0cc518`。 [竞争及兼容日志](force-review-contracts.log)

- 普通非强制的四个竞争场景通过。单份和批量各覆盖普通解析为 `completed` 或 `failed` 时，由协会先发布。单份返回胜出字节，批量报告复用及胜出状态，正式键和来源证据继续可读。
- 原普通首写的 `completed`、`partial`、`failed` 可由单份与批量复用。原独立探针确认三组均只解析一次，显式成功强制重跑可更新正式字节，随后部分或失败强制重跑保留新结果。原有 HTTP 422 和数值无可用格网时停止保存的行为通过回归。已有协会绑定被显式成功强制更新时，旧来源证据按原契约校验正式字节，发生变化会报告冲突。
- 实测匹配 ETag 可写入，过期 ETag 返回 412 `PreconditionFailed`，并发删除返回 404 `NoSuchKey`。按旧失败对象尝试替换遇删除后重新按缺键创建，遇新失败对象后重读并用新 ETag 替换，遇完整对象则拒绝。测试也覆盖缺键首写和直接替换旧失败。各次请求只解析一次。 [竞争及兼容日志](force-review-contracts.log)

## Standards

固定差异无新增阻断发现。弱强制保存按同次 GET 的对象字节和 ETag 判断可否替换，沿用普通路径的原子条件创建。条件不满足后只重查正式键。新的同次 GET 同时提供正文和 Content-Type，现有 `get` 的响应仍为 `body/contentType`。条件请求封装在 MinIO 适配器，项目固定 SDK 为 `minio==7.2.20`。隔离 MinIO 验证了读写以及条件失败的映射。异常仍通过现有存储错误路径转换。 [保存分支](<C:/Users/zx/orca/workspaces/保险项目/association-ocr-review-force/新开发/apps/backend-python/baoxian_api/documents.py:166>) · [MinIO 适配器](<C:/Users/zx/orca/workspaces/保险项目/association-ocr-review-force/新开发/apps/backend-python/baoxian_api/storage.py:26>)

上轮 README 和项目状态中的 OCR 入口描述问题可关闭。Coordinator 实际 README 已描述扫描及混合页的 OCR 尝试、失败诊断、来源读回和部分或失败重跑保护。项目状态已说明扫描数值页分流及 AC-02 缺口，其强制竞态派工状态等本轮验收回填。仓库无独立文档检查入口，本次对规格、实施计划、现行开发入口、项目状态 OCR 段落、评估 README 和引擎文档核对 36 个本地链接，记录实读文件 SHA，固定提交差异通过 `git diff --check`。 [文档检查](force-review-docs.log)

## 运行与范围

- 三轮使用固定 MinIO 镜像 `sha256:b6bfe7239bfc83fb90d31612d9704d86039dd714f7904b3f1ad68f211e602372` 和随机回环端口、随机凭据和桶、临时内存卷。Docker Desktop 初始未运行，为复审启动。竞争探针以替身给出资料行及可区分布局，MinIO 条件操作实际执行。OCR 使用留存页图和固定 RapidOCR CPU 权重。未连接业务库或生产桶，未改在途归一化，未使用 DSH。 [复跑脚本](run-force-review.ps1) · [模型哈希](force-review-models.log)
- 候选 `test_storage test_saved_layouts` 17 通过，留存读回单独执行。解析、OCR、评估及相邻契约回归 38 通过，历史数值 Agent 真实 PDF/layout 双目录缺失跳过 1 项。14 个固定页图哈希通过。沿用前轮 AC-05 引擎测量与人工真值，本轮重新核对输入并跑评估回归。 [定向日志](force-review-contracts.log) · [解析回归](force-review-parser.log) · [页图校验](force-review-inputs.log)

## 四类留存读回及边界

独立留存测试耗时 193.960 秒，1 项通过。对象清单记录实际 MinIO GET 返回的 32 个对象，包含 14 个页图、5 个 PDF 和 13 个 JSON。19 个页图及 PDF 对象的键、类型、大小及 SHA-256，与原复审和实施两份留存对象清单一致。四组页证据逐字段一致。layout JSON 含 OCR 计时，本次哈希对应本次读回字节。三个隔离容器均已停止并确认移除。 [留存日志](force-review-retained.log) · [对象清单](force-review-objects.json) · [独立哈希交叉检查](force-review-object-check.log)

| 输入 | 可用页 / 源页 | 状态 | 本次 layout SHA-256 |
| --- | --- | --- | --- |
| 真实协会条款 | 3/11 | partial，缺页待复核 | `00a00791745f5192b39233015aa4081ef640bbe209de97f6ba9fad6baf7cb017` |
| 真实协会费率 | 1/1 | completed_with_warnings | `c3fe083322f782bbb50e4fa5c55828a717dc4cf6059333d952a48cbae490109d` |
| 真实协会说明书 | 3/8 | partial，缺页待复核 | `4c83ac14b118d9179955400258e52d25246157e10e15ef19ffb29002701d2828` |
| 受控现金价值及续表 | 3/3 | completed_with_warnings | `012694aa2e4f629b22d3bd19980162358313b575b42b390b43d549eb7c851675` |

带文档 ID 的费率 layout 经带鉴权的 saved-layout GET、正式键及协会来源读回核对。独立 layout 和正式键读回字节 SHA-256 相同，重复处理返回 `reused`、原正式键、原 layout 键和原证据键。对象清单文件 SHA-256 为 `590eb6f509417e3b0e7c2f88f6ac892ed24c47216524a5a9303c7429cbc1decc`。 [哈希和正式键](force-review-object-check.log)

**AC-03 故障专项通过。** 缺页、无可用格网、缺模型及写入错误可区分，记录实际处理和缺失页。用隔离服务实际拒绝证据写和正式对象写，确认失败期间无可读正式 layout，随后同键恢复。来源验签覆盖 PDF 或页图缺失、哈希不符，以及文档绑定与页图内容不符。缺模型未覆盖正式成果，真实协会现金价值失败仅保留来源及复核证据。 [留存日志](force-review-retained.log) · [故障回执](force-review-objects.json)

**当前遗留项。** AC-02 仍缺至少一页可人工辨读的真实协会现金价值页，以核对格网、金额和坐标。已有真实原件的三张留存页均为 `ocr_grid_missing`，业务覆盖 0/8。受控现金价值及续表用于 AC-04 交付验证。生产并发频率及其他 S3 兼容服务不在本轮实测范围。最终验收仍待 AC-02。 [留存日志](force-review-retained.log)
