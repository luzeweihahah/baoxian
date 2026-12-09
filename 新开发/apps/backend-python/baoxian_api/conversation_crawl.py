"""The insurance conversation's client for the existing crawl task HTTP interface."""

import asyncio
from typing import Annotated
from collections import Counter
from hashlib import sha256
import json

import httpx
from fastapi import APIRouter, Path, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from .identity import TenantPrincipal
from .products import ProductNotFoundError
from .tasks import CompanySubmission, QueueUnavailableError, TaskNotFoundError, TaskSubmissionConflictError


class ConversationCrawlTasks:
    def __init__(self, origin, token, *, transport=None):
        self.origin = origin
        self.token = token
        self.transport = transport

    @classmethod
    def from_env(cls, env):
        if env.get('INSURANCE_CRAWL_ENABLED') != '1':
            return None
        token = env.get('INTERNAL_API_TOKEN', '').strip()
        if not token:
            return None
        host = '[::1]' if env.get('API_HOST', '').strip() == '::1' else '127.0.0.1'
        port = int(env.get('API_PORT', '').strip() or '3001')
        return cls(f'http://{host}:{port}', token)

    def submit(self, company_id, product_ids):
        return self._call('POST', '/api/crawl-tasks', json={
            'type': 'company_documents', 'companyId': company_id, 'productIds': product_ids,
        })

    def get(self, task_id):
        return self._call('GET', f'/api/crawl-tasks/{task_id}')

    def _call(self, method, path, **kwargs):
        try:
            with httpx.Client(base_url=self.origin, headers={'Authorization': f'Bearer {self.token}'},
                              timeout=httpx.Timeout(10.0, connect=3.0), trust_env=False,
                              follow_redirects=False, transport=self.transport) as client:
                response = client.request(method, path, **kwargs)
        except httpx.RequestError:
            return self._unconfirmed(method)

        try:
            payload = response.json()
        except ValueError:
            return self._unconfirmed(method)
        if not isinstance(payload, dict):
            return self._unconfirmed(method)
        if not response.is_success:
            if method == 'POST' and response.status_code >= 500:
                return self._unconfirmed(method)
            return {'code': payload.get('code', 'task_request_failed'),
                    'error': payload.get('message', '采集任务接口请求失败'), 'http_status': response.status_code}
        if type(payload.get('id')) is not int or payload['id'] <= 0 or not isinstance(payload.get('status'), str):
            return self._unconfirmed(method)
        units = payload.get('units', [])
        if not isinstance(units, list) or not all(isinstance(item, dict) and isinstance(item.get('state'), str)
                                                 for item in units):
            return self._unconfirmed(method)
        return _summary(payload)

    @staticmethod
    def _unconfirmed(method):
        if method == 'POST':
            return {'code': 'submission_unconfirmed', 'error': '未能确认任务是否已创建。请先在采集任务页核对，避免重复提交。'}
        return {'code': 'task_unavailable', 'error': '暂时无法读取采集任务。'}


def _summary(payload):
    units = payload.get('units', [])
    failed = [item for item in units if item['state'] == 'failed']
    summary = {
        'task_id': payload['id'], 'status': payload['status'], 'type': payload.get('type'),
        'read_count': payload.get('readCount'), 'unit_counts': dict(Counter(item['state'] for item in units)),
        'failed_units': [{'unit_key': item.get('unitKey'), 'reason': item.get('lastError')} for item in failed[:10]],
    }
    if payload.get('error'):
        summary['reason'] = payload['error']
    return summary


def _company_receipt(task):
    scope = task['scope']
    return {
        **_summary(task),
        'company_id': scope['company']['id'],
        'product_ids': sorted(item['id'] for item in scope['products']),
    }


class CrawlError(Exception):
    def __init__(self, status, code, message):
        self.status = status
        self.payload = {'code': code, 'message': message}
        super().__init__(message)


def _key(*values):
    return sha256(json.dumps(values, ensure_ascii=False, separators=(',', ':')).encode('utf8')).hexdigest()


def _owner_key(principal):
    return _key(principal.tenant_id, principal.principal_id)


