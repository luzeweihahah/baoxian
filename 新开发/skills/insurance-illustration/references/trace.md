# 按列定位公式、原格和展示值

在 `新开发/` 下执行。用 [存档盘点](test-record.md) 的 `gap_examples` 找到产品、存档场景号、年度和叶列。只需查一个格子时无需运行引擎、连接数据库或展开整张表。

## 先选表，再查列

```powershell
$py = '.venv-python/Scripts/python.exe'
$trace = 'skills/insurance-illustration/scripts/trace_column.py'
$root = '.runtime/codex-cutover-20261212/release-03'
$archive = '.runtime/illustration-review/review-current'
$handoff = '.runtime/lineage-review-20261212/handoff-31'
& $py -B -X utf8 $trace --snapshot-root $root --product 112
& $py -B -X utf8 $trace --snapshot-root $root --product 112 --table brochure.case_1
```

第一条列出登记表、案例和页码。第二条给出该案例投保条件和叶列键。表键重复时加 `--case <case_id>`。登记表按 `table_key + case_id` 找，展示场景 `--scenario` 从 1 开始，二者独立。按保单年度查行，跨页、跳年或有第 0 年时也不按列表位置猜年度。

```powershell
& $py -B -X utf8 $trace --snapshot-root $root --product 112 --table brochure.case_1 --column c03 --branch under41 --year 1 --archive-root $archive --scenario 1 --handoff $handoff
```

#112 示例中，`c03` 是身故保障，列绑定 `normal.death`。不传 `--branch` 时只列分支名。选 `under41` 可见正常演示的 18 至 40 岁分支，金额取累计保费乘 1.6 与现价的较大值。公式来自条款 564 第 3 页，示例数值来自说明书 565 第 5 页。男 40 岁、5 年交、每年 12,000 元，第一年累计保费 12,000 元，现价 6,300 元，取 19,200 元。若要证明某次试算确实走了该分支，再核该次实际输入和执行结果。

## 读懂结果

- `binding` 给出列依赖。合计沿 `components` 查子列，累计还要查此前年度。普通指标沿 `path` 查。存在 `scenario_paths` 时，`registered_path` 只对应登记案例。换领取方法须查该次业务输入。
- `formula.via` 为 `column` 时直接绑定给付，为 `annual_adapter` 时经同版年度适配取得。分支仅展开实际引用的事实。`other_facts` 指此处未展开的变量，先查后端注入或系数资产，不能直接判缺。原件中只引决定公式的段落。
- `fixed_cash_profile` 表示从登记指定的固定现金情景取得给付。检查 `profile_id` 和 `same_registered_facts`。后者为假时需对照实际运行配置与登记，先核 `archive.formula_trace` 里命中的分支、年龄、交费期间和年度。`ordinary_comparison` 仅是待核格的普通计算旁证。
- 传入隔离版时，`version=isolated_overlay`。用 `candidate_registration_sha256` 区分重接后的登记内容。旧 `base_release` 和 `base_registration` 不能用作候选已发布的证据。
- 对已封装的换版快照，`version=sealed_snapshot`。从 `.runtime/codex-cutover-20261212/active.json` 读取目录名。传该目录为 `--snapshot-root`，其 `data` 子目录为 `--archive-root`。先核 `active_and_accepted` 与 `edition`，再用 `inspect_demo.py --archive production` 验证服务实际版本。
- `registered_cell` 是登记原格及原位置，`archive.cell` 是另取的存档结果。原格只供内部诊断。展示可经补充逻辑、红利估算、主附险组合和取整，须分别识别。按存档的 `trialInputs` 复现自填条件。`same_release_and_source` 只比发布号和该表来源，仍须对齐输入、表头和实际代码。
- `year_not_registered` 表示登记的表没有该年度。回到合并布局确认是否漏登。若原件也未披露，按保证利益与红利分别处理。`table_not_in_scenario` 或 `column_not_in_scenario` 时先检查选表、领取方式、联合演示和重排。程序不会借用另一张同名表。
- 可选 `--handoff` 会核实交接文件摘要并报告布局关系。见 [换版与影响评估](refresh.md)。脚本不写入登记，也不把新布局的行列号用于旧表。

## 三个排错入口

```powershell
$opts = @('--snapshot-root', $root, '--archive-root', $archive, '--scenario', '1')
& $py -B -X utf8 $trace @opts --product 17 --table brochure.case_1 --column c10 --year 3
& $py -B -X utf8 $trace @opts --product 217 --table annual --column dignity --year 11
& $py -B -X utf8 $trace @opts --product 264 --table 'case-1:page-7:table-3' --column c17 --year 11
```

| 案例 | 这次存档里看到的内容 | 排查方向 |
|---|---|---|
| #17 第 3 年 | 累计增额 6,349 元，状态 `original` | 同条件 `published_primary`。另查反推旁证，原格不用于续算 |
| #217 第 11 年 | 生命尊严保险金缺项 | 同条件主险身故和现价缺失。保留原因，禁止拿红利曲线补保证给付 |
| #264 第 11 年 | 登记无该年度，存档总身故或全残保险金 155,939 元，状态 `estimated` | 先分解保证和增额，再看参考条件、假设及交清增额现价。不能把估算记为原披露 |
