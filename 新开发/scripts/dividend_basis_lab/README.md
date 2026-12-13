# 年度红利交费基准实验

> 状态：已完成离线 Excel 验证，未发布。2026-12-13。

[研究报告](../../docs/0.项目整体/不同交费期红利基准实验-20261213.md) · [离线交费期对照](../../.runtime/dividend-basis-lab/16款年度红利基准对照.html) · [逐格明细](../../.runtime/dividend-basis-lab/16款Excel重算与误差明细.zip)

## 使用

打开本地 HTML 即可选产品、性别、年龄、保险期间或年金起领年龄，输入趸交或每期年交保费。各列并排显示适用交费年数，点年度查看每万元基准和工作簿坐标。页面只依赖已提取的本地数据，不读生产数据库或端口。

脚本均在 `新开发/` 下运行。依赖 Windows 上的 PowerShell 7、Microsoft Excel、项目的 jsdom、bundled Python 下的 openpyxl 和已有 `.runtime/dividend-study-1212/libs` 中的 python-calamine。原工作簿来自既有 49 款 Excel 对应资料清单。只读实验不执行宏、事件或外链更新，务必保留原文件及既有回执。

## 证据与复用

`.runtime/dividend-basis-lab/` 是本次实验专用目录。`cases.json` 记录 17 本工作簿及输入，`*.series.json.gz` 按条件保存每万元金额和原格位置，`*.actual.json` 为原公式回执，`*.bounded.json` 为限制空白搜索行后的回执。原始 10 款的 `report.json`、`comparison.csv.gz` 与 `leave-pay-out.csv.gz` 保留不动。本次完整结果读取 `verified.json` 和 `verified.csv.gz`，不能把历史暂停记录当成当前状态。

- `inputs.py` 根据工作簿页签及表头选择列和输入位置。只使用已绑定工作簿，并与固定版同产品费率组合取交集。仅用于已核对的工作簿模板。
- `extract.py` 读取每期基准与来源。原始时间点与演示有效年域分开。单元格无依据时不能补成零。
- `release_compare.py` 离线使用本批试算输入回放 release-12 年度红利列。优化后的 release-14 相关模块和登记未变。此结果只用于比较。
- `recalculate.ps1` 在专用进程重算并逐例原子保存。首次工作簿范围和预期值已固定，暂停后只跑无回执的案例。原始输入有变时应另建实验目录，不套用本批回执。
- `evaluate.py` 使用同版工作簿显示精度与原生 Excel 输出比较，测算基准覆盖及隐藏中间交费期的误差。`--resume` 沿用前批已确认结果，合并剩余 7 本。无交集或重叠结果不一致时停止合并。
- `deliver.py` 由合并记录生成报告、HTML 和证据包。`test_viewer.mjs` 用 jsdom 向本地页面提交 246 组条件，逐年核对 13,992 个显示结果。

## #528 的计算范围

原工作簿以整列数组查询准备金和净保费。仅在临时副本内将 M9:O114 的 318 个单格数组公式中每个整列查询范围限制在第 1 至第 18,569 行。末行来自表内实际使用范围，所有查询从 1 起且长度相同。测试保留原公式中的列、条件、乘数、年序、金额与舍入。全部 36 组在微软 Excel 计算，另有 6 组未改引用范围的对照，含 55 岁起领的趸交和 3 年交，410 个年度结果完全相同。其余 30 组仅有缩短范围版的结果。未改动或保存原工作簿。两组重叠时采用未改范围的回执，仅计一次。

## 重新生成

以下命令仅从本批已经完成的回执重建交付结果，无需再次启动 Excel。换版或扩充数据时应单独冻结新基准。

```powershell
$reader = "$env:USERPROFILE/.cache/codex-runtimes/codex-primary-runtime/dependencies/python/python.exe"
& $reader -B -X utf8 scripts/dividend_basis_lab/evaluate.py --resume
& $reader -B -X utf8 scripts/dividend_basis_lab/deliver.py
node scripts/dividend_basis_lab/test_viewer.mjs
```

