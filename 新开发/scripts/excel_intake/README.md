# Excel 对应产品的隔离解析与复验

本批次仅处理已确认同版的公开附件。目录以 `新开发/` 为基准，固定工作簿目录为桌面“要计算产品20250509”。原有 `.runtime/cash-pdf-excel-audit-20261210` 保存了 58 个工作簿的摘要、同版判定、协会详情页、初始现金价值原件及 Excel 列映射。报告和解析结果在 `verified-materials/excel-batch-20261212/`。不得将此目录作为生产发布指针。

## 查阅

- index.html 可搜索名称、编号和原始工作簿名。产品行展开可访问原件、条款章节、表格定位、OCR、工作簿对账及核验结果。
- audit.json 是逐产品结果索引。products.json 固定协会记录、四个公开附件地址及来源。workbooks.json 固定输入文件和排除状态。checksums.json 覆盖其余存档文件。
- products 下各目录按旧对账的产品编号或协会 UUID 区分，不能据此推断已获得正式产品 ID。cash、rate、terms、brochure 分别指现金价值表、费率表、条款和产品说明书。parse.json 中的 local_document_id 仅供本批标识。原始 layout.json.gz 保留首轮结果。
- 数字复核先使用逐字形坐标。遇到紧排跨界，复用原 PDF 的文字对象作为完整读值单元。最终采用的回执见 audit.json 的 grid_file。原有字形差异记录仍保留。#545 的单行续表由原 PDF 上下横边恢复范围，金额格网不变。#531 表头“投保年龄”末字越过年龄 0 的左界，结合标题、显示位置、连续轴和原页放大核对。
- 说明书的原生终版为 brochure.v3.merged.json。v3 的独立基准和原基准分别保留。新增规则识别全宽表内标题、起领年龄、已达年龄和相邻的保险期间与缴费期间，另用矢量边界处理影线切碎的表。早期回执保留用于复盘。6 份图片表不适用原生 v3，初跑的原生途径报错另存。采用 brochure.visual.merged.json 与视觉核对回执。visual-reference.json 来自逐页目视记录，不能拿它重新声称另一人员的独立盲测。
- 条款正文验证对比每页可读字符频次、章节范围、引用闭合性。terms.anchors.json 将独立编号和同一基线上的右侧标题通过 PDFium 原文字核对，保存坐标、块 ID 和标题起始文字。补充索引不改动原文。rate.axes.json 保留费率标题、分层表头、同页上下文及续表证据，未签署计价和公式审核。

## 复跑方式

在 `新开发/` 下用项目环境运行。重新生成时请使用新的输出子目录，保留原 pin 和视觉证据。已存结果可以直接核验。运行前检查磁盘容量，避免两个进程同时处理同一产品的同类资料。

```powershell
$python = '.venv-python/Scripts/python.exe'
$reader = "$env:USERPROFILE/.cache/codex-runtimes/codex-primary-runtime/dependencies/python/python.exe"
$dir = 'scripts/excel_intake'
& $python -B -X utf8 "$dir/collect.py"
& $python -B -X utf8 "$dir/brochures.py" freeze
& $python -B -X utf8 "$dir/brochures.py" freeze3
& $python -B -X utf8 "$dir/parse_batch.py" rate,brochure,terms,cash
& $python -B -X utf8 "$dir/check_terms.py"
& $python -B -X utf8 "$dir/axes.py"
& $python -B -X utf8 "$dir/verify_grid.py" rate,cash
& $python -B -X utf8 "$dir/verify_grid.py" rate,cash --objects
& $python -B -X utf8 "$dir/annotate.py"
& $python -B -X utf8 "$dir/brochures.py" v2
& $python -B -X utf8 "$dir/picture.py"
# 图片需先完成原页独立目视记录，保留原 visual-reference.json
& $python -B -X utf8 "$dir/image_review.py"
& $python -B -X utf8 "$dir/vector_candidate.py"
& $python -B -X utf8 "$dir/brochures.py" v3
& $reader -B -X utf8 "$dir/reconcile.py"
& $python -B -X utf8 "$dir/verify.py"
& $python -B -X utf8 "$dir/basis.py"
& $python -B -X utf8 "$dir/regression.py"
& $python -B -X utf8 "$dir/negative_controls.py"
& $python -B -X utf8 "$dir/report.py"
```

首次全量运行读取 9 份同摘要的已解析现价格网，reuse.py 记录源路径和 JSON 校验值。其余 187 份本批解析。复验只需执行 verify.py、regression.py、negative_controls.py 和 report.py。reconcile.py 使用 3.12 工作簿读取环境及原评测的 compare_cash.py 中各工作簿的列配置和通用表型读取函数。Excel 映射仅用于评测。按产品重跑可在命令末尾给出独立目录编号。不得从 Excel 把缺值填回 PDF。

## 口径

按工作簿、工作表和金额部分留存全部比较，汇总按同一产品、工作表、部分及相同参考键值摘要去重。严格按十进制比较，不使用近似容差，不连接内部空格数字。零、空白和无键分别保留。当前 15 款计价依据未完全核实，basis-evidence.json 只保存辅助线索。未绑定工作簿不计入分母。本批结果不代表已生成可供上线的正式数值 v2、合同公式和利益演示计划。
