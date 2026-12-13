# 外部 Codex 资料接入与本机消费

## 边界

外部 Codex 持有采集、候选库和发布对象写权限。生产者负责处理原件与修订，独立复核者只接收原件目录，在看到候选之前冻结自己的证据。协调者独立保存冻结摘要。两个角色使用隔离的工作目录和会话。程序检查姓名不同和摘要一致，不能证明两个操作者确实独立。不要把候选表、公式、Excel 或旧分数送给复核者。

本机 Hermes 只接收查询、演示、给付和方案工具。产品数值、公式、条款和说明书读取同一版发布清单。目录和来源诊断仍可显示未就绪产品，不能据此判定能试算。可保存客户方案和会话。管理端仍有抓取和解析接口，供外部操作者使用。部署时给网关使用只读库账号和仅能读取发布对象的凭据，禁止向 Hermes 传递管理端令牌、发布者凭据或通用终端工具。共用后端进程的工具隔离不能替代账号权限。

**切换前先发布存量产品。** 旧的 layouts、单表登记、公式记录均为候选输入。没有产品指针或现行 PDF 清单变更时，业务侧返回缺口，正文接口返回 409。正式切换需重启使用新代码的 API、原生 Gateway 和 MCP。没有自动重写历史记录。

## 操作顺序

在 `新开发/apps/backend-python` 下使用后端 Python 环境。设置接入进程独享的 DATABASE_URL、CRAWL_DATABASE_URL、MINIO_ENDPOINT、MINIO_PORT、MINIO_ACCESS_KEY、MINIO_SECRET_KEY、MINIO_BUCKET 和采集所需的 REDIS_URL。所有输出目录和证据文件按批次隔离。下面以 PowerShell 变量代表实际路径和数字 ID。

```powershell
$py = '../../.venv-python/Scripts/python.exe'
$ingest = 'baoxian_api.codex_ingestion'
& $py -m $ingest acquire $product $company $capture --goal '核对版次并接入已确认的产品附件'
& $py -m $ingest export $product $originals
```

已有现行原件的产品从 export 开始。acquire 沿用官方产品目录核对、采集和证据留存工具。只对已确认对应版次做正式接入。隔离评测附件不能直接进入产品库。

1. 复核者从 PDF 原件独立识别章节、表头层级、行列、表注、续表、单位、条件和计算规则。把业务结论写入独立目录的 review.json，按下文准备逐格或图片证据。
2. 运行 `& $py -m $ingest freeze $originals $blind`。记录返回的 pin，复核者保管原件及冻结目录的只读副本。重做基准时另开目录，记录原因。
3. 生产者执行下列命令，识别器输出只是初稿。Codex 根据原件坐标和可见内容解释条件、复核跨页关系、纠正错列和缺行。修订只在候选区生效。

```powershell
& $py -m $ingest parse $product $layouts
& $py -m $ingest numeric $work $task $pdf $layout --goal '核对计价、轴和适用范围，保留未决'
& $py -m baoxian_api.numeric_artifact_workflow publish $source $revisionLayout $result
& $py -m $ingest revise $product $brochureId $revision
& $py -m baoxian_api.formula_workflow extract $termsno --output-dir $formulaDir --numeric-artifact-id $rate --numeric-artifact-id $cash
& $py -m $ingest inspect $product --artifact $rate --artifact $cash
```

parse 默认复用已有布局。显式加 --force 会重算候选。numeric 适用于数值 PDF，每份独立执行。source 是与提交版本和布局字节匹配的数值来源回执。未修订的上游交接也可使用 `numeric_artifact_workflow normalize-handoff`。两个数值入口都只登记单表。revise 只用于说明书，接受 `baoxian_api.independent_audit revise` 或 `picture-revise` 生成的、与保存布局逐字节对应的修订。也可运行 `annotate <原布局> <决策文件> <修订文件>`，决策文件包含原布局的 input_sha256、unresolved 数组和以 table_id 为键的 reviews。每个 review 记录完整的 illustration_review 列路径、行轴、情景和来源。用 revise 应用修订，再对更新后的候选重核。合并时保留正文，重建分块与布局摘要。公式提取最后做，引用必须命中最终布局。登记快照发生变化就重新 inspect。

