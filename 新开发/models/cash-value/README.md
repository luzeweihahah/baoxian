# 现价公式与拟合回验导出

本目录存放 `python -m baoxian_api.formula_workflow read <product_id>` 的导出结果，用于把某款产品在开发库里已入库的条款公式与现价拟合回验随分支交付。

## 文件格式

每个 `product-<id>.json` 包含：

- `product`：协会记录、产品 ID、保司与产品名称；
- `documents`：参与提取的原件清单（documents_id、类型、PDF SHA-256、布局哈希）；
- `formulas`：`read` 命令的原样输出，含 `definition`、`evidence`、`source_position`、`review_status`。现金价值公式在 `definition.cash_value_checks` 下保存逐条件的分段线性插值回验（训练节点、保留点原值、预测、残差、容差与原件坐标）。

## 导入

导入方需要有同版原件与布局（`documents` 中的哈希可校验）：

```python
from baoxian_api.product_formulas import MySQLProductFormulaRepository

repository = MySQLProductFormulaRepository(database_url)
repository.save(product_id, documents, formulas)
```

`documents` 由 `documents` 清单补上 `layout_version`、`layout_sha256`、`pages` 与 `complete` 后构成，写法与提取工作流一致。重复导入返回同一组公式 ID。

## 覆盖说明

`cash_value_checks` 只证明已测条件的误差，不代表整表全部年龄列完成回验；未覆盖的年龄、交费方式或保险期间按原表查表，不作为拟合结论。
