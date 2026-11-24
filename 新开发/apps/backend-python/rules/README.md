# 产品计算规则包

本目录是产品公式与参数表的统一存放位置。规则包可被计算接口、测算页和 `rules_onboard` 工具直接读取。

## 目录约定

| 目录 | 用途 | 是否入库 |
|---|---|---|
| `RX-ZXB-2025/` | 国寿瑞鑫年金保险（分红型）（尊享版） | 是，`verified` |
| `JXB-2026/` | 国寿嘉享保两全保险（2026版），15 年期 / 3、5 年交 | 是，`verified` |
| `XYXB-2025/` | 国寿鑫耀相伴两全保险（2025版） | 是，`verified` |
| `candidates/` | 已通过全表和官方演示验算、但尚未人工审批入库的候选规则 | 否，待审批 |
| `_drafts/` | 本地接入草稿（被 `.gitignore` 忽略） | 否 |
| `_probe/` | 本地探测用 PDF/layout（被忽略） | 否 |
| `_backup/` | 本地备份（被忽略） | 否 |

## 生产规则

| 规则号 | 产品 | 口径 | 验算 |
|---|---|---|---|
| `RX-ZXB-2025` | 国寿瑞鑫年金保险（分红型）（尊享版） | 年金，保额/费率口径 | 官方 26 点 + 全表 40,010 格 |
| `JXB-2026` | 国寿嘉享保两全保险（2026版） | 保费口径，15 年期，满期=保费×1.05 | 172 组 / 2,580 格 / 15,480 项；30 年演示非现价指标 112 点 |
| `XYXB-2025` | 国寿鑫耀相伴两全保险（2025版） | 保额口径，满期=保额+保费 | 4,515 组 / 150,915 年 / 905,490 项；官方演示 11/11 |

## 候选规则（未审批，勿直接当生产数据）

| 规则号 | 产品 | 口径 | 验算 | 备注 |
|---|---|---|---|---|
| `FZET3-2025` | 国寿福泽E泰3.0两全保险（互联网专属） | 保费口径，满期=基本保额 | 1,258 组 / 171,096 项；演示 5/5 | 12 年期不支持 10 年交 |
| `XYB-2025` | 国寿鑫颐宝两全保险（2025版） | 保费口径，满期=基本保额 | 1,536 组 / 224,208 项；演示 41/41 | 女性投保年龄上限 55 |
| `XYH-2025` | 国寿鑫鸿运两全保险（分红型） | 保额/保费口径，含生存金，满期=基本保额 | 3,244 组 / 618,338 项；演示 15/15 | 分红未纳入，仅保证利益 |

候选包中的 `product.json` 状态为 `review`；`review.md` 和 `issues.json` 记录了需人工确认的事项。

## 加载到数据库

先应用审批记录表（幂等）：

```bash
cd 新开发/apps/backend-python
python scripts/apply_rule_review_schema.py
```

加载生产规则并写入参数表明细：

```bash
python scripts/load_product_formula.py --rules rules/XYXB-2025 --store-values
```

脚本会按 `rule_key`、公司+产品名匹配已有产品；匹配不到时默认不创建产品，需显式加 `--product-id` 或先建产品。

## 新产品的自动接入

```bash
cd 新开发/apps/backend-python

# 1. 从产品库/MinIO 取四类 PDF，生成 spec 草稿
python -m baoxian_api.rules_onboard prefill \
  --product-id <产品ID> --rule-key <规则号> --out rules/_drafts/<规则号>

# 2. 人工补 spec.json 的 formula_params / demo_cases
# 3. 建表、生成公式、验算、输出 review.md / issues.json
python -m baoxian_api.rules_onboard prepare --draft rules/_drafts/<规则号>

# 4. 人工批准（写 rule_review）
python -m baoxian_api.rules_onboard approve \
  --draft rules/_drafts/<规则号> --reviewer <姓名> --notes "条款口径已确认"

# 5. 审批通过后入库
python -m baoxian_api.rules_onboard commit \
  --draft rules/_drafts/<规则号> --product-id <产品ID> --target rules/<规则号>
```

每个规则包都包含：

```text
product.json      输入、约束、参数表元信息、来源文档
formulas.json     公式 AST（formula-dsl-v1）
tables/*.csv      费率表、现价表等参数表
verification.json 全表/官方演示/结构验算结果
mapping.json      期间×交费×性别×年龄覆盖矩阵
review.md         人工复核清单
issues.json       阻塞项/警告
spec.json         接入参数（公式口径、演示点）
```

## 已知边界

- `JXB-2026` 的 20/30 年期和 10 年交缺少官方现价表，未注册进计算器。
- `FZET3-2025`、`XYB-2025`、`XYH-2025` 是候选包，需人工审批后再 `commit`。
- `XYH-2025` 的分红/累积红利未纳入，只覆盖保证利益。
- 全表验算证明“计算器与规则参数表一致”；官方演示点用于外部锚定。新增产品至少应录入一组官方演示。
