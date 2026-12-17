import { useRef, useState } from 'react';
import { authHeaders, readError, yearMetrics } from './api';
import type { CaseRevision, ConversationSummary, SavedResult } from './api';
import { fields, IllustrationResult } from './IllustrationPanel';
import type { Inputs, Result } from './IllustrationPanel';
import BenefitReceipt, {type BenefitResult} from './BenefitReceipt';

const benefitPrompts = [
  ['给付演示', '请演示这份合同的给付。'],
  ['按真实合同核算', '请按真实合同核算给付，并说明采用的假设和待核事实。'],
  ['严格核算 · 不用假设', '请只按已核事实核算合同给付，不使用假设。'],
] as const;

function SavedResultReceipt({saved}: {saved: SavedResult}) {
  const {result} = saved;
  const conditions = conditionSummary(saved.conditions);
  const status = {ok: '', partial: '部分指标可用', needs_conditions: '试算条件不足', unavailable: '暂无可用数据'};
  return <section className="detail" aria-label="保存的试算结果">
    <h3>保存的试算结果</h3>
    <p>{caseLabel(saved)}</p>
    {conditions && <p className="muted">{conditions}</p>}
    {status[result.status] && <p>{status[result.status]}</p>}
    {'display' in result ? <IllustrationResult result={result} /> : <>
      {result.missing.length > 0 && <p>请补充 {result.missing.map(key =>
        key === 'basic_amount_or_annual_premium' ? '基本保险金额或年交保费' : fields[key as keyof Inputs] ?? key
      ).join('、')}</p>}
      {'metrics' in result ? <div className="parse-grid-scroll">
        <table>
          <caption>指定年度（金额单位为元）</caption>
          <thead><tr><th>保单年度</th>{result.metrics.map(metric =>
            <th key={metric}>{yearMetrics[metric]}</th>
          )}</tr></thead>
          <tbody>{result.rows.map(row => <tr key={row.year}>
            <td>{row.year}</td>{result.metrics.map(metric => <td key={metric}>{row[metric] ?? '—'}</td>)}
          </tr>)}</tbody>
        </table>
      </div> : <p>
        年交保费 {result.annual_premium ?? '—'} · 基本保险金额 {result.basic_amount ?? '—'} · 总保费 {result.total_premium ?? '—'}（元）
      </p>}
    </>}
  </section>;
}

type ChatError = {message?: string; code?: string; current_revision?: number};
type ChatResponse = {status: number; body: Turn | ChatError};

async function readInsurance<T>(path: string, token: string, signal?: AbortSignal): Promise<T> {
  const response = await fetch('/api/insurance/' + path, {headers: authHeaders(token), signal});
  if (!response.ok) throw new Error(await readError(response));
  return response.json();
}

function caseLabel(selection: CaseRevision) {
  return `产品 #${selection.product_id} · 第 ${selection.revision} 版 · ${selection.case_id}`;
}

function conditionSummary(conditions: Inputs) {
  const labels: Record<string, string> = {
    male: '男', female: '女', survival: '生存', surrender: '退保', death: '身故',
    annual: '年交', single: '趸交', year_end: '年末', event_day: '事件当日',
  };
  return (Object.keys(fields) as (keyof Inputs)[]).flatMap(key => {
    const value = conditions[key];
    return value == null ? [] : [`${fields[key]} ${labels[String(value)] ?? value}`];
  }).join(' · ');
}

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
  case_id?: string;
  revision?: number;
};

type Candidate = {
  product_id: number;
  name: string;
  company: string | null;
  filing_number: string | null;
  sales_status: string | null;
};

type Turn = {
  turn_id: string;
  request_id: string;
  conversation_id: string;
  message: string;
  answer: string | null;
  status: 'running' | 'completed' | 'failed' | 'interrupted';
  product_id: number | null;
  case_id?: string | null;
  revision?: number | null;
  conditions: Inputs;
  candidates: Candidate[];
  result: Result | null;
  benefit_result?: BenefitResult;
  missing: (keyof Inputs)[];
  error: {message: string} | null;
};
type History = ConversationSummary & {turns: Turn[]};

function conversationSummary({conversation_id, product_id, case_id, revision}: ConversationSummary): ConversationSummary {
  return {conversation_id, product_id, case_id, revision};
}

