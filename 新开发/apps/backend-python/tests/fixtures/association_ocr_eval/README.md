# 协会资料 OCR 离线评估

> 状态：现行，OCR-01 的 AC-05 样本及交换契约

## 样本与拆分

[固定清单](manifest.json)登记 10 张太平协会留存页图和 4 张受控页图。每项绑定原图字节 SHA-256、像素大小、原页号和分组。协会附件另登记 `termsno`、附件标识和原始页数。三个附件合计 18 张未留存页在来源层单列。评估只调度清单中的 14 张已留存或受控页，候选漏交这些页时计入 `missing_record`。

| 组 | 开发 | 留出 |
| --- | --- | --- |
| 受控 | 枚举费率整份（1 页） | 现金价值续表整份（3 页） |
| 留存 | 太平条款和说明书的第 1–2 页（4 页） | 条款和说明书的第 3 页、费率整份及现金价值留存 1–3 页（6 页） |

留存正文的 6 个区域及费率页 34 个数字、6 个空格来自对原图及像素放大裁片的人工转录。费率的结构为并排男、女两表，表格数、行列、表头、合并、单位及无续表按原图核对。现金价值 3 页在原始分辨率下数字过密，放大仍无法可靠辨读，清单逐页注明未覆盖项，三页仍计运行状态和有记录的性能。正文 CER 只覆盖已转录区域，目录页仅核对标题。留存部分集中于一个产品，留出是文档或页段级复核。

受控渲染复用[枚举原件及布局](../numeric_agent_eval/enumerated-rate.layout.json)和[续表原件及布局](../numeric_agent_eval/continuation.layout.json)。现金价值第 3 页的区分来自受控 PDF 的可见原格，一格为 `424`，下一行对应格为空。受控 PNG 按 144 DPI、RGB、无 alpha 生成并固定字节；图、源 PDF、布局分别绑定哈希。

## 运行

以下命令从仓库根目录执行。评分及哈希校验使用 Python 3.11+ 标准库；只有重新栅格化需要清单指定的 PyMuPDF 版本。

```powershell
$fixture = '新开发/apps/backend-python/tests/fixtures/association_ocr_eval'
$source = 'C:/Users/zx/Desktop/保险项目/新开发/.runtime/hermes-tool-demo'
python -X utf8 新开发/scripts/association-ocr-eval.py verify-images --retained-root $source
python -X utf8 新开发/scripts/association-ocr-eval.py render-controlled --output-dir 新开发/.runtime/ocr-eval-rendered
python -X utf8 新开发/scripts/association-ocr-eval.py score --split all --run "$fixture/controlled-replay.json" --run "$fixture/engine-replay.json" --out 新开发/.runtime/ocr-eval-rendered/report.json
python -X utf8 -m unittest discover -s 新开发/apps/backend-python/tests -p test_association_ocr_eval.py -v
python -X utf8 -m unittest discover -s 新开发/apps/backend-python/tests -p test_numeric_agent_eval.py -v
```

`score` 默认使用 `holdout`，可显式选 `development` 或 `all`。省略 `--out` 时写标准输出。JSON 契约或哈希错误时退出 2；报告内可以包含识别失败，成功写出报告时退出 0。[受控端到端回放](controlled-replay.json)和[受控引擎回放](engine-replay.json)是合成记录。完整报告由上述命令重放，[报告摘要示例](example-summary.json)保留两个 track 的实际回放汇总。真值以固定清单为准。

## JSON 交换契约

输入为 `association-ocr-manifest-v1` 与一份或多份落盘的 `association-ocr-run-v1`。清单的正文窗口、格地址及结构项供评分使用。生成候选时只使用固定样本与引擎或解析器实际输出，正文、格坐标、行列和续表引用均按候选自身结果投影。比较引擎时复用同一清单字节、原图、拆分、硬件与冷/热口径，分别保存每次跑的逐页结果，然后用重复的 `--run` 在同一份报告里评分。

- 运行根对象包含 `schema`、唯一 `run_id`、`kind`（`measurement` 或 `replay`）、`track`（`engine` 或 `end_to_end`）、`manifest_sha256`（清单文件字节的 SHA-256）、`engine` 和 `pages`。引擎对象含 `name`、`version`、`model`、`device`（可为 null）与 `weights`（模型文件标签到小写 SHA-256 的映射，无权重信息时为空对象）。
- 每页含 `page_id`、`image_sha256`、`status`。可选 `phase` 为 `cold` 或 `warm`，`elapsed_ms` 为实际运行该页毫秒数，`peak_rss_bytes` 为同一测量口径的进程峰值常驻字节数，`review_required` 为页级布尔值。首个包含惰性初始化的 OCR 调用记为冷启动。状态为 `ok` 或 `partial` 时提供 `result`。除 `ok` 外均提供非空 `error`。端到端数值页有 OCR 检测记录而无可用格网时记为 `business_failed`。其他失败状态为 `error`、`engine_unavailable`、`unreadable`、`missing_input`。页 ID 重复、未知或哈希不一致会拒绝该运行。
- 端到端实测记录 `ocr_status` 和 `ocr_box_count`。检测框状态为 `boxes_detected`、`no_boxes`、`engine_failed` 或 `not_run`，正数框计数来自引擎的初次检测。报告分别汇总页级产物状态和 OCR 检测状态。离线测量生成的逐份 layout 保存原始识别框、坐标和置信度。
- 坐标为原始 PNG 像素，左上原点，`bbox` 为 `[x0,y0,x1,y1]`，终边界排除。缩放、旋转或裁片识别后须换算回原图坐标。
- `engine` 的 `result` 只含 `text_blocks`。每条为 `{text,bbox}`，可附 `confidence`（0–1）和 `review_required`。将多边形取轴对齐外接框，按预计阅读顺序记录。文字窗口保留候选顺序；原始框中心落在数值格区域时，以该检测的整段原文核对数值。
- `end_to_end` 的 `result` 含 `text_blocks`、`tables`、`cells`。正文为产物实际顺序和坐标。表含 `table_id`（页内唯一）、`bbox`、`rows`、`columns`、`header_rows`（0 起）、`headers`（与表头行对应的二维原文）、`merges`（按行列排序的 `[row,column,row_span,column_span]` 列表）、`continuation_of`（`null` 或 `[page_id,table_id]`），若产物明确提供单位可附 `unit`。格含 `table_id`、从 0 起的 `row`、`column`、`bbox`、`raw`（原值文本，可为空串）及可选 `review_required`。表通过候选表框中心与金标区域一对一匹配；格须同时匹配像素区域、物理表及行列。合并覆盖位置和未观察格可以省略。

