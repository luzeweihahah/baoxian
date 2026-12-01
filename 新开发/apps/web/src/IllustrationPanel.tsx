import { useState } from 'react';
import { authHeaders, readError } from './api';

export type Inputs = { scenario?: string | null; exit_year?: number | null; sex?: string | null; payment_years?: number | null; table_key?: string | null; age?: number | null; annual_premium?: string | null; basic_amount?: string | null };
type Year = {
  source_year: number | null; policy_year?: number; attained_age: number; cash_value: string | null; benefit: string | null;
  events?: { formula_id: number; document_id: number; title?: string; month?: number; gap?: string; pages: number[]; amount: string | null }[];
  quality?: string; source_value?: string; absolute_tolerance?: string; relative_tolerance?: string;
  premium?: string; cumulative_premium?: string; cumulative_benefit?: string; death_benefit?: string;
};
export type Result = {
  conditions: Inputs; table_keys: string[]; missing: string[]; gaps: string[]; rows: Year[];
  source?: CashValueSource;
  exit?: {year: number; time: string; amount: string | null; quality?: string};
  assumptions?: string[];
  basic_amount?: string;
  rate_source?: { artifact_id: number; document_id: number; rate: string; measure: { quantity: string; denominator: string; basis: number }; cell: {page: number; row: number; column: number} };
};

export const fields = {exit_year:"退出年序", scenario:"情景", sex:'被保险人性别', payment_years:'交费年数', table_key: '现金价值表条件', age: '被保险人投保年龄', annual_premium: '年交保费', basic_amount: '基本保险金额'};

export type CashValueSource = {
  document_id: number; page: number; table_id: string; unit: string;
  cash_value_basis?: {input: keyof Inputs; amount: string | null; table_unit_amount: string};
};

export function CashValueReference({ source }: { source: CashValueSource }) {
  return <>
    <p>文档 {source.document_id}，第 {source.page} 页，表 {source.table_id}，{source.unit}</p>
    {source.cash_value_basis && <p>计价基数：{fields[source.cash_value_basis.input]} {source.cash_value_basis.amount ?? '待补充'} 元，表单位基数 {source.cash_value_basis.table_unit_amount} 元</p>}
  </>;
}

export default function IllustrationPanel({ productId, token }: { productId: number; token: string }) {
  const [inputs, setInputs] = useState<Inputs>({});
  const [options, setOptions] = useState<string[]>([]);
  const [question, setQuestion] = useState('');
  const [message, setMessage] = useState('');
  const [result, setResult] = useState<Result>();
  const [busy, setBusy] = useState(false);

  function change(values: Inputs) {
    setInputs(values);
    setResult(undefined);
    setMessage('');
  }
  async function run(chat: boolean) {
    setBusy(true);
    setMessage('');
    setResult(undefined);
    try {
      const response = await fetch(`/api/products/${productId}/illustration${chat ? '/chat' : ''}`, {
        method: 'POST', headers: { ...authHeaders(token), 'Content-Type': 'application/json' },
        body: JSON.stringify(chat ? { question, conditions: inputs } : inputs),
      });
      if (!response.ok) throw new Error(await readError(response));
      const body = await response.json();
      const data: Result | null = chat ? body.result : body;
      if (chat) setMessage(body.message);
      if (data) {
        setOptions(data.table_keys);
        setInputs(data.conditions);
        setResult(data);
      }
    } catch (error) {
      setMessage(error instanceof Error ? error.message : '演示请求失败');
    } finally { setBusy(false); }
  }

  return <section aria-label="产品利益演示"><h4>产品利益演示</h4>
    <fieldset disabled={busy}><legend>试算条件</legend>
      <label>现金价值表条件 <select value={inputs.table_key ?? ''} onChange={e => change({...inputs, sex:undefined, payment_years:undefined, table_key:e.target.value || undefined})}>
        <option value="">请选择</option>{options.map(key => <option key={key}>{key}</option>)}</select></label>
      <label>情景 <select value={inputs.scenario ?? 'survival'} onChange={e => change({...inputs, scenario:e.target.value, exit_year:undefined})}>
        <option value="survival">生存</option><option value="surrender">年末退保</option><option value="death">年末身故</option></select></label>
      {inputs.scenario && inputs.scenario !== 'survival' && <label>退出年序 <input type="number" min={0} value={inputs.exit_year ?? ''}
        onChange={e => change({...inputs, exit_year:e.target.value === '' ? undefined : Number(e.target.value)})}/></label>}
      <label>被保险人性别 <select value={inputs.sex ?? ''} onChange={e => change({...inputs, table_key:undefined, sex:e.target.value || undefined})}><option value="">请选择</option><option value="male">男</option><option value="female">女</option></select></label>
      {(['age', 'payment_years', 'annual_premium', 'basic_amount'] as const).map(key =>
        <label key={key}>{fields[key]} <input type="number" min={key === 'age' ? 0 : 0.01} step={key === 'age' ? 1 : 'any'}
          value={inputs[key] ?? ''} onChange={e => change({...inputs, table_key:key === 'payment_years' ? undefined : inputs.table_key, [key]: e.target.value === '' ? undefined :
            (key === 'age' || key === 'payment_years') ? Number(e.target.value) : e.target.value})}/></label>)}
      <button type="button" onClick={() => void run(false)}>{options.length ? '更新演示' : '读取产品演示条件'}</button>
      <label>向 Hermes 描述投保条件 <input value={question} onChange={e => setQuestion(e.target.value)} /></label>
      <button type="button" disabled={!question.trim()} onClick={() => void run(true)}>提交问题</button>
    </fieldset>
    {message && <p role="status">{message}</p>}
    {result && <IllustrationResult result={result} />}
  </section>;
}

