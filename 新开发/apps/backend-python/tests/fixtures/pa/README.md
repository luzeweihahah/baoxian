# PA 官网适配取证

> 状态：现行；2026-12-02；基线 c52dc16e793ec34c29e65ff238cf44da2c0d8b25

注册建议：法人 `中国平安人寿保险股份有限公司`，域 `life.pingan.com`，工厂 `baoxian_api.pa_adapter:PingAnLifeAdapter`。注册表由 Coordinator 修改。本票只新增专用 adapter、测试及本目录样本，不修改公共工具、数据库或运行服务。

## 官网路径与协议

从 `https://life.pingan.com/` 跳转 `https://life.pingan.com/p/index.html#/home`，其 app 脚本链接 `https://life.pingan.com/p/#/attachment-page?disclosureChannel=ilifeInfoDisclosure`。披露树的 `产品基本信息` 指向 `https://life.pingan.com/gongkaixinxipilu/baoxianchanpinmulujitiaokuan.jsp`，另有新型产品与互联网保险入口。披露树为 POST `/ilife-home/docAttachment/queryAttachmentPageTree?disclosureChannel=ilifeInfoDisclosure`；公司概况明确列出上述法人全称。

三类目录均 POST `/ilife-home/product/getProductList`，传 `isOrNotSale=Y/N`、`planSalesStatus=Y/N` 和 `sourceCode=ilife-core`。基本信息另传 `isOnlyNew=Y`、空 `planCode/planDesc`；新型产品另传 `productType=noTraditional`；互联网另传 `planSalesChannel=8`。响应为 `CODE=00, DATA=[...]`，无服务端总量或页码；官网对完整数组作客户端分页。适配器一次保留全数组，不用调用方 page_size 伪造服务端分页。

基本信息每行 `versionCount > 1` 提供历史入口，POST `/ilife-home/product/getOldProductInfo`，传原展示 `planCode`、`isOnlyNew=N`。接口包含最新及旧版，适配器比较父行 versionNo 区分 current/historical，并保留父引用。历史显示开关 `/ilife-home/product/getOldProductInfoFlag` 实取为 true。

附件 GET `/ilife-home/product/getPlanClausePdf`，参数 `planCode=actualPlanCode || planCode`、`versionNo`、`attachmentType`。类型 1 条款、2 费率、4 备案清单、5 精算师声明、6 法律责任人声明、7 说明书、8 审批清单、12 现金价值全表。对应字段见 adapter FIELDS；保留 available/empty/missing/invalid，不把省略字段当作已披露空值。保留备案号、渠道、时间、风险等级及产品级别等行证据，归属及备案核对沿用公共层。

`history.json` 是真实 L0611 两版本响应，原响应 SHA-256 为 `c1b0331799c82406e34074e224c3012d7b71ddfc015f34bf86abbc54ee235fac`。其他完整目录、脚本和原件仅留在工作树独立证据目录，避免向 fixture 提交大体积产物。

## 验证与复现

RED：从 backend 根目录运行 `python -X utf8 -m unittest discover -s tests -p test_pa_adapter.py -v`，首次因专用模块缺失得到 ModuleNotFoundError；依赖已先由现有项目虚拟环境确认可用。GREEN：专用测试最终 7 项通过。回归：official_catalog 9 项、company_registry 6 项、catalog_acceptance 5 项、catalog_completeness_regression 5 项，共计 32 项通过。`test_product_catalog.py` 不存在，早期该模式运行 0 项，不计通过数。compileall 通过；当前项目无独立文档检查脚本。

本机标准 Python 通过 PYTHONPATH 读取既有依赖目录，不安装或修改运行环境。完整测试输出为 `新开发/pa-evidence/tests.log`。真实只读命令从 backend 根目录运行 `python -X utf8 tests/pa_live_probe.py ../../pa-evidence/live`；域间隔 1000 ms，超时 40000 ms，重试 2 次，使用公共 CompanyHttpGateway/CatalogReader 和下载核验。仅选择 20 个不同附件 URL，按在售/停售/历史与四类资料轮转选样。

离线公共读回为 `python -X utf8 -m baoxian_api.catalog_acceptance read ../../pa-evidence/live`。全目录只抽取 20 份原件，因此公共完整下载验收会报告未抽样引用缺回执，这是有界试点预期。逐试点引用再读回为 `python -X utf8 tests/pa_live_probe.py ../../pa-evidence/live --read-pilot`，校验引用属于原 manifest、回执来源、原件 SHA-256 和 PDF 可读页数。

## 覆盖边界

