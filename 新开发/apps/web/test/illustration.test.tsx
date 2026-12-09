// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import IllustrationPanel from '../src/IllustrationPanel';

afterEach(() => { cleanup(); vi.unstubAllGlobals(); });
it('displays one decimal, separates the first source point and clears the old result on edit', async () => {
  const request = vi.fn(async () => Response.json({
    conditions: {age: 0}, table_keys: ['选择表'], missing: [], gaps: ['缺少责任规则'],
    rows: [{source_year: 0, attained_age: 0, cash_value: '1225.52', quality: 'external_fit',
            relative_tolerance:'0.005', absolute_tolerance:'4', source_value:'612.76'},
           {source_year: 1, attained_age: 1, cash_value: '1234.56', death_benefit: '4321'}],
  }));
  vi.stubGlobal('fetch', request);
  render(<IllustrationPanel productId={7} token="test" />);
  fireEvent.click(screen.getByRole('button', {name:'读取产品演示条件'}));
  expect(await screen.findByText('源表第 0 年现价 1225.5 元')).toBeTruthy();
  expect(screen.getByText('1234.6')).toBeTruthy();
  expect(screen.getByRole('columnheader', {name: '身故给付'})).toBeTruthy();
  expect(screen.getAllByRole('row')).toHaveLength(2);
  expect(screen.queryByText('外部拟合近似')).toBeNull();
  expect(screen.queryByText('缺少责任规则')).toBeNull();
  expect(request.mock.calls[0]).toEqual(['/api/products/7/illustration', expect.objectContaining({ method:'POST', body:'{}' })]);
  fireEvent.change(screen.getByLabelText('被保险人投保年龄'), {target:{value:'1'}});
  expect(screen.queryByText('源表第 0 年现价 1225.5 元')).toBeNull();
});

it('uses server selection for single payment and clears incompatible fields when switching modes', async () => {
  const annualTable = '服务端年交表';
  const singleTable = '服务端趸交表';
  const request = vi.fn(async (_url: string, init: RequestInit) => {
    const conditions = JSON.parse(String(init.body));
    return Response.json({
      conditions: conditions.payment_mode === 'single' ? {...conditions, table_key: singleTable} : conditions,
      table_keys: [annualTable, singleTable],
      missing: [],
      rows: [],
    });
  });
  vi.stubGlobal('fetch', request);
  render(<IllustrationPanel productId={7} token="test" />);
  const changeField = (label: string, value: string) =>
    fireEvent.change(screen.getByLabelText(label), {target: {value}});
  fireEvent.click(screen.getByRole('button', {name:'读取产品演示条件'}));
  await screen.findByRole('option', {name:annualTable});
  changeField('交费年数', '3');
  changeField('年交保费', '10000');
  changeField('现金价值表条件', annualTable);
  changeField('交费方式', 'single');
  expect(screen.queryByLabelText('年交保费')).toBeNull();
  expect(screen.queryByLabelText('交费年数')).toBeNull();
  expect(screen.queryByLabelText('现金价值表条件')).toBeNull();
  changeField('被保险人性别', 'female');
  changeField('被保险人投保年龄', '0');
  changeField('保险期间（年）', '5');
  changeField('趸交保费', '100000');
  fireEvent.click(screen.getByRole('button', {name:'读取产品演示条件'}));
  expect(await screen.findByText(`现金价值表条件 ${singleTable}`)).toBeTruthy();
  expect(request.mock.calls[1]).toEqual(['/api/products/7/illustration', expect.objectContaining({
    body: expect.any(String),
  })]);
  expect(JSON.parse(String(request.mock.calls[1][1].body))).toEqual({
    payment_mode: 'single', sex: 'female', age: 0, coverage_years: 5, single_premium: '100000',
  });

  changeField('保险期间（年）', '6');
  expect(screen.queryByText(`现金价值表条件 ${singleTable}`)).toBeNull();
  changeField('交费方式', 'annual');
  expect(screen.queryByLabelText('趸交保费')).toBeNull();
  expect(screen.queryByRole('option', {name:singleTable})).toBeNull();
  expect((screen.getByLabelText('年交保费') as HTMLInputElement).value).toBe('');
  expect((screen.getByLabelText('交费年数') as HTMLInputElement).value).toBe('');
  expect((screen.getByLabelText('保险期间（年）') as HTMLInputElement).value).toBe('6');
});

it('displays a reverse-calculated single premium and only the server-provided gross exit amount', async () => {
  const request = vi.fn(async (_url: string, init: RequestInit) => Response.json({
    conditions: JSON.parse(String(init.body)),
    table_keys: [], missing: [], basic_amount: '110700', single_premium: '100000',
    exit: { year: 2, time: '年末，已发生给付后', amount: '99000.25', scenario: 'surrender', amount_kind: 'gross_cash_value' },
    rows: [
      {source_year: 1, attained_age: 1, premium: '100000', cumulative_premium: '100000', cash_value: '97000'},
      {source_year: 2, attained_age: 2, premium: '0', cumulative_premium: '100000', cash_value: '99000.25'},
    ],
  }));
  vi.stubGlobal('fetch', request);
  render(<IllustrationPanel productId={7} token="test" />);
  const changeField = (label: string, value: string) =>
    fireEvent.change(screen.getByLabelText(label), {target: {value}});
  changeField('交费方式', 'single');
  changeField('保险期间（年）', '6');
  changeField('基本保险金额', '110700');
  changeField('情景', 'surrender');
  changeField('退出年序', '2');
  fireEvent.click(screen.getByRole('button', {name:'读取产品演示条件'}));
  expect(await screen.findByText('趸交保费 100000 元')).toBeTruthy();
  expect(screen.getByText('第 2 个保单年度末退保毛额 99000.3 元')).toBeTruthy();
  expect(screen.queryByText(/终止给付/)).toBeNull();
  expect(within(screen.getAllByRole('row')[2]).getAllByRole('cell').slice(2, 4).map(cell => cell.textContent)).toEqual(['0', '100000']);
  expect(JSON.parse(String(request.mock.calls[0][1].body))).toEqual({
    payment_mode: 'single', coverage_years: 6, basic_amount: '110700',
    scenario: 'surrender', exit_year: 2, exit_timing: 'year_end',
  });
});
