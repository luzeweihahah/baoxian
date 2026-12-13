# 交费期间和保障期间

## 已知年龄和性别时

在 `新开发/` 下直接查询当前费率行。指定 `--age` 和 `--sex` 时只列匹配的组合，不改存档或试算输入。

```powershell
$py = '.venv-python/Scripts/python.exe'
$inspect = 'skills/insurance-illustration/scripts/inspect_demo.py'
& $py -B -X utf8 $inspect --product 112 --age 58 --sex male --summary
& $py -B -X utf8 $inspect --product 415 --age 8 --sex female --summary
```

在 `current_rules.payment_by_rate_row.combinations` 中按同一行的 `axes` 和 `payment_periods` 选择。#112 男 58 岁在 10 年、15 年两个保障期间都仅有一次性交清。#415 女 8 岁的固定 10 年交与交至 18 岁都交 10 年，须保留各自 `payment_term_kind`。没有匹配费率行时返回 `no_registered_rate_row`，先核接入范围。产品级 `dividend_policy` 仍列出全部实现方式，需结合本次交费条件再选。

## 从基础费率确定候选

1. 查同版条款或说明书的投保范围，再按基础费率实际有值的坐标列出可计算组合。区分趸交、期交、交至指定年龄，排除交清增额购买净费率、保单年度和重复角色。保留真实原生轴，空格、井号和未印组合不提供报价。
2. 每次新增或更新费率，同步 `payment_rules.json` 和 `test_payment_options.py`。`payment_options.for_product(pid)` 读取分组，`live.options(pid).paymentChoices` 对外提供 `[{axes, ages}]`。`axes` 保存性别、保障期间及适用的方案、起领年龄、责任等条件，`ages` 以原生交费年数为键，列出允许投保年龄。若只接部分资料，说明“当前登记支持的组合”。#115、#217、#360、#364 均有这种限制。
3. 页面用 `app.js` 中的 `paymentPeriods` 和 `applyPayment` 过滤当前年龄、性别及已选产品轴，展示一个“交费期间”。单项自动确定，多项可选，空集合说明缺少可用组合。条件变化时清掉失效的交费期间、对应保费类型、旧保障年数和不再适用的红利选项。后端 `payment_options.validate` 也要拒绝非法组合。

| 页面 | 完整演示请求 | 原生含义 |
|---|---|---|
| 一次性交清 | `payment_mode="single"`，省略 `payment_years` | 交费年数键为 `0`，实收一次，以后年度保费为零 |
| N 年交 | `payment_mode="annual"`，`payment_years=N` | 年交表示频率，N 取实际允许的正整数 |
| 交至 18 岁 | 保留期交年数和 `scenario_axes.payment_term_kind="to_age18"` | #415 与同年数的 `fixed_years` 属于不同坐标 |

每次只传 `annual_premium`、`single_premium` 或 `basic_amount` 之一。主附险联合演示的另一份合同可另填 `partner_basic_amount`。比较金额前规范化币种和数字，例如 `1000元` 与 `1000` 等价。对齐费率、现价的每千保额或每千保费分母。#17 现价表 239、#317 费率表 1612 和现价表 1613 的趸交行与期交共用表头，`live.single_view` 在本次趸交试算中按一次性保费取值，原表保持不变。

## 保障期间单独判断

`live.illustration_snapshot` 和 `evidence_policy.resolve_term` 优先使用有同版依据的合同边界，再按当前投保条件匹配费率和现价。若交费期间对应多个保障期间，先给交费选项，再筛保障期间。仅一种时直接作为确定条件。按 `native_input` 决定是否传 `coverage_years`。保至年龄保留 `coverage_to_age`，不要用投保年龄推算的固定期限覆盖原生轴。

按投保年龄所在行或列读取有值的保单年度。合同内空格保留缺项，期后空格不生成正常年度。终身无固定终止年，现价表最后一年仅表示有来源的展示范围。若只有来源范围，单列说明。#23、#317、#363 的早期登记由同版说明书补足终身依据。

## 有区分力的回归

- #266 小魁星 A 款的首接预览从包内 `options.paymentChoices` 读取交费选项，在独立进程挂载，保留正式版规则文件。女 8 岁保至 30 岁可 10 年交，改为 9 岁须移除该选项。女 13 岁仅可保至 30 岁。参见 [接入与计量实测](intake-example.md)。
- 国寿鑫安盈 #112 的条款 564、说明书 565 和费率 567 对应一次性交清、3 年交、5 年交。男 40 岁可选三项，男 58 岁只可一次性交清。保障期间另有 10 年、15 年。应拒绝年交 1 年或 2 年。
- #315 男 40 岁趸交仅保 6 年，3 年交可保 6、8、10 年。不要把某个交费方式下的唯一值固定到整款产品。女 73 至 78 岁 3 年交保 10 年要核第 85 页跨页续表。
- #162 趸交保至指定年龄时保留 `term_age` 与 `annuity_first`。相关数表使用至龄且没有固定年数轴时，避免额外传空的 `coverage_years`。男 63 岁保至 105 岁、85 岁分别为 43、23 个展示年度。另查原件井号，不以缩短期限消掉缺项。
- #415 交至 18 岁与同年数的固定期交分开查费率和现价，续页按原角色和完整业务键接回。检查从期交切换趸交会隐藏抵交保险费。
- 用 `test_payment_options.py`、`test_trial_form.mjs` 和 `test_review_routing.py` 验证选项、请求及换条件结果。