class TenantCrawlAccess:
    def __init__(self, tasks, companies, products, writers, *, credentials=None):
        self.tasks, self.companies, self.products = tasks, companies, products
        self.writers = writers
        self.credentials = credentials

    @classmethod
    def from_env(cls, env, tasks, companies, products, *, credentials=None):
        if env.get('INSURANCE_CRAWL_ENABLED') != '1':
            return None
        writers = json.loads(env.get('INSURANCE_CRAWL_WRITERS', '{}'))
        if (not isinstance(writers, dict)
                or any(not isinstance(clients, list)
                       or any(not isinstance(client, str) or not client for client in clients)
                       for clients in writers.values())):
            raise ValueError('INSURANCE_CRAWL_WRITERS requires a JSON object mapping tenant IDs to client ID lists')
        return cls(tasks, companies, products, {tenant: frozenset(clients) for tenant, clients in writers.items()},
                   credentials=credentials)

    def _active(self, principal):
        return isinstance(principal, TenantPrincipal) and (
            self.credentials is None or self.credentials.is_active(principal)
        )

    def can_submit(self, principal):
        return self._active(principal) and principal.client_id in self.writers.get(principal.tenant_id, ())

    async def submit(self, principal, product_ids, request_id, *, company_id=None):
        if not await asyncio.to_thread(self.can_submit, principal):
            raise CrawlError(403, 'crawl_write_forbidden', '当前客户端无权发起采集任务')
        product_ids = sorted(set(product_ids))
        submission = CompanySubmission(
            _owner_key(principal),
            _key(principal.tenant_id, principal.principal_id, principal.client_id, 'company_documents', request_id),
            _key(product_ids),
        )
        try:
            previous = await self.tasks.replay_company_submission(submission)
            if previous is not None:
                return _company_receipt(previous)
            if company_id is None:
                company_id = await asyncio.to_thread(self._company_id, product_ids)
            companies = await asyncio.to_thread(self.companies.list)
            company = next((row for row in companies if row['id'] == company_id), None)
            if company is None or not company.get('officialSiteUrl'):
                raise CrawlError(400, 'company_site_missing', '公司未配置官网')
            products = await asyncio.to_thread(self.products.list, company_id=company_id)
            selected = [row for row in products if row['id'] in product_ids]
            if len(selected) != len(product_ids):
                raise CrawlError(400, 'invalid_company_scope', '请选择属于同一家保司且已有关联的产品版本')
            task = await self.tasks.create_company_task(company, selected, submission=submission)
            return _company_receipt(task)
        except TaskSubmissionConflictError as error:
            raise CrawlError(409, 'request_conflict', '此请求号已用于不同的采集范围') from error
        except QueueUnavailableError as error:
            raise CrawlError(503, 'submission_unconfirmed', '未能确认任务已入队，可使用原请求号重试') from error

    def _company_id(self, product_ids):
        try:
            companies = {self.products.get(product_id).get('companyId') for product_id in product_ids}
        except ProductNotFoundError as error:
            raise CrawlError(404, 'product_not_found', '采集范围包含不存在的产品') from error
        if len(companies) != 1 or None in companies:
            raise CrawlError(400, 'invalid_company_scope', '请选择属于同一家保司且已有关联的产品版本')
        return next(iter(companies))

    def read(self, principal, task_id):
        if not self._active(principal):
            raise CrawlError(403, 'crawl_forbidden', '此入口需要有效的租户客户端凭证')
        try:
            return _company_receipt(self.tasks.get(task_id, owner_key=_owner_key(principal)))
        except TaskNotFoundError as error:
            raise CrawlError(404, 'task_not_found', '采集任务不存在') from error

    def for_turn(self, principal, turn_id):
        return TurnCrawlTasks(self, principal, turn_id)


class TurnCrawlTasks:
    can_retry_unconfirmed = True

    def __init__(self, access, principal, turn_id):
        self.access, self.principal, self.turn_id = access, principal, turn_id
        self.can_submit = access.can_submit(principal)

    def submit(self, company_id, product_ids):
        try:
            request_id = _key(self.turn_id, product_ids)
            return asyncio.run(self.access.submit(self.principal, product_ids, request_id, company_id=company_id))
        except CrawlError as error:
            return {'code': error.payload['code'], 'error': error.payload['message']}

    def get(self, task_id):
        try:
            return self.access.read(self.principal, task_id)
        except CrawlError as error:
            return {'code': error.payload['code'], 'error': error.payload['message']}


class CrawlInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    product_ids: list[Annotated[int, Field(strict=True, gt=0)]] = Field(min_length=1)
    request_id: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)]


def crawl_router(access):
    router = APIRouter(prefix='/api/insurance/crawl-tasks')

    @router.post('', status_code=202)
    async def submit(data: CrawlInput, request: Request):
        try:
            return await access.submit(request.state.principal, data.product_ids, data.request_id)
        except CrawlError as error:
            return JSONResponse(status_code=error.status, content=error.payload)

    @router.get('/{task_id}')
    def read(task_id: Annotated[int, Path(gt=0)], request: Request):
        try:
            return access.read(request.state.principal, task_id)
        except CrawlError as error:
            return JSONResponse(status_code=error.status, content=error.payload)

    return router