覆盖上述三类目录及基本信息公开的全部历史子表；行键保留官网 planCode，版本键保留 versionNo，目录键保留类别和销售状态。多个目录重叠的行及附件引用不静默合并。

现金价值条件查询 `/product/getResvOption`、`/product/getResvSpecial` 返回条件化金额，属于独立查询能力，不冒充现金价值原件。披露树另有长期医疗、短期健康、专属养老及税优健康等专项文件/公告入口，本票未将其作为产品版本目录纳入，不能宣称平安全站披露文件完整覆盖。没有批量下载、业务写库、Worker/Hermes 真服务联验；集成票仍需登记注册并按公共路径验证。

## 本次实测结果

三类六根目录及 324 个公开历史子表全部读取，330 个目录响应均成功、无目录失败，所有分页终点均为完整响应数组；源站未单独报告总数。根目录行数如下，均保留原始响应和请求参数。

| 目录 | 在售 | 停售 |
| --- | ---: | ---: |
| 产品基本信息 | 348 | 1008 |
| 新型产品 | 42 | 170 |
| 互联网保险 | 24 | 1 |

根目录 1593 行，历史子表 823 行，合计 2416 行；按目录/产品代码/版本保留 2416 个行引用，跨目录去重产品代码/版本为 1855 组。版本状态 current 1917、historical 499。附件字段引用 19328 条，其中 available 12993、missing 6335，没有将省略字段解释为空值。330 份目录快照离线哈希验证无缺口。此处 complete 只表示上述目录范围遍历完成，不表示全部附件已下载。

| 试点范围 | 条款 PDF | 费率 PDF | 说明书 PDF | 现金价值 |
| --- | ---: | ---: | ---: | --- |
| 在售 | 2 份通过 | 2 份通过 | 2 份通过 | 2 份 ZIP，format |
| 停售 | 2 份通过 | 2 份通过 | 2 份通过 | 1 份 ZIP，format；1 份 timeout |
| 历史 | 1 份通过 | 1 份通过 | 1 份通过 | 1 份 ZIP，format |

共选择 20 个不同附件 URL，15 份 PDF 原件通过魔数、可读页数和 SHA-256 检查；5 个缺口逐引用保留。历史现金价值 `planCode=1843, versionNo=1843-1, attachmentType=12` 首轮传输长期未结束，停止本票探针后用 `--resume-pilot` 仅续读缺回执项，响应体读取增加 40 秒总时限并保留公共 2 次重试，最终 timeout；未重新遍历或覆盖目录，也未重取已完成 19 项。所有 20 条引用、来源快照与回执均经独立 `--read-pilot` 离线读回，15 份 PDF 重新解析页数及核验原件哈希，4 份 ZIP 重新核验完整响应哈希。共享 PDF 读回全部 19328 个字段引用，15 verified、19313 unresolved（含未抽样项、missing 字段及上述 5 个试点缺口），其退出码 1 为预期有界结果。

4 份完整 ZIP 均为 HTTP 200、`application/zip;charset=UTF-8`，原始字节不作 PDF 成功登记；已按 Coordinator 裁定保留 format 缺口，公共 ZIP 支持另行处理。

| planCode / versionNo | 字节数 | SHA-256 |
| --- | ---: | --- |
| 4052 / 4052-1 | 1606786 | a239e54c162fcc86a15c3723f8906b59248254fe7da0bbd760ac3c03aac2ac7d |
| 1860 / 1860-1 | 2274684 | 763bbfcefab4504b7fe1e161ba2d1c0d4d72ff66a74a2a622e5ccf89d61f0545 |
| 2120 / 2120-1 | 2264357 | 41c3c4b566b53057a489931ddfbef7e5bebbcd934994135bf4b2d0f232abe1af |
| 2143 / 2143-1 | 30231603 | 0b3766d590e3a24b9e4dfdff2adcf1a2be4ebf93afa3f5d5f59cf32ea3834856 |

各原响应的完整公开 URL、Content-Type、字节数、SHA-256 和保存路径见 `新开发/pa-evidence/live/pilot-readback.json`。完整目录清单为同目录 `manifest.json`，覆盖报告 `report.json`，原请求/响应索引 `http.json`，目录快照 `snapshots/`，原件 `originals/`，逐引用回执 `receipts/`；ZIP 完整原响应在 `http/<sha256>`。独立读回输出在 `新开发/pa-evidence/offline-pilot.json` 和 `offline-full.json`，试点汇总在 `live/summary.json`。这些本机产物未提交 Git；集成时需从本工作树读取或复制，不能仅依赖 cherry-pick。
