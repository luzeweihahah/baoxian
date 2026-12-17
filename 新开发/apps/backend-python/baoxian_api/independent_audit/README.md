# 原生文字利益演示表独立复核

适用输入为说明书原 PDF 和含 illustration_review 的 document-content 快照。从 apps/backend-python 运行，使用项目虚拟环境，额外依赖组为 independent-audit，已装 OCR 依赖的环境也可用。

```powershell
$python = '../../.venv-python/Scripts/python.exe'
$hash = & $python -m baoxian_api.independent_audit freeze original.pdf witness.json
if ($LASTEXITCODE -ne 0) { throw '生成基准失败' }
& $python -m baoxian_api.independent_audit check witness.json $hash candidate.json report.json
# 需要返修时保留原件和原报告，生成单独的复核候选
& $python -m baoxian_api.independent_audit revise original.pdf candidate.json revision.json
if ($LASTEXITCODE -ne 0) { throw '生成候选失败' }
& $python -m baoxian_api.independent_audit check witness.json $hash revision.json recheck.json
```

- freeze 只收 PDF 和新文件路径。逐页渲染，按水平和垂直分隔线恢复表区与局部合并表头，用字符坐标重新定位正文、年度和年龄。无表头短尾页也参与发现。续页须满足页码、列边界、年度顺序和条件兼容要求。有跳年疑点会保留告警。原页上下文、行列坐标、各行原文和来源 SHA-256 随基准保存。
- 要盲验，应由独立进程先执行 freeze，在验收侧另存输出的摘要，再提供候选。散列可核对文件完整性，无法证明操作者没有提前看过候选。两个命令均拒绝覆盖已有输出。
- check 校对 PDF 指纹和页数，从候选自身的 grid、声明列路径、row_axis、context、verified_context 和继承关系建立另一份索引。独立检查表区、数据边界（容差 1.5 PDF 点）、表头层级和续表关系。表区配对的粗定位容差为 6 点，不能豁免边界检查。
- 正向按原页表段、数据行和列检查值与含义。反向按案例条件、单位、年度及年龄坐标、完整列头路径回查原格。页号、表号和行列序号均不进入业务键。重复键保留全部位置。金额用十进制精确比较，空白、占位符、零分别处理。
- 退出码 0 表示已覆盖规则通过，2 表示待核，运行错误单独报错。报告 issues 中的表段标识 pN-M 对应基准内的 id，后续行列序号从 0 开始，行号从数据首行起算。source_numbers 只计原件重建的可读金额。same_position_value 只说明配对表段同序号金额相同。unique_key_and_position 包括空白和占位，仍需结合边界和结构告警判断。
- 先看原件重建的 issues，再看候选差异。任一上游条件分歧可能引发整段的错键、缺键和多键。不能把它们相加作为错误金额个数。即使数值全部相同，任一阻断项也会返回 review。

## 边界

第二版的基准格式为 independent-illustration-v2。由于条件和业务键语义有变更，旧版基准请用旧版代码回放，或重新冻结原 PDF 后同时评分原候选和修订版。不同基准的通过率不能直接当作返修收益。

revise 接受原 PDF 和已保存的候选。它通过 PDFMiner / pdfplumber 获取文字、矢量线和短尾表，不读取基准及其表区。只有完整行列线相互支持时才调整边界。首行在下一页、没有新增场景、列宽和年度能接上时尝试恢复短续表。已存在的表体不得改变，原先存在的业务维度不得静默丢失。输出 audit-candidate-only-v1 仅供复核，不能当作已更新的完整发布快照。changes 记录变更，revision_issues 记录阻断项。还需复查上下文变化、原文和注释，尤其注意多人、主附险和条件交叉引用。

disclosed_jumps 记录页边没有其他正文且第二年龄轴变化与年度变化相符的跨页跳年。没有据此推算中间年度金额。premium_conflict 表示首年保费列与表注的保费不一致，遇到折扣、非标准交费和例外情形应回到原件确认。

这是独立运行的复核工具，不写业务库，不修改现有发布状态。图片、复杂无框表、过大页面、多人场景、无法确证的条件或单位仍需要人工核对。表外数字行扫描仅提供漏表线索，不能证明所有视觉内容都已识别。物理重建独立于主解析器，双方共用归一规则和有限的条件词表，未覆盖的脚注、责任范围和自然语言仍可能同错。当前没有对费率表、现价表、条款正文或 OCR 语义作出验收结论。

## 图片利益演示表

图片复核单独出具报告，适用于原页有清晰框线、两层表头、整数正文、首列保单年度、每张表从首年开始的单人自投示例。需要 independent-audit 依赖。完整原图中的字形需要人工或具备视觉能力的 Agent 审阅。不要用候选 OCR 反填标注。

```powershell
& $python -m baoxian_api.independent_audit picture-prepare original.pdf images
# 只查看原件、images/source.json、各表图片和完整字形图，写出 review.json
$hash = & $python -m baoxian_api.independent_audit picture-freeze original.pdf review.json frozen.json
if ($LASTEXITCODE -ne 0) { throw '请检查图片证据' }
& $python -m baoxian_api.independent_audit picture-check frozen.json $hash candidate.json before.json
& $python -m baoxian_api.independent_audit picture-revise original.pdf candidate.json revised.json
& $python -m baoxian_api.independent_audit picture-check frozen.json $hash revised.json after.json
```

review.json 是按各图的 id 索引的对象。每张图都要记录以下字段。

- pixels_sha256 和 atlas_sha256 绑定原图像素与字形总览。digits 是从 0 号组起逐组确认的数字字符串。图中多行可能属于同一组。逐个查看组内全部字形，出现混组、粘连、缺字或不确定时保留待核。全部确认后方可填 all_glyphs_checked 为 true。
- paths 逐列抄录完整表头路径，保留收益与利益等原文差异。context_page 是案例所在原页，anchor 是从投保描述到单位的连续原文，删除空白。case 含投保年龄 age、性别 sex、交费年限 years、年交保费 premium、基本保险金额 insured、红利领取方式 payout、单位 unit。数额以元填写。
- 重新冻结时从原件渲染并复核摘要、各组覆盖、跨列表头、表注、年交及累计保费。候选返修不读取冻结结果，只能从嵌入图像和 PDFMiner 文字另行取证。details 逐行记录表段、正文行号、列号、原图值、候选值、业务键是否相同，行列从 0 开始。

仅扫描占页面积至少 3% 的嵌入图像，不适用于碎片拼图、旋转、无框、空白格、小数金额和整页无文字案例说明。该报告不能替代混排文档中其他原生表的复核。两条链路的结果应分开保存。

## 测试

```powershell
& $python -m unittest discover -s tests -p test_independent_audit.py
```

测试自行构造有合并表头、同值不同含义列和单行无头续页的 PDF。缺少可选依赖时会跳过渲染测试，应在安装后检查执行数。
