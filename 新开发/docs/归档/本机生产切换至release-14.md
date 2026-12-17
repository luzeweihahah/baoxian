# 本机生产切换记录 · 截至 release-14

> 状态：历史记录。不可据此重启、部署或回退当前服务。请以[现行说明](../0.项目整体/本机生产切换.md)为准。

## release-14 选品、状态和同版问答

正式页 5173、API 3001、Gateway 8642 和候选预览 8733 已切换。47 款登记不变。原 33 款候选仍未发布。见 [P0 联验、入口和回退](../0.项目整体/P0联验-20261213/README.md)。以下均为对应版次的历史切换记录。

## release-12 累积生息资格和利率基准

本机 5173 已使用 release-12。47 款中 32 款为分红险，27 款提供累积生息，其中明示基准 11 款，推算基准 8 款，允许选择 8 款。#16 保留现金领取和抵付，不以储存推定计息。原有 33 款候选仍在 8733。逐款查看[资格与利率依据](../0.项目整体/分红险累积生息资格与基准利率-20261213.md)。

[开放回执](../../.runtime/codex-cutover-20261212/checks-release-12/accepted.json) · [正式页面和利率复查](../../.runtime/codex-cutover-20261212/checks-release-12/rate-readback.json) · [回退指针](../../.runtime/codex-cutover-20261212/checks-release-12/prior/active.json)

封装 SHA-256 为 `ba57c6fb4bbea641f8ace5b8dd3de223c4e4f057478aecc9caf870d0f875a4f4`。历史记录中曾将 16 号储存选项作为累息试算，此口径已停用。

## release-10 试算表单精简