const salesLabels: Record<string, string> = {
  on_sale: '在售', off_sale: '停售', disabled: '停用', stopped: '停售/停用组', unknown: '未知',
};
const statusLabels = {running: '处理中', completed: '已完成', failed: '失败', interrupted: '已中断'};

function TurnReceipt({ turn, chooseProduct }: {turn: Turn; chooseProduct?: (id: number) => void}) {
  const candidates = turn.candidates.length === 1 && turn.candidates[0]?.product_id === turn.product_id
    ? [] : turn.candidates;
  return <article className="detail insurance-turn">
    <p className="insurance-message"><strong>你</strong> {turn.message}</p>
    {turn.answer && <p className="insurance-message"><strong>保险 Agent</strong> {turn.answer}</p>}
    {turn.status !== 'completed' && <p className={turn.error ? 'error' : 'muted'}>
      {statusLabels[turn.status]}{turn.error && ` · ${turn.error.message}`}
    </p>}
    {chooseProduct && candidates.length > 0 && <>
      <h3>选择产品</h3>
      <ul className="parse-materials">{candidates.map(candidate => <li key={candidate.product_id}>
        <button type="button" className="secondary" aria-label={`选择产品 #${candidate.product_id}`}
          onClick={() => chooseProduct(candidate.product_id)}>{candidate.name}</button>
        <span>{[
          candidate.company, candidate.filing_number,
          salesLabels[candidate.sales_status ?? ''] ?? candidate.sales_status,
        ].filter(Boolean).join(' · ')}</span>
      </li>)}</ul>
    </>}
    {turn.result?.display === 'full' && <IllustrationResult result={turn.result} />}
    {turn.benefit_result && <BenefitReceipt result={turn.benefit_result} />}
    {!turn.answer && turn.result?.display !== 'full' && turn.missing.length > 0 &&
      <p>请补充 {turn.missing.map(key => fields[key] ?? key).join('、')}</p>}
  </article>;
}

