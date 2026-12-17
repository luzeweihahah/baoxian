> 状态：现行

# 现价公式与拟合回验导出

本目录存放 `python -m baoxian_api.formula_workflow read <product_id>` 的导出结果，用于把某款产品在开发库里已入库的条款公式与现价拟合回验随分支交付。导出顺序为"先发布 `cash_value_model`、再读取"，因此 `formulas` 中同时包含条款公式和组长设计中的现价模型行。

## 文件格式

每个 `product-<id>.json` 包含：

- `product`：协会记录、产品 ID、保司与产品名称；
- `documents`：参与提取的原件清单，含 `document_id`、`source_sha256`、`layout_version`、`layout_sha256`、`pages` 与 `complete`，可直接构成读取范围；`pages` 只声明被引用的页，`complete=false` 表示这是增量交付而非整份文档替换；
- `formulas`：`read` 命令的原样输出，含 `definition`、`evidence`、`source_position`、`review_status`、`evidence_pages`。现金价值公式在 `definition.cash_value_checks` 下保存逐条件的分段线性插值回验；模型行的 `definition.kind = cash_value_model`，含 `tables`、`tolerance`、`source_sha256`、`layout_sha256`、`parameter_sha256`，并带一条落在锚点表页的主证据，可被利益演示服务直接消费。

## 模型表结构

模型行与主分支 `external_cash_value.lookup()` 的共用年度末模型一致：

- `table_type`、`sex`、`payment_years`、`payment_mode`、`page`、`table_id`、`unit`、`basis`、`timing`、`requires_rate`；
- `domain` / `blanks`：按投保年龄声明原件有值与印刷空白的年序闭区间；`printed_zero` 以到达年龄区间记录印刷零；
- `calculation = "piecewise_linear_age"`，`parameters.years[年序] = {ages: [...], values: [...]}`，即每年一条按投保年龄的折线，值为原表逐格读数；
- `source`：`{document_id, source_sha256, layout_sha256}`；`source_cell` 保留建表锚点的页、表、行列；
- `original_cells`：只保留锚点原格（每年首末年龄、每年龄首末年度），带 `document_id`、`source_sha256`、`layout_sha256` 与行列号，其余格子由折线求值。

折线节点即原表读数值，因此 `evaluate()` 在节点上返回与原件完全相同的金额（`quality=external_fit`），锚点命中时返回 `original_cell`。

```python
from baoxian_api.external_cash_value import lookup

lookup(definition, table_key='现金价值|女|趸交|6年', age=40, year=3)
```


## 导入

导入方需要有同版原件与布局（`documents` 中的哈希可校验，`evidence[].layout_key` 指向 MinIO 布局对象）：

```python
import json
from baoxian_api.product_formulas import MySQLProductFormulaRepository

receipt = json.load(open('product-<id>.json', encoding='utf-8'))
documents = {int(item['document_id']): item for item in receipt['documents']}
MySQLProductFormulaRepository(database_url).save(
    receipt['product']['product_id'], documents, receipt['formulas'])
```

重复导入返回同一组公式 ID；`complete=false` 不会删除库中已有的其他公式。模型行随 `read_product_formulas` 一起被利益演示读取，`review_status=supported`、引用页全部可读时 `illustration.supported()` 为真。

## 覆盖说明

`cash_value_checks` 只证明已测条件的误差，不代表整表全部年龄列完成回验；未覆盖的年龄、交费方式或保险期间按原表查表，不作为拟合结论。

