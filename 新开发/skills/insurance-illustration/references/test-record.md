# 存档与复验

在 `新开发/` 下执行。先查用户正在看的入口，确认是旧档、更新后的存档、当前试算还是独立发布。

## 正式端

在 `新开发/` 下运行。先看返回的 `pin.release` 和 `pin.sha256`。盘点使用本机 5173 实际提供的存档，试算走同一端口的 `/api/trial/{产品编号}`。查询单款时按该版 `options` 取交费和红利选项。无需数据库、对象桶或管理员令牌。

```powershell
$py = '.venv-python/Scripts/python.exe'
$inspect = 'skills/insurance-illustration/scripts/inspect_demo.py'
& $py -B -X utf8 $inspect --archive production --summary
& $py -B -X utf8 $inspect --archive production --trial 112 --summary
& $py -B -X utf8 $inspect --archive production --product 415
```

正式端使用 `--scenario` 或 `--request` 指定条件，不接收开发快照或候选输入编号。若正式入口无法连接、尚未开放或服务版本变化，明确报告此状态。不要用离线结果代替已上线结论。版本更换后保留旧验收回执，使用新版本的同输入基准，分开核对整张表和首表金额。

## 开发端只读盘点

```powershell
$py = '.venv-python/Scripts/python.exe'
$inspect = 'skills/insurance-illustration/scripts/inspect_demo.py'
& $py -B -X utf8 $inspect --summary
& $py -B -X utf8 $inspect --product 264
& $py -B -X utf8 $inspect --archive original --summary
& $py -B -X utf8 $inspect --archive candidate --summary
```

- 默认与 `serve.py` 一致。若 `.runtime/illustration-review/review-current/catalog.json` 存在，按该目录盘点。否则读 `data`。`--archive original` 选择原档。查看输出的 `archive`，不要用旧档推断今天的试算能力。
- `--archive candidate` 只读本次隔离重接存档。加 `--trial` 时自动加载配套修正。它与默认存档、发布服务分开。用 [指定试算输入](replay.md) 比较某个注册案例和当前存档。
- `current_rules` 取当前代码的产品级选项，即使选择原档也保持此口径。目录模式汇总分红产品数和产品与方式组合数，仅表示已配置的选项。具体客户仍需按年龄、性别和其他轴过滤。
- 查客户可选交费期间时加 [年龄和性别过滤](conditions.md)。查一格原件和计算时用 [按列定位](trace.md)。原件或公式换版时先做 [影响评估](refresh.md)，保留原档用于相同输入对照。
- `first_table_gaps`、`gaps` 分别统计首表和所有表的缺项格。`first_tables_without_gaps` 仅计有行且无缺项的首表。`missing_first_tables` 单列未出表场景。跨版本先对齐实际投保条件、选表和年份，不能用删行删列压低缺项。
- 指定产品时，`gap_examples` 按列和原因列出最多三组缺项，含首个场景、表序号和年度。例如 #217 的 `dignity` 从第 11 年出现缺项，先核主险资料，避免把它当作红利缺年。

## 一次进程内业务试算

```powershell
$root = '.runtime/codex-cutover-20261212/release-03'
& $py -B -X utf8 $inspect --trial 264 --snapshot-root $root
& $py -B -X utf8 $inspect --trial 363 --scenario 2 --snapshot-root $root
```

`--snapshot-root` 传现有、版次匹配且含 `published/` 的快照目录。示例用固定历史输入和当前项目代码，仅在本进程计算，不代表线上结果。`--scenario` 从 1 开始，默认第一个。优先复用 `trialInputs`，缺失才按 `refresh_cases.request` 重建并标 `reconstructed`。`--request <文件.json>` 可改用完整的 UTF-8 条件对象，替代存档条件。示例为国寿鑫安盈男 40 岁、一次性交清 10 万元、保障 10 年。

```json
{"age":40,"sex":"male","payment_mode":"single","single_premium":"100000","coverage_years":10}
```

需要读取实时隔离登记时，用 `& ./apps/illustration-review/start-live.ps1 -InspectProduct 315`。先看 `business_entry_executed`，再看 `display`、`guarantee`、首表和其他表。`status=ok` 也可能仍有展示缺项。`-Audit` 是代表条件和变更金额的批量对照，不能替代逐方式测试。

## 更新存档

已授权刷新时，先核对 `live.TARGETS` 与输入快照的产品、发布号和登记号。在已有完整缓存上可按产品更新。示例只重算 #264 并汇总已有各款结果。

```powershell
& $py -X utf8 apps/illustration-review/refresh_cases.py --root $root --catalog 264
```