export default function InsuranceConversationPage({token}: {token: string}) {
  const [restoreId, setRestoreId] = useState('');
  const [turns, setTurns] = useState<Turn[]>([]);
  const [conversationContext, setConversationContext] = useState<ConversationSummary | null>(null);
  const conversationId = conversationContext?.conversation_id ?? null;
  const [cases, setCases] = useState<CaseRevision[] | null>(null);
  const [sessions, setSessions] = useState<ConversationSummary[] | null>(null);
  const [selectedCase, setSelectedCase] = useState<CaseRevision>();
  const [caseNeedsReview, setCaseNeedsReview] = useState(false);
  const [resultId, setResultId] = useState('');
  const [savedResult, setSavedResult] = useState<SavedResult>();
  const [feedback, setFeedback] = useState('');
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
    setSelectedCase(undefined);
    setCaseNeedsReview(false);
    setPending(null);
  }

  function newConversation() {
    setRestoreId('');
    setTurns([]);
    setConversationContext(null);
    setFeedback('');
    setError('');
    setCopyStatus('');
    clearDraft();
    questionField.current?.focus();
  }

  async function readConversation(id: string) {
    setBusy(true);
    setError('');
    try {
      const data = await readInsurance<History>('conversations/' + encodeURIComponent(id), token);
      setConversationContext(conversationSummary(data));
      setFeedback('');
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

  async function loadCases() {
    setBusy(true);
    setError('');
    try {
      const {items} = await readInsurance<{items: CaseRevision[]}>('cases', token);
      setCases(items);
    } catch (error) {
      setError(error instanceof Error ? error.message : '读取试算方案失败');
    } finally {
      setBusy(false);
    }
  }

  async function loadSessions() {
    setBusy(true);
    setError('');
    try {
      const {items} = await readInsurance<{items: ConversationSummary[]}>('conversations', token);
      setSessions(items);
    } catch (error) {
      setError(error instanceof Error ? error.message : '读取会话列表失败');
    } finally {
      setBusy(false);
    }
  }

  async function loadSavedResult(id: string) {
    setBusy(true);
    setError('');
    setSavedResult(undefined);
    try {
      setSavedResult(await readInsurance<SavedResult>('results/' + encodeURIComponent(id), token));
    } catch (error) {
      setError(error instanceof Error ? error.message : '读取保存结果失败');
    } finally {
      setBusy(false);
    }
  }

  function chooseCase(selection?: CaseRevision) {
    setSelectedCase(selection);
    setCaseNeedsReview(false);
    setFeedback('');
    setError('');
    if (selection) setSelectedProduct('');
  }

  function selectProduct(id: string) {
    if (id) {
      if (selectedCase) {
        setFeedback('已取消待使用的试算方案。');
        setError('');
      }
      setSelectedCase(undefined);
      setCaseNeedsReview(false);
    }
    setSelectedProduct(id);
  }

  async function send(request: ChatRequest, checkRevision = false) {
    setBusy(true);
    setError('');
    setFeedback('');
    setDraft('');
    const controller = new AbortController();
    activeRequest.current = controller;
    try {
      if (checkRevision && request.case_id) {
        const current = await readInsurance<CaseRevision>(
          'cases/' + encodeURIComponent(request.case_id), token, controller.signal,
        );
        if (current.revision !== request.revision) {
          setCases(previous => previous?.map(item => item.case_id === current.case_id ? current : item) ?? [current]);
          setCaseNeedsReview(true);
          throw new Error(`试算方案已更新至第 ${current.revision} 版，请重新选择后发送。`);
        }
      }
      setPending(request);
      const response = await fetch('/api/insurance/chat', {
        method: 'POST', headers: {...authHeaders(token), 'Content-Type': 'application/json', Accept: 'text/event-stream'},
        body: JSON.stringify(request), signal: controller.signal,
      });
      const {status, body} = await readChat(response, text => setDraft(previous => previous + text));
      if (!('turn_id' in body)) {
        if (status < 500 || status === 503) setPending(null);
        if (status === 409 && body.code === 'revision_conflict') {
          setCaseNeedsReview(true);
          throw new Error(body.current_revision == null
            ? '试算方案版本冲突，请重新加载方案。'
            : `试算方案已更新至第 ${body.current_revision} 版，请重新加载方案。`);
        }
        throw new Error(body.message ?? `HTTP ${status}`);
      }

      setRestoreId(body.conversation_id);
      setTurns(previous => previous.some(turn => turn.turn_id === body.turn_id)
        ? previous.map(turn => turn.turn_id === body.turn_id ? body : turn)
        : [...previous, body]);
      if (body.status === 'completed') {
        if (conversationContext?.case_id && !body.case_id) {
          setFeedback('已解除会话与原试算方案的关联。');
        } else if (conversationContext?.product_id != null && body.product_id != null
            && body.product_id !== conversationContext.product_id) {
          setFeedback(`已切换至产品 #${body.product_id}。`);
        }
      }
      if (body.status === 'completed' || !conversationId) {
        setConversationContext(conversationSummary(body));
      }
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
  const locked = busy || !!pending || hasRunningTurn;
  const newerCase = cases?.find(item => item.case_id === selectedCase?.case_id && item.revision !== selectedCase.revision);
  const planConditions = selectedCase ? conditionSummary(selectedCase.conditions) : '';
  const productWillChange = !!selectedProduct && conversationContext?.product_id != null
    && Number(selectedProduct) !== conversationContext.product_id;

  return <section className="insurance-conversation" aria-label="保险 Agent 对话">
    <header className="insurance-toolbar">
      <h2>对话</h2>
      <button type="button" className="secondary" onClick={newConversation} disabled={busy}>新建会话</button>
    </header>
    <div className="insurance-id">
      <label>试算方案
        <select value={selectedCase?.case_id ?? ''} disabled={locked || !cases?.length}
          onChange={event => chooseCase(cases?.find(item => item.case_id === event.target.value))}>
          <option value="">请选择试算方案</option>
          {cases?.map(item => <option key={item.case_id} value={item.case_id}>
            {caseLabel(item.case_id === selectedCase?.case_id ? selectedCase : item)}
          </option>)}
        </select>
      </label>
      <button type="button" className="secondary" disabled={!token || locked}
        onClick={() => void loadCases()}>加载试算方案</button>
      {newerCase && <button type="button" className="secondary" disabled={locked}
        onClick={() => chooseCase(newerCase)}>改用第 {newerCase.revision} 版</button>}
    </div>
    {cases?.length === 0 && <p className="muted">当前凭证下没有试算方案。</p>}
    {planConditions && <p className="muted">{planConditions}</p>}
    {conversationContext?.case_id && <p className="muted">
      会话关联方案 {conversationContext.case_id} · 第 {conversationContext.revision} 版
    </p>}
    <form className="insurance-id" onSubmit={event => {
      event.preventDefault();
      if (token && !busy && resultId.trim()) void loadSavedResult(resultId.trim());
    }}>
      <label>保存结果 ID
        <input disabled={busy} value={resultId} onChange={event => {
          setResultId(event.target.value);
          setSavedResult(undefined);
        }} />
      </label>
      <button type="submit" className="secondary" disabled={!token || busy || !resultId.trim()}>读取保存结果</button>
    </form>
    {savedResult && <SavedResultReceipt saved={savedResult} />}
    {conversationId && <div className="insurance-id">
      <label>业务会话 ID
        <input ref={idField} readOnly value={conversationId} onFocus={event => event.target.select()} />
      </label>
      <button type="button" className="secondary" onClick={() => void copyId(conversationId)}>复制业务会话 ID</button>
      <button type="button" className="secondary" disabled={busy} onClick={() => void readConversation(conversationId)}>刷新会话</button>
    </div>}
    {copyStatus && <p className="ok" role="status">{copyStatus}</p>}
    <div className="insurance-id">
      <label>原生会话
        <select value={sessions?.some(entry => entry.conversation_id === restoreId) ? restoreId : ''}
          disabled={busy || !sessions?.length} onChange={event => setRestoreId(event.target.value)}>
          <option value="">请选择要恢复的会话</option>
          {sessions?.map(entry => <option key={entry.conversation_id} value={entry.conversation_id}>
            {entry.conversation_id}{entry.product_id != null ? ` · 产品 #${entry.product_id}` : ''}
          </option>)}
        </select>
      </label>
      <button type="button" className="secondary" disabled={!token || busy}
        onClick={() => void loadSessions()}>加载原生会话</button>
    </div>
    {sessions?.length === 0 && <p className="muted">当前凭证下没有可恢复的会话。</p>}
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
        selectProduct(String(id));
        questionField.current?.focus();
      } : undefined} />)}
    <form className="insurance-compose" onSubmit={event => {
      event.preventDefault();
      if (locked || caseNeedsReview || newerCase || !question.trim()) return;
      void send({
        request_id: crypto.randomUUID(), conversation_id: conversationId, message: question.trim(),
        ...(selectedCase ? {case_id: selectedCase.case_id, revision: selectedCase.revision}
          : selectedProduct ? {product_id: Number(selectedProduct)} : {}),
      }, !!selectedCase);
    }}>
      {!question && <div className="insurance-id">
        {benefitPrompts.map(([label, prompt]) => <button type="button" className="secondary" key={label} disabled={locked}
          onClick={() => {
            setQuestion(prompt);
            questionField.current?.focus();
          }}>{label}</button>)}
      </div>}
      <label>你的问题
        <textarea ref={questionField} rows={3} maxLength={4000} value={question}
          disabled={busy || !!pending || hasRunningTurn} onChange={event => setQuestion(event.target.value)} />
      </label>
      <div className="insurance-id">
        <label>指定产品 ID（可选）
          <input type="number" min="1" max={Number.MAX_SAFE_INTEGER} value={selectedProduct}
            disabled={busy || !!pending || hasRunningTurn} onChange={event => selectProduct(event.target.value)} />
        </label>
        <button type="submit" disabled={locked || caseNeedsReview || !!newerCase || !question.trim()}>发送</button>
        {busy && activeRequest.current && <button type="button" className="secondary"
          onClick={() => activeRequest.current?.abort()}>停止生成</button>}
        {pending && !busy && <button type="button" className="secondary" onClick={() => void send(pending)}>重试本轮</button>}
      </div>
    </form>
    {productWillChange && <p className="muted">
      {conversationContext?.case_id ? '发送后将切换产品，清除会话原方案及条件。' : '发送后将切换产品并清除原试算条件。'}
    </p>}
    {feedback && <p className="ok" role="status">{feedback}</p>}
    {busy && <p role="status" className="insurance-message">{draft || '等待服务响应…'}</p>}
    {error && <p className="error" role="alert">{error}</p>}
  </section>;
}
