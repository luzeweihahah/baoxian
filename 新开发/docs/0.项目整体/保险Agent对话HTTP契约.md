# 保险 Agent 对话 HTTP 契约

> 状态：现行。供独立网页与本机 WorkBuddy 适配使用。

## 启用与身份

配置 `ILLUSTRATION_PROVIDER_CONFIG` 及 `INSURANCE_CONVERSATION_DIR`，再启动本机 API。前者复用产品详情试算对话的 provider JSON，后者为可写的专用目录，建议用绝对路径并保留在重启后的同一位置。后端 Python 需能导入[固定 Hermes 源码及依赖](Hermes-Agent接入规格.md)。服务默认监听 `127.0.0.1:3001`。所有下列请求均携带 `Authorization: Bearer <INTERNAL_API_TOKEN>`，同一服务访问令牌映射到首轮本机用户。客户端保存会话与请求 ID。

Hermes 的原生会话 ID 与原生历史供网页和 MCP 共用。项目库保存产品、条件、结构化结果、证据、请求指纹和回合状态。目录包含应用 `conversations.sqlite3`、应用会话锁及隔离的 `hermes-home/state.db`。首次启动写入专用 Hermes 配置，使业务工具直接可见，并关闭额外的自动标题模型调用。回合只提供只读业务工具。重启后按最后一次完成回合的原生消息边界续接，保持助手调用及工具结果配对。模型失败或进程中止的原生后缀会在下一次调用前归档退出活动历史。首轮固定活动历史并关闭压缩，超出模型可用上下文时可开启独立新会话。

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
- 首个请求收不到响应时要按原输入重试，包括相同请求键。服务已响应后也可用该会话 ID 重试同一请求。服务对比同一会话内请求键对应的消息与产品 ID，复用完全相同的回执。同键改输入返回 409。另一个请求在会话执行中提交返回 409，客户端可以先读取历史再重试。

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
- `GET /api/insurance/conversations/{conversation_id}` 返回同一会话对象及按提交顺序排列的 `turns` 回执数组。中断或失败的回合仍可见。服务进程退出时留下的执行态，在读取该会话或提交下一轮时转为 `interrupted`。
- 直接试算继续使用 `POST /api/products/{product_id}/illustration`。产品详情单轮对话继续使用 `POST /api/products/{product_id}/illustration/chat`，输入仍为 `{question, conditions}`。

## 网页流式回合

网页为同一个 POST 对话接口发送 Accept: text/event-stream。Hermes 模型文本增量由 delta 事件返回，字段为 text。result 事件承载 status 与 body，其中 status 是等价 JSON 请求的 HTTP 状态，body 是已保存回执或错误。连接存活期间发送 SSE 注释作为心跳。网页停止生成或连接断开后，服务用 Hermes 原生硬中断尝试结束该回合。回合最终状态以历史或相同请求键读回为准。

## 本机 MCP 与 WorkBuddy

先按上面的配置启动本机 API。从 `新开发/` 用将供 WorkBuddy 启动的 Python 安装官方 SDK 可选依赖。

```powershell
& .\.venv-python\Scripts\python.exe -m pip install './apps/backend-python[mcp]'
```

在 WorkBuddy 的自定义连接器添加本机 stdio 配置。替换 `command` 为安装了可选依赖的 Python 绝对路径。通过 WorkBuddy 的凭据配置为子进程注入 `INTERNAL_API_TOKEN`，值与本机 API 相同。使用连接器包的 token 模式时，在 `token-schema.json` 中声明同名字段。模型凭据保留在 HTTP 服务的 provider 配置中。 [WorkBuddy 连接器规范](https://open.workbuddy.cn/docs/connector)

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
