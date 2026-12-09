# 协会 OCR 存储返修验证

基线 `36dde3b95fce4994eed1d4be6a319dc81f8bc74e`。规格为新书接入工作区的 `新开发/docs/1.信息接入与资料获取/协会资料OCR规格.md`。查阅独立报告和 `ocr-review-artifacts.py`、`ocr-review-probe.py` 相关发现，并使用 dev-tdd、orchestration 与 systematic-debugging。此次只处理 S1/S2/S4 和 Standards 的正式键并发。

## 入口、对象与状态

- `DocumentService.parse_association_attachments` 验证来源标识、页顺序、页哈希与 PDF 绑定。正式键为 `layouts/v1/{documentId}/{type}/{sha256}.json`。同一 DocumentService 的协会与普通保存入口持有同一正式键锁。无正式键的留存附件仍按证据键加锁。
- 来源 PDF、原图及独立内容寻址 layout 先持久化。绑定证据记录 `publication_target`，随后以 MinIO 条件创建发布正式对象。成功确认当前正式对象字节后才返回 `saved_layout_key`。旧 `saved_layout_key` 证据字段仍支持验证。
- 清单写失败时，新的正式键保持缺失，回执是 `failed/storage_error`，包含失败对象键；回执不提供正式键或可读清单键。正式键写失败时，已有清单可供同键恢复，但公开协会读回和普通 saved-layout 读回均报告正式对象不存在。清单落盘后的重试使用已绑定的 layout 字节，发布后返回 `saved`，进一步重复返回 `reused`。
- 来源证据可能保留清单写失败前已写入的独立 layout。清单尚未持久化时需要重新解析，OCR 耗时属于 layout JSON，内容哈希可变化。来源、清单及正式对象的键保持稳定。清单成功后 layout 键也保持稳定。
- 绑定协会流程采用条件创建，现有正式对象只有同字节或通过完整的原件／schema／文档版本绑定校验才能被采纳。普通成功强制重解析可继续更新正式对象。普通正文的 partial/failed 重跑保护完整、带警告和已有部分结果，返回现有 HTTP 422；读取仍返回已有字节。两类文档的原有 schema、正式键与 HTTP URL 兼容。
- 独立读回和复用校验 PDF 和每张原图的实存字节，提供 `source_pdf_missing`、`source_pdf_hash_mismatch`、`source_image_missing`、`source_image_hash_mismatch`。既有已发布清单遇到后续正式对象换版时，协会读回与重试返回 `existing_saved_layout_conflict`，防止回执把新版本认作旧快照；原始证据对象保留。传统 HTTP 正式键读回继续返回当前内容。
- 局部覆盖或解析失败只有独立证据或审查 layout 的状态，无新正式键。MinIO 条件创建保护同键创建竞争。共享锁的验证范围为同一 DocumentService 实例，未做跨进程强制覆盖事务。

## 实际执行

Python 使用 `C:/Users/zx/orca/workspaces/保险项目/association-ocr-02/新开发/.runtime/ocr02/backend-env/Scripts/python.exe`。命令从 `新开发/apps/backend-python` 执行，回归 `PYTHONPATH=.;tests`，禁用字节码写入。OCR 使用同一既有 `ocr02/models` 固定权重，真实留存从 `C:/Users/zx/Desktop/保险项目/新开发/.runtime/hermes-tool-demo` 只读取得。

