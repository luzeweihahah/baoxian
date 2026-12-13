# 非分红产品构建接口
每组 module.py 只用标准库及包内相对导入。material_root 为 Path 指向 acceptance-20261212 或同结构的只读子集。pid 为字符串，勿依赖工作目录或硬编码绝对路径。

spec(pid, material_root) 返回字典，必需字段如下
- axes 为所有有效费率条件行列表。每项仅含 sex 为 male 或 female、age 整数、pay 交费年数整数（1 趸交）、term 字符串。term 同时可区分计划，起领年龄等不同维度。固定时也传 term。
- examples 列表按原件案例顺序给出相同四字段及 premium 数字。仅 #544 改传 basic_amount 数字。适用月领/年领时加 frequency 为 annual 或 monthly，多案例请确保用户可用同组条件直接试算，不要依赖 example 行号。
- terms 映射每个 term 到 dict(kind='fixed',years=10) 或 dict(kind='to_age',age=105) 或 dict(kind='whole_life')，按合同保障期。若 term 是养老金起领年龄或计划，在该 dict 加 label 中文完整名称（例如 '60 岁起领' 或 '计划一 · 至 85 岁'）。可用 term_label 字符串指定选择控件的中文名。
- frequencies 若支持多种领取方式，填 ['annual','monthly']，默认不显示。notes 为说明列表，非必填。
- 示例 {"examples":[{"sex":"male","age":40,"pay":3,"term":"终身","premium":10000}],"axes":[{"sex":"male","age":40,"pay":3,"term":"终身"}],"terms":{"终身":{"kind":"whole_life"}}}

compute(pid, material_root, request) 接收与 examples 同格式参数，首选按 premium 查保额。#544 按 basic_amount 查 premium。上层反算使用标准金额比例，无需自己支持反算。无效组合抛 ValueError。
- 返回 {"headers":[["保单年度"],["保证利益","现金价值"]],"rows":[[1,3500],[2,null]],"notes":["说明"],"gaps":{"2:1":"原因"},"evidence":{"1":{"kind":"terms","page":3,"quote":"原文","formula":"计算过程"}},"basic_amount":12000,"premium":10000}
- 每列标题为多层字符串列表，表体按原件精度，第一列年度，逐年输出至可演示年限。数字 int/float/Decimal，原格横线或空字符串保留，缺失为 None 对应 gaps 键 年度:列号（从0）。evidence 按列号字符串，kind 限 terms/brochure/rate/cash，sources 可按 年度:列号 加有原件数值的 page/row/column/raw/kind 等坐标。返回 basic_amount、premium 及 basic_amount_source（取数坐标）。可额外提供 decimals 为列号字符串到显示小数位数的映射。
- 本批不做独立验收。自行做开发端自测并保存 .runtime/ordinary33/组名/selftest.json，含 products 对象以产品号为键，每款有 status、notes（逐款不足或适用限制，字符串列表）和自测统计。单款尽量覆盖原件示例、变额、各期间分支、年龄边界和无效组合，严禁以期望金额特判。不要运行跨组验收或启动服务。
