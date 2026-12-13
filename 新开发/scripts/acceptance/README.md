# 本批保险资料验收复查

本批使用项目技能 [insurance-intake-audit](../../skills/insurance-intake-audit/SKILL.md)。项目目录为 `新开发/`。输入包括 `verified-materials/excel-batch-20261212/` 保留的同版原件和首轮候选、独立任务目录 `verified-materials/acceptance-20261212/`、Excel 参考及现行后端。仅为隔离评测，没有生产写入。

## 证据与版本

原件独立区 originals 仅含四类 PDF 和文件散列，按产品编号或协会 UUID 分目录。三名复核者在无历史上下文的独立会话内工作。cash_blind 和 rate_blind 分别从现金价值与费率原件提取。narrative_blind 负责条款和说明书，并仅基于原件与自身证据补做规则分支。各有 manifest.json 和重建脚本。独立性依赖任务分工与上下文隔离，共享同一主机文件权限。协调者已见过旧版产物和 Excel 成绩。新旧参照和原始核验错误均保留。

候选端使用以下数据。

- parse.py 重跑条款、费率、说明书 147 份，布局与原批次初稿逐对象相同。现价使用原件同摘要初稿，对单行续页有补充边界的先核实网格和值未变。cash.py 只取 PDF 来源的原生格网、页注和同版条款，重新生成整份现价金额及未印位置。实际解析器与公开工作簿对照分开，工作簿未用于推断候选金额。候选端复用旧评测的表格函数和 Python 3.12 读表环境。页面和行列仅供定位，不计入业务键。
- 第一版候选目录 candidates 已锁定，禁止在原目录上重跑生成。费率终版在 rate-revision，含补齐空列、修正首行与跨页标题后的布局、映射及业务键。客户参考评分由 score_excel.py 在现金价值候选锁定后单独执行。过往评分不包含的 PDF 独有键本次也进入反向检查。
- 说明书基于新初稿匹配同版修订，包含 43 份原生、6 份图片。独立端使用原件上的情景、父子表头、坐标与读数，双方都不依赖工作簿。候选按续页显式继承计价单位。图片有独立目读及字形核对，不能推断所有 OCR 都能无人工干预自动通过。
- 条款与规则分别见 terms-revision、clause-audit、blind-logic、logic-audit。标题按印刷行前缀、跨页分栏和条号定位，页眉差异单列。条款文字流可能存在脚注及表格顺序变化。复核者提出的分支与计算式由协调端复算并检查条款定位、算符线索、状态条件。没有两套独立完整的生产公式引擎。合成案例不替代真实保单、责任适用或死亡理赔审查。
- 原件未标明的计价基数不使用反算结果填充。cross-doc 下按独立示例条件反查费率及现价，保留整元差异。表内样本不代替完整计算验收。

## 只读复验

在 `新开发/` 下运行。下列命令不改写基准、候选、工作簿或发布数据。终版检查可更新报告，复验时若需保全输出请在新目录操作。

```powershell
$python = '.venv-python/Scripts/python.exe'
$folder = 'verified-materials/acceptance-20261212'
$tools = 'skills/insurance-intake-audit/scripts'
& $python -B -X utf8 "$tools/pin.py" "$folder/candidates" "$folder/pins/candidate-v1.json" --verify 4f9383fc5dd53fcade6eed9fff628c6fabc33255f3d76cc73c256b032aa91241
& $python -B -X utf8 "$tools/pin.py" "$folder/rate-revision" "$folder/pins/revised-rate.json" --verify c1ecf50cf4a71bcf6954e4db41757b8c17103e78b3577a647b6b39b2b9882b0f
& $python -B -X utf8 scripts/acceptance/test_gates.py
& $python -B -X utf8 scripts/acceptance/join.py cash
& $python -B -X utf8 scripts/acceptance/join.py rate
& $python -B -X utf8 scripts/acceptance/clauses.py
& $python -B -X utf8 scripts/acceptance/logic.py
& $python -B -X utf8 scripts/acceptance/excel_verify.py
& $python -B -X utf8 scripts/acceptance/finish.py
& $python -B -X utf8 scripts/acceptance/publish_report.py
```

独立来源、接入发布及盲审门槛见总回执。diff/cash 和 diff/rate-v2 是本批数值终版，diff/rate 是首轮，比较时要区分两者。不同项目或更新输入要换批次和重新固定摘要。不得将这些产品的金额、页号、列坐标或职责编码用于给其他产品打分。
