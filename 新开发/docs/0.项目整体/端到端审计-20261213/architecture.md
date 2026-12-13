# 架构审计与可退役范围

2026-12-13 · 工作树与本机 release-07 · 静态代码及现有封装审计

**最大的维护风险是正式服务与主开发树分叉。** 现有正式服务能把两个产品批次放在同一个界面，但两组使用不同计算、查年及证据实现。开发树有更完整的资料管理和会话接口，计算与发布入口却和正式服务不同。仅启动开发树会丢失部分完整演示能力，仅保留生产镜像会丢失上游、租户和会话管理。合并应以一套可在干净环境构建的源码为准，保留已验证能力，停止按批次复制整套程序。

[分文件差异、工具名和逐款状态计数](architecture.json) · [静态核对脚本](architecture_probe.py)

本文代码位置相对 `新开发/`。表中 B 代表 `apps/backend-python/baoxian_api`，R 代表 `.runtime/codex-cutover-20261212/release-07`，E 代表 R 下 `engine-7391c75630e41488b38e5fb4b30a3155ee33d418/baoxian_api`。按相对路径和字节摘要比较 Python 文件。文件数与物理行数包括注释、空行及评测代码，剔除以 test_ 开头的 Python 文件，无运行时调用次数含义。未扫描旧实现。

## 链路分界

| 链路 | 代码实际执行的步骤 | 能力的边界 |
|---|---|---|
| 发现和采集 | B/worker_runtime.py 97–128 将协会索引、保司原件、官网发现和统一资料任务交给 Worker，按公司锁、任务状态及调度恢复执行。B/company_registry.py 40–71 按法人和域名选择 10 家专用适配器，其他公司回落至 HTML 发现。 | 目录条目、附件、实际文件、可执行规则需逐级确认。正式 47 款覆盖 12 个法人，其中太平 4 款和国华 2 款来自协会这批，开发注册表没有这两家的专用官网适配器。 |
| 保司资料 | B/company_refresh.py 34–48、118–148 定义法人、机构、偿付、证券报告、红利、目录六类刷新。10 家有偿付入口，7 家有证券报告入口，其中包括年报，2 家有机构入口。B/dividend/acquisition.py 18–26 列 7 家红利来源，工银安盛另走刷新专用入口。 | 调度需启用并匹配公司。入口个数不能当成已采齐的期数，实际历史红利也不能替代说明书的情景假设。 |
| 解析、修订、审核 | B/codex_ingestion.py 74–131、B/codex_release.py 151–231 对候选资料、独立回执、原件摘要、引用与逐格见证做核对。B/agent_runtime/numeric_table_model.py 6–12 拒收旧 observations 格式。 | 候选和正式发布之间有明确门槛，独立性与覆盖率仍需审核人确认。原件目录、已保存布局、单表或公式入库都不能代表产品已发布。 |
| 按产品发布 | B/codex_release.py 234–266 以内容摘要存对象并读回，复核清单后按 ETag 更新 MinIO 的 published/v1/产品号/current.json。B/main.py 120–121 配置 B/published_materials.py 36–44、65–78 读取同版快照。 | 该读端遇到原件清单变更、缺指针或某些对象缺失时都可能返回同一个“尚未完成接入发布”。应在管理端区分未发、过期、缺件和校验失败，继续拒绝跨版拼接。 |
| 本机正式发布 | scripts/start-reviewed-production.py 19–32、45–68 从 active.json 固定封装和摘要，启动 R/app/published_server.py 与 R/app/published_mcp.py。3001、5173 共用一个 ASGI 应用。8642 用独立网关。 | 正式服务不订阅上述 MinIO 指针，更新单份接入回执或开发代码不会改动线上 47 款。发布隔离有价值，欠缺的是从同版通过审核的产品到固定发布清单的统一装配路径。 |
| 候选预览 | scripts/ordinary33/bridge.py 34–85 另有选项、校验和试算，ui.py 1–45 以字符串和区间替换改造固定页面，start.py 10–30 独立监听 8733。 | 33 款走开发自测，未独立验收。#266 和 #267 的旧预览按最新清单仅保留历史证据。 |

开发 API 的 `integrationStatus` 对 completed 和 partial_failed 产品按四类现行文件重新计算，见 B/products.py 213–218。B/illustration_coverage.py 128–162 在候选集上核查同版费率和年末现价。该能力在 B/insurance_conversation.py 621–629 的内置工具中提供，开发业务 MCP 与正式六工具均未定义同名接口。B/product_distribution.py 41 对目录完整度明确标记未评估。产品的接入、发布、可试算、给付可执行、存档是否缺值，至少是五个独立状态。

