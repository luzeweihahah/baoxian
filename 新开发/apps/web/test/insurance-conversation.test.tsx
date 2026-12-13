// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import App from '../src/App';

const sessionId = 'insurance-session';
const conditions = {sex: 'male', age: 0, payment_years: 1, annual_premium: '2000', scenario: 'surrender', exit_year: 0};
const source = {document_id: 9, formula_id: 10, page: 2, table_id: 'cash-table', unit: '每 1000 元年交保险费',
  cash_value_basis: {input: 'annual_premium', amount: '2000.00', table_unit_amount: '1000'}};
const candidates = [
  {product_id: 382, name: '同名产品', company: '样例公司', filing_number: '备案 A', sales_status: 'active'},
  {product_id: 383, name: '同名产品', company: '样例公司', filing_number: '备案 B', sales_status: 'stopped'},
];

type Request = {request_id: string; message: string; conversation_id: string | null; product_id?: number; case_id?: string; revision?: number};

function receipt(input: Request, extra: Record<string, unknown>) {
  return {...input, conversation_id: sessionId, turn_id: input.request_id, status: 'completed',
    answer: null, product_id: null, conditions: {}, candidates: [], result: null, evidence: [],
    missing: [], gaps: [], error: null, ...extra};
}

function calculation(input: Request, amount: string, premium: string, display = 'focused') {
  const data = {...conditions, annual_premium: premium};
  const basis = {...source, cash_value_basis: {...source.cash_value_basis, amount: premium}};
  return receipt(input, {product_id: 382, conditions: data, evidence: [basis], answer: '现价已计算', result: {
    display, conditions: data, source: basis, missing: [], gaps: ['身故给付待核'], table_keys: [],
    assumptions: ['合同持续有效'],
    rows: [{source_year: 0, attained_age: 0, cash_value: amount},
           {source_year: 1, attained_age: 1, cash_value: '1728.36'}],
  }});
}

function ask(message: string) {
  fireEvent.change(screen.getByLabelText('你的问题'), {target: {value: message}});
  fireEvent.click(screen.getByRole('button', {name: '发送'}));
}

function restore() {
  fireEvent.change(screen.getByLabelText('要恢复的业务会话 ID'), {target: {value: sessionId}});
  fireEvent.click(screen.getByRole('button', {name: '读取会话'}));
}

function openConversation() {
  window.history.replaceState(null, '', '/insurance');
  sessionStorage.setItem('baoxian.insurance.token', 'test');
  return render(<App />);
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  sessionStorage.clear();
  window.history.replaceState(null, '', '/');
});

it('独立对话页使用自己的标签标题并遮住本机访问令牌', () => {
  sessionStorage.setItem('baoxian.token', 'management');
  openConversation();
  expect(document.title).toBe('保险 Agent 对话');
  const token = screen.getByLabelText<HTMLInputElement>('保险客户端令牌');
  expect(token.type).toBe('password');
  expect(token.value).toBe('test');
  expect(sessionStorage.getItem('baoxian.token')).toBe('management');
});

