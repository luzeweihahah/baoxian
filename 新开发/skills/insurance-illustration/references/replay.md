# 隔离换版的复跑方法

以下命令用于本轮 31 款，工作目录为 `新开发/`。它们依赖本机留存的 `release-03`、同版核验批次、合并说明书和开发引擎。后续版本沿用方法，单独保存自己的来源与输出。常规查一款只用第一节。若查询正式端，改用 [正式端试算](test-record.md)。

## 查结果或复现一格

```powershell
$py = '.venv-python/Scripts/python.exe'
$skill = 'skills/insurance-illustration/scripts'
$rr = '.runtime/review-refresh-31'
$candidate = "$rr/candidate-final"
& $py -B -X utf8 "$skill/inspect_demo.py" --archive candidate --summary
& $py -B -X utf8 "$skill/inspect_demo.py" --archive candidate --trial 162 --probe registered-2 --summary
& $py -B -X utf8 "$skill/trace_column.py" --snapshot-root $candidate --archive-root "$candidate/review-current" --scenario 1 --product 17 --table brochure.case_1 --column c14 --year 13 --branch adult_from_payment_end --handoff .runtime/lineage-review-20261212/handoff-31
```

`--probe` 是 `replay-final/inputs/<产品编号>.json` 的输入编号。它在隔离进程执行一次业务试算。与 `--scenario`、`--request` 三者择一。存档序号从 1 起，输入编号按文件原样填写。对 #162，`registered-2` 是案例三。候选返回 `version=isolated_overlay`，`base_release` 和 `base_registration` 仅用于定位底稿。

| 现象 | 对照入口 |
|---|---|
| 换资料后仍有旧缺格 | 比较 `--archive original`、默认开发存档和 `--archive candidate` 的同一组 `trialInputs`。查 `candidate-final/review-current/<编号>.stats.json` 的输入摘要、前后行列与缺格数。 |
| 原案对得上，其他年份身故合计消失 | 检查固定现金的 `formula.profile_id`、`same_registered_facts`、`bound_facts` 和 `archive.formula_trace`。示例 #17 第13年未直接披露，增额身故按47岁、5年交走交费期满后分支。 |
| 净额或交费条件不同 | 在 `numeric/<编号>.json` 比较同一业务键、计价分母和物理页。按 `continuation` 下的 before、final 对照有值年度和原始位置。 |
| 计算接近但有系统性偏差 | 查看 `disclosed/<编号>.json` 的原格与实际显示值。#167 查 `fix167/comparison.json` 的整额保额证据。#415 查 `death415/README.md` 的两种给付时点。 |

## 复跑本批次

本节是切换前固定对照和重建的操作记录。`pin` 会核实当时的活动版本。正式指针变更后，日常验证直接查已封装的服务和回执，不要为了重跑旧对照而切回生产指针。新批次按当前版本重新固定输入。切换记录见 [本机生产切换](../../../docs/0.项目整体/本机生产切换.md)。

复用现有映射和基线时从第二组开始。仅看已有证据可直接读 [逐款报告](../../../.runtime/review-refresh-31/31款影响与重接报告.md)。命令会更新隔离回执，原始版本、正式读服务和历史存档不参与写入。使用不同解释器分别跑对照与修复，避免修正逻辑带入旧结果。

```powershell
$sr = 'scripts/review_refresh'
function Invoke-IllustrationReviewStep {
    param([string]$Step, [string[]]$Options = @())
    & $py -B -X utf8 "$sr/$Step.py" @Options
    if ($LASTEXITCODE -ne 0) { throw "$Step 执行失败，查看该步骤回执" }
}

Invoke-IllustrationReviewStep pin
Invoke-IllustrationReviewStep replay
Invoke-IllustrationReviewStep numeric
Invoke-IllustrationReviewStep numeric_summary
Invoke-IllustrationReviewStep brochure @('--test','--fast')
Invoke-IllustrationReviewStep evidence
Invoke-IllustrationReviewStep coeff114
Invoke-IllustrationReviewStep brochure_verify
Invoke-IllustrationReviewStep brochure_summary
Invoke-IllustrationReviewStep fix167_check @('--fast')
Invoke-IllustrationReviewStep fix167_report
Invoke-IllustrationReviewStep fixaxis_test @('162')
Invoke-IllustrationReviewStep fixaxis_test @('264')
Invoke-IllustrationReviewStep fixaxis_test @('264','--ui')
Invoke-IllustrationReviewStep continuation @('before')
```

下列步骤使用上面的函数和变量。单款定位可对 `compose` 和 `final_replay` 追加 `--products 17`。复用其他款回执前检查代码和快照是否仍匹配。全量结果齐备后再汇总，单款运行不能替代整批验收。

```powershell
Invoke-IllustrationReviewStep compose @('--name','candidate-final')
Invoke-IllustrationReviewStep final_replay @('--prepare')
Invoke-IllustrationReviewStep final_replay
Invoke-IllustrationReviewStep prepare_archive
Invoke-IllustrationReviewStep disclosed
Invoke-IllustrationReviewStep continuation @('final')
Invoke-IllustrationReviewStep death415_test
Invoke-IllustrationReviewStep methods
Invoke-IllustrationReviewStep report
```

1. `pin` 固定原件、应用、引擎和存档。核对版次后，按数值、说明书、文字依据的顺序重建。#114 系数输入布局取相同摘要原字节。保留空白。重投影同时核行列和格值。
2. `compose` 以实际给付计划和年度适配重建登记，再从登记生成固定现金和直接增额场景。`candidate/` 是刻意保留的未重建场景版本，不可作最终结果。仅复制 `candidate-final/published` 也会遗漏年度选格、示例基数和给付时点修正。业务入口需在本进程调用 `final_replay.install()` 后指向该快照。
3. `replay-final/replacement` 中 `app` 比较两版代码使用旧资料，`source` 比较开发版换资料和配套修正前后，`combined` 比较候选与发布版。保留越界和无数据的结果。按共同坐标计数的变化位置可包含多次请求和重复表样。
4. `disclosed` 逐表核同条件，分开原格展示、计算、已对齐精度、估算与未决。`methods` 先试每种方式，未披露累息率时另用 2% 做敏感性测试。这个探针不写入产品规则，也不代表历史利率。对关键改动另查 `fixaxis`、`fix167`、`continuation`、`death415` 的独立算例。
5. 交付 `31款影响与重接报告.md`、`31款逐款核对.csv` 和 `impact.json`。发布需要后续独立验收，存档重建和技能更新均不会切换线上指针。