- 协议 RED 和 GREEN 执行 `python -X utf8 -m unittest discover -s tests -p test_saved_layouts.py -v`。固定基线只加入测试，11 项中有 13 个目标失败断言；修复后 11 项全部通过。
- 隔离 MinIO RED 用 `git archive --format=zip --output=storage-baseline.zip 36dde3b95fce4994eed1d4be6a319dc81f8bc74e -- 新开发/apps/backend-python` 导出基线到本票 scratch，将更新的 `test_storage.py` 放入基线测试路径并指向基线的 app 和 tests，执行 `python -X utf8 -m unittest -v test_storage.StorageTests.test_association_ocr_retained_inputs_write_and_read_in_isolated_bucket`。真实 MinIO 对证据清单写入返回错误后，正式对象仍存在，命中目标断言。
- 完整定向回归 `python -X utf8 -m unittest -v test_saved_layouts test_numeric_pdf_layout test_text_pdf_layout test_numeric_pdf_ocr test_association_ocr_eval test_numeric_agent_eval test_agent_artifacts test_agent_numeric_tables`。48 项执行，47 项通过，1 项缺真实归一化输入目录而跳过。
- 隔离 MinIO GREEN 执行 `python -X utf8 -m unittest -v test_storage`。本机用 `docker run --rm -d --pull never --name baoxian-ocr-storage-task-a0d281d49b29 --tmpfs /data -p 127.0.0.1::9000` 加测试身份运行已在本机的 `pgsty/minio:latest server /data`，映射到 `127.0.0.1:60245`。每个测试使用随机 `python-tdd-*` 桶。用 S3 对不存在的隔离桶写入触发故障。业务数据库和已有桶均无修改。
- `git diff HEAD --check`、暂存区和提交差异检查通过。项目未找到独立文档检查脚本，本票无文档改动。解析、评估和项目入口文档更新在本票之外。

日志和证据文件与本报告同目录。`saved-layout-red.log`、`saved-layout-green.log`、`ocr-storage-regression.log`、`ocr-storage-minio-red.log`、`ocr-storage-minio-green.log` 和 `ocr-storage-minio-objects.json`。

## 候选与实际对象证据

候选 `4edf042ba97de8dddc2cc1463178a1637c9be14d`，父提交即固定基线。候选工作树干净。实际 MinIO RED 为 1 项目标失败，耗时 69.010 秒。GREEN 两项通过，耗时 320.084 秒。测试结束后查询确认没有测试桶残留。

隔离桶 `python-tdd-a38e5482f8494098ae533528f35b0234` 的证据清单核对了 32 个对象，包括 30 个协会对象、1 个 PDF 原件和 1 个正式 layout。逐项检查了回执引用的 PDF、独立 layout、正式 layout 和页图的字节 SHA-256。对象证据 JSON 的 SHA-256 为 `8bcdbb28c607365900a25b728139805b69b93a1814a522d79ffbbd25ca01d350`。

| 样本 | Schema | 实际状态 | 覆盖页 |
|---|---|---|---|
| 留存条款 | document-content-v1 | partial，缺页待复核 | 3 / 11 |
| 留存说明书 | document-content-v1 | partial，缺页待复核 | 3 / 8 |
| 留存费率表，文档 401 | mapping-input-v1 | completed_with_warnings，可经现有 HTTP 读回 | 1 / 1 |
| 受控现金价值表 | mapping-input-v1 | completed_with_warnings，可读出格网 | 3 / 3 |
| 留存现金价值表 | 无可用 layout | failed，ocr_grid_missing | 0 / 8，尝试 3 页 |

绑定费率表的 PDF SHA-256 为 `1be68c29480e699e95bf0d0c0023a564280ca467e6d45887066c2b444de63c3f`，正式键为 `layouts/v1/401/rate_table/1be68c29480e699e95bf0d0c0023a564280ca467e6d45887066c2b444de63c3f.json`。正式对象、清单引用的独立 layout 与旧 HTTP 入口返回值的 SHA-256 相同，均为 `3d380decc27bb73712a0364e2c6c9ae449988bb02b08b05063e92cd9ac2cb3f5`。证据清单第一次写失败时留下同来源范围的另一份独立 layout，SHA-256 为 `1a2c415c927de90088bd272623e8bfaf77cfe78dd108ace4fa9e6dc968c1b611`，该次故障没有正式对象。正式键写失败后，同键重试发布了清单绑定的 layout，继续重复提交返回 reused。实际移除或改写费率表 PDF 与页图对象各一次，四项故障在独立读回与复用路径均被区分，恢复后旧 HTTP 返回的 layout 字节保持一致。

留存现金价值表的真实格网、说明书章节与批量业务覆盖仍是单独的质量验收问题。测试只进行了本机隔离容器的对象操作。代码、测试和提交均限定在本票四个文件。