- 只做试验时用 `--dest <独立目录>` 并省略 `--catalog`。首次生成完整缓存或明确要求全量时才省略产品 ID，该命令默认遍历全部产品。`--catalog` 汇总需要全目录各款结果与统计均已存在。原档 `data/` 始终保留。
- 复查 `review-current/<ID>.stats.json` 与 `summary.json`，按场景检查前后年度、主表、缺因和 trace。更新技能留存的 [盘点快照](inspection.json) 时，使用无筛选参数的盘点输出，按 UTF-8 保存。参考 [逐款清单](../../../docs/0.项目整体/利益演示-存档与交费红利核对.md)。
- 8765 隔离演示与 5173、3001 独立发布分开。刷新或更新技能不会替换已封装版本。正式发布另按 [本机生产切换](../../../docs/0.项目整体/本机生产切换.md) 执行。HTTP 鉴权与独立 stdio 在最终统一验收，日常改动用业务入口和定向测试。

## 2026-12-12 基线

31 款、80 个存档。原档首表缺 8,740 格，更新后 79 个首表无缺项，#217 仍缺 40 格。全部表由 216 张变为 207 张，包含按条件选表和主附险组合调整。16 款分红产品的 38 组方式试算中，37 组无缺项，#360 交清第 66 年缺 3 格。方式试算与存档采用不同分母。

本次技能复测用只读快照。#112 的第 1、3 个场景分别出 15、10 年。#264 交清增额 65 年、#415 累息 26 年、#363 第二案 65 年均无缺项且展示状态为估算。#217 保证完整但展示部分可用。#315 原档重建 2 张表共 12 行。该记录仅适用于所测条件。

## 2026-12-12 隔离换版候选

用 [登记扫描](refresh.md) 逐列检查 `release-03` 和合并候选。两边各 69 张登记表、669 个叶列均能定位。242 列直接绑定给付，61 列经年度适配取得给付，另 1 列追到固定现金场景中的给付，共展开 390 次分支引用。旧版命中 31 份旧布局，候选命中 31 份合并布局。

- 80 个候选场景共 207 张表，78 个首表无缺项。#217 的生命尊严金缺 40 格。#415 女 4 岁、8 年交的第 13、14 年身故金新增 2 格待核。若改查 `--trial 415 --probe registered-0`，则是男 0 岁、10 年交，仅第 18 年待核。
- 同条件 9,578 个披露金额中，9,567 格主值相同，10 格在 1 元以内，1 格待核。这个口径包含同条件原格展示和估算。检查公式需另验给付事实和变额，不能从主值相同推断全部计算都正确。
- 38 组红利实现方式全部出表。未另填利率时 26 组无缺项，给 9 组补充 2% 测试假设后 35 组无缺项。#360 的交清缺 3 格，#415 的现金与累息各缺 2 格身故金。只有同样输入和同版展示逻辑才可比较缺项。
- 本批结果见 [复跑步骤](replay.md)。换源前 `inspection.json` 仍对应默认存档，不以候选结果覆盖。

## 协会 16 款的正式接入

2026-12-13 首次接入此批时使用 release-07 的 47 款封装。先用正式端盘点命令核对当前活动版本。协会 16 款的试算经 `app/dividend16/bridge.py` 消费本版登记及 `materials/`。不要套用 50 款 worker 的默认批次和旧版快照。太平乐享一生的本机演示编号为 251075493778654，原 UUID 仍保存在登记中。

按 [查验步骤](../../../scripts/dividend16/README.md) 核对原件、回执、公式和实际端点。[逐款验收报告](../../../docs/0.项目整体/分红险16款接入与逐款验收-20261213.md) 记录缺率、月领现价、增额再分红及披露精度限制。#266 和 #267 继续按待接入处理。

## 协会 33 款非分红险的独立预览

本批仅为开发候选，入口为 [本机预览](http://127.0.0.1:8733/)。已有候选从 `新开发/` 执行 `.venv-python/Scripts/python.exe -B -X utf8 scripts/ordinary33/start.py`。按 [启动与取数说明](../../../scripts/ordinary33/README.md) 区分 8733 候选与 5173 正式服务。产品范围、Worker 自测和待核项见 [逐款记录](../../../docs/0.项目整体/非分红险33款候选与开发自测-20261213.md)。未独立验收或发布。

## 累积生息与曲线试算更新

本机运行版本以 [现行发布说明](../../../docs/0.项目整体/本机生产切换.md)和服务健康状态为准。旧 8734 预览已退役。参照[资格与利率依据](../../../docs/0.项目整体/分红险累积生息资格与基准利率-20261213.md)核对同版适用范围。

在 `options.dividendPolicy.methods` 中查 `accumulate`。#16 只有储存字样，未绑定累息。#510 读取说明书 2%，#528 读取同条件披露表推算的 2%，均不传利率。#17 等缺少利率及可反推余额时保留利率选择。按 #511 的 `scenarios[0].trialInputs` 设置 `dividend_option=accumulate` 和 `accumulation_rate=1.75`，试算表第 7 列为累积红利。省略分红假设与填写 100 的曲线一致。0% 年利率与 0% 分红假设含义不同。
