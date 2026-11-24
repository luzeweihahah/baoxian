import { useEffect, useMemo, useState, type FormEvent } from 'react';

import { authHeaders, readError } from './api';

interface InputSpec {
  type: string;
  min?: number;
  max?: number;
  options?: (string | number)[];
  description?: string;
}

interface RuleProduct {
  product_id?: number | null;
  product_code: string;
  product_name: string;
  company: string;
  version?: number;
  status?: string;
  currency?: string;
  inputs?: Record<string, InputSpec>;
}

interface MetricRow {
  policy_year: number;
  value: string | null;
  exact: string;
}

interface QuoteResult {
  product_code: string;
  product_name: string;
  inputs: Record<string, string>;
  metrics: Record<string, MetricRow[]>;
  constraints?: Record<string, unknown>;
  rules_version?: number;
  verification?: {
    status?: string;
    cases?: number;
    matched?: number;
    combos?: number;
    policy_years?: number;
    generated_at?: string;
    baseline?: string;
  };
}

const SHOWN_METRICS: [string, string][] = [
  ['cash_value', '现金价值'],
  ['cumulative_premium', '累计保费'],
  ['annual_annuity', '当年年金'],
  ['maturity_benefit', '满期金'],
  ['death_benefit', '身故金'],
  ['surrender_value', '退保金'],
];

function periodLabel(value: string | number) {
  const number = Number(value);
  return [60, 70, 80].includes(number) ? `至 ${number} 周岁` : `${number} 年`;
}

