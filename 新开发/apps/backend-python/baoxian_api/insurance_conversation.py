"""Local conversation ownership, turn admission and durable business receipts."""

import asyncio
import errno
from hashlib import sha256
import json
import logging
import os
import sqlite3
from contextlib import ExitStack, closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from threading import Lock
from typing import Annotated
from uuid import uuid4

from fastapi import APIRouter, Query, Request
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field, StringConstraints

from .illustration import Conditions, illustration, supported
from .illustration_chat import summarize_illustration
from .illustration_rules import digest
from .products import ProductNotFoundError


_OWNER = 'local'
_ID = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)]
_LOG = logging.getLogger(__name__)


class TurnInput(BaseModel):
    message: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]
    request_id: _ID
    conversation_id: _ID | None = None
    product_id: int | None = Field(default=None, strict=True, gt=0)


def _now():
    return datetime.now(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00', 'Z')


def _json(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False)


def _response(code, message, status):
    return JSONResponse(status_code=status, content=dict(code=code, message=message))


def _turn_response(turn):
    return JSONResponse(status_code={'running': 202, 'completed': 200}.get(turn['status'], 503),
                        content=turn)


@contextmanager
def _execution_lock(path):
    """Release the session lock even when the API process exits mid-turn."""
    with path.open('a+b') as handle:
        handle.seek(0)
        if os.name == 'nt':
            import msvcrt
            try:
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError as error:
                if error.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                    raise
                yield False
                return
        else:
            import fcntl
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                yield False
                return
        yield True


class ConversationStore:
    def __init__(self, directory):
        directory = Path(directory)
        self.lock_dir = directory / 'locks'
        self.lock_dir.mkdir(parents=True, exist_ok=True)
        self.path = directory / 'conversations.sqlite3'
        with closing(self._connect()) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS conversations (
                    id TEXT PRIMARY KEY, owner TEXT NOT NULL, updated_at TEXT NOT NULL,
                    product_id INTEGER, conditions TEXT NOT NULL, checkpoint INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS initial_requests (
                    request_id TEXT PRIMARY KEY,
                    conversation_id TEXT NOT NULL REFERENCES conversations(id)
                );
                CREATE TABLE IF NOT EXISTS turns (
                    conversation_id TEXT NOT NULL REFERENCES conversations(id),
                    request_id TEXT NOT NULL, input TEXT NOT NULL, receipt TEXT NOT NULL,
                    status TEXT NOT NULL, PRIMARY KEY(conversation_id, request_id)
                );
            """)

    def _connect(self):
        db = sqlite3.connect(self.path)
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA foreign_keys=ON')
        return db

    def _public(self, row):
        return dict(conversation_id=self._native_id(row['id']), updated_at=row['updated_at'],
                    product_id=row['product_id'], conditions=json.loads(row['conditions']))

    @staticmethod
    def _native_id(conversation_id):
        # Previous releases used a 32-character UUID5 as the project key.
        if len(conversation_id) == 32 and all(c in '0123456789abcdef' for c in conversation_id):
            return f'insurance-{conversation_id}'
        return conversation_id

    def _conversation(self, db, conversation_id):
        legacy = conversation_id.removeprefix('insurance-')
        key = legacy if conversation_id == self._native_id(legacy) else conversation_id
        return db.execute('SELECT * FROM conversations WHERE id=? AND owner=?',
                          (key, _OWNER)).fetchone()

    def _public_conversation(self, db, session_id):
        row = self._conversation(db, session_id)
        return row if row is not None and self._native_id(row['id']) == session_id else None

    @staticmethod
    def _gateway_managed(db, key):
        table = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='gateway_runs'").fetchone()
        return table is not None and db.execute(
            'SELECT 1 FROM gateway_runs WHERE conversation_id=? LIMIT 1', (key,)).fetchone() is not None


class ConversationService(ConversationStore):
    def __init__(self, directory, run_turn, sessions):
        super().__init__(directory)
        self.run_turn = run_turn
        self.sessions = sessions

    def _recover(self, db, conversation_id):
        row = db.execute("SELECT receipt FROM turns WHERE conversation_id=? AND status='running'",
                         (conversation_id,)).fetchone()
        if row:
            receipt = json.loads(row['receipt'])
            self._finish(db, dict(receipt, status='interrupted', finished_at=_now(),
                                  error={'code': 'turn_interrupted', 'message': '服务中断，当前回合未完成'}))

    def _finish(self, db, receipt, checkpoint=None):
        conversation_id = receipt['conversation_id']
        with db:
            db.execute('UPDATE turns SET status=?, receipt=? WHERE conversation_id=? AND request_id=?',
                       (receipt['status'], _json(receipt), conversation_id, receipt['request_id']))
            db.execute('UPDATE conversations SET updated_at=? WHERE id=?', (receipt['finished_at'], conversation_id))
            if checkpoint is not None:
                db.execute('UPDATE conversations SET product_id=?, conditions=?, checkpoint=? WHERE id=?',
                           (receipt['product_id'], _json(receipt['conditions']), checkpoint, conversation_id))

    def list(self, limit, offset):
        try:
            session_ids = self.sessions.list_ids()
        except Exception:
            _LOG.exception('Hermes 会话列表读取失败')
            return _response('history_unavailable', 'Hermes 会话列表暂不可读', 503)
        with closing(self._connect()) as db:
            owned = {self._native_id(row['id']): row for row in
                     db.execute('SELECT * FROM conversations WHERE owner=?', (_OWNER,))}
        ids = [session_id for session_id in session_ids if session_id in owned]
        return {'items': [self._public(owned[session_id]) for session_id in ids[offset:offset + limit]]}

    def _receipts(self, db, row):
        saved = db.execute('SELECT request_id, receipt FROM turns WHERE conversation_id=? ORDER BY rowid',
                           (row['id'],)).fetchall()
        receipts = [dict(json.loads(turn['receipt']), request_id=turn['request_id']) for turn in saved]
        session_id = self._native_id(row['id'])
        try:
            native = self.sessions.history(session_id, row['checkpoint']) if row['checkpoint'] else {}
            legacy = iter(native.values())
            for receipt in receipts:
                receipt['conversation_id'] = session_id
                checkpoint = receipt.pop('checkpoint', None)
                if receipt['status'] == 'completed':
                    text = native.get(checkpoint) if checkpoint is not None else next(legacy, None)
                    if text is None:
                        raise ValueError('Missing completed Hermes turn')
                    receipt.update(text)
                else:
                    receipt.update(message='', answer=None)
        except Exception:
            _LOG.exception('Hermes 会话历史读取失败 %s', session_id)
            return None
        return receipts

    def history(self, conversation_id):
        with closing(self._connect()) as db:
            row = self._public_conversation(db, conversation_id)
            if row is None:
                return _response('conversation_not_found', '会话不存在', 404)
            key = row['id']
            if self._gateway_managed(db, key):
                return _response('conversation_unavailable', '此会话通过 Hermes Gateway 执行', 503)
            running = db.execute("SELECT 1 FROM turns WHERE conversation_id=? AND status='running'",
                                 (key,)).fetchone()
            if running:
                with _execution_lock(self.lock_dir / key) as acquired:
                    if acquired:
                        self._recover(db, key)
            db.execute('BEGIN')
            row = self._conversation(db, key)
            turns = self._receipts(db, row)
            if turns is None:
                return _response('history_unavailable', 'Hermes 会话历史暂不可读', 503)
            return dict(self._public(row), turns=turns)

    def _request_receipt(self, db, key, request_id):
        db.execute('BEGIN')
        row = self._conversation(db, key)
        receipts = self._receipts(db, row)
        if receipts is None:
            return _response('history_unavailable', 'Hermes 会话历史暂不可读', 503)
        return _turn_response(next(turn for turn in receipts if turn['request_id'] == request_id))

    def submit(self, data, products, read, lookup, *, stream=None):
        payload = _json(data.model_dump(exclude={'conversation_id'}))
        fingerprint = sha256(payload.encode('utf8')).hexdigest()
        with closing(self._connect()) as db, ExitStack() as locks:
            if data.conversation_id:
                row = self._public_conversation(db, data.conversation_id)
                if row is None:
                    return _response('conversation_not_found', '会话不存在', 404)
            else:
                request_key = sha256(data.request_id.encode('utf8')).hexdigest()
                admitted = locks.enter_context(_execution_lock(self.lock_dir / f'request-{request_key}'))
                initial = db.execute('SELECT conversation_id FROM initial_requests WHERE request_id=?',
                                     (data.request_id,)).fetchone()
                row = self._conversation(db, initial['conversation_id']) if initial else None
                if row is None and not admitted:
                    return _response('conversation_busy', '当前请求正在处理', 409)
            key = row['id'] if row is not None else self.sessions.new_id()
            if row is not None and self._gateway_managed(db, key):
                return _response('conversation_unavailable', '此会话通过 Hermes Gateway 执行', 503)
            acquired = locks.enter_context(_execution_lock(self.lock_dir / key))
            if row is None and (not acquired or self._conversation(db, key) is not None):
                return _response('conversation_busy', '无法分配会话，请重试', 409)
            if acquired:
                self._recover(db, key)
            previous = db.execute('SELECT input FROM turns WHERE conversation_id=? AND request_id=?',
                                  (key, data.request_id)).fetchone()
            if previous:
                if previous['input'] not in (fingerprint, payload):
                    return _response('request_conflict', '此请求号已用于不同的输入', 409)
                return self._request_receipt(db, key, data.request_id)
            if not acquired:
                return _response('conversation_busy', '当前会话正在处理另一回合', 409)
            row = self._conversation(db, key)
            product_id = row['product_id'] if row else None
            conditions = json.loads(row['conditions']) if row else Conditions().model_dump(mode='json')
            checkpoint = row['checkpoint'] if row else 0
            tools = ConversationTools(products, read, lookup, product_id, conditions)
            if data.product_id is not None:
                tools.select(data.product_id)
            receipt = dict(conversation_id=key, turn_id=uuid4().hex, request_id=data.request_id,
                           status='running', product_id=product_id, conditions=conditions,
                           candidates=[], result=None, evidence=[], missing=[], gaps=[], error=None,
                           started_at=_now(), finished_at=None)
            with db:
                if row is None:
                    db.execute('INSERT INTO conversations VALUES(?, ?, ?, ?, ?, ?)',
                               (key, _OWNER, receipt['started_at'], product_id, _json(conditions), 0))
                    db.execute('INSERT INTO initial_requests VALUES(?, ?)', (data.request_id, key))
                db.execute('INSERT INTO turns VALUES(?, ?, ?, ?, ?)',
                           (key, data.request_id, fingerprint, _json(receipt), 'running'))
            result = self._run(data.message, tools, receipt, checkpoint, stream)
            if result['status'] == 'completed':
                self._finish(db, dict(receipt, **tools.receipt(), status='completed',
                                      checkpoint=result['checkpoint'], finished_at=_now()), result['checkpoint'])
            else:
                status = 'interrupted' if result['status'] == 'interrupted' else 'failed'
                self._finish(db, dict(receipt, status=status, finished_at=_now(),
                                      error={'code': f'turn_{status}', 'message': '保险 Agent 未完成当前回合'}))
            return self._request_receipt(db, key, data.request_id)

    def _run(self, message, tools, receipt, checkpoint, stream):
        try:
            return self.run_turn(message, tools.instructions(), self._native_id(receipt['conversation_id']),
                                 receipt['turn_id'], checkpoint, tools.definitions(),
                                 **({'stream': stream} if stream is not None else {}))
        except Exception:
            _LOG.exception('保险对话回合失败 %s', receipt['turn_id'])
            return {'status': 'failed'}


def _product(row):
    return dict(product_id=row['id'], name=row.get('confirmedName') or row['name'],
                company=row.get('companyName'), filing_number=row.get('filingNumber'),
                sales_status=row.get('confirmedSalesStatus') or row.get('salesStatus'))


class ConversationTools:
    def __init__(self, products, read, lookup, product_id, conditions):
        self.products, self.read, self.lookup = products, read, lookup
        self.product_id, self.conditions = product_id, conditions
        self.snapshot = None
        self.result = None
        self.evidence = []
        self.candidates = []
        self.lock = Lock()

    def select(self, product_id):
        product = _product(self.products.get(product_id))
        if product_id != self.product_id:
            self.product_id = product_id
            self.conditions = Conditions().model_dump(mode='json')
            self.snapshot = self.result = None
            self.evidence = []
        return product

    def _select(self, args):
        product_id = args.get('product_id')
        if type(product_id) is not int or product_id <= 0:
            return {'error': '请输入有效的产品 ID'}
        try:
            return self.select(product_id)
        except ProductNotFoundError:
            return {'error': '产品不存在'}

    def _search(self, args):
        query = args.get('query')
        if not isinstance(query, str) or not 0 < len(query.strip()) <= 255:
            return {'error': '请输入有效的产品名称或关键字'}
        self.candidates = [_product(row) for row in self.products.list(q=query, limit=10)]
        return self.candidates

    def _snapshot(self):
        if self.snapshot is None:
            self.snapshot = self.read(self.product_id)
        return self.snapshot

    def _evidence(self, args):
        if self.product_id is None:
            return {'error': '请先确定产品版本'}
        snapshot = self._snapshot()
        rules = snapshot if isinstance(snapshot, list) else snapshot['formulas']
        formula_id = args.get('formula_id')
        formulas = [
            dict(formula_id=rule['id'], document_id=rule['document_id'], title=rule.get('title'),
                 source_sha256=rule['definition'].get('source_sha256'), definition_sha256=digest(rule['definition']),
                 pages=[{key: page[key] for key in ('document_id', 'page_number', 'layout_key', 'reference', 'status')
                         if key in page} for page in rule.get('evidence_pages', [])],
                 citations=rule.get('evidence', []))
            for rule in rules if supported(self.product_id, rule)
            and (formula_id is None or rule['id'] == formula_id)
        ]
        response = dict(product_id=self.product_id, formulas=formulas[:10])
        if response not in self.evidence:
            self.evidence.append(response)
        return response

    def _calculate(self, args):
        if self.product_id is None:
            return {'error': '请先确定产品版本'}
        base = dict(self.conditions)
        if 'table_key' not in args and any(key in args and args[key] != base[key] for key in ('sex', 'payment_years')):
            base['table_key'] = None
        conditions = Conditions.model_validate({**base, **args})
        self.result = illustration(self.product_id, self._snapshot(), conditions, self.lookup)
        self.conditions = self.result['conditions']
        return summarize_illustration(self.result)

    def instructions(self):
        state = _json(dict(product_id=self.product_id, conditions=self.conditions))
        return (
            '你是保险产品助手，当前业务状态为 ' + state + '。'
            '未知产品时先查询目录，同名或版本含糊时请用户确认，明确后选择产品。'
            '换产品后确认条件，旧产品的条件和证据不能沿用。按依赖顺序逐次调用工具。'
            '试算只采用用户确认的条件，按试算回执补问缺项并引用金额、计价基数、适用域和证据。'
            '报告外部拟合近似并使用对应年度行的绝对容差。追问刚才的依据时优先引用历史工具结果。'
        )

    def definitions(self):
        def serial(handler):
            def invoke(args):
                with self.lock:
                    return handler(args)
            return invoke

        def tool(name, description, handler, key, field):
            return dict(schema=dict(name=name, description=description, parameters=dict(
                type='object', properties={key: field},
                required=[] if name == 'read_insurance_evidence' else [key])), handler=serial(handler))

        return [
            tool('search_insurance_products', '按名称搜索并区分产品版本。', self._search, 'query', {'type': 'string'}),
            tool('select_insurance_product', '选择用户明确确认的产品版本，切换会清除旧条件。', self._select,
                 'product_id', {'type': 'integer'}),
            tool('read_insurance_evidence', '读取当前产品已核验的公式原件引用，可指定公式 ID。', self._evidence,
                 'formula_id', {'type': 'integer'}),
            dict(schema=dict(name='illustrate_product', description='按已确认条件补充或试算当前产品。',
                             parameters=Conditions.model_json_schema()), handler=serial(self._calculate)),
        ]

    def receipt(self):
        result = self.result or {}
        evidence = self.evidence + [result[key] for key in ('source', 'rate_source') if result.get(key)]
        events = {event['formula_id']: {key: event[key] for key in (
            'formula_id', 'document_id', 'title', 'pages', 'definition_sha256', 'evidence_sha256')}
            for row in result.get('rows', []) for event in row.get('events', [])}
        return dict(product_id=self.product_id, conditions=self.conditions, candidates=self.candidates,
                    result=self.result, evidence=evidence + list(events.values()),
                    missing=result.get('missing', []), gaps=result.get('gaps', []))


class TurnStream:
    """Carry native text deltas and bind a disconnect to the current Hermes Agent."""

    def __init__(self, loop):
        self.loop = loop
        self.events = asyncio.Queue()
        self.lock = Lock()
        self.agent = None
        self.cancelled = False

    def attach(self, agent):
        with self.lock:
            if self.cancelled:
                return False
            self.agent = agent
            return True

    def detach(self):
        with self.lock:
            self.agent = None

    def delta(self, text):
        if isinstance(text, str) and text:
            self.loop.call_soon_threadsafe(self.events.put_nowait, ('delta', {'text': text}))

    def cancel(self):
        with self.lock:
            self.cancelled = True
            if self.agent is not None:
                self.agent.interrupt(hard_cancel=True)

    async def frames(self, invoke):
        async def execute():
            try:
                response = await asyncio.to_thread(invoke, stream=self)
                body = json.loads(response.body)
                result = {'status': response.status_code, 'body': body}
            except Exception:
                _LOG.exception('保险流式对话失败')
                result = {'status': 503, 'body': {'code': 'turn_failed', 'message': '保险对话未完成'}}
            self.events.put_nowait(('result', result))

        task = asyncio.create_task(execute())
        try:
            while True:
                try:
                    event, data = await asyncio.wait_for(self.events.get(), timeout=15)
                except TimeoutError:
                    yield ': keepalive\n\n'
                    continue
                yield f'event: {event}\ndata: {_json(data)}\n\n'
                if event == 'result':
                    break
        finally:
            if not task.done():
                self.cancel()


def conversation_router(service, products, reader, lookup):
    router = APIRouter(prefix='/api/insurance')

    @router.get('/conversations')
    def list_conversations(limit: int = Query(default=50, ge=1, le=200), offset: int = Query(default=0, ge=0)):
        if service is None:
            return _response('conversation_unavailable', '保险对话服务未配置', 503)
        return service.list(limit, offset)

    @router.get('/conversations/{conversation_id}')
    def read_conversation(conversation_id: _ID):
        if service is None:
            return _response('conversation_unavailable', '保险对话服务未配置', 503)
        return service.history(conversation_id)

    @router.post('/chat')
    async def submit_turn(data: TurnInput, request: Request):
        if service is None:
            return _response('conversation_unavailable', '保险对话服务未配置', 503)
        loop = asyncio.get_running_loop()

        def read(product_id):
            return asyncio.run_coroutine_threadsafe(reader(product_id), loop).result()

        if 'text/event-stream' in request.headers.get('accept', ''):
            stream = TurnStream(loop)
            def invoke(**options):
                return service.submit(data, products, read, lookup, **options)
            return StreamingResponse(stream.frames(invoke), media_type='text/event-stream',
                                     headers={'Cache-Control': 'no-cache'})

        return await asyncio.to_thread(service.submit, data, products, read, lookup)

    return router
