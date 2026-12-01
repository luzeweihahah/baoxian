# Hermes Gateway 原生执行探针

> 状态：现行验证记录。项目基线 `a49e010`，Hermes 固定源码 `04be1bc06ba9fb3a7326679b0036bb65daaeda85`。覆盖 GW-01 与 GW-02 合成前置验证。

## 复跑

从仓库根目录运行 [探针](../../scripts/hermes-gateway-native-probe.py)。使用带有 Hermes 依赖和 `httpx` 的 Python，指定已解压的固定源码、该解释器的 `site-packages` 和两个尚不存在的运行目录。本次使用的源码 ZIP 的 SHA-256 为 `a02da83148b24d93a8a5cc4c7ba3b9db36c58922180627ed2c570bb59d1c6da4`。探针核对八个入口及关联模块的 SHA-256。

```powershell
& $hermesPython -I -B -X utf8 '新开发/scripts/hermes-gateway-native-probe.py' `
  --source $hermesSource --deps $hermesSitePackages `
  --run-dir '新开发/.runtime/gateway-native-probe/rotation-sse'
& $hermesPython -I -B -X utf8 '新开发/scripts/hermes-gateway-native-probe.py' `
  --source $hermesSource --deps $hermesSitePackages `
  --run-dir '新开发/.runtime/gateway-native-probe/inplace-sse' --in-place
```

每次运行都通过原生 `hermes gateway run --no-supervise` 启动两个独立进程。首进程回合完成后执行 Windows 强制终止，再用同一探针 profile、API Key 和模型端点重启。每个 profile 分开写入 `evidence.json`、`gateway-first.log`、`gateway-restart.log`、`probe-tool.jsonl` 和 SQLite 状态。父进程提供回环模型，子进程使用白名单环境与回环 socket 限制，模型仅获得合成 `fixture_quote` 工具。实际保险资料、服务和凭据均未参与。SQLite 查询仅在探针内用只读连接观察物理消息行。

## GW-01

- 两次完整探针均退出 0。原生 `GET /v1/capabilities` 在 `features` 下返回 `runs_idempotency={supported:true,durable:true,retention_seconds:86400}` 和 `run_unknown_resolution:true`。普通 Gateway 启动即初始化 launch profile 的 SessionAuthority，无需额外开启 canonical 模式。后者由 Gateway 启动源码及 `/v1/runs` 响应的 `admission_id`、`execution_generation` 与排队实测共同印证。
- `POST /v1/runs` 以同一 `Idempotency-Key` 和相同请求体重放，在首进程及重启后都返回 `202`、`replayed:true` 和同一个已完成 run。轮换组的 run 为 `run_1b1edd26bb2f4c079f30b88c8cedf45b`。重启后历史整份一致，重放未调用模型。同键更换输入在重启前后均为 `409 idempotency_key_conflict`。
- 回环模型同时挂起会话 A 首轮和会话 B 的一轮。观察到 A 首轮 `running`（generation 2）、A 次轮 `queued`（generation 为 null）、B 回合 `running`（generation 1）。A 次轮在 A 首轮释放后才进入模型，模型输入含 A 首轮历史，原生状态最终为 `completed`（generation 3）。探针未设置同会话执行锁。
- 模型在途时请求 `POST /v1/runs/{run_id}/stop`，返回 `stopping`，随后轮询为 `cancelled`，输出为等待模型期间中断，使用量为 0。轮换组的取消 run 为 `run_5a093a55bc4144e3982cfdc897bba845`。进程在回合进行中被杀后的恢复及 `unknown` 处置留给 GW-04。

## GW-02 压缩及工具引用

两组都用长合成消息触发原生阈值压缩。回环模型收到对 `probe-summary` 的真实摘要请求，`post_compaction` 记录 `kind=summarize`、`reason=turn_start_threshold`、估算 token `8771 → 3956`、移除 12 条消息。压缩后继续向原会话 ID 提交，合成工具通过原生 `conversation_id` 读出之前的金额 2000 和 `fixture:table-A`，跟随轮返回金额 3000、前次金额 2000 和同一依据引用。

