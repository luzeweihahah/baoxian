# L2 条款公式评测夹具

> 状态：现行

`counterexamples.json` 提供独立布局、合规草稿和逐项改动。测试会在内存中加入正确的冻结哈希，先验证合规草稿通过，再检查每个反例的失败原因。

- **#140 国寿鑫颐一生终身寿险（分红型）**。原件 9 页，核对第 3 页身故保险金额年增 1.75%、第 3–4 页的身故保险金取大分支、第 7 页的未成年人累计身故保险金限额。限额由监管规定，条款未列数值。单段与跨段依赖回放使用同一版原件。
- **#384 泰康福寿延年 2026 养老年金保险（分红型）**。原件 8 页。第 3 页身故给付以首个领取日零时为界，现金价值后的小字 5 对应同页脚注。第 4 页自杀免责有无民事行为能力人但书。第 5 页核对退付表两个数据行的事项、合同状态和收款方，宽限期满日 24 时的中止门槛，以及满两年无复效协议、保险人解除后的「中止之日」现金价值。未成年人适用限额保留为受影响分支的明确缺项，评分为 `pending_review`。
- **20–40+ 页复杂长条款**。长条款模板保留页面计划、共享定义、续表和尝试字段。真实长条款及对应金标尚未冻结，放量标志为 false。

两个短条款目录内的 PDF 和布局来自已有本机留存。文件哈希与留存准备回执一致。金标是经原页核对的定向抽样，每条断言包含责任键、结构化条件和必需引用。布局状态均为 `completed_with_warnings`，金标草稿的业务覆盖逐项记录，页面交付 `complete` 为 false。

## 回放入口

后端目录运行 `python -X utf8 -m unittest discover -s tests -p test_eval_l2_formula.py -v`。自定义评测通过 `register_l2_formula(registry, case_index)` 注册到 EV-01 的 `SuiteRegistry`。案例索引支持 `draft`、`manifest` 和 `compare`，路径相对于索引目录。评测使用 `frozen/replay`。

`l2-clause-manifest-v1` 里的 `identity` 绑定来源、产品、文档、版次、布局版本及原件和布局文件的 SHA-256。所有留存文件通过 manifest 目录内的相对路径读取。计划页与 PDF 页号一致，从 1 开始。格坐标从 0 开始，范围右端为开区间；引用跨多个物理格时逐格提供引文。坐标采用布局标准页坐标，也支持原始页文本的半开字符区间及对应引文。

每段记录 `planned_pages`、共享块 `shared_definitions` 和续表 `continuation_refs`。段输入字节由 `segment_input` 生成，包含选定页和冻结块／表；段输出为公式草稿 JSON。尝试记录输入和输出的 SHA-256 及事件文件，`selected_attempt_id` 指定参与合并的尝试。失败重试可以保留无输出的尝试及其事件。相同结果键的等价结果合并证据，差异候选随复核回执保留。

事件文件为 JSONL。可信采集器记录 `model_payload` 的 `attempt_id`、`direction`、`sha256` 和 `complete`，以及 `attempt_end` 的 `attempt_id`、`status`、`elapsed_seconds`。这两类事件用于确认送达和正常结束。工具日志中的 `truncated` 计为日志裁剪；显式载荷不完整或达到上下文／生成上限计为模型截断。缺载荷回执时保留待核。

`usage` 事件记录包含缓存读写的 `input_tokens`、`output_tokens`、`cached_tokens`、可选的 `cache_write_tokens` 及同一计价币种的可选 `cost`。也可读取留存 Headless 的逐步 usage，同一尝试使用一种口径。成本汇总标示 `cost_complete`，并保留尝试耗时及 P50/P95。
