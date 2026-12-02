# 太保寿险适配器样本

> 状态：现行
> 采样日期：2026-12-02

样本为官网移动产品表的前两行、一个历史子表及一个说明书跳转页；表外导航已删除。测试中的分页总数为受控值，不代表线上覆盖。

- 法人：中国太平洋人寿保险股份有限公司。官网公司简介：`https://www.cpic.com.cn/xrsbx/gytpysx/gsjj/`。
- 主导航：`https://www.cpic.com.cn/xrsbx/gkxxpl/jbxx/gsgk/jydbxcpmljtk/`。桌面和移动导航重复列出在办、停办各四类目录，仅声明八个根。
- 工厂：`baoxian_api.cpic_adapter:CpicLifeAdapter`，构造参数为现行 `CompanyHttpGateway`。登记域名为 `cpic.com.cn`，注册时必须同时核验寿险法人，不可将集团、财险或健康险法人分发至此工厂。注册表由协调者维护。
- 目录键为 `zbcp_sx/nj/ywx/jkx` 和 `tbcp_sx/nj/ywx/jkx`；从 1 开始按官网固定分页（通常每页 10 行）读取。关键词由公共 `CatalogReader` 本地过滤。历史子表保留父行及材料停用日期；根目录停售日期和变更日期分别保留。多资料链接保留逐项引用，不按产品名称合并。
- `rate_table` 采用官网“费率表”列的分类，原始链接文字同时保留；该列亦可能披露基本保险金额表或风险保障费用表。

真实取证留在本工作区 `新开发/.runtime/cp-evidence/`，没有业务数据库或对象存储写入。`capture.py` 使用共用网关、顺序限流和重试取得页面；`replay.py` 用最终代码重放保存的公开响应，补存异常详情，并通过公共下载、PDF 检查及验收读回路径处理有界样本。真实覆盖以 `final-catalog/manifest.json` 和 `final-pilot/report.json` 为准，不能用本 fixture 推断。

实测八根目录页数及行数（官网报告页数，不报告行总数）：

| 状态 | 寿险 | 年金 | 意外险 | 健康险 |
| --- | --- | --- | --- | --- |
| 在办 | 8 页 / 71 行 | 6 页 / 51 行 | 5 页 / 46 行 | 19 页 / 184 行 |
| 停办 | 32 页 / 312 行 | 13 页 / 126 行 | 10 页 / 91 行 | 28 页 / 278 行 |

共 121 页、1,159 条根行及 80 个历史入口、83 条历史行。根行条款 URL 无重复；同名跨状态、跨类别及同类不同版本仍保留。官网声明历史列只展示 2024-03-01 后变更产品的停用材料，不能证明更早版本齐备。

停办寿险第 30、32 页两个说明书单元格各列出 20 个其他产品的历史页，没有 PDF 跳转，保留 40 条 `attachment_resolution_error`。全目录覆盖为不完整；不从详情页隐藏属性猜测这些资料与当前产品的归属。原始响应留在快照和附件 `raw.snapshot`。

有界试点最终为 24 个不同 URL / SHA-256 原件：八根各一份条款、12 份历史说明书、在办及停办费率/基本保险金额表各一份、在办及停办现金价值表各一份。24 份均可下载并经公共验收路径逐引用读回，离线再次核验 SHA-256、大小和 PDF 共 3,539 页，来源快照 201 份无缺口；原件共 31,821,888 字节。试点下载通过不抵销上述目录解析缺口，验收 CLI 因目录缺口返回 1。全目录 5,006 个字段引用中 3,806 可达候选、1,160 显式空字段、40 无法解析；未下载全部原件。

测试入口（将后端根目录加入 `PYTHONPATH`）：

```text
python -m unittest discover -s 新开发/apps/backend-python/tests -p test_cpic_catalog.py -v
python -m unittest discover -s 新开发/apps/backend-python/tests -p test_*catalog*.py -v
python -m baoxian_api.catalog_acceptance read 新开发/.runtime/cp-evidence/final-pilot
```

TDD 的 RED、最终 GREEN 与相关回归日志保存在取证目录；不存在独立文档检查脚本。扩大到 `test_company_*.py` 的尝试有 75 项因工作区缺少 `.env` 出错，未配置或启动业务环境；直接相关的 `test_company_adapter`、`test_company_gateway` 14 项通过。
