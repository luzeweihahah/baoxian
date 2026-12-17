# 协会分红险的本机演示与复核

> 状态：产品规则与历史验收记录。原版打包和换版命令已退役。现行交付见[本机生产切换](../../docs/0.项目整体/本机生产切换.md)。

在 `新开发/` 下运行。此组从 `verified-materials/acceptance-20261212/` 的 49 款中选择 16 款。两款历史预览 #266 和 #267 仍在待接入清单。上一批的 31 款走原有只读引擎。这批按同版材料单独登记，由同一网页、业务接口和 MCP 提供服务。

## 查看正式版本

```powershell
$py = '.venv-python/Scripts/python.exe'
$inspect = 'skills/insurance-illustration/scripts/inspect_demo.py'
& $py -B -X utf8 $inspect --archive production --summary
& $py -B -X utf8 $inspect --archive production --trial 510 --summary
```

核对活动摘要和 [逐款验收](../../docs/0.项目整体/分红险16款接入与逐款验收-20261213.md)。新版本试算省略分红百分比时，按 100% 参考曲线演示。100% 表示采用参考曲线，0% 为零红利假设。明示和推算基准自动生效。仅允许 `rateMode=assumption` 的产品按百分数指定试算利率。现金领取、抵交、交清增额、累息及增额红利按当前产品的实际选项选择。特定保险责任以合同和真实条件为准。

## 复查与证据

- 产品标识取 `manifest.json` 的 `source_id`。太平乐享一生保留 UUID，数字接口使用前 12 位十六进制转换的本地编号。原件的本地路由号由来源标识和文档种类散列生成，映射保存于各款登记。
- `freeze.py` 复查原件及结构回执，从 PDF 原文坐标和既有图片基准建立来源侧对照。生成的基准在 `.runtime/dividend16/independent/reference.json`，已有基准须一致。费率使用 `rate-revision`，现价使用 `candidates`，保留首次取证及后续修订。
- 三组 `module.py` 实现各款规则，`selftest.py` 是各组自测。`bridge.py` 将投保条件、原件坐标、产品试算和缺项转换为网页与 MCP 使用的格式。每个发布版本只加载封装内的代码。
- `audit16.py` 以封装目录名为参数，使用同批独立数值见证和说明书，核对适用组合、逐列披露、原案、交费期与年龄边界、变额、红利方式和拒绝条件。新旧版本回执分开保存。仅在独立核查需要时重跑。
- `verify_http.py` 在隔离端口回放所有产品的两个请求，逐张表及首表金额对照发布清单，检查权限、原件、产品目录和两种查年格式。`form16.mjs` 使用 jsdom 测试实际服务的页面与试算请求。`mcp16.py` 经 stdio 复核每款的证据、详情、报价、查年和演示。
- 早期按批次复制和替换源码的封装脚本已归档。请用[现行封装入口](../package-reviewed-entry.py)，按[发布说明](../../docs/0.项目整体/本机生产切换.md)核对。

## 试算输入

使用 `/api/trial/{产品编号}/options` 获取 `example`、`paymentChoices`、`axes`、`dividendPolicy`。按年龄、性别和起领条件过滤，使用 `/api/trial/{产品编号}/term` 确认保障期。向 `/api/trial/{产品编号}` 提交完整投保条件。趸交用 `single_premium`，期交用 `annual_premium` 和 `payment_years`。也可只填 `basic_amount` 反算，须能按同版费率还原目标保额。#528 用 `scenario_axes.annuity_start_age` 及 `scenario_axes.receipt_frequency` 选择起领年龄和年领或月领。

每个 `case.tables` 的表头保留原始层级。根据列的 `evidence_refs`、单格的 `original_cell` 或 `original` 查源。表注的页码对应物理页。原件未披露的金额、缺少依据的假设和不适用项目分开标记。

## 累息资格

`rate_basis.py` 根据 release-10 的封存 PDF 和披露表，先筛选资格、抽取表注，再使用同一案例相邻年度的现金红利及余额推算。输出位于 `.runtime/product-annual-rate/`。部署用 `annual_rates.json` 逐项绑定说明书编号与原件摘要。换版时重新生成并审阅，不能根据前一版的估计值推定当前版本。`test_rate_basis.py` 覆盖取整区间、非利息列、跨年跳转和冲突情形。
