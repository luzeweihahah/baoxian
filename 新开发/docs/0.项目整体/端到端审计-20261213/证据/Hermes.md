# Hermes 端到端核验

核验日期为 2026 年 12 月 13 日。新开发当前工作树与实际运行的本机发布版 release-07 分开取证，后者摘要为 474976bbad0cc4f62161a61747b296127e685b331d33c436136f0e005739369c。下列相对代码路径从新开发起算，回执位于本文同目录。

## 决策结论

**直接开放对话仍有两处阻断。** 现行启动脚本指向的 Hermes 解释器在隔离复跑时无法发现保险工具。将解释器与依赖切为固定版本后，原生工具可用，但开发 API 和纯 MCP Gateway 的回合确认机制仍不相容。当前发布站点自身也没有挂载该对话 API。修复后再退役旧插件，先迁移它仍承担的回执职责。

| 实际走过的边界 | 结果 | 证据 |
|---|---|---|
| 现网本机 3001 加独立 stdio 客户端 | 6 项业务工具均调用成功。#16 查产品、公式证据、报价、指定年现价和带情景估算的 70 行演示分页。搜索全目录返回 47 项 | [MCP 回执](mcp-verification.json)、[异常与边界](edges.json) |
| 现网本机 8642 | 健康可读。实际进程树为 3.11，检查时没有发布 MCP 子进程。没有向其发起收费生成 | [进程记录](processes.json)、[默认日志统计](live-log-summary.json) |
| 按启动脚本隔离复现，3.11.16，模型替换为本机确定性服务 | 两次冷启动各做六个会话，均无工具调用。第二次逐次记录，模型收到的工具数六次均为零，但事件均以 run.completed 结束 | [首轮](loopback-no-tools.json)、[带诊断回放](loopback.json)、[启动日志](../../../../.runtime/audit1213/hermes/loopback-start.log) |
| 固定 Hermes 同一份源码，换 3.14.4 和对应锁文件依赖，再接 3001 | 6 个业务工具和 4 个资源、提示辅助入口可见，6 个会话各调用 1 个真实业务工具。可见工具开始、完成、正文增量、结束。按游标续读及同键重连成功，同键换内容返回 409 | [逐回合记录](loopback314.json) |
| 开发 FastAPI TestClient → 3.14 原生 Gateway → 发布版 stdio → 3001 | JSON、SSE 两次搜索均成功返回到模型，原生状态 completed。业务 JSON 返回 503，SSE 外层 200 先收到正文增量、最终 result.status 503。回看业务历史仍为 turn_failed，答案为空 | [双路径回执](bridge.json) |
| 临时失联期间的观测 | 01:07:07 至 01:07:17 访问 3001 连续三次被拒，MCP 暂停后续调用约一分钟。六次原生会话都标 completed。此时底层工具失败，与刚才的成功回放分开计 | [断路日志](../../../../.runtime/audit1213/hermes/loopback314-interrupted-start.log)、[会话状态](loopback314-interrupted.json) |

## 具体断点与修复验收

1. **P0 运行环境和启动验收。** scripts/start-reviewed-production.py 第 52–64 行指向本地 Hermes 3.11 虚拟环境和 web-agent-py311-deps。固定源 .runtime/hermes-04be1bc/gateway/run.py 第 1865 行导入 mcp_oauth，其 tools/mcp_oauth.py 第 730 行使用 threading.Lock 与 None 的联合类型，3.11 启动时触发 TypeError。gateway/run_bootstrap.py 第 804–806 行捕获异常且仅写 DEBUG，服务仍可健康。正式默认日志没有同一报错，mcp-stderr.log 在检查时仅有七次 ListToolsRequest，无业务 CallToolRequest。现有 .runtime/codex-cutover-20261212/hermes_tools.py 直接执行发现函数，绕开了这个导入。原生 /v1/toolsets 在 gateway/platforms/api_server.py 第 2411 行排除了默认 MCP，仅凭 enabled 为空不能判断业务工具是否加载。建议固化 3.14 与对应依赖，并把原生会话内实调一次真实只读查询、检查模型实际收到的工具和对应结果作为启动门槛。
2. **P0 业务回执契约。** apps/backend-python/baoxian_api/main.py 第 76–105 行仍组装 GatewayConversationService。insurance_gateway.py 第 155 行只在候选回执已经写入时接受原生成功。旧插件 agent_runtime/insurance_plugin.py 第 174 行写入候选，纯 MCP 模式不加载该插件。isolated_session_state.py 的 IsolatedSessionStore 目前只由测试引用。建议让 API 根据受信工具结果建立同租户、同会话、同回合的候选回执，校验后提交。开发网页 apps/web/src/InsuranceConversationPage.tsx 第 324–351 行在终帧更新会话并清除临时文本，因此用户可能先看到内容，随后只剩失败信息。验收同时检查原生状态、工具状态、JSON、SSE 终帧、刷新历史、取消和续读。
3. **P1 模型只看见部分证据。** #16 的 read_insurance_evidence 直接返回 4 个公式、47,555 字符。Gateway 把原文保存到文件，传给模型的内容共 2,511 字符，内含 persisted-output 标签。固定源码 tools/tool_result_storage.py 第 734–740 行提示使用 read_file 或 execute_code，两个工具在此配置均未开放。get_product 没有公式目录。按已知 formula_id=1 重取可缩至 9,911 字符。建议先返回责任及公式目录、页码和证据摘要，再按 ID 分页，不授予通用文件权限。[明细](evidence.json) 与 [模型实收开头](loopback314.json) 交叉验证。日志里的 truncated 字段仅检测英文截断关键词，判断转存以 persisted-output 标签为准。
4. **P1 无匹配和错误提示。** [编号搜索](search.json) 输入 16 返回 7 款，输入 #16 返回 0 款，输入臻裕人生能唯一命中。搜索无匹配时返回零段内容，未知产品仅返回 HTTP 404 和 MDN 链接，演示缺条件只返回 422 和链接，表索引越界为 list index out of range。见发布版 app/published_mcp.py 第 19、59–70 行。应保留同版业务原因、缺失参数、合法表范围和可继续动作。
5. **P1 开发能力与发布能力差异。** 开发业务 MCP 覆盖 23 个工具，含方案与结果、公司披露、话术、给付、原文等。已发布 MCP 只有六项，启动器另写短 SOUL，未接入开发六场景 Playbook。开发脚本的 --assistant 已弃用。正式站点的 app/published_server.py 第 117–191 行只包含产品和试算相关路由，/insurance 与 /api/insurance/chat 没有挂载。不能将开发端测试通过换算为发布能力。