## 评分与分母

输出 `association-ocr-report-v1`，包括绑定清单的哈希、来源页覆盖、所用拆分、各运行的引擎及模型信息、总计、按样本组总计与逐页状态、耗时、差异和未覆盖记录。

- 正文 CER 为字符编辑距离之和除以金标字符总数。只消除空白和 Unicode NFKC 的表现差异，保留标点。区域按框中心投影，同一区域按记录顺序拼接。缺页、失败使用空候选。
- 数值覆盖率为有非空观测的金标数值格数除以全部金标数值格数。精确率按已命中格计算，同时报告全部金标上的精确值比例和含多报分母的精确率。按十进制比较，保留正负号及小数语义，接受表意相同的千分位和末尾零。错列、漏格、同格重复、作用域内额外数字、错误小数点、单位混入和负号均可定位或扣计。空格、占位横线与数值零分别评分；对原始 OCR，`ok` 页的空格无检测即为正确。
- 结构按可判定的存在、行列、合并、表头、续表及可选单位逐项计分。完整表集内多报表加入结构分母。原始 OCR 只提供文字与位置，结构保留相同分母并标为 `supported: false`。端到端表将续表目标解析为实际候选表 ID 后核对。
- 报告保留缺交、显式缺输入、不可读、引擎不可用、部分成功、业务产物失败和执行失败。页面失败时，可评分金标仍计入分母。零分母输出 `null`。冷/热耗时分别汇报样本数、中位数和 nearest-rank p95，纳入已计时的 `ok`、`partial` 和 `business_failed` 页。峰值内存取已报告样本最大值。复核布尔值由产物提供，报告页级覆盖情况和格级标记比例。

OCR-01 实测 14 个图哈希、4 个可复现栅格、2 条回放轨道、4 项 OCR 回归。现有数值评估回归通过 5 项，原件绑定依赖的历史目录未配置，1 项跳过。仓库未配置文档检查入口，本文件相对链接另行检查。实际 RapidOCR/PaddleOCR 计时与模型对照见 [OCR-02 引擎实测](engine-measurement.md)。

## OCR-04 存储验收

调用 `DocumentService.parse_association_attachments(attachments)`，每项使用 [RetainedAttachment](../../../baoxian_api/association_layouts.py)，传入 `termsno`、附件标识、文档类型、原始页数以及严格按原页号升序排列的图像字节与 SHA-256。对于已授权的文档 ID，同时传入登记的 PDF SHA-256。服务读取登记的 PDF，校验哈希、页序和全页图像像素。独立附件可传入 `pdf_storage_key` 和 `pdf_sha256` 绑定已留存的图片 PDF，也可由页图无损组装 PDF。

回执逐份报告状态、尝试解析的原页、可用页、缺页、复核原因和成功写入的对象键。用 `get_association_layout(evidence_key)` 读取证据和校验过字节哈希的 layout。证据含原始页图键、哈希和像素尺寸，以及 layout 原页号和左上原点的 PDF 尺寸。完整且已绑定的结果还沿用 `GET /api/documents/{id}/saved-layout`。来源的页集或哈希变化形成另一版本。完整的来源与所有留存页可读的缺页样本都可以重用同一回执。OCR 失败的页可在重试时重新识别，既有对象通过 MinIO 条件创建保留。缺页或解析失败只提交协会复核证据，不发布到文档 saved-layout 键。

从仓库根目录运行。启动独立 MinIO，设置其 `MINIO_ENDPOINT`、`MINIO_PORT`、`MINIO_USE_SSL`、`MINIO_ACCESS_KEY` 和 `MINIO_SECRET_KEY`，并按 [OCR-02](engine-measurement.md) 准备 Python 环境及 `BAOXIAN_OCR_MODEL_DIR`。

```powershell
$env:PYTHONPATH = '新开发/apps/backend-python;新开发/apps/backend-python/tests'
$env:ASSOCIATION_OCR_RETAINED_ROOT = 'C:/Users/zx/Desktop/保险项目/新开发/.runtime/hermes-tool-demo'
New-Item -ItemType Directory -Force '新开发/.runtime/ocr04' | Out-Null
$env:ASSOCIATION_OCR_STORAGE_REPORT = '新开发/.runtime/ocr04/minio-evidence.json'
& $rapidPy -X utf8 -m unittest -v test_saved_layouts test_storage
```

测试用随机桶，保存并读回条款、费率、说明书和受控现金价值表。太平现金价值表的三张留存页用来验证识别失败的记录。报告保留 MinIO 端点、桶、对象键、字节 SHA-256、输入页覆盖、拒绝写入和重试回执，测试结束后清理随机桶。