## 冗余与实际依赖

| 核查对象 | 量化结果 | 维护判断 |
|---|---|---|
| B 对 E | 197 / 200 个 Python 文件，41,442 / 43,092 行。179 个同路径，137 个字节相同、42 个不同。18 个仅工作树有，21 个仅封装有。 | 冻结副本含大量相同代码，差异同时存在。E 独有 full_illustration_runtime、full_illustration_publication、product_formula_queries、scenario_axes 等；B 独有 codex_ingestion、codex_release、published_materials 等。不能以任一目录直接覆盖另一目录。 |
| 源码对正式应用 | apps/illustration-review 与 R/app 的 Python、JS、CSS、HTML 共有 18 个同路径文件，15 个相同，published_server.py、app.js 和 style.css 不同。封装多出 9 个文件。 | scripts/review_refresh/package_release.py 137–156 先向代码插入 hooks。scripts/dividend16/package16.py 23–56、68–78 再复制 release-04 并替换后端及页面源码。单独编辑常规源码无法保证下次换版生效。 |
| 三组批次脚本 | scripts/review_refresh、dividend16、ordinary33 计 65 个 Python 文件、12,288 行，占 scripts 目录 Python 物理行的约 59%。 | 内含回放、审核、交付、打包及业务规则，不能都算废代码。运行必要规则应迁入可复用模块，验收脚本分开维护，一次性换版逻辑留在历史回执中。 |
| Python 构建副本 | apps/backend-python/build/lib/baoxian_api 另有 178 个文件、37,858 行，属于被忽略的构建输出。 | 可重建的清理候选，需确认没有进程或测试按路径引用。勿计入活动实现体量。 |
| 模板和给付 | B/formula_templates.json 有 7 个 released 条目，E 同名文件有 20 个。根 PROJECT_STATE.md 29–45 的 18 模板对应独立集成记录。两处默认 benefit_bindings.json 都是 #4–13 的 61 个绑定和 14 个结算计划。 | 这些默认绑定的产品号与正式 47 款没有交集。原 31 款封装还带各自快照的 benefit_registry。不能由模板数量、默认绑定数量推断业务可用范围。 |

### 正式运行中的分叉

- R/app/published_server.py 35–41、130–166 将 31 款分发至固定引擎和 live，另 16 款分发至批次 Adapter。报价、查年、证据和整表均分叉。31 款的完整试算和证据还经过 R/app/published_hooks.py 5–16 安装的四组运行时修改。scripts/review_refresh/fixaxis.py 20–63 对 #162、#264 调整坐标；apps/illustration-review/live.py 183–216、260–262 为 #23、#317、#363 补保期，给 #17、#317 调整一次交费语义。保留核验条件和原页依据，将适用条件显式写入版次登记，减少按产品号修改共享函数。
- R/app/published_server.py 144–166 对原 31 款的 full 动作调用 live._calculate；页面与正式 MCP full_illustration 走 trial 和 live.run_trial。新增 16 款的 trial、full 共用 Adapter.run。故“同名 full”也需按返回结构、保证状态、金额与缺项分别比对。
- E/illustration_tools.py 170–196 依输入指标投影年度结果。scripts/dividend16/bridge.py 223–247 从保证利益表头匹配“现金价值”“退保金”“身故”等关键词并保留第一个同名值，metrics 只校验和影响状态，未按请求裁剪。默认空指标时 all 对空集合恒真。建议用版次化的指标绑定、责任分支、时点、单位和来源，未能确定时返回未决。
- E/insurance_service.py 65–79 按 formula_id 返回，默认最多 10 条且没有总数和翻页。#215 发布快照 11 条，编号 58–68，最后一条默认列表不可见。scripts/dividend16/bridge.py 248–252 按示例表的列证据重新编号为 id。这两种引用不可当作相同粒度的合同公式。R/app/published_mcp.py 58–75 每次翻页先重新整表试算，且仅检查表号下界。R/app/published_server.py 69–72、130–148 又使用同一全局锁，重计算请求互相排队。属静态性能风险，未用并发压测定量。
- scripts/dividend16/deploy.py 15–35、61–94 把进程归属、版次、验收及回读等关键检查写成 assert。Python 优化模式可移除断言，发布脚本应使用明确异常并在隔离目录验证拒绝路径。本机已开放版本不能据此倒推曾跳过验收。

### 会话与历史兼容

