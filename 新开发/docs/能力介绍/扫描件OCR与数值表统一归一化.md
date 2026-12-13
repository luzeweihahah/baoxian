# 新增能力介绍：扫描件本地 OCR 与数值表统一归一化

> 2026-12-10 归一更新：新写入为原生 `numeric-table-v2`，共享条件/计价、行列轴来源与矩阵直接生成；历史 v1 只读。下文逐格观测示意仅表示兼容消费行视图，不再作为新存储格式。新契约与 schema 见[本地模型](../0.项目整体/本地数值表统一模型.md)和[v2 schema](../0.项目整体/numeric-table-v2.schema.json)。handoff 仅传元数据、layout 与 bindings；采集/解析已核原件摘要，归一不再重读 PDF。新对象用存储成功回执，读回核摘要及登记，不重跑逐格语义。


> 状态：现行
> 所属层级：Data → Knowledge 层（文档结构化解析、栅格表格提取与标准观测发布）
> 相关现行契约：[本地数值表统一模型](../0.项目整体/本地数值表统一模型.md) · [numeric-table-v2 Schema](../0.项目整体/numeric-table-v2.schema.json) · [全流程数据模型与存储契约](../0.项目整体/全流程数据模型与存储契约.md) · [协会资料 OCR 规格](../1.信息接入与资料获取/协会资料OCR规格.md)

---

## 一、相对 `main` 分支的演进背景

在 `main` 基线中，后端 `numeric_pdf/` 模块仅针对原生文字层 PDF 生成二维表格布局 `mapping-input-v1` 与正文分块 `document-content-v1`：
1. 扫描页与混合页缺少固定版本的本地 CPU OCR 权重、扫描数值栅格重建及量化评估工具，且对协会留存图片附件缺乏安全持久化机制；
2. `mapping-input-v1` 停留在物理页面网格层，尚未表达保险费率表与现金价值表的**业务条件维度（年龄、性别、交费期、保单年度等）**与**计价基准（每百元/千元保额或年交保费、正反向换算）**，下游精算与公式模块无法直接按业务条件查询观测值。

`zxx060204/新书接入` 分支补齐了**扫描件本地 OCR 解析与留存发布**，并设计落地了 **`numeric-table-v2` 本地数值表统一模型**及 MySQL + MinIO 不可变归一产物发布链路。

---

## 二、核心模块与代码入口

| 模块文件 | 核心职责 |
| --- | --- |
| [numeric_pdf/ocr.py](../../apps/backend-python/baoxian_api/numeric_pdf/ocr.py) / [raster_numeric.py](../../apps/backend-python/baoxian_api/numeric_pdf/raster_numeric.py) | 锁定本地 CPU RapidOCR 3.10 与 ONNX Runtime 1.32，恢复扫描说明书章节标题并从扫描/图像页重建数值表二维栅格 |
| [numeric_pdf/image_pdf.py](../../apps/backend-python/baoxian_api/numeric_pdf/image_pdf.py) / [association_layouts.py](../../apps/backend-python/baoxian_api/association_layouts.py) | 校验有序页图哈希并封装图像 PDF，向 MinIO 写入协会附件解析布局及证据清单，防止弱结果覆盖可读布局 |
| [association-ocr-eval.py](../../scripts/association-ocr-eval.py) / [association-ocr-measure.py](../../scripts/association-ocr-measure.py) | 扫描页 OCR 引擎耗时/准确率评测与受控样本离线回放打分脚本 |
| [agent_runtime/numeric_table_model.py](../../apps/backend-python/baoxian_api/agent_runtime/numeric_table_model.py) / [numeric_tables.py](../../apps/backend-python/baoxian_api/agent_runtime/numeric_tables.py) | 实现 `normalize_numeric_tables`，将选定版本的 `mapping-input-v1` 与业务分段绑定转换为 `numeric-table-v2` |
| [numeric_contract.py](../../apps/backend-python/baoxian_api/numeric_contract.py) / [numeric_artifacts.py](../../apps/backend-python/baoxian_api/numeric_artifacts.py) | 校验 `numeric-table-v2` 词表、区域覆盖与哈希一致性，事务登记 `numeric_table_artifact` 并持久化至 MinIO |
| [numeric_artifact_workflow.py](../../apps/backend-python/baoxian_api/numeric_artifact_workflow.py) | 提供 `normalize-handoff`、`publish`、`read` 命令行工作流 |

---

## 三、能力详解

### 3.1 本地 CPU OCR 升级与留存附件布局保护

- **固定本地推理栈**：可选依赖 `apps/backend-python[ocr]` 升级锁定为 `rapidocr==3.10.0`、`onnxruntime==1.32.0` 与 `opencv-python-headless==5.1.0.95`，通过环境变量 `BAOXIAN_OCR_MODEL_DIR` 加载本地权重，无需外部联网 OCR 服务。
- **扫描正文与数值栅格双恢复**：
  - 条款与说明书扫描页保留逐块 OCR 文本框坐标、识别置信度及权重模型哈希，支持从扫描说明书恢复章节标题；缺少 OCR 环境或模型时显式标记 `needs_ocr` 并附原因。
  - 扫描费率表与现金价值表经 `raster_numeric.py` 恢复行列对齐网格并输出标准 `mapping-input-v1`；缺失有效栅格的扫描数值页按业务失败明确计分，不伪装成空页完成。
