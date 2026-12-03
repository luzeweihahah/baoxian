import { useState } from 'react';
import { authHeaders, readError } from './api';

export type Inputs = {
  scenario?: string | null;
  exit_year?: number | null;
  exit_timing?: 'year_end' | 'event_day';
  sex?: string | null;
  payment_mode?: 'annual' | 'single' | null;
  payment_years?: number | null;
  coverage_years?: number | null;
  table_key?: string | null;
  age?: number | null;
  annual_premium?: string | null;
  single_premium?: string | null;
  basic_amount?: string | null;
};
type Year = {
  source_year: number | null;
  policy_year?: number;
  attained_age: number;
  cash_value: string | null;
  benefit: string | null;
  premium?: string;
  cumulative_premium?: string;
  cumulative_benefit?: string;
  death_benefit?: string | null;
};
export type Result = {
  conditions: Inputs;
  table_keys: string[];
  missing: string[];
  rows: Year[];
  display?: 'full' | 'focused';
  exit?: {year: number; time: string; amount: string | null; scenario?: string; amount_kind?: string};
  assumptions?: string[];
  basic_amount?: string;
  single_premium?: string | null;
};

export const fields = {
  exit_year: '退出年序', exit_timing: '退出时点', scenario: '情景', sex: '被保险人性别', payment_mode: '交费方式',
  payment_years: '交费年数', coverage_years: '保险期间（年）', table_key: '现金价值表条件',
  age: '被保险人投保年龄', annual_premium: '年交保费', single_premium: '趸交保费', basic_amount: '基本保险金额',
};

const cashFormatter = new Intl.NumberFormat('zh-CN', {
  minimumFractionDigits: 1, maximumFractionDigits: 1, useGrouping: false,
});

function cashAmount(value: string | null) {
  return value == null ? '—' : cashFormatter.format(Number(value));
}

