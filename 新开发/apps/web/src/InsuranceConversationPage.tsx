import { useRef, useState } from 'react';
import { authHeaders, readError } from './api';
import { CashValueReference, fields, IllustrationResult } from './IllustrationPanel';
import type { CashValueSource, Inputs, Result } from './IllustrationPanel';

type ChatResponse = {status: number; body: Turn | {message?: string}};

async function readChat(response: Response, onDelta: (text: string) => void): Promise<ChatResponse> {
  if (!response.headers.get('content-type')?.includes('text/event-stream') || !response.body) {
    return {status: response.status, body: await response.json()};
  }
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = '';
  try {
    while (true) {
      const {value, done} = await reader.read();
      if (done) throw new Error('对话连接中断，可重试原请求。');
      buffer += decoder.decode(value, {stream: true});
      let boundary: number;
      while ((boundary = buffer.indexOf('\n\n')) >= 0) {
        const frame = buffer.slice(0, boundary);
        buffer = buffer.slice(boundary + 2);
        const [event, data] = frame.split('\n');
        if (!data?.startsWith('data: ')) continue;
        const payload = JSON.parse(data.slice(6));
        if (event === 'event: delta') onDelta(payload.text);
        if (event === 'event: result') return payload as ChatResponse;
      }
    }
  } finally {
    reader.releaseLock();
  }
}

type ChatRequest = {
  request_id: string;
  conversation_id: string | null;
  message: string;
  product_id?: number;
};

type Candidate = {
  product_id: number;
  name: string;
  company: string | null;
  filing_number: string | null;
  sales_status: string | null;
};

type Reference = {
  document_id?: number;
  formula_id?: number;
  title?: string;
  pages?: (number | {page_number: number})[];
  artifact_id?: number;
  cell?: {page: number; row: number; column: number};
};

type Evidence = CashValueSource | Reference | {formulas: Reference[]};
type Turn = {
  turn_id: string;
  request_id: string;
  conversation_id: string;
  message: string;
  answer: string | null;
  status: 'running' | 'completed' | 'failed' | 'interrupted';
  product_id: number | null;
  conditions: Inputs;
  candidates: Candidate[];
  result: Result | null;
  evidence: Evidence[];
  missing: (keyof Inputs)[];
  gaps: string[];
  error: {message: string} | null;
};
type History = {conversation_id: string; turns: Turn[]};

const salesLabels: Record<string, string> = {
  on_sale: '在售', off_sale: '停售', disabled: '停用', stopped: '停售/停用组', unknown: '未知',
};
const conditionValues: Record<string, string> = {
  male: '男', female: '女', survival: '生存', surrender: '年末退保', death: '年末身故',
};
const statusLabels = {running: '处理中', completed: '已完成', failed: '失败', interrupted: '已中断'};

function EvidenceReference({ evidence }: {evidence: Evidence}) {
  if ('table_id' in evidence) return <CashValueReference source={evidence} />;
  if ('formulas' in evidence) {
    return evidence.formulas.length > 0 ? (
      <ul>{evidence.formulas.map((formula, index) => <li key={index}><EvidenceReference evidence={formula} /></li>)}</ul>
    ) : <p>本轮未读到符合条件的公式依据。</p>;
  }
  const pages = evidence.pages?.map(page => typeof page === 'number' ? page : page.page_number);
  return <p>
    {[
      evidence.title,
      evidence.document_id != null && `文档 ${evidence.document_id}`,
      evidence.formula_id != null && `公式 ${evidence.formula_id}`,
      evidence.artifact_id != null && `费率产物 ${evidence.artifact_id}`,
      evidence.cell && `第 ${evidence.cell.page} 页，行 ${evidence.cell.row}，列 ${evidence.cell.column}`,
      pages?.length && `第 ${pages.join('、')} 页`,
    ].filter(Boolean).join('，')}
  </p>;
}

