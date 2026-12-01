// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import IllustrationPanel from '../src/IllustrationPanel';

afterEach(() => { cleanup(); vi.unstubAllGlobals(); });
it('displays the API value with fit quality and clears the old result on edit', async () => {
  const request = vi.fn(async () => Response.json({
    conditions: {age: 0}, table_keys: ['选择表'], missing: [], gaps: ['缺少责任规则'],
    rows: [{source_year: 0, attained_age: 0, cash_value: '1225.52', quality: 'external_fit',
            relative_tolerance:'0.005', absolute_tolerance:'4', source_value:'612.76'}],
  }));
  vi.stubGlobal('fetch', request);
  render(<IllustrationPanel productId={7} token="test" />);
  fireEvent.click(screen.getByRole('button', {name:'读取产品演示条件'}));
  expect(await screen.findByText('1225.52')).toBeTruthy();
  expect(screen.getByText('外部拟合近似')).toBeTruthy();
  expect(request.mock.calls[0]).toEqual(['/api/products/7/illustration', expect.objectContaining({ method:'POST', body:'{}' })]);
  fireEvent.change(screen.getByLabelText('被保险人投保年龄'), {target:{value:'1'}});
  expect(screen.queryByText('1225.52')).toBeNull();
});
