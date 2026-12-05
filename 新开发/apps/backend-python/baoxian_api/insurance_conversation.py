"""Local conversation ownership, turn admission and durable business receipts."""

import asyncio
import errno
from hashlib import sha256
import json
import logging
import os
import sqlite3
from contextlib import ExitStack, closing, contextmanager
from copy import copy
from datetime import datetime, timezone
from pathlib import Path
from threading import Lock
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import APIRouter, Query, Request
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError, model_validator

from .benefits import BenefitInput, BenefitResult, Key as BenefitGroupKey
from .benefit_requirements import BenefitRequirements
from .companies import CompanyNotFoundError
from .company_lookup import CompanyLookupQuery
from .company_materials_agent import CompanyMaterialsAgentInput, company_materials_agent_result
from .company_profile import CompanyProfileUnavailable
from .conversation_materials import ProductDocumentRead
from .dividend.queries import DividendHistoryUnavailable
from .illustration import Conditions, RateConditions
from .illustration_tools import CALCULATION_REPLY, calculation_definitions, calculation_inputs
from .identity import ManagementPrincipal, TenantPrincipal
from .insurance_service import InsuranceService, InvalidProductQuery, product_identity
from .products import ProductNotFoundError
from .quote_cases import CaseError, Revision
from .tasks import TaskNotFoundError


_OWNER = 'local'
_ID = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)]
_LOG = logging.getLogger(__name__)


class BenefitSelection(BaseModel):
    model_config = ConfigDict(extra='forbid')
    group_keys: list[BenefitGroupKey] = Field(default_factory=list, max_length=30)


_BINDING_SCHEMA = (
    """CREATE TABLE IF NOT EXISTS conversation_profile (
        slot INTEGER PRIMARY KEY CHECK (slot=1),
        tenant_id TEXT NOT NULL, runtime_id TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS conversation_bindings (
        conversation_id TEXT PRIMARY KEY REFERENCES conversations(id),
        tenant_id TEXT NOT NULL, runtime_id TEXT NOT NULL,
        case_context TEXT
    )""",
    """CREATE TABLE IF NOT EXISTS tenant_initial_requests (
        owner TEXT NOT NULL, request_id TEXT NOT NULL,
        conversation_id TEXT NOT NULL REFERENCES conversation_bindings(conversation_id),
        PRIMARY KEY(owner, request_id)
    )""",
)


class TurnInput(BaseModel):
    model_config = ConfigDict(extra='forbid')

    message: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]
    request_id: _ID
    conversation_id: _ID | None = None
    product_id: int | None = Field(default=None, strict=True, gt=0)
    case_id: UUID | None = None
    revision: Revision | None = None

    @model_validator(mode='after')
    def validate_selection(self):
        if self.case_id is None and self.revision is not None:
            raise ValueError('指定方案版本时必须提供方案 ID')
        if self.case_id is not None and self.product_id is not None:
            raise ValueError('请分别选择方案或产品')
        return self