## 评测覆盖

- [L3 隔离工具评测](../../../../.runtime/audit1213/hermes/l3/bc8730aed25141d7a35c1a77c25d76f5/report.md) 通过 5/6，精算、受控 WorkBuddy 兼容 SDK、保司资料、热更新及租户隔离通过。话术冻结集 Recall@3 为 24/24，盲集 21/24（87.5%，下限 85%），越域误召 3/10（30%，超过 15% 上限）。宠物、香港美元保单及航班延误问题被误配人身险话术。Route A 采用写好的重写及跳过决策，见 baoxian_api/evals/suites/l3_tools.py 第 435–466 行。
- [L4 冻结回放](../../../../.runtime/audit1213/hermes/l4/201a0d67427b4e48b6bd41883433a331/report.md) 共 37 条，均为 pending_review。本次未启用收费模型、Judge 和真实 WorkBuddy 桌面。历史 .runtime/eval-runs/full-run-20261207/deepseek_l4_adapter.py 第 61–70 行直接注入预设业务事实与话术，无法验证模型自主检索。
- 对照实验采用相同的 release-07 和同一只读服务。模型按固定顺序返回工具调用，每次会话仅验证一个工具，最后回固定文字。这能验证工具和流转，不能证明自然语言理解、引用忠实度或多轮推理能力。
- 复核已有回执可在新开发/.runtime/audit1213/hermes 运行 python -X utf8 check.py。重新跑真实链路需可读的同版发布目录及本机服务，verify_mcp.py、search.py、edges.py、evidence.py、loopback.py、loopback314.py、bridge.py 均在原始回执目录。3.14 试验使用 uv 从固定源码 uv.lock 导出的 [依赖清单](../../../../.runtime/audit1213/hermes/requirements.txt)，创建独立 gateway 虚拟环境。未修改业务实现、正式密钥、会话和数据库。
## 固定源额外集成测试

[原始回归日志](../../../../.runtime/audit1213/hermes/native-pinned.log) 记录 7 例，耗时 745.584 秒，4 通过，3 例未通过。unittest 输出 1 个断言失败与 3 个 error 记录，其中一例同时报超时及清理异常。

- 旧插件 6 例中给付、原文、重启压缩和流式、跨租户迁移 4 例成功。取消及强退场景在清理 host-gateway.lock 时出现 WinError 32。检查采集工具已退役的场景在等候 22 秒后超时，且清理时遇相同锁冲突。这两例不计为业务验收通过，也不能据此推断原文能力缺失。
- 纯 MCP 双主体测试运行至 apps/backend-python/tests/test_eval_l4_runner.py 第 476 行，仍断言应提交 1 条采集任务，实得 0。现行方向已退役这些工具，测试应断言无采集能力，再独立覆盖后半部分 SSE 恢复与重启。此处失败不能解释为应恢复采集工具。

三项独立链路复核不依赖该旧组合。相应本地命令为 python -X utf8 -m unittest test_eval_l4_runner.NativePureMcpMatrix test_insurance_gateway_native.NativeInsuranceGatewayTest -v，使用固定源码、3.14 Gateway 与独立的后端依赖。