- **原生紧凑表与续表增强**：改进 `compact_native.py` 与 `continuations.py`，解决多列年龄挤压在同一单元格、表尾连续行漏入主网格及并排双表性别上下文归属问题。
- **协会留存页图安全发布**：`association_layouts.py` 对已留存的有序页图核验页序与逐页 SHA-256，先写入 `association-layout-evidence-v1` 来源清单再发布正式 `layouts/v1/...`；首次非强制发布受并发幂等保护，且当 `force=true` 重跑仅产出部分或失败结果时，拒绝覆盖已存在的可读布局。

### 3.2 本地数值表统一模型（`numeric-table-v2`）

`numeric-table-v2` 在物理布局 `mapping-input-v1` 与下游精算/公式消费之间建立了一层**具有原件坐标、共享条件、轴证据和格值状态的分段矩阵**：

```mermaid
flowchart LR
    PDF["原件 PDF<br/>(source_sha256)"] --> Layout["物理布局 mapping-input-v1<br/>(layout_sha256 + version_id)"]
    Binding["显式业务绑定<br/>segments[] + measure + unresolved[]"] --> Normalizer["normalize_numeric_tables()"]
    Layout --> Normalizer
    Normalizer --> Artifact["统一模型 numeric-table-v2<br/>physical_tables + segments + axis_values + cells"]
```

1. **五层作用域结构**：
   - **文档层**：绑定 `source_sha256`、`document_type`、`document_version_id`、`base_version_id` 与实际选用的修订 `version_id`。
   - **物理表层（`physical_tables`）**：保留各页物理表的 `table_id`、`page`、`bbox`、行列数、`structure_status` 及续表提示。
   - **业务分段层（`segments[]`）**：同一分段共享一组固定条件（如性别、保险期间）与同一计量基准 `measure`；跨页续表按顺序归入同一分段，左右并排异条件表拆分为独立分段。
   - **行列区域层（`segments[].regions[]`）**：通过 `table_id` 与零基半开区间 `rows`、`columns` 框定数据区，支持交叉表（二维轴）与枚举表形态及跨页表头继承。
   - **轴与矩阵层（`axis_values` / `cells`）**：共享保存行列轴标签及来源，值格只存原始数值文本或状态例外。分页行视图按需汇合固定条件与轴值，通过 `axis_sources` 和 `source` 返回标题及数值格坐标，不持久化平铺观测副本。
2. **标准化业务词表与计量基准**：
   - 维度键统一采用 `age`、`sex`（`male`/`female`）、`payment_years`（归一层趸交为 `0`）、`policy_year`、`coverage_years`、`coverage_to_age`、`care_max_years` 等。
   - `measure` 显式记录 `quantity`（如 `annual_premium`、`cash_value`）、`denominator`（如 `sum_assured`、`annual_premium`）、`basis`（如 `100`、`1000`）、`unit`（`CNY`）及换算方向 `direction`，同时支持正向费率表（保额→保费）、反向费率表（保费→保额）与绝对金额表（`denominator: null, basis: null`）。
   - 单元格明确区分五种状态：`value`（十进制字符串，含 `"0"`）、`blank`（原表留白）、`not_applicable`（原表不适用标记）、`missing`（续表推定缺位）与 `unresolved`（存在歧义待决）。

### 3.3 归一产物登记、发布与读回工作流

已通过核验的 `numeric-table-v2` 通过 MySQL 表 `numeric_table_artifact` 与 MinIO 内容寻址对象联合持久化：

```powershell
# 1. 直接消费上游正式交接包、同源 PDF/layout 与分段绑定，一步完成归一化并发布
python -m baoxian_api.numeric_artifact_workflow normalize-handoff <product_id> <handoff.json> <source.pdf> <layout.json> <bindings.json> <task_dir>

# 2. 将已生成的任务归一结果发布登记至 MySQL 与 MinIO
python -m baoxian_api.numeric_artifact_workflow publish <source.json> <selected-layout.json> <result.json>

# 3. 按产品 ID 与产物 ID 校验并读回完整归一整表
python -m baoxian_api.numeric_artifact_workflow read <product_id> <artifact_id>
```

- **写后验证与并发幂等**：发布时先将 exact layout 快照与 `numeric-table-v2` JSON 按哈希写入 MinIO 并读回校验，再写入 MySQL `numeric_table_artifact`（唯一键约束 `(product_id, document_id, layout_sha256, layout_revision_id, payload_sha256)`）。并发提交同一产物返回同一 `artifact_id`；数据库失败可安全重试，不会暴露脏索引。
- **下游消费与外部对账**：发布后的正式费率产物直接供精算演示引擎（`/illustration/*`）与公式提取任务（`--numeric-artifact-id`）只读调用。现价查询使用已核同版分段的原格值和坐标。
