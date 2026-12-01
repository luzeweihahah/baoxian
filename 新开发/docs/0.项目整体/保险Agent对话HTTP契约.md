# 保险 Agent 对话 HTTP 契约

> 状态：现行。供独立网页与本机 WorkBuddy 适配使用。

## 启用与身份

设置可写的 `INSURANCE_CONVERSATION_DIR`，使用绝对路径并在重启后保留同一位置。新部署按下文配置 Gateway。进程内对话和产品详情对话由 `ILLUSTRATION_PROVIDER_CONFIG` 启用，其 Python 环境需能导入[固定 Hermes 源码及依赖](Hermes-Agent接入规格.md)。服务默认监听 `127.0.0.1:3001`。所有下列请求均携带 `Authorization: Bearer <INTERNAL_API_TOKEN>`，同一服务访问令牌映射到首轮本机用户。客户端保存会话与请求 ID。

Hermes 的原生会话 ID 与原生历史供网页和 MCP 共用。项目库保存产品、条件、结构化结果、证据、请求指纹和回合状态。目录包含应用 `conversations.sqlite3`、应用会话锁及隔离的 `hermes-home/state.db`。首次启动写入专用 Hermes 配置，使业务工具直接可见，并关闭额外的自动标题模型调用。回合只提供只读业务工具。重启后按最后一次完成回合的原生消息边界续接，保持助手调用及工具结果配对。模型失败或进程中止的原生后缀会在下一次调用前归档退出活动历史。首轮固定活动历史并关闭压缩，超出模型可用上下文时可开启独立新会话。这些活动历史边界适用于进程内对话。

### Gateway 执行

配置 `INSURANCE_CONVERSATION_DIR` 后，新会话默认走 Gateway 原生 `/v1/runs`。API 需要 `INSURANCE_GATEWAY_API_KEY`，地址默认是 `http://127.0.0.1:8642`。已建立的进程内会话继续通过原入口读回和续接，请保留 `ILLUSTRATION_PROVIDER_CONFIG`。已有进程内会话可能是 Hermes `cli` 来源，固定版 Gateway 拒绝直接向该来源提交原生 run。两种会话使用同一 API、项目库及原生会话 ID。

