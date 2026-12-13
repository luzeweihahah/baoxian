"""Insurance receipts for runs executed and ordered by the local Hermes Gateway."""

from contextlib import closing, contextmanager
from datetime import datetime, timezone
from hashlib import sha256
import json
import logging
from threading import Thread
from time import monotonic, sleep
from uuid import uuid4

from fastapi.responses import JSONResponse, StreamingResponse

from .agent_runtime.gateway_client import (
    GatewayError, GatewayProtocolError, GatewayReattachRequired, GatewayRefusal,
)
from .identity import TenantPrincipal
from .illustration import Conditions
from .insurance_conversation import (
    ConversationStore, TurnInput, _OWNER, _json, _now, _response, _turn_payload, _turn_response,
)
from .quote_cases import CaseError

_LOG = logging.getLogger(__name__)
_TERMINAL = {'completed', 'failed', 'cancelled', 'interrupted'}
_PREFIX = 'baoxian-insurance/v1:'


def _digest(text):
    return sha256(text.encode('utf8')).hexdigest()


class GatewayReceipts(ConversationStore):
    def __init__(self, directory, *, tenant_id=None, runtime_id=None, cases=None):
        if (tenant_id is None) != (runtime_id is None):
            raise ValueError('Tenant and runtime must be configured together')
        profile = (tenant_id, runtime_id) if tenant_id is not None else None
        super().__init__(directory, profile=profile, cases=cases)
        with closing(self._connect()) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS gateway_runs (
                    turn_id TEXT PRIMARY KEY,
                    conversation_id TEXT NOT NULL,
                    request_id TEXT NOT NULL,
                    message TEXT NOT NULL,
                    product_id INTEGER,
                    run_id TEXT UNIQUE,
                    execution_order INTEGER,
                    user_timestamp REAL,
                    answer_digest TEXT,
                    candidate TEXT,
                    tool_calls TEXT NOT NULL DEFAULT '[]',
                    waiting_for_binding INTEGER NOT NULL DEFAULT 0,
                    stop_requested INTEGER NOT NULL DEFAULT 0,
                    UNIQUE (conversation_id, request_id),
                    FOREIGN KEY (conversation_id, request_id) REFERENCES turns(conversation_id, request_id)
                );
                CREATE TABLE IF NOT EXISTS gateway_run_cases (
                    turn_id TEXT PRIMARY KEY REFERENCES gateway_runs(turn_id),
                    selection TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS gateway_crawl_clients (
                    turn_id TEXT PRIMARY KEY REFERENCES gateway_runs(turn_id),
                    client_id TEXT NOT NULL
                );
            """)
        with self.write() as db:
            saved = db.execute('SELECT tenant_id, runtime_id FROM conversation_profile').fetchone()
            if saved is None and self.profile:
                db.execute('INSERT INTO conversation_profile VALUES (1, ?, ?)', self.profile)
            elif saved is not None and tuple(saved) != self.profile:
                raise ValueError('Conversation directory belongs to another tenant or runtime')

    @contextmanager
    def write(self):
        with closing(self._connect()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            yield db

    def link(self, turn_id, run_id):
        with self.write() as db:
            update = db.execute("""UPDATE gateway_runs SET run_id=?
                                  WHERE turn_id=? AND (run_id IS NULL OR run_id=?)""",
                                (run_id, turn_id, run_id))
            if update.rowcount != 1:
                raise ValueError('Gateway run does not match the saved insurance request')

    def run(self, turn_id):
        with closing(self._connect()) as db:
            return db.execute("""SELECT g.*, t.status, t.receipt FROM gateway_runs g
                JOIN turns t USING (conversation_id, request_id) WHERE g.turn_id=?""", (turn_id,)).fetchone()

    def binding(self, db, key):
        return db.execute("""SELECT b.*, c.owner, c.product_id, c.conditions
            FROM conversation_bindings b JOIN conversations c ON c.id=b.conversation_id
            WHERE b.conversation_id=? AND b.tenant_id=? AND b.runtime_id=?""",
                          (key, *self.profile)).fetchone()

    def plugin_context(self, key, turn_id):
        with closing(self._connect()) as db:
            row = self.binding(db, key) if self.profile else self._conversation(db, key)
            selection = db.execute('SELECT selection FROM gateway_run_cases WHERE turn_id=?', (turn_id,)).fetchone()
        return row, json.loads(selection['selection']) if selection is not None else None

    def crawl_principal(self, turn_id, binding):
        with closing(self._connect()) as db:
            row = db.execute('SELECT client_id FROM gateway_crawl_clients WHERE turn_id=?', (turn_id,)).fetchone()
        if row is None:
            return None
        return TenantPrincipal(tenant_id=binding['tenant_id'], principal_id=binding['owner'], client_id=row['client_id'])

    def pending(self, key):
        with closing(self._connect()) as db:
            return db.execute("""SELECT g.*, t.status, t.receipt FROM gateway_runs g
                JOIN turns t USING (conversation_id, request_id)
                WHERE g.conversation_id=? AND t.status='running'
                ORDER BY g.execution_order, g.rowid""", (key,)).fetchall()

    def prepare(self, turn_id, candidate, user_timestamp):
        with self.write() as db:
            db.execute("""UPDATE gateway_runs SET candidate=?, user_timestamp=?, execution_order=(
                    SELECT coalesce(max(old.execution_order), 0) + 1 FROM gateway_runs old
                    WHERE old.conversation_id=gateway_runs.conversation_id)
                WHERE turn_id=? AND execution_order IS NULL
                    AND EXISTS (SELECT 1 FROM turns t WHERE t.conversation_id=gateway_runs.conversation_id
                                AND t.request_id=gateway_runs.request_id AND t.status='running')""",
                       (_json(candidate), user_timestamp, turn_id))

    def record_tool(self, turn_id, candidate, call):
        with self.write() as db:
            row = db.execute("""SELECT g.tool_calls FROM gateway_runs g JOIN turns t
                USING (conversation_id, request_id) WHERE g.turn_id=? AND t.status='running'""",
                             (turn_id,)).fetchone()
            if row is None:
                raise ValueError('Insurance run has already settled')
            calls = json.loads(row['tool_calls'])
            db.execute('UPDATE gateway_runs SET candidate=?, tool_calls=? WHERE turn_id=?',
                       (_json(candidate), _json(calls + [call]), turn_id))

    def settle(self, turn_id, state):
        native_status = state['status']
        if native_status not in _TERMINAL:
            return
        with self.write() as db:
            run = db.execute("""SELECT g.*, t.receipt FROM gateway_runs g JOIN turns t
                USING (conversation_id, request_id) WHERE g.turn_id=? AND t.status='running'""",
                             (turn_id,)).fetchone()
            if run is None:
                return
            if state.get('run_id') != run['run_id']:
                raise ValueError('Gateway status belongs to another run')
            key = run['conversation_id']
            receipt = json.loads(run['receipt'])
            answer = state.get('output')
            if (native_status == 'completed' and not state.get('receipt_missing')
                    and run['candidate'] is not None and isinstance(answer, str) and answer):
                receipt.update(json.loads(run['candidate']), status='completed')
                db.execute('UPDATE gateway_runs SET answer_digest=? WHERE turn_id=?', (_digest(answer), turn_id))
                newer = db.execute("""SELECT 1 FROM gateway_runs g JOIN turns t USING (conversation_id, request_id)
                    WHERE g.conversation_id=? AND g.execution_order>? AND t.status='completed'""",
                                   (key, run['execution_order'])).fetchone()
                if not newer:
                    db.execute('UPDATE conversations SET product_id=?, conditions=? WHERE id=?',
                               (receipt['product_id'], _json(receipt['conditions']), key))
                    self._save_case_context(db, key, receipt)
            else:
                status = 'interrupted' if native_status in {'cancelled', 'interrupted'} else 'failed'
                receipt.update(status=status, error={'code': f'turn_{status}', 'message': '保险 Agent 未完成当前回合'})
                if state.get('receipt_missing'):
                    receipt['error'] = {'code':'tool_unconfirmed', 'message':'本次未取得同版工具结果，未确认回答。请核对产品与条件后重试。'}
                candidate = json.loads(run['candidate']) if run['candidate'] is not None else {}
                if candidate.get('crawl_tasks'):
                    receipt['crawl_tasks'] = candidate['crawl_tasks']
            receipt.update(finished_at=_now(), gateway_status=native_status)
            db.execute('UPDATE turns SET status=?, receipt=? WHERE conversation_id=? AND request_id=?',
                       (receipt['status'], _json(receipt), key, run['request_id']))
            db.execute("UPDATE gateway_runs SET candidate=NULL, message='' WHERE turn_id=?", (turn_id,))
            db.execute('UPDATE conversations SET updated_at=? WHERE id=?', (receipt['finished_at'], key))


class _StopRun:
    def __init__(self, service, turn_id):
        self.service, self.turn_id = service, turn_id

    def interrupt(self, *, hard_cancel):
        Thread(target=self.service.stop, args=(self.turn_id,), daemon=True).start()


class GatewayConversationService(GatewayReceipts):
    def __init__(self, directory, gateway, *, legacy=None, wait_seconds=240, retention_seconds=86400,
                 tenant_id=None, runtime_id=None, cases=None, published_edition=None):
        self.published_edition = published_edition
        super().__init__(directory, tenant_id=tenant_id, runtime_id=runtime_id, cases=cases)
        self.gateway = gateway
        self.legacy = legacy
        self.wait_seconds = wait_seconds
        self.retention_seconds = retention_seconds

    def for_principal(self, principal):
        service = super().for_principal(principal)
        if self.legacy is not None:
            service.legacy = self.legacy.for_principal(principal)
        return service

    def _existing(self, db, data):
        if data.conversation_id:
            return self._public_conversation(db, data.conversation_id)
        if self.profile:
            initial = db.execute('SELECT conversation_id FROM tenant_initial_requests WHERE owner=? AND request_id=?',
                                 (self.principal.principal_id, data.request_id)).fetchone()
        else:
            initial = db.execute('SELECT conversation_id FROM initial_requests WHERE request_id=?',
                                 (data.request_id,)).fetchone()
        return self._conversation(db, initial['conversation_id']) if initial else None

    def _remember(self, data, fingerprint):
        with self.write() as db:
            row = self._existing(db, data)
            if row:
                prior = db.execute('SELECT * FROM turns WHERE conversation_id=? AND request_id=?',
                                   (row['id'], data.request_id)).fetchone()
                if prior:
                    if prior['input'] not in (fingerprint, _turn_payload(data)):
                        return None, None, _response('request_conflict', '此请求号已用于不同的输入', 409)
                    return row['id'], json.loads(prior['receipt'])['turn_id'], None
            if self.published_edition and row:
                if data.product_id and row['product_id'] not in (None,data.product_id):
                    return None, None, _response('product_conflict', '切换产品请新建会话', 409)
                if db.execute("SELECT 1 FROM turns WHERE conversation_id=? AND status='running'",(row['id'],)).fetchone():
                    return None, None, _response('turn_running', '当前会话仍在生成，请先恢复或停止', 409)
            selection = self.case_selection(data) if data.case_id is not None else None
            if row is None:
                if data.conversation_id:
                    return None, None, _response('conversation_not_found', '会话不存在', 404)
                key = self.gateway.create_session().get('session', {}).get('id')
                if not isinstance(key, str) or not key:
                    raise GatewayProtocolError('Missing native session ID')
                conditions = Conditions().model_dump(mode='json')
                owner = self.principal.principal_id if self.profile else _OWNER
                db.execute('INSERT INTO conversations VALUES(?, ?, ?, ?, ?, ?)',
                           (key, owner, _now(), None, _json(conditions), 0))
                if self.profile:
                    db.execute('INSERT INTO conversation_bindings VALUES (?, ?, ?, NULL)', (key, *self.profile))
                    db.execute('INSERT INTO tenant_initial_requests VALUES (?, ?, ?)', (owner, data.request_id, key))
                else:
                    db.execute('INSERT INTO initial_requests VALUES(?, ?)', (data.request_id, key))
                row = self._conversation(db, key)
            key = row['id']
            turn_id = uuid4().hex
            receipt = dict(conversation_id=self._native_id(key), request_id=data.request_id, turn_id=turn_id,
                           status='running', product_id=row['product_id'], conditions=json.loads(row['conditions']),
                           candidates=[], result=None, evidence=[], missing=[], gaps=[], error=None,
                           message='', answer=None, started_at=_now(), finished_at=None)
            if self.published_edition:
                receipt.update(product_id=data.product_id or row['product_id'], edition=self.published_edition,
                               intent=data.intent or 'product', conditions=data.trial_conditions
                               if data.trial_conditions is not None else json.loads(row['conditions']))
                if selection:
                    receipt.update({k:selection[k] for k in ('case_id','revision','product_id','conditions')})
                elif self.profile and row['case_context'] and not data.product_id:
                    receipt.update(json.loads(row['case_context']))
            db.execute('INSERT INTO turns VALUES(?, ?, ?, ?, ?)',
                       (key, data.request_id, fingerprint, _json(receipt), 'running'))
            db.execute('INSERT INTO gateway_runs(turn_id, conversation_id, request_id, message, product_id) '
                       'VALUES(?, ?, ?, ?, ?)', (turn_id, key, data.request_id, data.message, data.product_id))
            if self.profile:
                db.execute('INSERT INTO gateway_crawl_clients VALUES (?, ?)', (turn_id, self.principal.client_id))
            if selection is not None:
                db.execute('INSERT INTO gateway_run_cases VALUES (?, ?)', (turn_id, _json(selection)))
            return key, turn_id, None

    def _start(self, run):
        if run['run_id']:
            return run['run_id']
        started = datetime.fromisoformat(json.loads(run['receipt'])['started_at'].replace('Z', '+00:00'))
        if (datetime.now(timezone.utc) - started).total_seconds() >= self.retention_seconds:
            self.settle(run['turn_id'], {'run_id': None, 'status': 'interrupted'})
            return None
        turn_id = run['turn_id']
        if run['waiting_for_binding']:
            return None
        try:
            prompt = _PREFIX + turn_id
            if self.published_edition:
                from .published_turn import instructions
                prompt = instructions(json.loads(run['receipt']))
            state = self.gateway.start_run(self._native_id(run['conversation_id']), run['message'],
                                           idempotency_key=turn_id, instructions=prompt)
        except GatewayReattachRequired:
            with self.write() as db:
                db.execute('UPDATE gateway_runs SET waiting_for_binding=1 WHERE turn_id=?', (turn_id,))
            return None
        native_id = state.get('run_id')
        if not isinstance(native_id, str) or not native_id:
            raise GatewayProtocolError('Missing native run ID')
        self.link(turn_id, native_id)
        return native_id

    def _refresh(self, run, events=None):
        native_id = run['run_id']
        if not native_id:
            return
        state = self.gateway.run_status(native_id)
        if state.get('run_id') != native_id or not isinstance(state.get('status'), str):
            raise GatewayProtocolError('Invalid native run status')
        if state['status'] == 'unknown':
            try:
                self.gateway.resolve_unknown(native_id, admission_id=state['admission_id'],
                                             execution_generation=state['execution_generation'])
            except GatewayRefusal as exc:
                if exc.status_code != 409:
                    raise
            state = self.gateway.run_status(native_id)
        elif self.run(run['turn_id'])['stop_requested'] and state['status'] not in _TERMINAL:
            try:
                self.gateway.stop_run(native_id)
            except GatewayRefusal as exc:
                if exc.status_code != 409:
                    raise
            else:
                with self.write() as db:
                    db.execute('UPDATE gateway_runs SET stop_requested=0 WHERE turn_id=?', (run['turn_id'],))
            state = self.gateway.run_status(native_id)
        if self.published_edition and state.get('status') == 'completed':
            from .published_turn import native_receipt
            if run['stop_requested']:
                state = dict(state, status='cancelled')
            else:
                prepared = native_receipt(self.gateway, state, run, json.loads(run['receipt']), events)
                if prepared:
                    self.prepare(run['turn_id'], *prepared)
                else:
                    state = dict(state, receipt_missing=True)
        self.settle(run['turn_id'], state)

    def stop(self, turn_id):
        with self.write() as db:
            db.execute('UPDATE gateway_runs SET stop_requested=1 WHERE turn_id=?', (turn_id,))
        try:
            self._refresh(self.run(turn_id))
        except GatewayError:
            _LOG.warning('Gateway cancellation pending for insurance turn %s', turn_id)

    def _owned_run(self, conversation_id, turn_id):
        with closing(self._connect()) as db:
            row = self._public_conversation(db, conversation_id)
        run = self.run(turn_id) if row is not None else None
        return run if run is not None and run['conversation_id'] == row['id'] else None

    def cancel(self, conversation_id, turn_id):
        run = self._owned_run(conversation_id, turn_id)
        if run is None:
            return _response('turn_not_found', '会话回合不存在', 404)
        if run['status'] == 'running':
            self.stop(turn_id)
        current = self.run(turn_id)
        return JSONResponse(status_code=202 if current['status'] == 'running' else 200,
                            content=dict(turn_id=turn_id, status=current['status']))

    def events(self, conversation_id, turn_id, last_event_id):
        run = self._owned_run(conversation_id, turn_id)
        if run is None:
            return _response('turn_not_found', '会话回合不存在', 404)
        native_id = run['run_id']
        if not native_id:
            return _response('events_unavailable', '原生回合尚未绑定，请重试', 409)

        def frames():
            try:
                for event in self.gateway.run_events(native_id, last_event_id=last_event_id):
                    if event.get('run_id') == native_id:
                        if self.published_edition:
                            kind = event.get('event','')
                            if kind not in ('message.delta','tool.started','tool.completed','tool.failed',
                                            'run.completed','run.cancelled','run.failed','run.interrupted'):
                                continue
                            event = {k:v for k,v in event.items() if k in ('event','seq','tool','delta','error')}
                        seq = event.get('seq')
                        cursor = f'id: {seq}\n' if type(seq) is int else ''
                        yield f'{cursor}data: {_json(event)}\n\n'
            except GatewayError:
                yield 'event: error\ndata: {"code":"events_unavailable"}\n\n'

        return StreamingResponse(frames(), media_type='text/event-stream', headers={'Cache-Control': 'no-cache'})

    def _native_turns(self, key, rows):
        timestamps = {row['user_timestamp'] for row in rows if row['user_timestamp'] is not None}
        if not timestamps:
            return [json.loads(row['receipt']) for row in rows]

        # Projected message row IDs can change on rotation. The source timestamp is retained.
        transcript = {}
        offset = 0
        while True:
            page = self.gateway.read_session_history(self._native_id(key), order='oldest', limit=500, offset=offset)
            data = page.get('data')
            if not isinstance(data, list):
                raise GatewayProtocolError('Missing native transcript')
            for message in data:
                role, timestamp, content = message.get('role'), message.get('timestamp'), message.get('content')
                if role in {'user', 'assistant'} and isinstance(timestamp, (int, float)) and isinstance(content, str):
                    transcript.setdefault(timestamp, {})[(role, content)] = None
            if len(data) < 500:
                break
            offset += len(data)

        answers, questions = {}, {}
        current = None
        for stamp, entries in sorted(transcript.items()):
            for role, content in entries:
                if role == 'user' and stamp in timestamps:
                    current = stamp
                    questions[current] = content
                elif role == 'assistant' and current is not None:
                    answers.setdefault(current, {})[_digest(content)] = content
        turns = []
        for row in rows:
            receipt = json.loads(row['receipt'])
            stamp = row['user_timestamp']
            if receipt['status'] == 'completed':
                receipt['message'] = questions.get(stamp, '')
                receipt['answer'] = answers.get(stamp, {}).get(row['answer_digest'])
                if receipt['answer'] is None:
                    # The display projection can lag a newly persisted canonical terminal result.
                    output = self.gateway.run_status(row['run_id']).get('output')
                    if isinstance(output, str) and _digest(output) == row['answer_digest']:
                        receipt['answer'] = output
                if not receipt['message'] or receipt['answer'] is None:
                    raise GatewayProtocolError('Native messages missing for a completed insurance run')
            turns.append(receipt)
        return turns

    @staticmethod
    def _turn_rows(db, key):
        return db.execute("""SELECT t.receipt, g.user_timestamp, g.answer_digest, g.run_id FROM turns t
            JOIN gateway_runs g USING (conversation_id, request_id)
            WHERE t.conversation_id=? ORDER BY t.rowid""", (key,)).fetchall()

    def _receipt(self, key, request_id):
        try:
            with closing(self._connect()) as db:
                rows = self._turn_rows(db, key)
            return _turn_response(next(turn for turn in self._native_turns(key, rows)
                                       if turn['request_id'] == request_id))
        except GatewayError:
            return _response('history_unavailable', 'Hermes 会话历史暂不可读', 503)

    def submit(self, data: TurnInput, products, read, lookup, *, stream=None, read_rates=None):
        if data.edition and self.published_edition != data.edition:
            return _response('edition_changed', '产品版次已变更，请刷新后重新选择', 409)
        if self.published_edition is None and (data.trial_conditions is not None or data.intent is not None):
            return _response('unsupported_context', '该入口不支持正式演示上下文', 400)
        try:
            with closing(self._connect()) as db:
                existing = self._existing(db, data)
                embedded = existing is not None and not self._gateway_managed(db, existing['id'])
            if existing is None and data.conversation_id:
                return _response('conversation_not_found', '会话不存在', 404)
            if embedded:
                if self.legacy is None:
                    return _response('conversation_unavailable', '已有会话需要原 Hermes 对话配置', 503)
                if self.profile:
                    data = data.model_copy(update={'conversation_id': self._native_id(existing['id'])})
                return self.legacy.submit(data, products, read, lookup, stream=stream, read_rates=read_rates)
            if data.product_id is not None:
                if self.published_edition and hasattr(products,'available') and not products.available(data.product_id):
                    return _response('product_unpublished', '本版未提供该产品，请重新选择',404)
                products.get(data.product_id)
            fingerprint = _digest(_turn_payload(data))
            key, turn_id, error = self._remember(data, fingerprint)
            if error is not None:
                return error
        except CaseError as error:
            return JSONResponse(status_code=error.status, content=error.payload)
        except (GatewayError, RuntimeError, ValueError):
            _LOG.exception('Gateway insurance request could not be prepared')
            return _response('conversation_unavailable', '保险对话服务暂不可用', 503)
        run = self.run(turn_id)
        if run is None or run['status'] != 'running':
            return self._receipt(key, data.request_id)
        try:
            if self.published_edition and stream is not None:
                stream.notice('accepted',dict(conversation_id=self._native_id(key), turn_id=turn_id))
            if stream is not None and not stream.attach(_StopRun(self, turn_id)):
                self.stop(turn_id)
            native_id = self._start(run)
            if native_id is None:
                return self._receipt(key, data.request_id)
            if self.run(turn_id)['stop_requested']:
                self._refresh(self.run(turn_id))
            evidence = None
            if stream is not None:
                try:
                    recorded = []
                    for event in self.gateway.run_events(native_id):
                        if self.published_edition and event.get('run_id') == native_id:
                            if event.get('event') in ('tool.started','tool.completed','tool.failed'):
                                recorded.append(event)
                                stream.notice('progress',dict(tool=event.get('tool'),stage=event['event']))
                            elif event.get('event') == 'run.completed':
                                evidence = recorded
                        if event.get('event') == 'message.delta' and event.get('run_id') == native_id:
                            stream.delta(event.get('delta'))
                except GatewayError:
                    pass  # The durable status still survives the stream.
            deadline = monotonic() + self.wait_seconds
            while (run := self.run(turn_id))['status'] == 'running':
                self._refresh(run, evidence)
                if monotonic() >= deadline:
                    break
                if self.run(turn_id)['status'] == 'running':
                    sleep(0.15)
        except GatewayError:
            _LOG.info('Gateway receipt pending for insurance turn %s', turn_id)
        finally:
            if stream is not None:
                stream.detach()
        return self._receipt(key, data.request_id)

    def history(self, conversation_id):
        with closing(self._connect()) as db:
            row = self._public_conversation(db, conversation_id)
            embedded = row is not None and not self._gateway_managed(db, row['id'])
        if row is None:
            return _response('conversation_not_found', '会话不存在', 404)
        if embedded:
            if self.legacy is None:
                return _response('history_unavailable', '已有会话需要原 Hermes 对话配置', 503)
            return self.legacy.history(conversation_id)
        key = row['id']
        for run in self.pending(key):
            try:
                self._refresh(run)
            except GatewayError:
                continue
        with closing(self._connect()) as db:
            db.execute('BEGIN')
            row = self._conversation(db, key)
            rows = self._turn_rows(db, key)
        try:
            return dict(self._public(row), turns=self._native_turns(key, rows))
        except GatewayError:
            return _response('history_unavailable', 'Hermes 会话历史暂不可读', 503)

    def list(self, limit, offset):
        with closing(self._connect()) as db:
            owned = {self._native_id(row['id']): row for row in self._owned_rows(db)}
        if not owned:
            return {'items': []}
        ids = []
        cursor = 0
        try:
            while len(ids) < offset + limit:
                page = self.gateway.list_sessions(limit=100, offset=cursor)
                for session in page['data']:
                    sid = session.get('_lineage_root_id') or session['id']
                    if sid in owned and sid not in ids:
                        ids.append(sid)
                if not page['has_more']:
                    break
                cursor += 100
        except GatewayError:
            return _response('history_unavailable', 'Hermes 会话列表暂不可读', 503)
        return {'items': [self._public(owned[sid]) for sid in ids[offset:offset + limit]]}
