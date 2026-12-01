"""Local conversation ownership, turn admission and durable business receipts."""

import asyncio
import errno
import json
import logging
import os
import sqlite3
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from threading import Lock
from typing import Annotated
from uuid import NAMESPACE_URL, uuid4, uuid5

from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse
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


class ConversationService:
    def __init__(self, directory, run_turn):
        directory = Path(directory)
        self.lock_dir = directory / 'locks'
        self.lock_dir.mkdir(parents=True, exist_ok=True)
        self.path = directory / 'conversations.sqlite3'
        self.run_turn = run_turn
        with closing(self._connect()) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS conversations (
                    id TEXT PRIMARY KEY, owner TEXT NOT NULL, updated_at TEXT NOT NULL,
                    product_id INTEGER, conditions TEXT NOT NULL, checkpoint INTEGER NOT NULL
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
        with closing(self._connect()) as db:
            rows = db.execute('SELECT * FROM conversations WHERE owner=? ORDER BY updated_at DESC, id LIMIT ? OFFSET ?',
                              (_OWNER, limit, offset)).fetchall()
        return {'items': [self._public(row) for row in rows]}

    @staticmethod
    def _public(row):
        return dict(conversation_id=row['id'], updated_at=row['updated_at'],
                    product_id=row['product_id'], conditions=json.loads(row['conditions']))

    def _conversation(self, db, conversation_id):
        return db.execute('SELECT * FROM conversations WHERE id=? AND owner=?',
                          (conversation_id, _OWNER)).fetchone()

    def history(self, conversation_id):
        with closing(self._connect()) as db:
            row = self._conversation(db, conversation_id)
            if row is None:
                return _response('conversation_not_found', '会话不存在', 404)
            running = db.execute("SELECT 1 FROM turns WHERE conversation_id=? AND status='running'",
                                 (conversation_id,)).fetchone()
            if running:
                with _execution_lock(self.lock_dir / conversation_id) as acquired:
                    if acquired:
                        self._recover(db, conversation_id)
            # Read the session state and turn receipts in the same snapshot.
            db.execute('BEGIN')
            row = self._conversation(db, conversation_id)
            turns = db.execute('SELECT receipt FROM turns WHERE conversation_id=? ORDER BY rowid',
                               (conversation_id,)).fetchall()
            return dict(self._public(row), turns=[json.loads(turn['receipt']) for turn in turns])

    def submit(self, data, products, read, lookup):
        # The first request must remain replayable when the client never received its conversation ID.
        conversation_id = data.conversation_id or uuid5(NAMESPACE_URL, f'baoxian:{_OWNER}:{data.request_id}').hex
        payload = _json(data.model_dump(exclude={'conversation_id'}))
        with closing(self._connect()) as db:
            row = self._conversation(db, conversation_id)
            if row is None and data.conversation_id:
                return _response('conversation_not_found', '会话不存在', 404)
            with _execution_lock(self.lock_dir / conversation_id) as acquired:
                if acquired:
                    self._recover(db, conversation_id)
                previous = db.execute('SELECT input, receipt FROM turns WHERE conversation_id=? AND request_id=?',
                                      (conversation_id, data.request_id)).fetchone()
                if previous:
                    if previous['input'] != payload:
                        return _response('request_conflict', '此请求号已用于不同的输入', 409)
                    return _turn_response(json.loads(previous['receipt']))
                if not acquired:
                    return _response('conversation_busy', '当前会话正在处理另一回合', 409)
                row = self._conversation(db, conversation_id)
                product_id = row['product_id'] if row else None
                conditions = json.loads(row['conditions']) if row else Conditions().model_dump(mode='json')
                checkpoint = row['checkpoint'] if row else 0
                tools = ConversationTools(products, read, lookup, product_id, conditions)
                if data.product_id is not None:
                    tools.select(data.product_id)
                receipt = dict(conversation_id=conversation_id, turn_id=uuid4().hex, request_id=data.request_id,
                               message=data.message, status='running', answer=None, product_id=product_id,
                               conditions=conditions, candidates=[], result=None, evidence=[], missing=[], gaps=[], error=None,
                               started_at=_now(), finished_at=None)
                with db:
                    if row is None:
                        db.execute('INSERT INTO conversations VALUES(?, ?, ?, ?, ?, ?)',
                                   (conversation_id, _OWNER, receipt['started_at'], product_id, _json(conditions), 0))
                    db.execute('INSERT INTO turns VALUES(?, ?, ?, ?, ?)',
                               (conversation_id, data.request_id, payload, _json(receipt), 'running'))
                result = self._run(data.message, tools, receipt, checkpoint)
                if result['status'] == 'completed':
                    self._finish(db, dict(receipt, **tools.receipt(), status='completed', answer=result['answer'],
                                          finished_at=_now()), result['checkpoint'])
                else:
                    status = 'interrupted' if result['status'] == 'interrupted' else 'failed'
                    self._finish(db, dict(receipt, status=status, finished_at=_now(),
                                          error={'code': f'turn_{status}', 'message': '保险 Agent 未完成当前回合'}))
                saved = db.execute('SELECT receipt FROM turns WHERE conversation_id=? AND request_id=?',
                                   (conversation_id, data.request_id)).fetchone()
                return _turn_response(json.loads(saved['receipt']))

    def _run(self, message, tools, receipt, checkpoint):
        try:
            return self.run_turn(message, tools.instructions(), receipt['conversation_id'],
                                 receipt['turn_id'], checkpoint, tools.definitions())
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
    async def submit_turn(data: TurnInput):
        if service is None:
            return _response('conversation_unavailable', '保险对话服务未配置', 503)
        loop = asyncio.get_running_loop()

        def read(product_id):
            return asyncio.run_coroutine_threadsafe(reader(product_id), loop).result()

        return await asyncio.to_thread(service.submit, data, products, read, lookup)

    return router
