> 状态：现行

# 现价曲线模型、缺失点投影与外推

本目录随分支交付 25 款产品的现价模型快照。模型先发布到开发库的 `product_formula`，再整理为 `product-<id>.json`。`python -m baoxian_api.formula_workflow read <product_id>` 只输出 `{product_id, formulas}`；文件里的 `product`、`documents` 是交付时补充的元数据。

## 文件格式

- `product`：协会记录、产品 ID、保司与产品名称。
- `documents`：参与提取的原件清单，含 `document_id`、`source_sha256`、`layout_version`、`layout_sha256`、`pages` 与 `complete`。
- `formulas`：含 `definition`、`evidence`、`source_position`、`review_status`、`evidence_pages`。模型行的 `definition.kind = cash_value_model`、`version = 1`，含 `tables`、`tolerance`、`source_sha256`、`layout_sha256`、`parameter_sha256`。

## 已观测节点

每张表包含 `table_type`、`sex`、`payment_years`、`payment_mode`、`page`、`table_id`、`unit`、`basis`、`timing`、`requires_rate` 等条件。`domain` 按投保年龄声明有观测值的年序闭区间，`blanks`、`printed_zero` 记录印刷空白和印刷零。

`calculation = "piecewise_linear_age"`，`parameters.years[年序] = {ages: [...], values: [...]}` 保存该保单年度按投保年龄排列的节点。节点是模型的观测锚点，不再把未知点当作原表值。`original_cells` 保存可在原布局定位的锚点格及其页、表、行列和来源哈希。

查询按以下顺序进行：

1. `domain` 外、空白或印刷零按原规则返回。
2. 命中 `original_cells` 返回 `quality=original_cell`、`derivation=original_cell`、`estimated=false`。
3. 命中已存折线节点返回精确节点值，`quality=external_fit`（兼容既有消费端）、`derivation=exact_node`、`estimated=false`。
4. 未命中节点时，只有表显式配置了 `parameters.projection` 才允许计算估算值；没有配置时返回 `prediction_unavailable` 或 `outside_domain`，不会默认插值或外推。

## 投影策略

投影策略放在每张表的 `parameters.projection`。距离单位是年龄年数或保单年度数，必须是非负整数；未写的字段默认为 `0`，表示关闭。`version` 目前只能是 `1`。

```json
"projection": {
  "version": 1,
  "age": {
    "interpolation_max_gap": 2,
    "extrapolate_below": 0,
    "extrapolate_above": 1
  },
  "year": {
    "interpolation_max_gap": 2,
    "extrapolate_below": 0,
    "extrapolate_above": 1
  }
}
```

- `interpolation_max_gap`：允许插值的两个已观测坐标之间的最大距离。折线节点精确命中不受该值影响。
- `extrapolate_below` / `extrapolate_above`：允许越过已观测边界向小／向大外推的最大距离。端点本身仍按精确节点返回。
- **年龄内插**：某个保单年度存在折线，查询年龄落在两个节点之间且间距不超过 `age.interpolation_max_gap`。
- **跨年度内插**：查询年度缺失，或该年度只是不含此年龄的部分锚点。算法只把能以精确节点或已允许的年龄内插提供该年龄的年度作为支撑曲线，再取左右最近的支撑年度按年度线性内插；两支撑年度间距受 `year.interpolation_max_gap` 限制。边界值本身若来自年龄内插，结果标为 `year_age_interpolation`。
- **年龄外推**：仅当查询年度有至少三个已存节点时，用该年度首两个或末两个节点连线向外延伸，且距离受 `age.extrapolate_*` 限制。两个节点的局部锚点不视为完整曲线，禁止外推。
- **年度外推**：查询年度在所有能提供该年龄的支撑曲线之外时，用最近两条支撑曲线按年度延伸趋势，且距离受 `year.extrapolate_*` 限制。年龄本身仍须由边界曲线精确给出或经允许的年龄内插得到。
- **禁止同时沿年龄和年度外推**：超出双轴观测边界的结果返回不可用，不能靠两次外推叠加出一个数。
- 外推值低于 `0` 时截为 `0`，仍标为估算。

估算结果继续使用 `quality=external_fit` 以兼容旧读取方，同时新增：

- `derivation`：`age_interpolation`、`year_interpolation`、`year_age_interpolation`、`age_extrapolation` 或 `year_extrapolation`；
- `estimated`：估算为 `true`，节点／原格／印刷零为 `false`；
- `boundary_age_method`：仅在跨年度投影时说明边界值来自 `exact` 还是 `interpolated`。

`illustration` 的各年度结果会透传 `derivation`、`estimated`、`boundary_age_method`。

## 策略校准与回验

策略不是按经验随便填的。`新开发/scripts/calibrate-cash-value-projection.py` 使用每张模型自己的 `tolerance` 做留出回验：

- 年龄内插：遮住相邻节点间距为 2 的中间节点，检查两侧节点线性还原误差。
- 年度内插：遮住相邻三年中的中间年度，检查前后两年线性还原误差。
- 年龄边界外推：对每个至少三节点的年度曲线，遮住首／末节点，用其余边界节点检验一步外推。
- 年度边界外推：对每个年龄遮住首／末观测年度，用相邻年度检验一步外推。

每个方向至少 3 个案例且全部满足 `绝对误差 <= absolute_tolerance` 或 `相对误差 <= relative_tolerance`，才会写入相应限制：内插最大缺口只开放到 `2`，端点外推只开放 `1` 步。失败方向保持 `0`。这是对已观测留出点的保守校准，不代表任意缺失点或更远外推都自动可信；业务使用估算结果时仍须保留 `estimated=true`。

重新校验或写入：

```powershell
python 新开发/scripts/calibrate-cash-value-projection.py
python 新开发/scripts/calibrate-cash-value-projection.py --write
```

## 查询与导入

```python
from baoxian_api.external_cash_value import lookup

result = lookup(definition, table_key='现金价值|女|趸交|6年', age=40, year=3)
if result['status'] == 'value' and result['estimated']:
    # 这是曲线估算值，不是原表印刷金额。
    ...
```

导入方需要有同版原件与布局。`documents` 的哈希与 `evidence[].layout_key` 指向的 MinIO 布局用于校验来源。

```python
import json
from baoxian_api.product_formulas import MySQLProductFormulaRepository

receipt = json.load(open('product-<id>.json', encoding='utf-8'))
documents = {int(item['document_id']): item for item in receipt['documents']}
MySQLProductFormulaRepository(database_url).save(
    receipt['product']['product_id'], documents, receipt['formulas'])
```

重复导入返回同一组公式 ID；`complete=false` 不会删除库中已有的其他公式。模型行随 `read_product_formulas` 被利益演示读取，`review_status=supported` 且引用页可读时 `illustration.supported()` 为真。

## 当前覆盖与边界

- 产品 148 男趸交 105 年、198 男趸交 55 年、882 男 10 年交至 75 周岁三张表已按内嵌原表网格恢复／修正全部数值节点，并由 `tests/test_cash_value_projection_models.py` 逐格对照。
- 其他表只能保证模型内部结构与策略合法；`supported` 或节点自洽不等于每格都已完成独立原件复核。
- 回验通过只说明已测留出点达标，不是对未观测点的误差保证。需要更高置信度时，应增加独立原件留点或按合同口径调整容差后重新校准。

