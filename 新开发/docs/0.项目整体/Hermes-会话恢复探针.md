# AC-03 Hermes 原生会话恢复探针

> 状态：现行验证记录。保险 Agent 双入口基线 `9505d4b`，Hermes 固定源码 `04be1bc06ba9fb3a7326679b0036bb65daaeda85`。

## 复跑

从仓库根目录运行 [探针](../../scripts/hermes-session-probe.py)。`$hermesSource` 指向已解压的固定 Hermes 源码，`$hermesPython` 指向有 Hermes 依赖的 Python，`$newRunDir` 指向尚不存在的短路径。可用 `--deps` 加载独立的依赖目录。探针校验三个源码入口的 SHA-256，本次使用的本机 ZIP 带有完整提交号，ZIP SHA-256 为 `a02da83148b24d93a8a5cc4c7ba3b9db36c58922180627ed2c570bb59d1c6da4`。

```powershell
& $hermesPython -I -B -X utf8 '新开发/scripts/hermes-session-probe.py' `
  --source $hermesSource --run-dir $newRunDir
```

父进程启动回环模型，并依次等待两个独立子进程退出。子进程从白名单构造环境，使用独立 `HERMES_HOME` 和合成凭据。运行目录保存 `first.json`、`second.json`、`requests.json` 和原生 `hermes-home/state.db`，模型记录只含本次合成样例。业务库、真实模型及共享 Hermes 配置均未参与。

## 结果

- 两次完整正向运行均通过。最终运行使用 Python 3.11.16、OpenAI SDK 2.24.0 和现有 Hermes 依赖，PID 为 `4668 → 41988`。五次 HTTP 请求全部发往 `127.0.0.1` 的 `/v1/chat/completions`。
- 首轮注册 `ac03_lookup_sample` 并实际执行一次。参数为 `{"sample":"fixture-17"}`，返回金额 `42.00` 和来源 `fixture-17 / 第 3 页 / B4`。助手调用和工具结果使用相同的 `call_ac03_basis`，两条消息相邻。第二进程从原生存储读到同一对消息和原始内容，回环模型在收到这对历史后返回 `Table fixture-17.`。
- 首轮原生历史 4 条，恢复后 6 条，前 4 条逐项一致。两次 `AIAgent.close()` 都将该会话标为 `agent_close`，显式 `reopen` 清除结束时间并允许续接。新会话问同一句话得到 `No prior table.`，其历史和模型请求均无首轮消息或工具证据。
- 未知会话在调用模型前由探针入口根据 `sessions.get` 拒绝。独立失败会话收到 HTTP 400，Hermes 返回 `format_error` 且 `failure_retryable=false`，已恢复会话的历史逐项保持一致。将探针的 `history=prior` 改为 `history=None` 后重复同一命令，出现预期失败 `resumed turn failed: No prior table.`。同一会话 ID 和显式 `reopen` 仍需搭配历史载入。
- 原有 `test_hermes_host.py` 5 项通过，其中 3 项经过真实 Hermes 回环执行。回归使用现有 `hermes-smoke.py` 的临时副本，指向当前工作树的测试目录，并放开 Python 3.14 版本门槛以复用本机 3.11 环境。机器上的 3.14 试跑缺少 `ruamel.yaml`。3.11 环境的 `nemo-relay` 0.8.4 在启动时记录了可恢复的兼容告警，以上结果仅覆盖此处运行的会话和工具路径。

## 接入判断

原生 SQLite 已满足本次短会话读回。建议用 `persistence_assembly.open_persistence(profile_scope())` 打开独立 profile 的原生存储，通过 `AIAgent(persistence=store, session_id=...)` 写入。恢复时用 `store.messages.read_conversation(ConversationRequest(repair_alternation=True, include_row_ids=True))` 读回指定会话，逐条调用 `as_openai_message()`，再传入 `run_conversation(conversation_history=...)`。调用方负责 `store` 的生命周期，先关闭 Agent，再关闭 store。固定版本已弃用旧的 `hermes_state.SessionDB` 外观，源码标记移除版本为 v0.27.0。项目仍需管理会话归属、业务引用和请求幂等，本票提供存储选择证据，供后续确认。

源码已有旧工具输出裁剪、保留首尾并总结中段、原地归档压缩及会话续接链。`ConversationRequest` 默认使用 `TranscriptView.ACTIVE`，对话投递与包含压缩行的审阅视图用途不同。产品接入若启用压缩，应验证 `store.lineage.resolve_resume_target`、活动历史和证据引用读回。此次短探针未触发压缩，也未覆盖中途强杀、负载或跨入口服务重启。