def _now():
    return datetime.now(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00', 'Z')


def _json(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False)


def _turn_payload(data):
    # Preserve the fingerprint used by requests saved before case selection existed.
    excluded = {'conversation_id'}
    if data.case_id is None:
        excluded.update(('case_id', 'revision'))
    return _json(data.model_dump(mode='json', exclude=excluded))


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
    def __init__(self, directory, *, profile=None, cases=None):
        self.profile = profile
        self.cases = cases
        self.principal = None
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
            for statement in _BINDING_SCHEMA:
                db.execute(statement)

    def _connect(self):
        db = sqlite3.connect(self.path)
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA foreign_keys=ON')
        return db

    def _public(self, row):
        result = dict(conversation_id=self._native_id(row['id']), updated_at=row['updated_at'],
                      product_id=row['product_id'], conditions=json.loads(row['conditions']))
        if self.profile and row['case_context'] is not None:
            result.update(json.loads(row['case_context']))
        return result

    def for_principal(self, principal):
        if self.profile is None or principal.tenant_id != self.profile[0]:
            raise ValueError('Principal does not belong to this conversation profile')
        service = copy(self)
        service.principal = principal
        return service

    def _owned_rows(self, db, *, key=None):
        if not self.profile:
            sql = """SELECT * FROM conversations WHERE owner=? AND NOT EXISTS
                     (SELECT 1 FROM conversation_bindings WHERE conversation_id=id)"""
            params = (_OWNER,)
        else:
            sql = """SELECT c.*, b.case_context FROM conversations c JOIN conversation_bindings b
                     ON c.id=b.conversation_id WHERE c.owner=? AND b.tenant_id=? AND b.runtime_id=?"""
            params = (self.principal.principal_id, *self.profile)
        return db.execute(sql + (' AND id=?' if key is not None else ''),
                          (*params, key) if key is not None else params)

    def case_selection(self, data):
        if self.principal is None or self.cases is None:
            raise CaseError(503, 'case_unavailable', '此对话入口未配置试算方案')
        return self.cases.read(self.principal, data.case_id, data.revision)

    def _save_case_context(self, db, key, receipt):
        if self.profile:
            context = {field: receipt[field] for field in ('case_id', 'revision')} if receipt.get('case_id') else None
            db.execute('UPDATE conversation_bindings SET case_context=? WHERE conversation_id=?',
                       (_json(context) if context else None, key))

    @staticmethod
    def _native_id(conversation_id):
        # Previous releases used a 32-character UUID5 as the project key.
        if len(conversation_id) == 32 and all(c in '0123456789abcdef' for c in conversation_id):
            return f'insurance-{conversation_id}'
        return conversation_id

    def _conversation(self, db, conversation_id):
        legacy = conversation_id.removeprefix('insurance-')
        key = legacy if conversation_id == self._native_id(legacy) else conversation_id
        return self._owned_rows(db, key=key).fetchone()

    def _public_conversation(self, db, session_id):
        row = self._conversation(db, session_id)
        return row if row is not None and self._native_id(row['id']) == session_id else None

    def owns(self, session_id):
        with closing(self._connect()) as db:
            return self._public_conversation(db, session_id) is not None

    @staticmethod
    def _gateway_managed(db, key):
        table = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='gateway_runs'").fetchone()
        return table is not None and db.execute(
            'SELECT 1 FROM gateway_runs WHERE conversation_id=? LIMIT 1', (key,)).fetchone() is not None


class ConversationService(ConversationStore):
    def __init__(self, directory, run_turn, sessions, *, crawl_tasks=None, documents=None, profile=None, cases=None,
                 crawl_access=None, company_materials=None):
        super().__init__(directory, profile=profile, cases=cases)
        self.crawl_tasks = crawl_tasks
        self.crawl_access = crawl_access
        self.company_materials = company_materials
        self.documents = documents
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
                self._save_case_context(db, conversation_id, receipt)

    def list(self, limit, offset):
        try:
            session_ids = self.sessions.list_ids()
        except Exception:
            _LOG.exception('Hermes 会话列表读取失败')
            return _response('history_unavailable', 'Hermes 会话列表暂不可读', 503)
        with closing(self._connect()) as db:
            owned = {self._native_id(row['id']): row for row in self._owned_rows(db)}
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

    def submit(self, data, products, read, lookup, *, stream=None, read_rates=None):
        payload = _turn_payload(data)
        fingerprint = sha256(payload.encode('utf8')).hexdigest()
        with closing(self._connect()) as db, ExitStack() as locks:
            if data.conversation_id:
                row = self._public_conversation(db, data.conversation_id)
                if row is None:
                    return _response('conversation_not_found', '会话不存在', 404)
            else:
                if self.profile:
                    return _response('conversation_unavailable', '原有 Hermes 会话需要会话 ID', 503)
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
            case_context = json.loads(row['case_context']) if self.profile and row['case_context'] else None
            if data.case_id is not None:
                try:
                    selection = self.case_selection(data)
                except CaseError as error:
                    return JSONResponse(status_code=error.status, content=error.payload)
                case_context = {field: selection[field] for field in ('case_id', 'revision')}
                product_id, conditions = selection['product_id'], selection['conditions']
            turn_id = uuid4().hex
            crawl_tasks = self.crawl_tasks
            if self.profile and self.crawl_access is not None:
                crawl_tasks = self.crawl_access.for_turn(self.principal, turn_id)
            tools = ConversationTools(products, read, lookup, product_id, conditions,
                                      read_rates=read_rates, crawl_tasks=crawl_tasks, documents=self.documents,
                                      case_context=case_context, company_materials=self.company_materials,
                                      principal=self.principal if self.profile else ManagementPrincipal())
            if data.product_id is not None:
                tools.select(data.product_id)
            receipt = dict(conversation_id=key, turn_id=turn_id, request_id=data.request_id,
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
                if tools.crawl_submissions:
                    receipt['crawl_tasks'] = tools.crawl_submissions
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


class ConversationTools:
    def __init__(self, products, read, lookup, product_id, conditions, *, read_rates=None, crawl_tasks=None,
                 documents=None, case_context=None, company_materials=None, principal=ManagementPrincipal()):
        self.business = InsuranceService(products, read, lookup, read_rates=read_rates, documents=documents)
        self.read_rates = read_rates
        self.crawl_tasks = crawl_tasks
        self.company_materials = company_materials
        self.principal = principal
        self.documents = documents
        self.crawl_submissions = []
        self.product_id, self.conditions = product_id, conditions
        self.case_context = case_context
        self.snapshot = None
        self.result = None
        self.benefit_result = None
        self.evidence = []
        self.candidates = []
        self.lock = Lock()

    def select(self, product_id):
        product = product_identity(self.business.get_product(product_id))
        if product_id != self.product_id:
            self.product_id = product_id
            self.conditions = Conditions().model_dump(mode='json')
            self.snapshot = self.result = None
            self.benefit_result = None
            self.case_context = None
            self.evidence = []
        self.candidates = []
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
        try:
            self.candidates = self.business.search_products(args.get('query'))
        except InvalidProductQuery as error:
            return {'error': str(error)}
        return self.candidates

    def _snapshot(self):
        if self.snapshot is None:
            self.snapshot = self.business.read_snapshot(self.product_id)
        return self.snapshot

    def _evidence(self, args):
        if self.product_id is None:
            return {'error': '请先确定产品版本'}
        response = self.business.read_insurance_evidence(
            self.product_id, args.get('formula_id'), snapshot=self._snapshot())
        if response not in self.evidence:
            self.evidence.append(response)
        return response

    def _submit_crawl_task(self, args):
        if not getattr(self.crawl_tasks, 'can_submit', True):
            return {'code': 'crawl_write_forbidden', 'error': '当前客户端无权发起采集任务'}
        product_ids = args.get('product_ids', [self.product_id] if self.product_id is not None else [])
        if not isinstance(product_ids, list) or not product_ids or any(
                type(product_id) is not int or product_id <= 0 for product_id in product_ids):
            return {'code': 'invalid_products', 'error': '请先选择要采集的产品版本，或提供非空产品 ID 列表。'}
        product_ids = sorted(set(product_ids))
        for index, submission in enumerate(self.crawl_submissions):
            if submission['product_ids'] == product_ids:
                if (submission.get('code') != 'submission_unconfirmed'
                        or getattr(self.crawl_tasks, 'can_retry_unconfirmed', False) is not True):
                    return submission
                company_id = submission['company_id']
                break
        else:
            index = len(self.crawl_submissions)
            try:
                companies = {self.business.get_product(product_id).get('companyId') for product_id in product_ids}
            except ProductNotFoundError:
                return {'code': 'product_not_found', 'error': '采集范围包含不存在的产品。'}
            if len(companies) != 1 or None in companies:
                return {'code': 'invalid_company_scope', 'error': '请选择属于同一家保司且已有关联的产品版本。'}
            company_id = next(iter(companies))
        response = self.crawl_tasks.submit(company_id, product_ids)
        if 'task_id' in response or response.get('code') == 'submission_unconfirmed':
            response = {**response, 'company_id': company_id, 'product_ids': product_ids}
            self.crawl_submissions[index:index + 1] = [response]
        return response

    def _get_crawl_task(self, args):
        task_id = args.get('task_id')
        if type(task_id) is not int or task_id <= 0:
            return {'code': 'invalid_task_id', 'error': '请输入有效的采集任务 ID。'}
        return self.crawl_tasks.get(task_id)

    def _find_companies(self, args):
        try:
            query = CompanyLookupQuery.model_validate(args)
        except ValidationError:
            return {'code': 'validation_error', 'error': '请提供有效的公司名称、外部编码或时点。'}
        try:
            return asyncio.run(self.company_materials.find_companies(query))
        except CompanyProfileUnavailable as error:
            return {'code': error.code, 'error': error.message}

    def _company_materials(self, args):
        try:
            request = CompanyMaterialsAgentInput.model_validate(args)
        except ValidationError:
            return {'code': 'validation_error', 'error': '请提供有效的法人 ID 和资料范围。'}
        try:
            result = asyncio.run(self.company_materials.read(request.company_id, request.query, principal=self.principal))
        except (CompanyNotFoundError, ProductNotFoundError, TaskNotFoundError):
            return {'code': 'not_found', 'error': '所选法人、产品或补采回执不存在。'}
        except DividendHistoryUnavailable:
            return {'code': 'dividend_history_unavailable', 'error': '历史红利快照服务未就绪。'}
        self.evidence.extend(citation for citation in result['citations'] if citation not in self.evidence)
        return company_materials_agent_result(request, result)

    def _diagnose_materials(self, args):
        if self.product_id is None:
            return {'code': 'product_required', 'error': '请先选择要核查的产品版本。'}
        try:
            return self.business.diagnose_product_materials(self.product_id)
        except ProductNotFoundError:
            return {'code': 'product_not_found', 'error': '当前产品不存在。'}

    def _read_document(self, args):
        if self.product_id is None:
            return {'code': 'product_required', 'error': '请先选择要查阅的产品版本。'}
        try:
            request = ProductDocumentRead.model_validate(args)
        except ValidationError:
            return {'code': 'invalid_document_request', 'error': '请提供有效的文档 ID、物理页码或章节。'}
        try:
            result = asyncio.run(self.business.read_product_document(self.product_id, request))
        except ProductNotFoundError:
            return {'code': 'product_not_found', 'error': '当前产品不存在。'}
        pages = sorted({chunk['page_number'] for chunk in result.get('chunks', [])})
        if pages:
            citation = {'kind': 'product_document', 'product_id': self.product_id, 'document_id': request.document_id,
                        'document_version_id': result['document_version_id'], 'source_sha256': result['source_sha256'],
                        'layout_sha256': result['layout_sha256'],
                        'version_status': result['document']['version_status'], 'pages': pages,
                        'file_url': result['document']['file_url'], 'snapshot_id': result['document']['snapshot_id']}
            if citation not in self.evidence:
                self.evidence.append(citation)
        return result

    def _calculate(self, model, calculate, args):
        if self.product_id is None:
            return {'error': '请先确定产品版本'}
        base, data = calculation_inputs(model, self.conditions, args)
        if model is RateConditions and self.read_rates and self.snapshot is None:
            snapshot = self.business.read_snapshot(self.product_id, rates_only=True)
        else:
            snapshot = self._snapshot()
        result, output = self.business.calculate(self.product_id, calculate, data, snapshot=snapshot)
        self.conditions = {**Conditions().model_dump(mode='json'), **base, **result['conditions']}
        full = self.result and self.result.get('display') == 'full'
        if (result['display'] == 'full' or not full or
                any(self.conditions[key] != self.result['conditions'][key] for key in (
                    'age', 'sex', 'payment_years', 'annual_premium', 'basic_amount', 'table_key'))):
            self.result = result
        return output

    def _benefit_requirements(self, args):
        if self.product_id is None:
            return {'error': '请先确定产品版本'}
        try:
            selection = BenefitSelection.model_validate(args)
        except ValidationError:
            return {'error': '请提供有效的责任组列表'}
        result = self.business.benefit_requirements(self.product_id, self._snapshot(), selection.group_keys or None)
        return BenefitRequirements.model_validate(result).model_dump(mode='json')

    def _calculate_benefits(self, args):
        if self.product_id is None:
            return {'error': '请先确定产品版本'}
        try:
            request = BenefitInput.model_validate(args)
        except ValidationError as error:
            return {'error': '给付试算输入无效', 'issues': [
                {'field': issue['loc'], 'message': issue['msg']} for issue in error.errors()
            ]}
        result = self.business.calculate_benefits(self.product_id, self._snapshot(), request)
        self.benefit_result = BenefitResult.model_validate(result).model_dump(mode='json')
        return self.benefit_result

    def instructions(self):
        state = _json(dict(product_id=self.product_id, conditions=self.conditions, **(self.case_context or {})))
        crawl = ''
        if self.crawl_tasks is not None:
            crawl = '用户询问进度时查询原任务号。'
            if getattr(self.crawl_tasks, 'can_submit', True):
                crawl += ('用户明确要求采集官网资料时，先确认产品版本，再提交采集任务。'
                          '提交后向用户说明任务号和当前状态。未确认入队时保留当前回执并说明状态。')
        return (
            '你是保险产品助手，当前业务状态为 ' + state + '。'
            '沿用已选产品。用户指定其他产品或当前产品不明时查询目录；'
            '同名或版本有歧义时列出候选请用户选择，唯一命中时直接选定。'
            '换产品后确认条件，旧产品的条件和证据不能沿用。按依赖顺序逐次调用工具。'
            '试算只采用用户确认的条件，缺少当前答案必需的条件时再补问。'
            '界面展示完整演示表，正文可以解释相关假设和用户关心的结果。'
            '用户明确询问依据时，引用相关的已核验记录。'
            '用户询问资料是否齐全或缺失原因时，核对协会披露、官网最新结果及当前与历史原件。'
            '查阅条款正文时先核对正式原件版本，再按章节或 PDF 物理页取证；引用文档号和页码。解析不完整时保留缺口。'
            '用户询问合同给付演示或实际合同给付核算时，先发现当前产品的责任组及事实要求，再用给付工具计算。'
            '给付试算默认采用正常情景。用户强调严谨或真实核算时仍采用正常情景，并列明实际采用的假设和待核事实。'
            '仅在用户明确要求按已核事实计算、不用假设或选择严格模式时传 mode=strict。'
            '事实只填用户明确提供或已核验的值，保留明确未知为 null，省略未给的事实。'
            '事件、时点、关键金额和估值证据须有依据。说明给付分支、金额或缺项、条款来源及此次试算的口径。'
            + CALCULATION_REPLY + crawl
            + ('先用 find_insurance_companies 按法人名称、别名或外部编码定位保司。保留多法人候选和证据时点。'
               '查询保司资料时用 get_insurance_company_materials，按类别、产品、期间或回执限定范围。'
               '查询单季偿付时指定 categories=["solvency"] 和 report_period，并引用该期现行报告及对应物理页。'
               '按官网披露的产品全名查历史红利时，传 query.official_product_name。官网系列名传 series_name，本地版本传 product_id。'
               '按官网产品名读取时核对 official_product_match 和快照，报告候选、来源及本地待核归属。'
               '名称未匹配、同名待消歧和所选范围暂无留存结果分别说明。'
               '披露机构按工具返回的 company.name 和原件写明，产品归属按官网候选及本地核验状态分别陈述。'
               '按实际查到的年度和累计区间回答。缺值或不适用不能用于推断开售年份、首个派发年度或整个累计区间实际计入的年度。'
               '同时查年度和累计红利时，省略 report_year 或使用 view=dossier 单列累计披露窗口。'
               '查主档、股东、机构沿革、季报或年度红利统计时，传 query.view=dossier。按机构键查询时传 institution_key。'
               '用 as_of 指定主档时点、start_period 和 end_period 指定季度区间、start_year 和 end_year 指定红利年度。'
               '引用对应快照、报告版次或文档号及原件链接，待核归属和覆盖缺口按回执说明。'
               if self.company_materials is not None else '')
        )

    def definitions(self):
        def serial(handler):
            def invoke(*args):
                with self.lock:
                    return handler(*args)
            return invoke

        def tool(name, description, handler, key=None, field=None, *, required=True):
            return dict(schema=dict(name=name, description=description, parameters=dict(
                type='object', properties={key: field} if key else {},
                required=[key] if key and required else [])), handler=serial(handler))

        tools = [
            tool('search_insurance_products', '按名称搜索并区分产品版本。', self._search, 'query', {'type': 'string'}),
            tool('select_insurance_product', '选择用户明确确认的产品版本，切换会清除旧条件。', self._select,
                 'product_id', {'type': 'integer'}),
            tool('read_insurance_evidence', '读取当前产品已核验的公式原件引用，可指定公式 ID。', self._evidence,
                 'formula_id', {'type': 'integer'}, required=False),
            tool('diagnose_product_materials', '查询当前产品的协会备案、逐类披露、官网查证结果及现行与历史原件。',
                 self._diagnose_materials),
            dict(schema=dict(
                name='get_insurance_benefit_requirements',
                description='读取当前产品的已核验给付责任、分支事实、可用假设及估值证据要求。',
                parameters=BenefitSelection.model_json_schema(),
            ), handler=serial(self._benefit_requirements)),
            dict(schema=dict(
                name='calculate_insurance_benefits',
                description='计算当前产品指定责任组的合同给付。省略模式使用正常情景。仅按用户明确要求使用 strict。',
                parameters=BenefitInput.model_json_schema(),
            ), handler=serial(self._calculate_benefits)),
            *calculation_definitions(serial(self._calculate)),
        ]
        if self.crawl_tasks is not None:
            tools.extend((
                tool('submit_company_document_task', '为用户明确要求的产品异步采集官网资料。省略产品列表时使用已选产品版本。',
                     self._submit_crawl_task, 'product_ids', {'type': 'array', 'minItems': 1,
                                                             'items': {'type': 'integer', 'minimum': 1}}, required=False),
                tool('get_crawl_task', '查询现有采集任务的状态、处理数量及失败原因。', self._get_crawl_task,
                     'task_id', {'type': 'integer', 'minimum': 1}),
            ))
        if self.company_materials is not None:
            tools.extend((
                dict(schema=dict(
                    name='find_insurance_companies',
                    description='按名称、别名、曾用名或外部编码查法人候选及证据。编码使用字符串并保留前导零。',
                    parameters=CompanyLookupQuery.model_json_schema(),
                ), handler=serial(self._find_companies)),
                dict(schema=dict(
                    name='get_insurance_company_materials',
                    description='按法人查留存资料。红利官网产品全名传 query.official_product_name，系列名传 series_name。'
                    '按法人查留存资料。单季偿付用 report_period。可用 detail 和 offset 续查大档案中的偿付或覆盖。',
                    parameters=CompanyMaterialsAgentInput.model_json_schema(),
                ), handler=serial(self._company_materials)),
            ))
        if self.documents is not None:
            tools.append(dict(schema=dict(
                name='read_product_document',
                description='读取当前产品的正式条款或说明书。只给文档 ID 时列章节，可按章节名称、编号或物理页码读取原文。用 next_offset 续取。',
                parameters=ProductDocumentRead.model_json_schema(),
            ), handler=serial(self._read_document)))
        return tools

    def receipt(self):
        result = self.result or {}
        evidence = self.evidence + [result[key] for key in ('source', 'rate_source') if result.get(key)]
        events = {event['formula_id']: {key: event[key] for key in (
            'formula_id', 'document_id', 'title', 'pages', 'definition_sha256', 'evidence_sha256')}
            for row in result.get('rows', []) for event in row.get('events', [])}
        receipt = dict(product_id=self.product_id, conditions=self.conditions, candidates=self.candidates,
                       result=self.result, evidence=evidence + list(events.values()),
                       missing=result.get('missing', []), gaps=result.get('gaps', []))
        if self.benefit_result is not None:
            receipt['benefit_result'] = self.benefit_result
        if self.crawl_submissions:
            receipt['crawl_tasks'] = self.crawl_submissions
        if self.case_context:
            receipt.update(self.case_context)
        return receipt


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


def conversation_router(service, products, reader, lookup, rate_reader=None, tenant_conversations=None):
    router = APIRouter(prefix='/api/insurance')

    def resolve(request):
        principal = request.state.principal
        if isinstance(principal, TenantPrincipal):
            return tenant_conversations(principal) if tenant_conversations is not None else None
        return service

    @router.get('/conversations')
    def list_conversations(request: Request, limit: int = Query(default=50, ge=1, le=200),
                           offset: int = Query(default=0, ge=0)):
        selected = resolve(request)
        if selected is None:
            return _response('conversation_unavailable', '保险对话服务未配置', 503)
        return selected.list(limit, offset)

    @router.get('/conversations/{conversation_id}')
    def read_conversation(conversation_id: _ID, request: Request):
        selected = resolve(request)
        if selected is None:
            return _response('conversation_unavailable', '保险对话服务未配置', 503)
        return selected.history(conversation_id)

    @router.get('/conversations/{conversation_id}/turns/{turn_id}/events')
    def subscribe_turn(conversation_id: _ID, turn_id: _ID, request: Request):
        selected = resolve(request)
        if selected is None or not hasattr(selected, 'events'):
            return _response('conversation_unavailable', '保险对话服务未配置', 503)
        cursor = request.headers.get('last-event-id')
        if cursor is not None and (not cursor.isascii() or not cursor.isdecimal() or len(cursor) > 18):
            return _response('validation_error', '事件序号无效', 400)
        return selected.events(conversation_id, turn_id, int(cursor) if cursor is not None else None)

    @router.post('/conversations/{conversation_id}/turns/{turn_id}/cancel')
    def cancel_turn(conversation_id: _ID, turn_id: _ID, request: Request):
        selected = resolve(request)
        if selected is None or not hasattr(selected, 'cancel'):
            return _response('conversation_unavailable', '保险对话服务未配置', 503)
        return selected.cancel(conversation_id, turn_id)

    @router.post('/chat')
    async def submit_turn(data: TurnInput, request: Request):
        selected = resolve(request)
        if selected is None:
            return _response('conversation_unavailable', '保险对话服务未配置', 503)
        loop = asyncio.get_running_loop()

        def read(product_id):
            return asyncio.run_coroutine_threadsafe(reader(product_id), loop).result()

        def read_rates(product_id):
            return asyncio.run_coroutine_threadsafe(rate_reader(product_id), loop).result()

        tools = {'read_rates': read_rates} if rate_reader is not None else {}
        if 'text/event-stream' in request.headers.get('accept', ''):
            if data.conversation_id and not await asyncio.to_thread(selected.owns, data.conversation_id):
                return _response('conversation_not_found', '会话不存在', 404)
            stream = TurnStream(loop)
            def invoke(**options):
                return selected.submit(data, products, read, lookup, **tools, **options)
            return StreamingResponse(stream.frames(invoke), media_type='text/event-stream',
                                     headers={'Cache-Control': 'no-cache'})

        return await asyncio.to_thread(selected.submit, data, products, read, lookup, **tools)

    return router