2026-12-13 已切换本机 [5173 正式页面](http://127.0.0.1:5173/?product=552&mode=live)。参考案例随投保条件和红利方式自动匹配。试算与存档中移除了参考案例控件、红利规则摘录、曲线提示和重复说明，保留实际缺项、单格依据与原始资料入口。

国华稳如意的 5 年期、6 年期按保障期间自动匹配现价。以往的年度演示表标识 annual 被误作现价表条件，手动选择后会收到 HTTP 422。现在年度结果保留内部标识，前端仅在引擎明确缺少选表条件且有多张不同现价表时提供选择。

正式端逐款检查了 47 个表单和 96 个存档案例。47 款原额和双倍金额共 94 次基准试算，166 张表与上一版一致。[开放回执](../../.runtime/codex-cutover-20261212/checks-release-10/accepted.json) · [页面检查](../../.runtime/codex-cutover-20261212/checks-release-10/clean-forms-5173.json) · [国华稳如意复测](../../.runtime/codex-cutover-20261212/checks-release-10/product-552-5173.json) · [回退指针](../../.runtime/codex-cutover-20261212/checks-release-10/prior/active.json)

封装 SHA-256 为 8620bfdbdf190bf275164c1a612af8483a62a8f17bd78b3c9b63cd481cf28eef。上一版及其开放回执仍保留。

## release-09 红利累积生息

2026-12-13 已更新 [本机正式端](http://127.0.0.1:5173/)，保留 47 款和原演示存档。33 款待验收候选仍在单独的 8733。红利试算默认采用 100% 曲线情景，年累息率支持 2%、1.75% 或自定义值。自动取值优先用说明书明示假设，没有明示利率时可从原案的年度红利及余额推算。原案没有对应累积列时，累积生息试算在表内补列。

[逐款复验](../0.项目整体/红利累积生息试算与逐款检查-20261213.md) · [正式开放回执](../../.runtime/codex-cutover-20261212/checks-release-09/accepted.json) · [回退到上一版的指针](../../.runtime/codex-cutover-20261212/checks-release-09/prior/active.json)

正式封装 SHA-256 为 `8819597486a80932722bb1ec47b60c32547ca1890bc110856294f88f9c1b8c59`。日常启动仍使用 `scripts/start-reviewed-production.py`。以下各节为历史换版记录。

## release-07 分红险扩展

2026-12-13 正式版已开放 [47 款演示](http://127.0.0.1:5173/)。本次新增 16 款，来自独立验收的 49 款协会资料。#266、#267 按最新确认仍为待接入。见 [产品清单](../0.项目整体/产品解析与演示清单-20261213.md) 和 [逐款验收](../0.项目整体/分红险16款接入与逐款验收-20261213.md)。

活动封装 `474976bbad0cc4f62161a61747b296127e685b331d33c436136f0e005739369c` 保留 release-04 的 31 款原登记，扩展部分通过只读适配器加载。同版原件、费率终稿、现价、正文、附注和产品规则按封装固定。原有封装和旧库未改。

[正式开放回执](../../.runtime/codex-cutover-20261212/checks-release-07/accepted.json) · [回退指针](../../.runtime/codex-cutover-20261212/checks-release-07/prior/active.json) · [查验步骤](../../scripts/dividend16/README.md)

日常重启仍用 `scripts/start-reviewed-production.py`，勿重建历史封装。发布过渡版本未开放，回退目标为 release-04。

## 上一版记录


2026 年 12 月 12 日已启用 **release-04**。访问 [本机生产页面](http://127.0.0.1:5173/) 或 [版本与健康状态](http://127.0.0.1:3001/health)。活动封装 SHA-256 为 `f764697e73826c703985e2a9994ce7831cf647cc1d64415de482a780b6329422`。

## release-04 换版和验收

本次以 [31 款隔离复验结果](../../.runtime/review-refresh-31/31款影响与重接报告.md) 为对照，部署对应新版说明书、数值资产、公式证据、分案表注、交费选项和红利方法。产品级发布号与登记号保留底稿身份，封装清单另存重建登记摘要。应用内置本版的选格、基本保额和身故时点处理。8765 开发环境、旧库与 50 款档案保持独立。

- [正式开放回执](../../.runtime/codex-cutover-20261212/checks-release-04/accepted.json) 和 [HTTP 核对](../../.runtime/codex-cutover-20261212/checks-release-04/http-verification.json) 覆盖 31 款原额及双倍共 62 次、134 张表和 124 份原件。比较全表的规范化 JSON、每个首表的年度和金额摘要。#115 联合演示包含 #114 的四份主险原件，按文档编号去重。
- 5173 的 80 个存档、207 张表均已读取。78 个首表无缺项。#217 缺同条件主险输入 40 格，#415 第 13、14 年身故金待核。双倍金额试算时两款分别缺 60 格和 2 格。其他条件下的限制照旧。给付时点未决项未填值。
- [6 个 MCP 只读工具](../../.runtime/codex-cutover-20261212/checks-release-04/mcp-verification.json) 均经 stdio 调用，另核 [Hermes 的工具范围](../../.runtime/codex-cutover-20261212/checks-release-04/gateway-tools.json)。网关位于 8642，业务接口位于 3001。未调用付费模型。
- 当前版从 `新开发/` 用 `scripts/review_refresh/package_release.py` 单独封装，使用 `scripts/start-reviewed-production.py` 启动，`scripts/review_refresh/verify_release.py` 对照隔离版留存试算，最后经 `apps/illustration-review/accept_reviewed.py` 开放。现有封装只需使用启动脚本，勿重新导出覆盖。跟随 [正式端盘点说明](../../skills/insurance-illustration/references/test-record.md) 核实实际版本和缺项。
- [回退指针](../../.runtime/codex-cutover-20261212/release-03-active.json) 和旧版镜像、验收标记均保留。若需回退，先按下文核实端口及进程身份，确认原版 seal 和 accepted 记录相符，再停止对应服务，将备份指针原子替换为活动指针并用同一启动脚本恢复 Web 和网关。检查两端版本、只读工具与页面恢复。不得混用两个版本的网关配置。

## release-03 历史记录

2026 年 12 月 12 日首轮切换曾启用 release-03。[原版开放回执](../../.runtime/codex-cutover-20261212/accepted-dc40497a91b03754cea353e74138163587343dccc06df895af058aeb81c66b54) 保留供对照。

31 款分两组共 62 次试算，134 张返回表的完整序列化摘要与隔离引擎导出一致，覆盖表头、附注、证据、缺项标识和表格内容。各次首表共 31,912 个展示位置，27,414 个金额位置按年度和列名再次对照交接前的金额摘要。仅 #217 首表留有缺项，两次分别 40 格和 60 格。124 份原件均已通过 HTTP 读回并核对 SHA-256。未对原件全表重新做一轮独立精算或盲审。

验证中发现首版漏带说明书表注的分离布局，第二版将系数资产整数索引读作字符串。当前部署按文档编号和源摘要打包同版引用，并在恢复快照时校验和还原两类系数索引。首次和第二次的失败回执以 first 和 second 前缀另存。原库独有的 #29 已验证不会出现在目录、试算和资料路径。

## 数据范围

按后续确认，先前核验的 50 款产品全部纳入保留范围。访问 [50 款资料索引](../../verified-materials/batch50-20261212/index.html) 或 [产品清单](../../verified-materials/batch50-20261212/产品清单.csv)。31 款演示产品都在这 50 款中，重合产品的名称、保司和全部 124 份原件摘要一致。另有 19 款仅保留资料，不能据此推断已经可以演示。

保留目录 `新开发/verified-materials/batch50-20261212/` 独立于运行缓存、原库和生产镜像。清理运行缓存、升级演示或调整生产目录时保留该目录。后续更新应另存新版本，不能把含井号的金额改成零。[索引中的结构结果](../../verified-materials/batch50-20261212/structure-final/final-structure-summary.json) 包含 1430 号现价表补入的 631 项，旧批次初次回执仅供追溯。

本次沿用演示会话的 31 款固定发布登记。原正式库未复制、未清空。原隔离库、对象桶和 8765 服务均独立留存。只读镜像按产品、发布号、登记号和版次摘要绑定 124 份 PDF、费率、现金价值、金额计划、说明书表注及证据。35 份费率资产、37 份现金价值资产按原登记读取，资产数与 PDF 份数口径不同。

这批产品沿用引擎 7391c756 的原登记，未补签新的 Codex 双盲审核，也没有把演示层的责任补充、红利曲线或主附险联动写成原生现价值。新资料仍由外部 Codex 按[接入契约](../0.项目整体/外部Codex资料接入.md)处理。新发布对象需要按版适配和单独验收才能加入本机镜像。当前服务不自动消费 MinIO 里的新指针。

#217 缺御享禧越主险保证身故及现价。#265 保留引擎保证结果 partial。#363 的额外交清对照有缺年。#167 原件井号缺失继续保留。跨期红利、插值及参考曲线只作情景演示。详见[原验收记录](../../apps/illustration-review/验收结果.md)。

## 运行与回退

- 网页和只读业务接口共用一份镜像，只绑定 127.0.0.1 的 5173 和 3001。访问 /health 可核对版本。/api/products 需要专用凭据。原中台管理接口、采集、客户方案、历史对话没有接入此服务。
- 独立 Hermes 网关监听 127.0.0.1 的 8642。单独的 MCP 进程通过本机 HTTP 读数据。启用 6 个保险工具和 SDK 的资源与提示词读取能力。管理令牌、MySQL、MinIO、Redis、采集工具和通用终端均不提供给该网关。个人 Hermes 配置不变。
- 工作目录为 `新开发/.runtime/codex-cutover-20261212/`。active.json 固定目录和封装摘要，目录内 manifest.json 记录原版次、原件和两组对照条件，seal.json 固定文件摘要。private 存放本机身份凭据、配置与日志，禁止随报告分发。
- 重启用 `新开发/scripts/start-reviewed-production.py`。不要运行旧 demo 的启动脚本替代生产入口。进程端口已占用时，先核对监听进程、启动命令及其父进程与 private 中保存的启动记录，只停本次启动的对应服务。
- 切换失败时停止对应的专用进程，保留证据。仅可回退到已经验收、封装摘要一致、有对应 accepted 标记的版本。首两次封装分别缺少表注和系数编号类型恢复，均不可上线。没有可用旧版时保留隔离服务用于核查，不能回退到未授权的旧产品数据。

## 验收

附加回归使用同一部署版本分两组验证。16 款的 25 个适用红利场景以原保费和 1.2 倍保费共运行 50 次，检查非保证及合计列，均未报缺。#363 的额外交清对照由原测试明确排除。首轮整套测试把测试样本目录也指向了生产目录，缺 214 表头对照文件并跳过 412 离线样本。保留[首轮记录](../../.runtime/codex-cutover-20261212/curve-tests.json)。将样本路径改回验收目录，复跑除上述在线曲线用例外的[其余 24 项](../../.runtime/codex-cutover-20261212/external-fixture-tests.json)，24 项全部通过。合并覆盖 25 项。

从 `新开发/apps/illustration-review/` 运行 export_reviewed.py 可在新目录导出固定登记。只有导出时需要隔离环境凭据。seal_reviewed.py 将同版表注、演示代码和引擎一起封装。验证新目录的 pin 后启动专用服务。verify_reviewed.py 比对原件、完整输出表、保证状态和此前的 62 组首表金额摘要，包含原金额、双倍金额、主附险组合和估算标识。HTTP 回执只记录所测场景，不能推断未测组合或担保未来收益。

使用私有配置运行切换目录内 verify_mcp.py 和 hermes_tools.py，分别检验实际 MCP 工具与 Hermes 解析出的工具集。前者记录的 tools_enabled 仅表示内置工具集，MCP 实际启用的名字见 gateway-tools.json。accept_reviewed.py 核对回执与当前版本，全部通过才开放网页。未执行付费模型推理。

[原版 HTTP 回执](../../.runtime/codex-cutover-20261212/release-03-http-verification.json) · [原版 MCP 回执](../../.runtime/codex-cutover-20261212/release-03-mcp-verification.json) · [原版 Hermes 工具集](../../.runtime/codex-cutover-20261212/release-03-gateway-tools.json)
