---
name: insurance-illustration
description: 保险利益演示接入与试算。用于归一化产品首接、交费与保障期间、分红和主附险联动、列公式溯源、存档和正式版核对、换版影响评估。
---

# 保险利益演示

在 `新开发/` 工作，按用户最新确认、根目录 `PROJECT_STATE.md`、现行契约处理冲突。只读当前任务所需小节。

## 资料交接边界

- 仅要求解析、表格或正文结构核验时使用 `$insurance-intake-audit`，到结构结论为止。不得因有 Excel、历史试算或业务待核项自动追加公式、算例或出表任务。
- 明确要求利益演示接入时，先核对批次、产品、原件及修订摘要和实际引用。复用同版证据，候选、自测、独立验收和正式发布分开报告。缺少对应资料时仅回查受影响的文档与坐标，不从另一批次或旧存档补取。结构通过不能替代演示验收。
- 指派复核时按相同边界传递任务。原件盲审不得读取生成端答案，换版对照使用已固定的同版输入。

## 新品

先运行 `.venv-python/Scripts/python.exe -B -X utf8 scripts/intake_check/worker.py 产品号 start kit`。用同一入口按块、行或函数选读。提示续读时重复原命令，已读内容用 `--repeat` 找回。见 [worker 用法](references/worker.md)。已有候选用 `--status`，独立验收用 [accept.py](references/acceptance.md)。

- [同版取数与绑定](references/intake.md) · [交费、年龄与期限](references/conditions.md) · [首接示例](references/intake-example.md)
- [红利](references/dividends.md) 从说明书正文区分分配和所有实现方式。同条件披露与跨期估算分开测，保证利益、净费率缺失保留原因。
- [正常给付、主附联动与展示](references/demo.md) 仅引决定公式的条件和算法，保留表头层级与显示精度。验证产品搜索和业务出表，逐款免跑鉴权 HTTP 和独立 stdio。

## 已有产品

- [存档与试算](references/test-record.md) 正式端先用本技能的 `scripts/inspect_demo.py --archive production --summary`。区分开发预览和正式发布。按 [单格追溯](references/trace.md) 查列、年度和缺因。
- [换版](references/refresh.md) 固定旧版和候选，用同一请求 [复验](references/replay.md)，只更新受影响的缓存，保留原档。规则或入口变化时同步技能和对应实测。
