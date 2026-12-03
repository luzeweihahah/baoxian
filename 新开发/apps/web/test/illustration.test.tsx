// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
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
