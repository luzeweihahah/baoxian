# 通用条款公式目录 v1

> 状态：现行提取与适配参考。公式 ID 与版本共同确定其含义。

产品提取先匹配目录，用 `definition.common_formula_bindings` 引用条目和变体。`uses` 是可按变体调用的其他通用公式。产品仍在既有依赖字段记录实际需要的输入，分支只消费自己使用的操作数。`required_bindings` 为核对项，未使用项说明不适用，实际缺项随分支提交待复核。有固定时点、比例、舍入、比较口径或扣款时，从产品同版原件取得。金额按实际计价基数计算。

```json
{
  "catalog": "insurance.common_terms",
  "version": 1,
  "formulas": [
    {
      "id": "event_timing",
      "name": "事件时点与时段",
      "uses": [],
      "required_bindings": [
        "起算事件",
        "到期规则",
        "单位",
        "端点是否包含"
      ],
      "variants": {
        "event_window": "在本产品约定的生效、复效、周年或解除事件上构造区间，并按两端开闭判定事件所在分支。"
      },
      "evidence_scope": "等待期、犹豫期、交费届满、起领与保证期。宽限期起点可为交费日次日零时；不能套用到其他时段。"
    },
    {
      "id": "age_basis",
      "name": "给付年龄口径",
      "uses": [],
      "required_bindings": [
        "投保年龄或生日",
        "年度或目标日期"
      ],
      "variants": {
        "policy_attained_age": "投保年龄 + 当前保单年度数 − 1。",
        "actual_age": "按事件日与生日取实际周岁。",
        "anniversary_at_age": "取得原文指定周岁所对应的保单周年日，再比较事件时间。"
      },
      "evidence_scope": "人保、泰康的到达年龄，平安的实际周岁与倍率年龄，新华的 18／41／61 周岁保单周年日。"
    },
    {
      "id": "premium_paid",
      "name": "已交保费口径",
      "uses": [],
      "required_bindings": [
        "缴费金额",
        "确认入账时点",
        "保额变更口径"
      ],
      "variants": {
        "actual_paid": "按合同定义及截止时点汇总已确认实交记录，并应用有证据的减保调整。",
        "deemed_paid": "按合同约定基数 × 已交期数，或明确约定的 min(交费期, 年度)；趸交按原约定。"
      },
      "evidence_scope": "平安及阳光使用可核定的计数口径；已交保费、年交保费、计划总保费分别绑定。"
    },
    {
      "id": "cash_value_at",
      "name": "按指定时点取现金价值",
      "uses": [],
      "required_bindings": [
        "取值时点",
        "现价组成与基数",
        "同版分段或保单数据"
      ],
      "variants": {
        "end_of_policy_year": "原表格值 × 实际对应基数 ÷ 原表基数，按组成和年度取数。",
        "event_day": "读合同认可的事件日保单金额或专表。",
        "explicit_zero": "在合同有明确归零并已达到触发条件时返回零。"
      },
      "evidence_scope": "基础、交清增额、红利和账户分别确定口径；只有原文允许且未含同项时相加。"
    },
    {
      "id": "paid_benefit_total",
      "name": "累计已给付与剩余给付",
      "uses": [],
      "required_bindings": [
        "给付流水",
        "责任集合",
        "本期计入顺序"
      ],
      "variants": {
        "sum_paid": "仅汇总在约定截止时点、属于指定责任且已支付的金额。",
        "remaining_guaranteed": "在约定的保证期间及结算时点，按合同认定尚未给付的期数和对应金额计算。"
      },
      "evidence_scope": "保证领取、已领扣减和累计总额。剩余保证金额仅在条款给出约定时使用。"
    },
    {
      "id": "benefit_schedule",
      "name": "周期给付",
      "uses": [
        "event_timing"
      ],
      "required_bindings": [
        "保单状态",
        "首次期次",
        "领取频次",
        "金额基数与比例",
        "终点"
      ],
      "variants": {
        "scheduled_payment": "有效给付日的本期给付 = 本期约定基数 × 已绑定频次／期次比例。",
        "scheduled_amount": "有效给付日使用约定固定额或同版表格原值。"
      },
      "evidence_scope": "安盛年领和月领共用，友邦两种教育金各自绑定起领和止领。满期同刻是否给付按原文。"
    },
    {
      "id": "payout_branch",
      "name": "给付分支与取值",
      "uses": [
        "event_timing",
        "age_basis"
      ],
      "required_bindings": [
        "触发事件",
        "分支顺序或互斥关系",
        "参与比较的金额",
        "扣减及限额作用域"
      ],
      "variants": {
        "choose_amount": "在有效分支按合同选固定额、比例、查表、取大或取小；扣减、上限和下限放在原文规定的运算位置。",
        "combine_amounts": "可另付的已触发组成按约定相加，互斥责任按原文择一或判定首次事故。"
      },
      "evidence_scope": "身故、全残、护理共用结构，候选项和比例均从原件绑定。状态被终止或豁免后仅影响适用责任。"
    },
    {
      "id": "net_settlement",
      "name": "净额及先付补差",
      "uses": [],
      "required_bindings": [
        "毛额或应付总额",
        "已核定应扣项",
        "已付金额（补差时）"
      ],
      "variants": {
        "after_deductions": "本次净额 = 毛额 − 按原文应扣且本次尚未扣的款项与利息。",
        "payment_balance": "后续应付 = 最终应付金额 − 已付金额，按原文处理可能发生的返还。"
      },
      "evidence_scope": "通用欠款扣除和先付后补。给付公式已扣的款项不重复扣；是否设下限、扣费或利息算法由原件确定。"
    },
    {
      "id": "surrender_amount",
      "name": "解除退付与退保净额",
      "uses": [
        "event_timing",
        "premium_paid",
        "cash_value_at",
        "net_settlement"
      ],
      "required_bindings": [
        "解除事由",
        "解除及取值时点",
        "现价组成",
        "相关费项与红利结算约定"
      ],
      "variants": {
        "cooling_off": "取原文指定的已收保费，按条款扣工本费等已核定项目。",
        "voluntary_surrender": "取指定日现金价值，另计原文明确且尚未包含的红利或账户金额，再应用实际净额扣减。",
        "termination_after_lapse": "按保险人解除且满足其他条件的分支，取合同指定的中止或解除时点及对应组成。"
      },
      "evidence_scope": "友邦和平安对通知时点、泰康对合同终止时点、太保欠费分支的特殊取值日；新华的工本费上限按其原件。"
    },
    {
      "id": "maturity_amount",
      "name": "满期给付",
      "uses": [
        "event_timing",
        "premium_paid"
      ],
      "required_bindings": [
        "满期事件",
        "生存和有效状态",
        "基数或约定金额"
      ],
      "variants": {
        "stated_amount": "满期且满足有效状态及存活条件时，取约定保额、固定金额或按基数乘约定比例。",
        "sum_of_components": "按合同列明的组件相加，分别核对已交保费、基本／有效保额、增额及红利。"
      },
      "evidence_scope": "国寿和人保取基本保额，阳光按其保费、保额及交清保额结构。满期同时终止的其他责任按约定处理。"
    },
    {
      "id": "dividend_ledger",
      "name": "红利及增额台账",
      "uses": [],
      "required_bindings": [
        "实际分配或演示情景",
        "红利应用方式",
        "执行时点",
        "实际利率或同版折算依据"
      ],
      "variants": {
        "cash_or_premium_offset": "按分配记录领取现金或抵交，计入对应台账。",
        "accumulate_interest": "按已核定的滚存起止、利率及入账顺序递推；先计息后入账仅在有据时使用。",
        "paid_up_addition": "按实际红利及适用折算关系增加交清保额，再按相关口径计算该组成的给付或现价。"
      },
      "evidence_scope": "分红产品共用台账。实际通知优先于演示数据，已含的红利／增额不得重复支付。"
    },
    {
      "id": "partial_surrender",
      "name": "减保给付与保额更新",
      "uses": [
        "cash_value_at",
        "net_settlement"
      ],
      "required_bindings": [
        "减保已批准／条件",
        "减少前后保额",
        "限额及已用额度",
        "现价与分段"
      ],
      "variants": {
        "value_of_reduced_part": "查已减少部分对应现价，并核对给付、保费与保额更新。",
        "proportional_reduction": "条款明确同比例时，以减保比例 × 约定现价；分别核对后续保额、当期和未来保费。"
      },
      "evidence_scope": "太保、新华区分基础及交清增额，泰康按其条款的减保比例更新。部分退保与全额退保采用不同触发。"
    },
    {
      "id": "policy_loan_limit",
      "name": "保单贷款和垫交额度",
      "uses": [
        "cash_value_at"
      ],
      "required_bindings": [
        "申请／垫交时点",
        "参照现价范围",
        "比例",
        "欠款和利息定义"
      ],
      "variants": {
        "percentage_after_debt": "贷款上限 = 比例 × (参照现价 − 约定欠款)。",
        "debt_after_percentage": "贷款上限 = 比例 × 参照现价 − 约定欠款。",
        "advance_balance": "可垫交余额或期限按同版条款和保单账户核定。"
      },
      "evidence_scope": "按任务中的保全场景使用。平安与太保的欠款运算顺序不同；工银安盛另有余额不足时的期限折算。"
    }
  ]
}
```
