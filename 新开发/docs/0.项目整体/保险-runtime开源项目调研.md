# 保险 runtime 开源项目调研

> 状态：现行调研记录
> 适用日期：2026-11-26
> 不要据此实施：是，设计取舍以确认后的接入规格为准

## 项目方向

Hermes 作为全项目 Agent 底座，首轮保留完整能力。保险 runtime 从调用方接收任务目标和资料范围，提供原件、既有 layout、业务工具及结果去向。Hermes 自主查证、修订 layout 并生成可统一存储的结果。首个场景是现金价值表和费率表，现有 PDF 解析与 layout 接口可作为证据入口。正式消费对象、持久化与发布边界待确认。 [Hermes 接入规格草案](Hermes-Agent接入规格.md) · [现有后端接口契约](后端Python接口与测试行为映射.md)

## 可参考的设计

GitHub 星标为本轮查阅仓库页时的约数。下表记录适用的设计，星标只作为项目采用度的线索。

| 项目 | 公开实现或文档 | 在本项目的参考点 |
| --- | --- | --- |
| **Hermes Agent** | 固定提交提供 `AIAgent.run_conversation()`、工具注册、工具执行回调与回合结果。 [Agent Loop](https://github.com/NousResearch/hermes-agent/blob/04be1bc06ba9fb3a7326679b0036bb65daaeda85/website/docs/developer-guide/agent-loop.md) · [工具接入](https://github.com/NousResearch/hermes-agent/blob/04be1bc06ba9fb3a7326679b0036bb65daaeda85/website/docs/developer-guide/adding-tools.md) | 直接复用执行循环。保险工具、任务上下文和结果交付由项目 runtime 装配。实际初始化、调用及清理仍需冒烟验证。 |
| **Orca** | 将 Run、Task 和 Dispatch 分开，Dispatch 表示一次执行并持有回报上下文。提供结果回执、任务信箱和可检查的工作区。 [官方仓库](https://github.com/stablyai/orca) · [编排契约](https://github.com/stablyai/orca/blob/48fcb4dfa59a0b145779a98f6d92c2890ef58262/docs/site/content/docs/cli/orchestration.mdx) · [恢复说明](https://github.com/stablyai/orca/blob/48fcb4dfa59a0b145779a98f6d92c2890ef58262/skill-guides/orchestration/references/recovery-and-cleanup.md) | 区分用户要完成的任务和 Hermes 的一次尝试，给多次尝试各自的输入版本、工作产物和回执。详见下方同版源码复核。 |
| **OpenAI Agents SDK**，约 30.9k 星 | 本地 `RunContext` 向工具和生命周期钩子提供依赖，模型通过提示、输入和工具结果按需获得内容。 [仓库](https://github.com/openai/openai-agents-python) · [Context 管理](https://openai.github.io/openai-agents-python/context/) | 业务工具共享文档版本、证据读取器和任务工作区。Hermes 可按需查指定页和区域，工具内部直接使用已绑定的读取能力。 |
| **Pydantic AI**，约 21.4k 星 | 支持工具依赖注入和基于 `RunContext` 动态提供工具集。 [仓库](https://github.com/pydantic/pydantic-ai) · [工具集](https://github.com/pydantic/pydantic-ai/blob/main/docs/toolsets.md) | runtime 可以根据随任务提供的资料补充能力。例如原件可用时提供区域取证、页面渲染与重提取。Hermes 自己选择工具与调用顺序。 |
| **OpenCode**，约 229k 星 | 应用可托管 Agent，提供显式会话、工作区和事件订阅。 [仓库](https://github.com/anomalyco/opencode) · [SDK 宿主、工作区与事件](https://opencode.ai/docs/build/sdk/) | 每次执行用工作区保存中间结果。记录基础 layout、修订及业务表的关联，使 Hermes 能继续使用修订版本，调用方能回看发生了哪些修改。 |
| **LangGraph**，约 45.4k 星 | 文档区分执行失败和回执丢失，并说明用幂等键保护存在副作用的重试。 [仓库](https://github.com/langchain-ai/langgraph) · [恢复与幂等](https://docs.langchain.com/oss/python/langgraph/fault-tolerance#retry-boundaries-and-idempotency) | 在有持久化写入后，提交结果可按任务和一次提交的标识查询。重试可先读回结果，避免同一次提交重复产生版本。 |

## Orca 同版源码复核

- 本机 `1.4.274` 对应官方提交 `48fcb4dfa59a0b145779a98f6d92c2890ef58262`。Orca 通过 ACP 启动完整的 Hermes 进程，为运行指定工作目录、profile 和指令，另外为共享工具进程传递会话身份。这是可参考的进程接入方式；项目业务工具接入仍通过 Hermes 的扩展点。固定 Hermes 快照与 Orca ACP 适配的实际兼容性待验证。 [启动定义](https://github.com/stablyai/orca/blob/48fcb4dfa59a0b145779a98f6d92c2890ef58262/src/main/hermes/hermes-acp-launch-spec.ts) · [会话工具环境](https://github.com/stablyai/orca/blob/48fcb4dfa59a0b145779a98f6d92c2890ef58262/src/main/hermes/hermes-session-tool-env.ts)
- Orca 把任务正文和宿主生成的身份、回报上下文合成投递指令，分别确认投递和执行开始，结算时核对当前 Dispatch。保险 runtime 可采用任务和执行尝试的关联记录，把业务工具实际提交的文件和数据作为结果。 [任务注入](https://github.com/stablyai/orca/blob/48fcb4dfa59a0b145779a98f6d92c2890ef58262/src/main/runtime/orchestration/workers/launch/worker-dispatch-preamble.ts) · [结果结算](https://github.com/stablyai/orca/blob/48fcb4dfa59a0b145779a98f6d92c2890ef58262/src/main/runtime/orchestration/db/dispatch-context/worker-report-settlement.ts)
- 人工复审可以借鉴 Orca 的差异批注，按原页、表格和坐标把反馈交回同一任务。重复提交可以借鉴 Orca 的持久回执。两项都是可按需求加入的外层能力。 [差异批注](https://github.com/stablyai/orca/blob/48fcb4dfa59a0b145779a98f6d92c2890ef58262/docs/site/content/docs/review/annotate-ai-diff.mdx) · [持久回执](https://github.com/stablyai/orca/blob/48fcb4dfa59a0b145779a98f6d92c2890ef58262/src/main/runtime/orchestration/db/mutation-receipts/mutation-receipt-store.ts)

## 与首切片的关系

建议让一次运行持有任务范围、基础 layout 及原件引用，允许 Hermes 在同一任务中回查 PDF、修订网格或上下文、重新读取修订产物并转换为业务表。运行记录带基础 layout 标识、修订涉及的范围和原件证据。用 #378 第 2 页验证真实上下文错绑，用受控漏格样本验证区域重提取后能继续完成任务。业务正确性由样本原件核对，程序验证输入、坐标范围及引用存在性。

设计可先用单次本地调用及可读取的产物验证。是否由最终业务表作为查询入口、是否在首轮写入现行存储、以及正式版本何时产生，均需结合 grilling 和项目改动协议确认。
