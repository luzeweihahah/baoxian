type BenefitSource = {
  document_id?: number;
  formula_id?: number;
  page?: number;
  title?: string;
  evidence?: {document_id: number; page: number; quote: string}[];
};

type BenefitTrace = {
  status: 'calculated' | 'missing_input' | 'not_applicable' | 'unverified';
  amount: string | null;
  branch_id: string | null;
  reason?: string | null;
  missing_inputs: string[];
  used_assumptions: Record<string, {description: string}>;
  valuations?: Record<string, {source?: BenefitSource}>;
  state?: Record<string, string | number | boolean> | null;
};

type BenefitComponent = BenefitTrace & {result_key: string; source: BenefitSource};

export type BenefitResult = {
  product_id: number;
  mode: 'normal' | 'strict';
  assumption_version: string | null;
  groups: {group_key: string; settlement: BenefitTrace; components: BenefitComponent[]}[];
  dependencies: Record<string, BenefitComponent>;
};

const statuses: Record<BenefitTrace['status'], string> = {
  calculated: '已判定状态', missing_input: '待补资料', not_applicable: '不适用', unverified: '待核验',
};
const labels: Record<string, string> = {
  death_settlement: '身故给付结算',
  covered_death: '保障给付',
  excluded_death_applicant_intent: '投保人故意行为免责',
  contract_in_force: '合同是否有效',
  applicant_intent_caused_event: '是否因投保人故意行为导致',
  other_clause_exclusion_caused_event: '是否触发其他条款免责',
  suicide_caused_event: '是否因自杀导致',
  contract_reinstated: '合同是否复效',
  no_civil_capacity_at_event: '事件发生时是否无民事行为能力',
  death_occurred: '是否发生身故事件',
  event_date: '事件日期',
  guaranteed_cash_value_at_event: '事件时保证现金价值',
  dividend_cash_value_at_event: '事件时红利现金价值',
  basic_sum_assured: '基本保险金额',
  deductible_debt: '可扣欠款',
  contract_status: '情景下合同状态',
  in_force: '有效',
  terminated: '终止',
  payment_kind: '款项类型',
  premium_refund: '退还保费',
  recipient: '款项领取人',
  recipient_basis: '款项归属',
  policyholder: '投保人',
  insured: '被保险人',
  death_beneficiary: '身故保险金受益人',
  insured_heirs_excluding_applicant: '被保险人的继承人（投保人除外）',
};

function label(key: string) {
  return labels[key] ?? key;
}

function Source({source}: {source: BenefitSource}) {
  return <ul className="benefit-sources">
    {source.evidence?.length ? source.evidence.map((cite, i) =>
      <li key={i}>文档 #{cite.document_id} · 第 {cite.page} 页{cite.quote && <q>{cite.quote}</q>}</li>
    ) : source.document_id != null && <li>
      文档 #{source.document_id}{source.page != null && ` · 第 ${source.page} 页`}
    </li>}
  </ul>;
}

function Trace({trace}: {trace: BenefitTrace}) {
  const assumptions = Object.entries(trace.used_assumptions);
  const branchLabel = trace.status === 'missing_input' || trace.status === 'unverified' ? '待核分支' : '分支';
  return <>
    <p><strong>{trace.amount === null ? statuses[trace.status] : `${trace.amount} 元`}</strong>
      {trace.branch_id && <span> · {branchLabel} {label(trace.branch_id)}
        {label(trace.branch_id) !== trace.branch_id && `（${trace.branch_id}）`}</span>}
    </p>
    {trace.reason && <p className="muted">状态依据 {trace.reason}</p>}
    {trace.state && <p>{Object.entries(trace.state).map(([key, value]) =>
      `${label(key)} ${typeof value === 'boolean' ? (value ? '是' : '否') : label(String(value))}`
    ).join(' · ')}</p>}
    {assumptions.length > 0 && <>
      <p>本次采用的假设，仍待核实</p>
      <ul>{assumptions.map(([key, assumption]) => <li key={key}>{assumption.description}</li>)}</ul>
    </>}
    {trace.missing_inputs.length > 0 &&
      <p>待补或核实 {trace.missing_inputs.map(label).join('、')}</p>}
    {Object.entries(trace.valuations ?? {}).map(([key, valuation]) => valuation.source && <div key={key}>
      <p>估值来源 {label(key)}</p><Source source={valuation.source} />
    </div>)}
  </>;
}

function Component({component}: {component: BenefitComponent}) {
  const {source} = component;
  return <details>
    <summary>{source.title ?? label(component.result_key)}
      {source.formula_id != null && ` · 公式 #${source.formula_id}`}</summary>
    <Trace trace={component} />
    <Source source={source} />
  </details>;
}

export default function BenefitReceipt({result}: {result: BenefitResult}) {
  return <section className="benefit-receipt" aria-label="合同给付结果">
    <h3>合同给付结果</h3>
    <p><strong>{result.mode === 'normal' ? '正常情景试算' : '严格核算'}</strong>
      {' · '}产品 #{result.product_id}{result.assumption_version && ` · 假设版本 ${result.assumption_version}`}
    </p>
    <p className="muted">{result.mode === 'normal'
      ? '按所列事实和假设试算。实际给付以合同、实际事件和估值核实后的结果为准。'
      : '按已提供的事实和证据试算。实际给付以核实结果为准。'}</p>
    {result.groups.map(group => <section key={group.group_key} className="benefit-group"
      aria-label={label(group.group_key)}>
      <h4>{label(group.group_key)}</h4>
      <div aria-label="结算" role="group"><Trace trace={group.settlement} /></div>
      {group.components.map(component => <div key={component.result_key}>
        <Component component={component} />
        {component.source.evidence?.length ? <p className="muted">条款来源 {component.source.evidence
          .map(cite => `文档 #${cite.document_id} · 第 ${cite.page} 页`).join('、')}</p> : null}
      </div>)}
    </section>)}
    {Object.keys(result.dependencies).length > 0 && <div className="benefit-group">
      <h4>关联给付</h4>
      {Object.values(result.dependencies).map(component => <Component key={component.result_key} component={component} />)}
    </div>}
  </section>;
}