it('AC-03 从完成回执及恢复历史展示实际假设、净额、分支、来源和严格模式缺项', async () => {
  const normal = {
    status: 'calculated', amount: '12400.00', branch_id: 'covered_death', missing_inputs: [],
    used_assumptions: {contract_in_force: {description: '假设合同在给付时点有效'}},
  };
  const strict = {
    status: 'missing_input', amount: null, branch_id: 'covered_death',
    missing_inputs: ['contract_in_force'], used_assumptions: {},
  };
  const turns: unknown[] = [];
  vi.stubGlobal('fetch', vi.fn(async (_url: string, init?: RequestInit) => {
    if (!init?.body) return Response.json({conversation_id: sessionId, product_id: 4, turns});
    const input = JSON.parse(String(init.body));
    const mode = turns.length === 0 ? 'normal' : 'strict';
    const settlement = mode === 'normal' ? normal : strict;
    const turn = receipt(input, {product_id: 4, answer: '请见计算结果', benefit_result: {
      product_id: 4, mode, assumption_version: mode === 'normal' ? 'normal-benefit-v1' : null,
      groups: [{group_key: 'death_settlement', settlement, components: [{
        ...settlement, result_key: 'death', source: {document_id: 7, formula_id: 9, title: '身故保险金',
          evidence: [{page: 2, document_id: 7, quote: '身故给付条款'}]},
      }]}], dependencies: {},
    }});
    turns.push(turn);
    return Response.json(turn);
  }));
  openConversation();
  ask('按正常情景试算身故给付');
  const result = await screen.findByRole('region', {name: '合同给付结果'});
  const settlement = within(within(result).getByRole('group', {name: '结算'}));
  expect(settlement.getByText('12400.00 元')).toBeTruthy();
  expect(settlement.getByText('假设合同在给付时点有效')).toBeTruthy();
  expect(settlement.getByText(/covered_death/)).toBeTruthy();
  expect(within(result).getByText(/条款来源 文档 #7 · 第 2 页/)).toBeTruthy();
  ask('改按已核事实核算，不使用假设');
  await screen.findByText('严格核算');
  await act(async () => restore());
  await screen.findByRole('button', {name: '刷新会话'});
  const [first, second] = screen.getAllByRole('region', {name: '合同给付结果'});
  expect(within(within(first).getByRole('group', {name: '结算'})).getByText('12400.00 元')).toBeTruthy();
  const strictSettlement = within(within(second).getByRole('group', {name: '结算'}));
  expect(strictSettlement.getByText(/待补或核实.*合同是否有效/)).toBeTruthy();
  expect(strictSettlement.getByText(/待核分支.*covered_death/)).toBeTruthy();
  expect(within(second).queryByText('12400.00 元')).toBeNull();
});

it('AC-01 从独立入口搜索候选并明确选择同名版本，选定后收起候选', async () => {
  const send = vi.fn((input: Request) => {
    if (!input.product_id) return receipt(input, {answer: '请选择一个版本', candidates});
    const current = input.product_id === 382 ? source : {...source, document_id: 11, table_id: 'different-table'};
    return receipt(input, {product_id: input.product_id, evidence: [current],
      candidates: candidates.filter(candidate => candidate.product_id === input.product_id),
      answer: `已选定产品 ${input.product_id}`});
  });
  vi.stubGlobal('fetch', vi.fn(async (url: string, init?: RequestInit) => {
    expect(url).toBe('/api/insurance/chat');
    expect(init?.headers).toMatchObject({Authorization: 'Bearer test'});
    return Response.json(send(JSON.parse(String(init?.body))));
  }));
  openConversation();

  ask('同名产品能退多少？');
  expect(await screen.findByText('请选择一个版本')).toBeTruthy();
  expect(screen.getByText(/备案 A/)).toBeTruthy();
  expect(screen.getByText(/备案 B/)).toBeTruthy();
  fireEvent.click(screen.getByRole('button', {name: '选择产品 #382'}));
  ask('用这一款');
  expect(await screen.findByText('已选定产品 382')).toBeTruthy();
  expect(screen.queryByRole('button', {name: '选择产品 #382'})).toBeNull();

  fireEvent.change(screen.getByLabelText('指定产品 ID（可选）'), {target: {value: '383'}});
  ask('换这款，查依据');
  expect(await screen.findByText('已选定产品 383')).toBeTruthy();
  expect(send.mock.calls.map(([input]) => [input.conversation_id, input.product_id]))
    .toEqual([[null, undefined], [sessionId, 382], [sessionId, 383]]);
});

it('AC-02 普通问答只显示答案，明确请求的完整演示从年度 1 开始', async () => {
  vi.stubGlobal('fetch', vi.fn(async (_url: string, init?: RequestInit) => {
    const input = JSON.parse(String(init?.body));
    return Response.json(calculation(input, '1225.52', '2000',
      input.message === '给出完整演示表' ? 'full' : 'focused'));
  }));
  openConversation();

  ask('第 0 年的现价是多少？');
  expect(await screen.findByText('现价已计算')).toBeTruthy();
  expect(screen.queryByRole('table')).toBeNull();
  expect(screen.queryByText('身故给付待核')).toBeNull();

  ask('给出完整演示表');
  const table = await screen.findByRole('table', {name: /逐年演示/});
  const rows = within(table).getAllByRole('row');
  expect(rows).toHaveLength(2);
  expect(within(rows[1]).getAllByRole('cell')[0].textContent).toBe('1');
  expect(within(rows[1]).getByText('1728.4')).toBeTruthy();
  expect(screen.getByText('源表第 0 年现价 1225.5 元')).toBeTruthy();
  expect(screen.getByText('演示假设：合同持续有效')).toBeTruthy();
  expect(screen.queryByText('查看依据回执')).toBeNull();
  expect(screen.queryByText('身故给付待核')).toBeNull();
  expect(screen.queryByRole('columnheader', {name: '身故给付'})).toBeNull();
});

it('AC-03 复制业务会话 ID，恢复后读取旧回合，再用同一 ID 追问，新对话清空上下文', async () => {
  const first = {request_id: 'initial-request', conversation_id: null, message: '金额和依据'};
  const stored = calculation(first, '1225.52', '2000.00');
  const send = vi.fn((input: Request) => receipt(input, input.conversation_id ? {
    product_id: 382, answer: '刚才用的是现金价值表 cash-table', evidence: [source],
  } : {conversation_id: 'fresh-session', answer: '请先给出产品'}));
  const writeText = vi.fn(async () => {});
  vi.stubGlobal('navigator', Object.create(navigator, {clipboard: {value: {writeText}}}));
  vi.stubGlobal('fetch', vi.fn(async (url: string, init?: RequestInit) => {
    if (url === '/api/insurance/conversations/' + sessionId) return Response.json({
      conversation_id: sessionId, product_id: 382, conditions, turns: [stored],
    });
    expect(url).toBe('/api/insurance/chat');
    return Response.json(send(JSON.parse(String(init?.body))));
  }));
  openConversation();

  restore();
  expect(await screen.findByText('金额和依据')).toBeTruthy();
  expect(screen.getByLabelText('业务会话 ID')).toHaveProperty('value', sessionId);
  fireEvent.click(screen.getByRole('button', {name: '复制业务会话 ID'}));
  expect(await screen.findByText('已复制业务会话 ID')).toBeTruthy();
  expect(writeText).toHaveBeenCalledWith(sessionId);
  ask('刚才用的是哪张表');
  expect(await screen.findByText('刚才用的是现金价值表 cash-table')).toBeTruthy();

  fireEvent.click(screen.getByRole('button', {name: '新建会话'}));
  expect(screen.queryByText('金额和依据')).toBeNull();
  ask('刚才用的是哪张表');
  expect(await screen.findByText('请先给出产品')).toBeTruthy();
  expect(send.mock.calls.map(([input]) => input.conversation_id)).toEqual([sessionId, null]);
  expect(send.mock.calls[0][0].request_id).not.toBe(send.mock.calls[1][0].request_id);
});

it('先显示 Hermes 流式内容，再使用完成回执替换临时文本', async () => {
  let stream!: ReadableStreamDefaultController<Uint8Array>;
  const encoder = new TextEncoder();
  let input!: Request;
  vi.stubGlobal('fetch', vi.fn(async (_url: string, init?: RequestInit) => {
    expect(init?.headers).toMatchObject({Accept: 'text/event-stream'});
    input = JSON.parse(String(init?.body));
    return new Response(new ReadableStream<Uint8Array>({start(controller) { stream = controller; }}), {
      headers: {'Content-Type': 'text/event-stream'},
    });
  }));
  openConversation();
  ask('试算');
  await act(async () => {
    stream.enqueue(encoder.encode('event: delta\ndata: {"text":"部'));
    stream.enqueue(encoder.encode('分答复"}\n\n'));
  });
  expect(await screen.findByText('部分答复')).toBeTruthy();
  await act(async () => {
    const final = JSON.stringify({status: 200, body: receipt(input, {answer: '最终答复'})});
    stream.enqueue(encoder.encode('event: result\ndata: ' + final + '\n\n'));
    stream.close();
  });
  expect(await screen.findByText('最终答复')).toBeTruthy();
  expect(screen.queryByText('部分答复')).toBeNull();
});

const sharedCase = {case_id: '3a513ed8-163e-417f-b74d-5cb47520abbb', revision: 2, product_id: 382, conditions};

it('MT07 AC-04/07 从当前凭证的方案列表开启对话，并用原生会话列表恢复已绑定版本', async () => {
  const chat = vi.fn((input: Request) => receipt(input, {
    ...sharedCase, message: input.message, answer: input.conversation_id ? '沿用原会话条件' : '已用共享方案试算',
  }));
  const fetcher = vi.fn(async (url: string, init?: RequestInit) => {
    expect(init?.headers).toMatchObject({Authorization: 'Bearer test'});
    if (url === '/api/insurance/cases') return Response.json({items: [sharedCase]});
    if (url === '/api/insurance/cases/' + sharedCase.case_id) return Response.json(sharedCase);
    if (url === '/api/insurance/conversations') return Response.json({items: [
      {conversation_id: sessionId, ...sharedCase},
    ]});
    if (url === '/api/insurance/conversations/' + sessionId) {
      return Response.json({
        conversation_id: sessionId, ...sharedCase, turns: [receipt({
          request_id: 'old-request', conversation_id: sessionId, message: '原生历史中的问题',
        }, {...sharedCase, answer: '原生历史中的答复'})],
      });
    }
    expect(url).toBe('/api/insurance/chat');
    return Response.json(chat(JSON.parse(String(init?.body))));
  });
  vi.stubGlobal('fetch', fetcher);
  const first = openConversation();
  fireEvent.click(screen.getByRole('button', {name: '加载试算方案'}));
  await screen.findByRole('option', {name: /产品 #382 · 第 2 版/});
  fireEvent.change(screen.getByLabelText('试算方案'), {target: {value: sharedCase.case_id}});
  expect(screen.getByText(/年交保费 2000/)).toBeTruthy();
  ask('请查第 1 年的现价');
  expect(await screen.findByText('已用共享方案试算')).toBeTruthy();
  expect(chat.mock.calls[0][0]).toMatchObject({
    conversation_id: null, case_id: sharedCase.case_id, revision: 2,
  });
  expect(chat.mock.calls[0][0]).not.toHaveProperty('product_id');

  first.unmount();
  openConversation();
  fireEvent.click(screen.getByRole('button', {name: '加载原生会话'}));
  await screen.findByRole('option', {name: new RegExp(sessionId)});
  fireEvent.change(screen.getByLabelText('原生会话'), {target: {value: sessionId}});
  fireEvent.click(screen.getByRole('button', {name: '读取会话'}));
  expect(await screen.findByText('原生历史中的答复')).toBeTruthy();
  expect(screen.getByText(/会话关联方案.*第 2 版/)).toBeTruthy();
  expect(screen.getByLabelText('试算方案')).toHaveProperty('value', '');
  ask('继续查第 2 年');
  expect(await screen.findByText('沿用原会话条件')).toBeTruthy();
  expect(chat.mock.calls[1][0]).toMatchObject({conversation_id: sessionId});
  expect(chat.mock.calls[1][0]).not.toHaveProperty('case_id');
});

it('MT07 拒绝用过期的方案选择发起回合，确认当前版本后继续，并给出产品切换反馈', async () => {
  let current = sharedCase;
  let sessionProduct = sharedCase.product_id;
  const chat = vi.fn((input: Request) => {
    sessionProduct = input.product_id ?? sessionProduct;
    return receipt(input, input.case_id ? {...current, answer: '采用新版条件'}
      : {product_id: sessionProduct, answer: '切换完成'});
  });
  vi.stubGlobal('fetch', vi.fn(async (url: string, init?: RequestInit) => {
    if (url === '/api/insurance/cases') return Response.json({items: [current]});
    if (url === '/api/insurance/cases/' + sharedCase.case_id) return Response.json(current);
    expect(url).toBe('/api/insurance/chat');
    return Response.json(chat(JSON.parse(String(init?.body))));
  }));
  openConversation();
  fireEvent.click(screen.getByRole('button', {name: '加载试算方案'}));
  await screen.findByRole('option', {name: /第 2 版/});
  fireEvent.change(screen.getByLabelText('试算方案'), {target: {value: sharedCase.case_id}});
  current = {...sharedCase, revision: 3, conditions: {...conditions, annual_premium: '5000'}};
  ask('按选定方案试算');
  expect((await screen.findByRole('alert')).textContent).toContain('已更新至第 3 版');
  expect(chat).not.toHaveBeenCalled();
  expect(screen.getByRole('button', {name: '发送'})).toHaveProperty('disabled', true);
  fireEvent.click(screen.getByRole('button', {name: '改用第 3 版'}));
  expect(screen.getByText(/年交保费 5000/)).toBeTruthy();
  fireEvent.click(screen.getByRole('button', {name: '发送'}));
  expect(await screen.findByText('采用新版条件')).toBeTruthy();
  expect(chat.mock.calls[0][0]).toMatchObject({case_id: sharedCase.case_id, revision: 3});

  fireEvent.change(screen.getByLabelText('指定产品 ID（可选）'), {target: {value: '383'}});
  expect(screen.getByText(/清除会话原方案及条件/)).toBeTruthy();
  ask('请切换产品');
  expect(await screen.findByText('已解除会话与原试算方案的关联。')).toBeTruthy();
  expect(chat.mock.calls[1][0]).toMatchObject({conversation_id: sessionId, product_id: 383});
  expect(chat.mock.calls[1][0]).not.toHaveProperty('case_id');
  expect(screen.queryByText(/会话关联方案/)).toBeNull();
});

it('MT07 按结果 ID 读回存档版本及指定年度，不替换待使用方案', async () => {
  const resultId = 'cd46137f-5ee2-453d-a126-796fd7fa55ea';
  vi.stubGlobal('fetch', vi.fn(async (url: string, init?: RequestInit) => {
    expect(init?.headers).toMatchObject({Authorization: 'Bearer test'});
    if (url === '/api/insurance/cases') return Response.json({items: [sharedCase]});
    expect(url).toBe('/api/insurance/results/' + resultId);
    return Response.json({...sharedCase, revision: 1, result_id: resultId,
      calculation: {kind: 'years', years: [0, 2], metrics: ['cash_value']},
      result: {status: 'partial', missing: [], metrics: ['cash_value'],
        rows: [{year: 0, cash_value: '1225.5'}, {year: 2, cash_value: null}]}});
  }));
  openConversation();
  fireEvent.click(screen.getByRole('button', {name: '加载试算方案'}));
  await screen.findByRole('option', {name: /第 2 版/});
  fireEvent.change(screen.getByLabelText('试算方案'), {target: {value: sharedCase.case_id}});
  fireEvent.change(screen.getByLabelText('保存结果 ID'), {target: {value: resultId}});
  fireEvent.click(screen.getByRole('button', {name: '读取保存结果'}));
  const archive = await screen.findByRole('region', {name: '保存的试算结果'});
  expect(within(archive).getByText(/第 1 版/)).toBeTruthy();
  expect(within(archive).getByText('1225.5')).toBeTruthy();
  expect(within(archive).getByText('—')).toBeTruthy();
  expect(within(archive).queryByRole('table', {name: /逐年演示/})).toBeNull();
  expect(screen.getByLabelText('试算方案')).toHaveProperty('value', sharedCase.case_id);
});