| Hermes 配置 | 压缩根和 tip | 原生历史与物理行 |
| --- | --- | --- |
| `compression.in_place: false` | `api_1796135451_73f2a847` → `20261201_223113_c4aa41`。压缩 hook 同时给出旧段和新段。 | 原始工具结果行 `3` 仍存于根段（`active=1`）。通过根查询 `/api/sessions/{id}/messages?include_compacted=true` 时，原生 lineage 投影在 tip 下返回相同调用、时间及结果内容，消息 ID 为 `28`。后续工具结果为 `36`。 |
| `compression.in_place: true`（固定版默认） | `api_1796135448_7548ac55`。压缩 hook 的 `old_session_id` 为空。 | 活动历史移除原始工具结果行 `3`，物理行标为 `active=0`。归档视图返回原始行 `3` 和同一工具调用 ID 的另一条投影 `27`，后续工具结果为 `35`。 |

轮换组的续聊 run `run_95e7e0d8a6d644e6a969bd100e90c5e8` 仍在状态响应中报告提交的根段 ID，而工具与历史在新 tip 上。业务引用应使用独立的证据引用与工具调用标识，消息 ID 可作显示定位。历史展示可调用原生消息接口，由 Hermes 解析 lineage。归档视图出现相同工具调用的多条消息时，应按已知回合与调用关联业务回执。

## 插件关联方式

| 入口 | 实际可见字段 |
| --- | --- |
| `register_tool` 的普通 handler | `task_id`、`session_id`、`conversation_id`、`user_task`。轮换组的 handler 在续聊收到新段的 `session_id` 和原始根的 `conversation_id`。 |
| `pre_tool_call` hook | 另含 `turn_id`、`tool_call_id`、`api_request_id` 和工具参数。两次调用的 `turn_id` 不同，轮换后 `conversation_id` 仍相同。 |
| `/v1/runs/{run_id}/events` | 两轮都观察到原生 `tool.started`、`tool.completed` 带 `run_id` 和 `tool_call_id`，分别匹配插件 hook 的 `call_fixture_quote`、`call_fixture_after`。 |

插件内以当前 Gateway profile 和 `conversation_id` 查找已确认的产品、条件和证据引用。以 hook 的 `turn_id` 与 `tool_call_id` 记录本轮候选结果，必要时加段 ID 追溯。保险服务消费当前 run 的工具事件，在同一会话与回合范围内匹配插件回执，等原生状态完成后发布业务结果。SSE 关联在 Gateway 同一进程中实测，重启后的 durable 状态和已采集的关联需分别读回。探针使用了两个不同的模型调用 ID，重复 ID 时的关联、业务持久化及失败后发布联验留待后续。

源码核对入口为 `gateway/run_bootstrap.py`、`gateway/run_runtime.py`、`gateway/platforms/api_server_runs.py`、`gateway/platforms/api_server_authority_runs.py`、`agent/prompt_cache_scope.py` 和 `model_tools.py`。其中 `conversation_id(agent)` 使用原生压缩 lineage 根，需沿用 Hermes 对分支与委派的语义。

## Windows 与检查

- 已运行环境为 Windows AMD64、Python 3.11.16、`aiohttp 3.14.3`、`openai 2.24.0`、`httpx 0.28.1`。原生 HTTP Gateway、SessionAuthority、工具、摘要及取消均可用。已有 `nemo-relay 0.8.4` 初始化报告 `initialize() got an unexpected keyword argument 'additional_plugins_toml'`，探针覆盖的路径继续运行。Python 3.14.4 裸解释器缺 `ruamel.yaml`、`aiohttp` 和 `openai`，需要独立依赖环境。固定版 `pyproject.toml` 为支持平台的 3.14+ 声明 `nemo-relay>=0.11,<0.12`，Windows 3.14+ 对应 `pywinpty>=3.0.5,<4`。本票未安装该组合或验证 Relay 功能。
- 实际执行按上述两条命令，输出目录分别为 `rotation-sse` 和 `inplace-sse`。两份 `evidence.json` 的 SHA-256 分别为 `1c3bb984144f17d5f4851f451a12ae80ddad2e0872d7a6d9bea252f46bca8917`、`1a49f8c3a40182ba39f7249d7b5640c4a21b883a0a68c648f560089b175395b5`。
- 观察到的失败用于校正探针断言。按默认配置要求 tip 变化会失败。开启轮换后，要求归档视图仍投影原消息 ID 也会失败。最终按原地与轮换的实际公共行为验收两套断言，并额外核对 SQLite 原始行。未改 Hermes 或产品生产模块。
- 现有 `test_hermes_host.py` 回归 5 项通过，其中 3 项走固定 Hermes 和回环模型。使用现有 `hermes-smoke.py` 的进程内副本，仅放开其 Python 3.14 版本门槛以复用 Windows 3.11 依赖环境。仓库未发现独立文档检查入口，执行本文件的本地链接检查和 Git diff 检查。