export function IllustrationResult({ result, collapseRows = false }: {result: Result; collapseRows?: boolean}) {
  const rows = <table><caption>逐年演示（金额单位为元）</caption>
        <thead><tr>{['源表年序 / 保单年度','到达年龄','当年保费','累计保费','当年保证领取','累计领取','身故情景','退保现价','计算依据'].map(h => <th key={h}>{h}</th>)}</tr></thead>
        <tbody>{result.rows.map(r => <tr key={r.source_year ?? r.policy_year}><td>{r.source_year ?? `第 ${r.policy_year} 年`}</td><td>{r.attained_age}</td>
          {[r.premium,r.cumulative_premium,r.benefit,r.cumulative_benefit,r.death_benefit,r.cash_value].map((v,i) => <td key={i}>{v ?? '待核'}</td>)}
          <td>{r.events?.map((e,i) => <details key={`${e.formula_id}-${i}`}><summary>{e.title || '保证领取'}</summary>{e.month ? `生效后第 ${e.month} 个月` : "周年日"}生存给付 {e.gap} {e.amount ?? '待核'} 元，文档 {e.document_id} 第 {e.pages.join('、')} 页</details>)}{r.quality === 'external_fit' && <details><summary>外部拟合近似</summary>模型格值 {r.source_value}；金额按表头基数换算。绝对容差 {r.absolute_tolerance ?? '待核'} 元，相对容差 {r.relative_tolerance == null ? "待核" : `${Number(r.relative_tolerance) * 100}%`}（取较大值）。</details>}</td>
        </tr>)}</tbody></table>;
  return <>
      {result.missing.length > 0 && <p>请补充 {result.missing.map(k => fields[k as keyof Inputs] || k).join('、')}</p>}
      {result.basic_amount && <p>基本保险金额（试算）{result.basic_amount} 元</p>}
      {result.rate_source && <details><summary>费率换算依据</summary>文档 {result.rate_source.document_id}，第 {result.rate_source.cell.page} 页，行 {result.rate_source.cell.row}，列 {result.rate_source.cell.column}，产物 {result.rate_source.artifact_id}。
        每 {result.rate_source.measure.basis} 元{result.rate_source.measure.denominator === 'annual_premium' ? '年交保费' : '基本保额'}对应 {result.rate_source.rate} 元{result.rate_source.measure.quantity === 'annual_premium' ? '年交保费' : '基本保额'}。</details>}
      {result.exit && <p>第 {result.exit.year} 年退出（{result.exit.time}），终止给付 {result.exit.amount ?? '待核'}{result.exit.amount && ' 元'} {result.exit.quality === 'external_fit' && '（外部拟合近似）'}</p>}
      {result.assumptions && <p>演示假设：{result.assumptions.join("；")}</p>}
      {result.gaps.map((gap, i) => <p key={i}>{gap}</p>)}
      {result.source && <CashValueReference source={result.source} />}
      {result.rows.length > 0 && (collapseRows ? <details><summary>查看逐年演示</summary><div className="parse-grid-scroll">{rows}</div></details> : rows)}
  </>;
}
