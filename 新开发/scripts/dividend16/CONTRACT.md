# 构建接口
每个包的 module.py 只用标准库及包内相对导入。项目脚本或发布时上层给定 material_root (Path 指向 acceptance-20261212 或同结构的只读子集)。pid 均为字符串，太平乐享一生传原 UUID。不得依赖工作目录。可用 lru_cache。
- spec(pid, material_root) -> dict 如下，JSON 安全。sex 一律 male/female，pay 为交费年数 1 趸交，term 用字符串(与费率表一致，多轴可自行组合)，premium 为原始年交/趸交保费，factor 为 0~200 的百分数，interest 为小数利率如0.02，可缺省或 None。金额输入上层按数字传递。方法 id 见 Skill。axes 是全部合法输入组合列表，每项仅含 sex age pay term。
- compute(pid, material_root, request) -> dict 如下，参数取自 examples，非法抛 ValueError。全期逐年，表头按说明书多层表头，表体纯数值(int/float/Decimal均可)或 None，原格的横线可保留字符串。第一列年度。各方式列可以不同。正常以条款和原件计算，按说明书精度显示，非保证估算注明假设。**特别** 同一披露方式输出列序和含义必须与原说明书一致，方便外部验收。展示原格如用直取须说明，不能代替保证公式。每格缺失原因放 gaps，非披露年依 skill 合理估算，未决不造数。尽量每列提供依据与公式。
- 请自测后留下 selftest.py 和自测结果，包括所用资料路径。运行时可以打开本批的 originals、candidates、rate-revision、terms-revision 内该产品文件。本批SHA和装配由上层负责。提交前及时报告无法解决的疑问。
spec 示例
{"examples":[{"sex":"male","age":40,"pay":3,"term":"终身","premium":10000,"method":"cash","factor":100,"interest":null}],"axes":[{"sex":"male","age":40,"pay":3,"term":"终身"}],"distribution":"现金红利","methods":[{"id":"cash","label":"现金领取","page":3,"quote":"原文"}],"default":"cash","notes":["适用限制或假设"]}
compute 示例
{"headers":[["保单年度"],["保证利益","现金价值"]],"rows":[[1,3500],[2,null]],"nonguaranteed":[1],"notes":["估算方法及适用范围"],"gaps":{"2:1":"具体原因"},"evidence":{"1":{"kind":"terms","page":3,"quote":"原文","formula":"计算过程"}},"basic_amount":12000}
nonguaranteed 是非保证列和含红利的合计列下标（从0计），不含纯保证/保费/年龄/年度，gaps 的键是 年度:列下标，evidence 的键是列下标字符串，kind 为 terms/brochure/rate/cash。若列动态引用现价等，可加 sources 字段按 年度:列下标 键存相同结构的原格位置（含page/row/column/raw等）。上层包装展示、表单和原件。多案例 examples 按原文顺序排列，若需按案例选取，用整数 example 从0起。年度保费为唯一金额输入，年利率 interest 如无输入且合同无演示假设则保留缺因。请避免输出过量日志。