export default function IllustrationPanel({ productId, token }: { productId: number; token: string }) {
  const [inputs, setInputs] = useState<Inputs>({});
  const [options, setOptions] = useState<string[]>([]);
  const [question, setQuestion] = useState('');
  const [message, setMessage] = useState('');
  const [result, setResult] = useState<Result>();
  const [busy, setBusy] = useState(false);
  const isSingle = inputs.payment_mode === 'single' || inputs.single_premium != null;
  const numberFields = isSingle
    ? (['age', 'coverage_years', 'single_premium', 'basic_amount'] as const)
    : (['age', 'payment_years', 'coverage_years', 'annual_premium', 'basic_amount'] as const);

  function change(values: Inputs) {
    setInputs(values);
    setResult(undefined);
    setMessage('');
  }
  function changePaymentMode(mode: 'annual' | 'single') {
    setOptions([]);
    change({
      ...inputs, payment_mode: mode, table_key: undefined,
      payment_years: undefined, annual_premium: undefined, single_premium: undefined,
    });
  }
  async function run(chat: boolean) {
    setBusy(true);
    setMessage('');
    setResult(undefined);
    try {
      const conditions = isSingle && !chat ? {...inputs, table_key: undefined} : inputs;
      const response = await fetch(`/api/products/${productId}/illustration${chat ? '/chat' : ''}`, {
        method: 'POST', headers: { ...authHeaders(token), 'Content-Type': 'application/json' },
        body: JSON.stringify(chat ? { question, conditions } : conditions),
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
      <label>交费方式 <select value={isSingle ? 'single' : 'annual'} onChange={e => changePaymentMode(e.target.value === 'single' ? 'single' : 'annual')}>
        <option value="annual">年交</option><option value="single">趸交</option>
      </select></label>
      {isSingle ? result?.conditions.table_key && <p>现金价值表条件 {result.conditions.table_key}</p> :
        <label>现金价值表条件 <select value={inputs.table_key ?? ''} onChange={e => change({...inputs, sex:undefined, payment_years:undefined, table_key:e.target.value || undefined})}>
          <option value="">请选择</option>{options.map(key => <option key={key}>{key}</option>)}</select></label>}
      <label>情景 <select value={inputs.scenario ?? 'survival'} onChange={e => change({...inputs, scenario:e.target.value, exit_year:undefined, exit_timing:'year_end'})}>
        <option value="survival">生存</option><option value="surrender">年末退保</option><option value="death">年末身故</option></select></label>
      {inputs.scenario && inputs.scenario !== 'survival' && <label>退出年序 <input type="number" min={0} value={inputs.exit_year ?? ''}
        onChange={e => change({...inputs, exit_year:e.target.value === '' ? undefined : Number(e.target.value)})}/></label>}
      <label>被保险人性别 <select value={inputs.sex ?? ''} onChange={e => change({...inputs, table_key:undefined, sex:e.target.value || undefined})}><option value="">请选择</option><option value="male">男</option><option value="female">女</option></select></label>
      {numberFields.map(key => {
        const isInteger = key === 'age' || key === 'payment_years' || key === 'coverage_years';
        return <label key={key}>{fields[key]} <input type="number" min={key === 'age' ? 0 : isInteger ? 1 : 0.01}
          max={isInteger ? 130 : undefined} step={isInteger ? 1 : 'any'} value={inputs[key] ?? ''}
          onChange={e => {
            const value = e.target.value;
            change({
              ...inputs, table_key: key === 'payment_years' || key === 'coverage_years' ? undefined : inputs.table_key,
              [key]: value === '' ? undefined : isInteger ? Number(value) : value,
            });
          }}/></label>;
      })}
      <button type="button" onClick={() => void run(false)}>{options.length ? '更新演示' : '读取产品演示条件'}</button>
      <label>向 Hermes 描述投保条件 <input value={question} onChange={e => setQuestion(e.target.value)} /></label>
      <button type="button" disabled={!question.trim()} onClick={() => void run(true)}>提交问题</button>
    </fieldset>
    {message && <p role="status">{message}</p>}
    {result && result.display !== 'focused' && <IllustrationResult result={result} />}
  </section>;
}

export function IllustrationResult({ result }: {result: Result}) {
  const initial = result.rows.find(row => (row.policy_year ?? row.source_year) === 0 && row.cash_value != null);
  const rows = result.rows.filter(row => (row.policy_year ?? row.source_year ?? 0) > 0);
  const hasDeathBenefit = rows.some(row => row.death_benefit != null);
  const single = result.conditions.payment_mode === 'single' || result.conditions.single_premium != null;
  const missing = single ? result.missing.filter(key => key !== 'table_key') : result.missing;
  return <>
    {missing.length > 0 && <p>请补充 {missing.map(key => fields[key as keyof typeof fields] || key).join('、')}</p>}
    {single && missing.length === 0 && result.missing.includes('table_key') && <p>未匹配已发布的现金价值表条件</p>}
    {result.basic_amount != null && <p>基本保险金额 {result.basic_amount} 元</p>}
    {result.single_premium != null && <p>趸交保费 {result.single_premium} 元</p>}
    {result.assumptions?.length ? <p>演示假设：{result.assumptions.join('，')}</p> : null}
    {result.exit?.amount != null && <p>
      {result.exit.year === 0 ? '源表第 0 年' : `第 ${result.exit.year} 个保单年度`}
      {result.exit.amount_kind === 'gross_cash_value' ? '末退保毛额' : '终止给付'}{' '}
      {result.exit.scenario === 'death' ? result.exit.amount : cashAmount(result.exit.amount)} 元
    </p>}
    {initial && result.exit?.year !== 0 && <p>源表第 0 年现价 {cashAmount(initial.cash_value)} 元</p>}
    {rows.length > 0 && <div className="parse-grid-scroll">
      <table>
        <caption>逐年演示（金额单位为元）</caption>
        <thead><tr>
          {['保单年度', '到达年龄', '当年保费', '累计保费', '当年保证领取', '累计领取'].map(label =>
            <th key={label}>{label}</th>)}
          {hasDeathBenefit && <th>身故给付</th>}
          <th>退保现价</th>
        </tr></thead>
        <tbody>{rows.map(row => {
          const year = row.policy_year ?? row.source_year;
          return <tr key={year}>
            <td>{year}</td><td>{row.attained_age}</td>
            <td>{row.premium ?? '—'}</td><td>{row.cumulative_premium ?? '—'}</td>
            <td>{row.benefit ?? '—'}</td><td>{row.cumulative_benefit ?? '—'}</td>
            {hasDeathBenefit && <td>{row.death_benefit ?? '—'}</td>}
            <td>{cashAmount(row.cash_value)}</td>
          </tr>;
        })}</tbody>
      </table>
    </div>}
  </>;
}