4. 生产者独立填写 candidate.json，将 inspect 的 inputs 原样带入。协调者对照同一 pin，先检查再发布。每次使用不同的报告文件名。失败时按冲突回查原页并修改候选，重跑受影响的步骤。不要通过放宽阈值、复制对方语义或填猜测值让结果通过。

```powershell
& $py -m $ingest check $product $blind $pin $candidate $checkReport --artifact $rate --artifact $cash
& $py -m $ingest publish $product $blind $pin $candidate $releaseReport --artifact $rate --artifact $cash
```

publish 每次重读并重新核验候选，先写不可变内容并读回，再按 export 时记录的 ETag 条件切换 `published/v1/<product_id>/current.json`。发布成功以命令返回的 release 和当前指针为准。检查报告本身不代表已发布。并发冲突需要重新导出并核对当前清单。归档原件、双方证据、冻结摘要、修订链和最终报告。

## 外部调用协议

acquire、numeric 和公式 extract 支持标准输入输出逐行 JSON。第一行返回任务与工具参数表。外部 Codex 每次提交一个动作，读到执行结果再决定下一步。工具只在当前任务中有效。示例为数值任务的查看动作，实际交付还需提交结果。

```json
{"name":"describe_numeric_layout","arguments":{"page":1}}
```

最后发 `{"finish":true}`。中断、空会话或没有有效提交均不能当作成功交付。也可传 --plan 调用 JSON 数组，此时遇到工具失败会停止。参数值可写 `{"$result":[0,"version_id"]}` 读取本轮第一个动作的返回字段。公式会话先调用 skill_view 读取 insurance-formula-extraction，再调用 list_formula_sources，按页取证、提交草稿。服务端无需模型配置。

## 证据约定

- review.json 包含 reviewer、documents、formulas、unresolved、not_applicable。documents 用文档号字符串索引，每项必须有 source_sha256、page_count、mode 和 semantics。缺少的 clause、prospectus、rate_table、cash_value_table 类型必须在 not_applicable 中逐一说明确实不适用的依据。没有公式须填写 no_formula_reason。无法确认的范围记入 unresolved，阻止发布。
- candidate.json 包含 product_id、author、inputs、documents、unresolved、not_applicable，适用时另填 no_formula_reason。documents 是文档号到生产者独立填写的 semantics 的映射。双方对照字段值和类型，只有全部一致才继续。
- numeric 模式另交 `<文档号>.jsonl.gz`，按物理页排序，每行一个独立重建的格，字段为 page、bbox、conditions、measure、status、value。bbox 为左上原点 PDF 点。金额使用十进制字符串。缺失格用 null，非适用符号另填 raw。所有行列轴与计价组合必须唯一。冻结时从原件字符坐标复取，核验时检查双向业务键、页码、边界和金额。无法可靠复取的旋转、叠印、乱码及特殊标记需要复核。semantics 记录计价、条件范围与续表依据。
- sections 模式的 semantics.sections 按原序列出 [起页,止页,标题,条号]。formulas 按待核规则排列，每项含 document_id、topic、title、definition、pages。pages 为 [文档号,物理页] 列表。definition 中 numeric_artifacts 的每项只填写 document_id 与 segment，数据库标识与快照摘要在发布端另行验证。独立公式表达不同、来源不完整或状态非 supported 时保留待核。表达一致也不能替代合同解释和算例测试。
- native 或 picture 模式的 semantics.tables 逐段列出 [页码,情景字段,列路径数组]。原生情景字段沿用独立核验的 facts 结构，图片情景采用 case 结构。复核者从原页独立填写，禁止从候选归一结果反推。图片另用 independent_audit picture-prepare 查看原页切片和字形图，填写 `<文档号>.pixels.json`。freeze 重建来源证据，check 重新按位置和业务键全量评分。混合版式或无法确证的表保留待核。
- 分红公告由外部在快照目录准备 `<key>.html`，运行 `python -m baoxian_api.codex_ingestion notice <key> <目录>`，核实后部署生成的 JSON 到 BAOXIAN_DIVIDEND_SNAPSHOT_DIR。业务请求不再实时抓取。已配置映射的说明书分红情景随产品发布预计算。

结构复核依赖独立证据的覆盖完整性。双方若遗漏同一业务范围，程序不能仅靠两份结果发现。新样本应保留独立原页复核记录，尤其是原件中的表外说明、跨页条件切换和隐含计价。