function TurnReceipt({ turn, chooseProduct }: {turn: Turn; chooseProduct?: (id: number) => void}) {
  const conditions = (Object.keys(fields) as (keyof Inputs)[]).filter(key => turn.conditions[key] != null);
  const resultReferences = [turn.result?.source, turn.result?.rate_source].filter(Boolean);
  const supplementaryEvidence = turn.evidence.filter(item =>
    !resultReferences.some(reference => JSON.stringify(reference) === JSON.stringify(item)));
  return <article className="detail insurance-turn">
    <p className="insurance-message"><strong>你</strong> {turn.message}</p>
    {turn.answer && <p className="insurance-message"><strong>保险 Agent</strong> {turn.answer}</p>}
    {turn.status !== 'completed' && <p className={turn.error ? 'error' : 'muted'}>
      {statusLabels[turn.status]}{turn.error && ` · ${turn.error.message}`}
    </p>}
    {turn.product_id != null && <p>当前产品 #{turn.product_id}</p>}
    {turn.candidates.length > 0 && <>
      <h3>产品候选</h3>
      <ul className="parse-materials">{turn.candidates.map(candidate => <li key={candidate.product_id}>
        <strong>{candidate.name}</strong>
        <span>{[
          candidate.company,
          candidate.filing_number,
          salesLabels[candidate.sales_status ?? ''] ?? candidate.sales_status,
          `#${candidate.product_id}`,
        ].filter(Boolean).join(' · ')}</span>
        {chooseProduct && <button type="button" className="secondary" onClick={() => chooseProduct(candidate.product_id)}>
          选择产品 #{candidate.product_id}
        </button>}
      </li>)}</ul>
    </>}
    {conditions.length > 0 && <>
      <h3>本轮条件</h3>
      <dl className="insurance-conditions">{conditions.map(key => <div key={key}>
        <dt>{fields[key]}</dt>
        <dd>{conditionValues[String(turn.conditions[key])] ?? turn.conditions[key]}</dd>
      </div>)}</dl>
    </>}
    {turn.result ? <div className="insurance-result">
      <h3>试算结果</h3>
      <IllustrationResult result={turn.result} collapseRows />
    </div> : <>
      {turn.missing.length > 0 && <p>请补充 {turn.missing.map(key => fields[key] ?? key).join('、')}</p>}
      {turn.gaps.map((gap, index) => <p key={index}>{gap}</p>)}
    </>}
    {turn.evidence.length > 0 && <>
      {supplementaryEvidence.length > 0 && <div>
        <h3>本轮依据</h3>
        {supplementaryEvidence.map((item, index) => <EvidenceReference key={index} evidence={item} />)}
      </div>}
      <details><summary>查看依据回执</summary>
        <pre>{JSON.stringify(turn.evidence, null, 2)}</pre>
      </details>
    </>}
  </article>;
}

export default function InsuranceConversationPage({token}: {token: string}) {
  const [conversationId, setConversationId] = useState<string | null>(null);
  const [restoreId, setRestoreId] = useState('');
  const [turns, setTurns] = useState<Turn[]>([]);
  const [question, setQuestion] = useState('');
  const [selectedProduct, setSelectedProduct] = useState('');
  const [pending, setPending] = useState<ChatRequest | null>(null);
  const [busy, setBusy] = useState(false);
  const [draft, setDraft] = useState('');
  const activeRequest = useRef<AbortController | null>(null);
  const [error, setError] = useState('');
  const [copyStatus, setCopyStatus] = useState('');
  const idField = useRef<HTMLInputElement>(null);
  const questionField = useRef<HTMLTextAreaElement>(null);

  function clearDraft() {
    setQuestion('');
    setSelectedProduct('');
    setPending(null);
  }

  function newConversation() {
    setConversationId(null);
    setRestoreId('');
    setTurns([]);
    setError('');
    setCopyStatus('');
    clearDraft();
    questionField.current?.focus();
  }

  async function readConversation(id: string) {
    setBusy(true);
    setError('');
    try {
      const response = await fetch(`/api/insurance/conversations/${encodeURIComponent(id)}`, {
        headers: authHeaders(token),
      });
      if (!response.ok) throw new Error(await readError(response));
      const data: History = await response.json();
      setConversationId(data.conversation_id);
      setRestoreId(data.conversation_id);
      setTurns(data.turns);
      setCopyStatus('');
      if (data.conversation_id !== conversationId ||
          data.turns.some(turn => turn.request_id === pending?.request_id && turn.status !== 'running')) {
        clearDraft();
      }
    } catch (error) {
      setError(error instanceof Error ? error.message : '读取会话失败');
    } finally {
      setBusy(false);
    }
  }

  async function send(request: ChatRequest) {
    setBusy(true);
    setError('');
    setPending(request);
    setDraft('');
    const controller = new AbortController();
    activeRequest.current = controller;
    try {
      const response = await fetch('/api/insurance/chat', {
        method: 'POST', headers: {...authHeaders(token), 'Content-Type': 'application/json', Accept: 'text/event-stream'},
        body: JSON.stringify(request), signal: controller.signal,
      });
      const {status, body} = await readChat(response, text => setDraft(previous => previous + text));
      if (!('turn_id' in body)) {
        if (status < 500 || status === 503) setPending(null);
        throw new Error(body.message ?? `HTTP ${status}`);
      }

      setConversationId(body.conversation_id);
      setRestoreId(body.conversation_id);
      setTurns(previous => previous.some(turn => turn.turn_id === body.turn_id)
        ? previous.map(turn => turn.turn_id === body.turn_id ? body : turn)
        : [...previous, body]);
      if (body.status !== 'running') clearDraft();
    } catch (error) {
      if (controller.signal.aborted) {
        setPending(null);
        setError('已请求停止。可刷新会话查看回合状态。');
      } else {
        setError(error instanceof Error ? error.message : '提交问题失败');
      }
    } finally {
      activeRequest.current = null;
      setDraft('');
      setBusy(false);
    }
  }

  async function copyId(id: string) {
    try {
      await navigator.clipboard.writeText(id);
      setCopyStatus('已复制业务会话 ID');
    } catch {
      idField.current?.select();
      setCopyStatus('已选中业务会话 ID，可手动复制');
    }
  }

  const hasRunningTurn = turns.some(turn => turn.status === 'running');
  return <section className="insurance-conversation" aria-label="保险 Agent 对话">
    <header className="insurance-toolbar">
      <h2>对话</h2>
      <button type="button" className="secondary" onClick={newConversation} disabled={busy}>新建会话</button>
    </header>
    {conversationId && <div className="insurance-id">
      <label>业务会话 ID
        <input ref={idField} readOnly value={conversationId} onFocus={event => event.target.select()} />
      </label>
      <button type="button" className="secondary" onClick={() => void copyId(conversationId)}>复制业务会话 ID</button>
      <button type="button" className="secondary" disabled={busy} onClick={() => void readConversation(conversationId)}>刷新会话</button>
    </div>}
    {copyStatus && <p className="ok" role="status">{copyStatus}</p>}
    <form className="insurance-id" onSubmit={event => {
      event.preventDefault();
      if (restoreId.trim()) void readConversation(restoreId.trim());
    }}>
      <label>要恢复的业务会话 ID
        <input disabled={busy} value={restoreId} onChange={event => setRestoreId(event.target.value)} />
      </label>
      <button type="submit" disabled={busy || !restoreId.trim()}>读取会话</button>
    </form>
    {turns.map((turn, index) => <TurnReceipt key={turn.turn_id} turn={turn}
      chooseProduct={index === turns.length - 1 && !busy && !pending && !hasRunningTurn ? id => {
        setSelectedProduct(String(id));
        questionField.current?.focus();
      } : undefined} />)}
    <form className="insurance-compose" onSubmit={event => {
      event.preventDefault();
      if (pending || busy || hasRunningTurn || !question.trim()) return;
      void send({
        request_id: crypto.randomUUID(), conversation_id: conversationId, message: question.trim(),
        ...(selectedProduct ? {product_id: Number(selectedProduct)} : {}),
      });
    }}>
      <label>你的问题
        <textarea ref={questionField} rows={3} maxLength={4000} value={question}
          disabled={busy || !!pending || hasRunningTurn} onChange={event => setQuestion(event.target.value)} />
      </label>
      <div className="insurance-id">
        <label>指定产品 ID（可选）
          <input type="number" min="1" max={Number.MAX_SAFE_INTEGER} value={selectedProduct}
            disabled={busy || !!pending || hasRunningTurn} onChange={event => setSelectedProduct(event.target.value)} />
        </label>
        <button type="submit" disabled={busy || !!pending || hasRunningTurn || !question.trim()}>发送</button>
        {busy && activeRequest.current && <button type="button" className="secondary"
          onClick={() => activeRequest.current?.abort()}>停止生成</button>}
        {pending && !busy && <button type="button" className="secondary" onClick={() => void send(pending)}>重试本轮</button>}
      </div>
    </form>
    {busy && <p role="status" className="insurance-message">{draft || '等待服务响应…'}</p>}
    {error && <p className="error" role="alert">{error}</p>}
  </section>;
}
