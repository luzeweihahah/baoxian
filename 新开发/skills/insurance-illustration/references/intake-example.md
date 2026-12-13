# 首次接入与计量实测

以下命令在 `新开发/` 下执行。#266 中邮附加小魁星 A 款重大疾病保险原来未在 release-04 的 31 款中。新增的第 32 款仅在隔离预览可见。正式指针、Hermes、原库保持不变。

## 复建与复验

```powershell
$py = '.venv-python/Scripts/python.exe'
$root = '.runtime/intake-266'
$inspect = 'skills/insurance-illustration/scripts/inspect_demo.py'
& $py -B -X utf8 scripts/intake_check/reference266.py
& $py -B -X utf8 scripts/intake_266/build266.py
& $py -B -X utf8 scripts/intake_check/prepare266.py
& $py -B -X utf8 scripts/intake_check/verify266.py
& $py -B -X utf8 $inspect --archive intake --intake-root $root --trial 266 --scenario 2 --summary
& $py -B -X utf8 $inspect --archive intake --intake-root $root --product 266 --age 9 --sex female
```

仅在需要打开本机页面且端口空闲时运行 `& $py -B -X utf8 apps/illustration-review/intake_preview.py $root --port 8766`。打开 [出表](http://127.0.0.1:8766/?product=266&mode=archive) 或 [自填](http://127.0.0.1:8766/?product=266)。另一个终端执行 `node scripts/intake_check/form266.mjs 8766` 核验实际页面脚本、两个存档、原件和自填。服务只读本机冻结包，挂载时先装载基础版公共适配，再调用 `scripts/intake_266/hooks266.py`。不要把开发预览的发布号、登记号当成正式记录。

## 从资料到交付

- 用 `verified-materials/batch50-20261212/catalog.json` 定位条款 1367、说明书 1370、费率 1368、现价 1371。按文档摘要和版本定位原件。两个数表以每 **1 万元基本保额** 计价。按性别、年龄、交费年数、保至年龄匹配，现价另加保单年度。续页首行是有效数据。
- 说明书第 6、7 页的两案各 8 列，分别披露 18、23 行。按附加险自身保额、已交保险费及现价给付，无需输入主险金额。只在金额确实依赖另一合同时联动。第 2、3 页提供正常给付公式。到达年龄按年初，满 18 岁时重疾由两倍保额转为一倍，额外特疾金额归零。身故取累计已交保险费与年末现价较大值。原案两表各保留 4、5 条说明书附注。
- 交费选项从费率逐行生成，0 表示趸交。10 年交只能选 0 至 8 岁。其他交费方式保至 25 周岁最高 12 岁投保，保至 30 周岁最高 17 岁。用 `scenario_axes.coverage_to_age` 选择 25 或 30。按所选保至年龄匹配表，保障年数自动推导。原案未列第 11 至 17 年，年度现价和给付公式都有依据，故可逐年补算。
- `verification.json` 记录构建端试算与模拟抽掉一格现价的缺项对照。`independent/acceptance.json` 记录独立验收。直接从数表物理行复算的基准独立于包内各列，冻结原案 328 格均一致。按 20 万保额覆盖 222 行费率、4,650 个保单年度、37,200 个展示格。另核 10 组输入、1,648 格和 8 个反例。原案是全量检查的子集。整元半入属于显示约定，说明书未明确合同取整方法。

## 独立 worker 计量

让每个被计量的任务从新会话开始。只读取目标会话的用量字段，以 response_id 去重并求和，核对最后一个累计计数。查看 `completed` 和 `counters_match`，worker 交付消息可能略早于最终用量落盘。

```powershell
& $py -B -X utf8 skills/insurance-illustration/scripts/measure_usage.py --session $sessionId --dispatch $dispatchId --out "$root/independent/worker-usage.json"
```

若同一会话有多项任务，使用 `--turn` 限定一次请求。输出只保留匿名用量字段和关联标识。总 token 等于输入加输出，缓存命中属于输入，推理属于输出。单列未缓存输入加输出便于比较，不据此推算费用。源文件大小、单次上下文长度与多次模型调用的累计 token 分开报告。