- B/insurance_mcp.py 298–510 有 23 个业务工具定义，其中 3 个为方案或结果写工具。229–269、531–560 另有已弃用的 --assistant 和 3 个助手工具。R/app/published_mcp.py 23–75 仅 6 个只读工具，只有报价、查年与开发业务工具同名。scripts/start-reviewed-production.py 45–56 生成专用 MCP 路径和一段独立提示词；scripts/hermes-isolated-mcp-gateway.py 50–67 的受管 SOUL 和 Playbook 同步在另一个启动器中。
- B/main.py 65–105 按配置保留内嵌会话并注入 GatewayConversationService。B/insurance_gateway.py 413–423、468–476 对历史会话仍转交旧实现。B/app.py 454–459 另有产品级单轮对话入口，B/illustration_chat.py 30–54 直接执行模型。应先核实旧调用方、保留历史回读，再退役并行执行入口。
- B/insurance_gateway.py 119–137、155–171 要求网关 completed、有文本并且已存在 candidate。B/agent_runtime/insurance_plugin.py 124、174 负责准备及记录该回执。纯 MCP 路线无这个插件。B/isolated_session_state.py 41 的新存储目前只见测试引用，未接 main。直接把开发浏览器指向正式网关无法保证一轮正常落账。验收应覆盖增量、终态、工具证据、停止、刷新、重试和跨主体隔离。
- B/conversation_crawl.py 保留旧对话采集与路由，B/app.py 232、B/insurance_mcp.py 285、B/agent_runtime/insurance_plugin.py 56 仍接收旧参数。当前主入口不挂载该采集路由，.env.example 12–13 仍列开关。tests/test_conversation_crawl.py 182–183 通过替换路由测试该能力。可以先撤示例和无效参数，把仍需要的负向测试改为直接验证正式入口不允许写入，再清理旧模块。采集 Worker 继续独立保留。
- B/external_cash_value.py 8–12、88–104 仍识别旧 external_cash_value_fit 和新 cash_value_model；B/illustration.py 76–80 从标签识别历史趸交；B/products.py 196–211 候选筛选接受两种现价规则。删除前检查所有活动指针与可恢复版本的规则种类，迁移后对账。numeric-tables/v1 是对象路径版本，mapping-input-v1 是布局协议，与原生数值模型 numeric-table-v2 属不同层，不能按 v1 字样批删。

## 用户可见状态的失真

正式存档逐格汇总共 47 款、96 案、223 张表，表级缺项计数与逐格 gap 计数一致，合计 42 格，#217 有 40 格，#415 有 2 格。另有 #23 的 1 案、#265 的 4 案保证部分标为 partial，目录仍归“存档完整”。96 案的 publication_status 分别为 complete 47、estimated 47、partial 2。两种口径需要分列。

25 款 56 案保留 138 条 pending，含重复限制、历史问题和适用范围，不能逐条当作当前缺陷。R/app/app.js 545–552 对 refreshed 存档一律跳过 pending，仍显示实际缺格。585 另有保证状态。47 款的 current 和 refreshed 全部为真，64–66 的“新版”无法进一步筛选。建议冻结回执留存原貌，另把仍有效的限制整理成有证据、带适用条件、区分已解决和未决的摘要，同时供页面及 MCP 读取。

## 只维护最新实现的建议顺序

1. 明确单一产品版次登记，分别记录原件版本、解析修订、候选及审核、所用计算规则、正式发布、可用业务、限制和最后验证时间。用 47 款、33 款和 19 款做互斥状态回归，普通目录和产品身份另算。先校对现有可重现基线，不改已签封装。
2. 先统一正式 HTTP、MCP 和页面的输入、错误、公式分页、年度指标、保证标记和缺项；把正式服务需要的独有计算代码纳入同一个可构建源码目录。将原件引用、规则差异和条件限制按版次声明。打包器仅装配清单和依赖，停止改写 Python、JS 和 CSS。
3. 在隔离环境从当前接入流程新增一款，核验审核未通过时不可见，通过后可在同一版本的网页、工具、会话读回，换版后能按旧版回放。校对现有 47 款两种金额条件、所有 223 张存档表及证据，添加边界和负例。明确正式用户能用的只读范围，管理写工具保留独立授权。
4. 接通纯 MCP 的应用回执后迁移历史会话；验证同一请求的重接、工具失败和无插件成功回合。确认调用方已迁移，再撤 --assistant、旧插件和嵌入执行。旧注册、验收见证、原件和可回退镜像留作追溯，不进入新服务的在线选择分支。

以上按静态代码和已留存文件审计，未重发版、改业务实现或重新核算精算金额。可在原工作区的 `新开发/` 下运行 `.venv-python/Scripts/python.exe -B -X utf8 docs/0.项目整体/端到端审计-20261213/architecture_probe.py` 重采同类统计。

