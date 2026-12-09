# OCR AC-04 跨实例保存修复

> 状态：候选验证记录

- 固定基线 `8583a6f832b10cf933666efab58c360ef1c2edc6`
- 候选提交 `5332fcd19760d4a8056e44461f9b3f0e8c8c69be`
- 改动范围为 `baoxian_api/documents.py`、`tests/test_saved_layouts.py`、`tests/test_storage.py`。普通首次发布通过现有 MinIO `put_if_absent` 提交，条件写未成功时读回正式键，按实际字节返回或总结状态。已有对象直接复用。显式成功强制解析继续具有覆盖权，文本失败或部分结果继续保留已有可用 layout。数值 OCR 无可用表格时继续返回解析失败。

## 基线 RED

用基线生产代码和新增测试运行：

```text
python -X utf8 -u -m unittest -v test_storage.StorageTests.test_cross_instance_nonforce_save_reuses_association_winner
```

隔离 MinIO 中两个 `DocumentService` 实例分别使用独立 MinIO 客户端，连接同一测试桶。普通请求已判空并在读取原件前暂停，随后协会入口提交正式键，最后恢复普通请求。普通候选为 `completed`、`failed` 各跑单文档和批量两个入口，共四项断言失败。单文档返回普通候选字节，批量返回 `saved` 及普通候选状态，预期为协会胜出的字节或 `reused / completed_with_warnings`。容器已清理。见 [red-minio.log](red-minio.log)。

## 候选 GREEN 和 MinIO 实跑

```text
python -X utf8 -u -m unittest -v test_storage
```

候选的 3 项测试在 232.021 秒内全部通过。RED 的四个子场景在候选均通过，普通单文档返回正式胜出字节，批量返回 `reused / completed_with_warnings`。正式键与协会独立 layout 字节一致，协会证据读回成功，同键复用无须再次解析。MinIO 存储的内容类型和并发条件写单胜者检查也通过。见 [green-minio.log](green-minio.log)。

真实 OCR 回归覆盖条款 3/11、费率 1/1、说明书 3/8，可辨读受控现金价值 3/3；真实现金价值的 3 个尝试页返回 `ocr_grid_missing`，无可用 layout。正式 layout、证据绑定对象与 HTTP GET 字节一致，SHA-256 为 `d05409c27229937fd23d433346be25ec1d5740f6315871830db79f26e2e7ffe0`。测试验证清单及正式键写失败后的恢复、同键复用、PDF 或页图缺失及哈希失配。对象清单包含 32 个临时对象，报告 SHA-256 为 `b331c8455fed2bfa9a7f49297835f999a2c8a16fd2b8f292fd9ec16b1c451a7a`。见 [green-minio-objects.json](green-minio-objects.json)。

留存回归使用环回端点 `127.0.0.1:58789`，随机测试桶 `python-tdd-cf79eddd6e4a49e092b59216bd9ac137`。测试清理随机桶，运行脚本已停止并自动移除隔离容器。见 [run-isolated-ocr.ps1](run-isolated-ocr.ps1)。

## 其他回归

```text
python -X utf8 -u -m unittest -v test_numeric_pdf_layout test_text_pdf_layout test_numeric_pdf_ocr test_saved_layouts test_association_ocr_eval test_numeric_agent_eval test_agent_artifacts test_agent_numeric_tables
```

运行 51 项，50 项通过，1 项因未设置数值 Agent 真实 PDF 和 layout 根目录而跳过。覆盖普通首写和已有结果复用、协会绑定普通先写的可用 layout、批量复用已保存的失败/部分文本结果、显式成功强制覆盖、强制失败和部分解析保护、数值 OCR 失败不保存或替换、协会来源校验和同键复用。见 [green-unit.log](green-unit.log)。

现有复审脚本核对四份相关文档的 18 个相对链接，全部有效。项目未配置独立文档检查命令。OCR 评估脚本核对 14 个固定页图的 SHA-256，全部一致，见 [doc-links.log](doc-links.log) 与 [verify-images.log](verify-images.log)。`git diff --check` 通过。

## 验证边界

竞态使用 MinIO 实际条件写，测试用替身返回可区分的解析结果，并以两个服务实例模拟共享存储部署。实际 OCR 回归使用固定 RapidOCR CPU 权重与已留存页图。显式成功强制覆盖后，先前协会证据的正式对象一致性读回仍按已有语义报告冲突。业务库、生产桶、归一化与项目入口文档在此候选范围之外。未部署或验证独立 API 进程及生产流量，未运行依赖业务栈的后端全套测试。真实现金价值样本可辨读数值不足仍是独立验收缺项。
