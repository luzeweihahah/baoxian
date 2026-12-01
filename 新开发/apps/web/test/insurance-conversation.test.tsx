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

type Request = {request_id: string; message: string; conversation_id: string | null; product_id?: number};

function receipt(input: Request, extra: Record<string, unknown>) {
  return {...input, conversation_id: sessionId, turn_id: input.request_id, status: 'completed',
    answer: null, product_id: null, conditions: {}, candidates: [], result: null, evidence: [],
    missing: [], gaps: [], error: null, ...extra};
}

function calculation(input: Request, amount: string, premium: string) {
  const data = {...conditions, annual_premium: premium};
  const basis = {...source, cash_value_basis: {...source.cash_value_basis, amount: premium}};
  return receipt(input, {product_id: 382, conditions: data, evidence: [basis], result: {
    conditions: data, source: basis, missing: [], gaps: [], table_keys: [],
    exit: {year: 0, time: '年末', amount, quality: 'external_fit'},
    rows: [{source_year: 0, attained_age: 0, cash_value: amount, quality: 'external_fit',
      absolute_tolerance: '4.00', relative_tolerance: '0.005', source_value: '612.76'}],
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
  sessionStorage.setItem('baoxian.token', 'test');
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
  openConversation();
  expect(document.title).toBe('保险 Agent 对话');
  const token = screen.getByLabelText<HTMLInputElement>('内部访问令牌');
  expect(token.type).toBe('password');
  expect(token.value).toBe('test');
});

it('AC-01 从独立入口搜索候选并明确选择同名版本，切换后显示新来源', async () => {
  const send = vi.fn((input: Request) => {
    if (!input.product_id) return receipt(input, {answer: '请选择一个版本', candidates});
    const current = input.product_id === 382 ? source : {...source, document_id: 11, table_id: 'different-table'};
    return receipt(input, {product_id: input.product_id, evidence: [current]});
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
  expect(await screen.findByText(/文档 9.*cash-table/)).toBeTruthy();

  fireEvent.change(screen.getByLabelText('指定产品 ID（可选）'), {target: {value: '383'}});
  ask('换这款，查依据');
  expect(await screen.findByText(/文档 11.*different-table/)).toBeTruthy();
  expect(send.mock.calls.map(([input]) => [input.conversation_id, input.product_id]))
    .toEqual([[null, undefined], [sessionId, 382], [sessionId, 383]]);
});

it('AC-02 追问显示两轮独立试算的条件、金额、计价基数和容差，并展示域外缺项', async () => {
  const send = vi.fn((input: Request) => {
    if (input.message === '改为 3000 元') return calculation(input, '1838.28', '3000.00');
    if (input.message === '改为 90 岁') return receipt(input, {
      product_id: 382, conditions: {...conditions, age: 90}, missing: ['table_key'],
      gaps: ['投保年龄超出现价模型已验证范围'],
    });
    return calculation(input, '1225.52', '2000.00');
  });
  vi.stubGlobal('fetch', vi.fn(async (_url: string, init?: RequestInit) =>
    Response.json(send(JSON.parse(String(init?.body))))));
  openConversation();

  ask('产品 382 男 0 岁趸交 2000 元，第 0 年末退保');
  expect(await screen.findByText(/终止给付 1225\.52 元/)).toBeTruthy();
  ask('改为 3000 元');
  expect(await screen.findByText(/终止给付 1838\.28 元/)).toBeTruthy();
  const turn = within(screen.getAllByRole('article')[1]);
  expect(turn.getByText('3000.00')).toBeTruthy();
  expect(turn.getByText(/计价基数.*3000.00.*1000/)).toBeTruthy();
  expect(turn.getByText(/绝对容差 4.00 元.*0.5%/)).toBeTruthy();
  expect(turn.getByText(/文档 9.*cash-table/)).toBeTruthy();

  ask('改为 90 岁');
  expect(await screen.findByText('投保年龄超出现价模型已验证范围')).toBeTruthy();
  expect(screen.getByText('请补充 现金价值表条件')).toBeTruthy();
  expect(send.mock.calls[1][0]).toMatchObject({conversation_id: sessionId});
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
