# L4 黄金场景与配对评测

> 状态：现行

`gold.json` 覆盖六种保险咨询、UP-19 偿付轻量投影、UP-20 官网全名年度和累计口径、UP-21 错版防串及拒答边界。友邦更正版数据与上游验收口径一致，标为「受控」的产品、金额、条款和红利字段用于离线回放。`failures.json` 留存固定 Rubric 的典型失败样本。

每例固定一个证据层。`tool_exclusive` 由模型查工具，裸模型可诚实拒答。`shared_evidence` 向三臂提供同份证据。Judge 在每臂之后收到相同问题、金标证据与 Rubric，以及该臂正文和同回合召回候选。结构化核验覆盖率、正文结论和人工门禁分别记录。

五组话术对照复用同一业务回执。正确候选以种子 `DIV_NON_GUARANTEED` v1 的正文作为对照集当前版 v2，旧版是对照集内的受控历史内容。报告分别记录调用、召回、采用和采用后污染。`script_adopted` 为 null 表示召回后的采用待核。固定 SOUL 开关配对检查业务回执指纹，指纹不同的样本缺少话术归因条件。五组对照另行报告指纹一致性。

## 命令行

在 `新开发/apps/backend-python` 下使用后端 Python。

```powershell
python -X utf8 -m baoxian_api.evals run --suite l4_agent --resource-mode frozen --model-mode replay
python -X utf8 -m baoxian_api.evals run --suite l4_agent --resource-mode frozen --model-mode loopback --judge --judge-config judge.json --l4-budget budget.json
python -X utf8 -m baoxian_api.evals report <run目录>
```

`--tag` 接收场景 ID 或证据层名，`--max-cases` 在配对前限制所选黄金样本数。默认写入 `新开发/.runtime/eval-runs`。请求前写入版本、配置和预算上限 `meta.json`。运行后写入 `cases.jsonl`、`summary.json` 和 `report.md`，臂间结果可在 `summary.json` 的 `pairs` 查看。省略 Judge 时正文计待复核，高风险行标记 `manual_gate`。

Judge JSON 配置为 `base_url`（含版本路径）、`model`、`api_key_env`、`max_input_tokens`、`max_output_tokens`、`input_price_per_million`、`output_price_per_million` 和可选 `currency`。HTTP 请求采用 OpenAI 兼容的 JSON 结果契约。回环可以使用零价格及无密钥的模型。

预算 JSON 含 `per_case`、`batch` 和 `concurrency: 1`。前两项分别含 `tokens`、`calls`、`seconds`、`cost`。每个臂内的作答和 Judge 共用一例预算。调用前按上限预留，完成后按实际用量计价，异常且无用量回执时按预留量记录。HTTP 402/429 触发批次停止，耗额失败、未执行与正文待复核各有独立计数。

## 作答适配器

回环省略 `--l4-adapter-config` 时回放作答，只将已启用的 Judge 发往本地 HTTP。真实 Ablation 通过 `--model-mode provider --resource-mode isolated_write --isolation-config … --provider-config … --l4-budget …` 连接本机受预算约束的作答适配器。配置字段为回环 `endpoint`、`api_key_env`、`model`、`sampling`、`request_ceiling`。真实跑批还需登记 `hermes_revision`、`tool_version`、`seed_version`、`index_version` 和 `currency`，两端共用计价币种。单请求上限含 `tokens`、`cost` 和包含内部重试的 `calls`。

作答适配器接收一次 POST，字段包括 `question`、`case_id`、`profile`、`model`、`sampling`、`evidence`、`scripts_enabled`、`script_override`、`soul_sha256`、`isolation_fingerprint`、`ceilings` 和 `timeout_seconds`。适配器在真实模型调用前按预算限制内部调用、保持独立上下文并核对已装载提示。返回 `configuration`（与请求一致的 profile、SOUL 哈希、话术开关及隔离指纹）、`turn`（EV-05 终结回合和可信回执）、`usage`（tokens、calls、cost）。回执的候选需包含正文或模板以供审阅采用。两种 HTTP 契约由回环测试覆盖，作答适配器的实际部署及收费基线留待 EV-07 联验。