export default function CalculationPage({ token }: { token: string }) {
  const [products, setProducts] = useState<RuleProduct[]>([]);
  const [code, setCode] = useState('');
  const [sex, setSex] = useState<'male' | 'female'>('male');
  const [entryAge, setEntryAge] = useState('40');
  const [paymentYears, setPaymentYears] = useState('10');
  const [insurancePeriod, setInsurancePeriod] = useState('15');
  const [premium, setPremium] = useState('82070');
  const [result, setResult] = useState<QuoteResult | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const current = useMemo(
    () => products.find((item) => item.product_code === code) ?? null,
    [products, code],
  );

  useEffect(() => {
    if (!token) {
      setError('请先在页面顶部输入内部访问令牌');
      return;
    }

    void (async () => {
      try {
        const response = await fetch('/api/calculation/products', {
          headers: authHeaders(token),
        });

        if (!response.ok) {
          setError(await readError(response));
          return;
        }

        const data = (await response.json()) as { items: RuleProduct[] };
        setProducts(data.items);
        setCode((value) => value || data.items[0]?.product_code || '');
        setError(null);
      } catch (cause) {
        setError(cause instanceof Error ? cause.message : '加载规则产品失败');
      }
    })();
  }, [token]);

  useEffect(() => {
    const options = current?.inputs?.payment_years?.options;
    if (options && options.length > 0) {
      setPaymentYears((value) =>
        options.map(String).includes(value) ? value : String(options[0]),
      );
    }
  }, [current]);

  useEffect(() => {
    const options = current?.inputs?.insurance_period?.options;
    if (options && options.length > 0) {
      setInsurancePeriod((value) =>
        options.map(String).includes(value) ? value : String(options[0]),
      );
    }
  }, [current]);

  async function runQuote(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    setResult(null);

    try {
      const response = await fetch('/api/calculation/quote', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', ...authHeaders(token) },
        body: JSON.stringify({
          ...(current?.product_id
            ? { product_id: current.product_id }
            : { product_code: code }),
          sex,
          entry_age: Number(entryAge),
          payment_years: Number(paymentYears),
          ...(current?.inputs?.insurance_period
            ? { insurance_period: Number(insurancePeriod) }
            : {}),
          annual_premium: premium,
        }),
      });

      if (!response.ok) {
        setError(await readError(response));
        return;
      }

      setResult((await response.json()) as QuoteResult);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : '测算失败');
    } finally {
      setBusy(false);
    }
  }

  const baseAmount = result?.metrics?.base_amount?.[0]?.value ?? null;
  const cashRows = result?.metrics?.cash_value ?? [];
  const visibleRows = cashRows.filter(
    (row) =>
      row.policy_year <= 10 ||
      row.policy_year % 5 === 0 ||
      row.policy_year === cashRows.length,
  );

  return (
    <section>
      <h2>产品测算</h2>
      <p className="muted">
        按产品编号取规则，代入客户参数，输出逐年度金额。金额为确定性计算，非模型估算。
      </p>

      {error && <p className="error">{error}</p>}

      <form className="company-form" onSubmit={(event) => void runQuote(event)}>
        <label className="wide">
          产品
          <select value={code} onChange={(event) => setCode(event.target.value)}>
            {products.length === 0 ? (
              <option value="">（还没有可测算的规则产品）</option>
            ) : (
              products.map((item) => (
                <option key={item.product_code} value={item.product_code}>
                  {item.product_code} · {item.product_name}
                </option>
              ))
            )}
          </select>
        </label>

        <label>
          性别
          <select
            value={sex}
            onChange={(event) => setSex(event.target.value as 'male' | 'female')}
          >
            <option value="male">男</option>
            <option value="female">女</option>
          </select>
        </label>

        <label>
          投保年龄
          <input
            type="number"
            min={current?.inputs?.entry_age?.min ?? 0}
            max={current?.inputs?.entry_age?.max ?? 60}
            value={entryAge}
            onChange={(event) => setEntryAge(event.target.value)}
          />
        </label>

        {current?.inputs?.insurance_period && (
          <label>
            保险期间
            <select
              value={insurancePeriod}
              onChange={(event) => setInsurancePeriod(event.target.value)}
            >
              {(current?.inputs?.insurance_period?.options ?? []).map((option) => (
                <option key={String(option)} value={String(option)}>
                  {periodLabel(option)}
                </option>
              ))}
            </select>
          </label>
        )}

        <label>
          交费期间（1 = 一次性）
          <select
            value={paymentYears}
            onChange={(event) => setPaymentYears(event.target.value)}
          >
            {(current?.inputs?.payment_years?.options ?? [1, 3, 5, 6, 8, 10, 20]).map(
              (option) => (
                <option key={String(option)} value={String(option)}>
                  {String(option) === '1' ? '一次性交付' : `${option} 年交`}
                </option>
              ),
            )}
          </select>
        </label>

        <label>
          年交保费（元）
          <input
            value={premium}
            onChange={(event) => setPremium(event.target.value)}
            inputMode="decimal"
          />
        </label>

        <div className="actions wide">
          <button type="submit" disabled={busy || !code}>
            {busy ? '计算中…' : '测算'}
          </button>
        </div>
      </form>

      {result && (
        <>
          <h3>
            {result.product_name} · {result.product_code}
          </h3>
          <p className="muted">
            基本保额 {baseAmount ?? '—'} 元 · 规则版本 {result.rules_version ?? '—'} · 验算{' '}
            {result.verification?.status === 'passed'
              ? result.verification.cases
                ? `通过（${result.verification.matched}/${result.verification.cases}）`
                : result.verification.combos
                  ? `通过（${result.verification.combos} 组 / ${result.verification.policy_years} 年）`
                  : '通过'
              : result.verification?.status ?? '未提供'}
          </p>

          <table>
            <thead>
              <tr>
                <th>保单年度</th>
                {SHOWN_METRICS.map(([key, label]) => (
                  <th key={key}>{label}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {visibleRows.map((row) => (
                <tr key={row.policy_year}>
                  <td>{row.policy_year}</td>
                  {SHOWN_METRICS.map(([key]) => (
                    <td key={key}>
                      {result.metrics[key]?.[row.policy_year - 1]?.value ?? '—'}
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
          <p className="muted">
            表格按年度 1–10、其后每 5 年、以及最后一年展示；接口返回全部年度数据。
          </p>
        </>
      )}
    </section>
  );
}