为 `INSURANCE_CONVERSATION_DIR/hermes-home` 准备专用 `config.yaml`，使用已授权的模型及网关环境。启动脚本会校验固定 Hermes 源码和以下必需配置。试算插件直接复用后端的目录、公式和现价读取服务。向 Gateway 进程提供与 API 相同的 `INSURANCE_CONVERSATION_DIR`、产品及采集库连接、MinIO 读取配置和 `INSURANCE_GATEWAY_API_KEY`。数据库和 MinIO 配置参见 [项目运行说明](../../README.md#运行与测试)。

```yaml
platform_toolsets:
  api_server: [insurance_read]
plugins:
  enabled: [baoxian-insurance]
memory:
  memory_enabled: false
  user_profile_enabled: false
tools:
  tool_search:
    enabled: 'off'
auxiliary:
  title_generation:
    enabled: false
  background_review:
    enabled: false
compression:
  enabled: true
```

使用可导入后端依赖与固定 Hermes 依赖的 Python，从仓库根目录启动 Gateway。脚本在专用 profile 内安装业务插件入口，Gateway 默认绑定 `127.0.0.1:8642`。API 进程设置 `INSURANCE_GATEWAY_URL=http://127.0.0.1:8642` 及相同的 `INSURANCE_GATEWAY_API_KEY` 后按原方式启动。网页和 MCP 继续使用原业务 API 令牌。

```powershell
& $hermesPython -B -X utf8 '新开发/scripts/hermes-insurance-gateway.py' --source $hermesSource
```

Gateway 对同会话的不同请求按原生队列顺序执行。后端暂时失联或回合超出等待时间时返回 HTTP 202。读回会话可检查状态。未取得原生 run ID 时，在首次提交后 24 小时内按原输入及同一个请求键重试。收到明确的已排队回执时等待原生回合重新绑定。取消由当前网页连接触发并交给原生 stop，强杀后由原生 admission ID 和执行代数处理 `unknown`。失败和中断回执仍以原有 HTTP 状态返回。Gateway 回执另带最终的 `gateway_status`，只有原生 run 完成时可发布已绑定的业务结果。

压缩和历史归档由 Hermes 负责。原生 `GET /api/sessions/{id}/messages?include_compacted=true` 随 lineage 读回旧消息和工具结果。网页和 MCP 从同一份 Hermes 原生历史读回完成回合的问答。项目库按原生消息时间和回复摘要关联业务回执，完成后清除待提交输入。新提交的确认丢失时，系统短期保留请求输入以按原键接回同一 run。插件按原生 run、回合及工具调用保存引用，模型重复使用工具调用 ID 时仍可区分。

隔离测试从 `新开发/apps/backend-python` 运行。设置固定源码与依赖路径，测试会自行创建临时 Hermes profile 和业务 SQLite，调用回环合成模型。若后端与 Hermes 依赖位于不同目录，通过 `BAOXIAN_TEST_INSURANCE_DEPS` 指定后端依赖目录。测试覆盖公共 HTTP 和原生 Gateway，GW-03 的环境和结果见[双入口验收记录](保险Agent双入口开发规划.md#gateway-执行迁移)。 [原生探针](Hermes-Gateway原生执行探针.md)

```powershell
$env:BAOXIAN_TEST_HERMES_SOURCE = $hermesSource
$env:BAOXIAN_TEST_HERMES_DEPS = $hermesSitePackages
& $hermesPython -B -X utf8 -m unittest discover -s tests -p 'test_insurance_gateway*.py' -v
```

## 提交回合

`POST /api/insurance/chat`

```json
{
  "request_id": "a-client-generated-uuid",
  "message": "男，0 岁，趸交 2000 元，第 0 年末退保有多少？",
  "conversation_id": null,
  "product_id": 4
}
```

- `message` 是 1–4000 字符的用户消息。`request_id` 是客户端生成的 1–128 字符请求键，每个新输入使用一个新键。
- 省略或传入 `null` 的 `conversation_id` 由 Hermes 生成新 ID。首轮请求键关联该 ID，供响应丢失时重试。需要续接时传入服务返回的 ID。接口只接受 Hermes 原生 ID。已有会话可从列表选取其原生 ID，旧业务 ID 和未知 ID 返回 404。
- `product_id` 可省略，服务会沿用会话产品，或让 Agent 查找候选并确认。传入库内正整数产品 ID 会明确选择该版本。产品切换清除此前的条件，当前回合成功后发布新状态。
- 首个请求收不到响应时要按原输入重试，包括相同请求键。服务已响应后也可用该会话 ID 重试同一请求。服务对比同一会话内请求键对应的消息与产品 ID，复用完全相同的回执。同键改输入返回 409。Gateway 会话中的新请求由原生队列接纳。进程内会话忙时返回 409，可在回合结束后重试。

成功返回 HTTP 200 和一个回合对象。回执字段如下。

| 字段 | 类型或含义 |
| --- | --- |
| `conversation_id`, `turn_id`, `request_id` | 会话、单次执行及客户端请求键，均为字符串 |
| `message`, `answer` | 完成回合的原用户消息及 Agent 文本答复，均从 Hermes 原生历史读回。未完成回合返回空 `message` 和 `null` 答复，保留状态与错误 |
| `status` | `running`、`completed`、`failed`、`interrupted` |
| `product_id`, `conditions` | 当前选择的产品 ID（可为 `null`）和确定性试算接口接受的条件对象 |
| `candidates` | 本轮目录搜索候选。每项有 `product_id`、`name`、`company`、`filing_number`、`sales_status` |
| `result` | 本轮最后一次当前产品试算的完整结果，含年度 `rows`。条件不足时也可返回结构化结果。未试算为 `null` |
| `evidence` | 回合读回的证据和试算来源。可包含公式与原件引用、现价表及计价基数、费率产物与格坐标、给付事件摘要。先前回合的证据可随历史读取 |
| `missing`, `gaps` | 缺失输入字段及业务缺项说明，均为字符串数组 |
| `started_at`, `finished_at`, `error` | UTC ISO 时间，未结束时 `finished_at` 为 `null`。失败或中断时 `error` 含 `code` 和 `message`。原生完成历史暂不可读时，接口返回 503 `history_unavailable` |

| HTTP | 含义 |
| --- | --- |
| 202 | 相同请求仍在执行，返回 `running` 回执。可查历史或重试同一请求 |
| 400 | `validation_error`，参数有误 |
| 401 | `unauthorized`，缺少令牌或令牌错误 |
| 404 | `conversation_not_found`，或显式选择的产品不存在（`not_found`） |
| 409 | `conversation_busy`，或同一请求键的输入发生变化（`request_conflict`） |
| 503 | `conversation_unavailable` 表示未配置服务。其余为终态回合对象，`error.code` 为 `turn_failed` 或 `turn_interrupted`。提交新请求键可再次尝试 |

## 历史和直接试算

- `GET /api/insurance/conversations?limit=50&offset=0` 返回 `{items: [...]}`。每项含 `conversation_id`、`updated_at`、`product_id`、`conditions`。按 Hermes 原生会话活跃顺序分页，`limit` 范围 1–200。
- `GET /api/insurance/conversations/{conversation_id}` 返回同一会话对象及按提交顺序排列的 `turns` 回执数组。中断或失败的回合仍可见。Gateway 模式下，API 重启后仍可查询 Gateway 正在执行的回合。Gateway 在途退出时通过原生运行状态恢复。
- 直接试算继续使用 `POST /api/products/{product_id}/illustration`。产品详情单轮对话继续使用 `POST /api/products/{product_id}/illustration/chat`，输入仍为 `{question, conditions}`。

## 网页流式回合

网页为同一个 POST 对话接口发送 Accept: text/event-stream。Hermes 模型文本增量由 delta 事件返回，字段为 text。result 事件承载 status 与 body，其中 status 是等价 JSON 请求的 HTTP 状态，body 是已保存回执或错误。连接存活期间发送 SSE 注释作为心跳。网页停止生成或连接断开后，服务用 Hermes 原生硬中断尝试结束该回合。回合最终状态以历史或相同请求键读回为准。

## 本机 MCP 与 WorkBuddy

先按上面的配置启动本机 API。从 `新开发/` 用将供 WorkBuddy 启动的 Python 安装官方 SDK 可选依赖。

```powershell
& .\.venv-python\Scripts\python.exe -m pip install './apps/backend-python[mcp]'
```

在 WorkBuddy 的自定义连接器添加本机 stdio 配置。替换 `command` 为安装了可选依赖的 Python 绝对路径。通过 WorkBuddy 的凭据配置为子进程注入 `INTERNAL_API_TOKEN`，值与本机 API 相同。使用连接器包的 token 模式时，在 `token-schema.json` 中声明同名字段。模型凭据保留在 Hermes 执行环境中。 [WorkBuddy 连接器规范](https://open.workbuddy.cn/docs/connector)

```json
{
  "mcpServers": {
    "insurance-agent": {
      "type": "stdio",
      "command": "C:/path/to/新开发/.venv-python/Scripts/python.exe",
      "args": ["-m", "baoxian_api.insurance_mcp"],
      "env": {
        "INSURANCE_MCP_BASE_URL": "http://127.0.0.1:3001",
        "INTERNAL_API_TOKEN": "${INTERNAL_API_TOKEN}"
      },
      "timeout": 300000
    }
  }
}
```

`INSURANCE_MCP_BASE_URL` 默认是 `http://127.0.0.1:3001`。自定义地址使用回环 IP 与端口。网关使用固定 API 路径，禁用代理和重定向。标准输出用于 MCP 消息。

| MCP 工具 | 输入与用途 |
| --- | --- |
| `insurance_chat` | `request_id`、`message`，可选 `conversation_id`、`product_id`。提交新回合或按原输入重试 |
| `list_insurance_conversations` | 可选 `limit`、`offset`。列出最近会话及当前产品和条件 |
| `read_insurance_conversation` | `conversation_id`。读回会话回合与证据 |
| `insurance_illustration` | `product_id`、`conditions`。直接试算并返回结构化结果 |

工具在 `structuredContent` 返回 HTTP JSON 对象，并同时提供 JSON 文本。HTTP 202 以正常工具结果携带 `running` 回执。HTTP 错误标记为 MCP `isError` 并保留服务的错误对象或失败回合回执。连接失败或超时使用网关错误码 `service_unreachable` 或 `service_timeout`。

从网页复制会话 ID，在 `insurance_chat` 输入该 ID、新请求 ID 和追问。原请求响应丢失时，用同一请求 ID 和原输入重试。断开 MCP 连接或重新启动子进程后，仍可使用同一会话 ID 续接，并在网页读回追加回合。

从 `新开发/apps/backend-python/` 运行官方 SDK 客户端测试。测试启动独立的本机 HTTP 服务，使用隔离会话目录和受控模型回执。

```powershell
& ..\..\.venv-python\Scripts\python.exe -m unittest discover -s tests -p test_insurance_mcp.py -v
```
