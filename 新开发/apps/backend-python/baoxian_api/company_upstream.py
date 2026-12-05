"""Submit and publish source observations on the main company Worker."""

import asyncio
import json
import logging
from collections import defaultdict
from datetime import datetime, timezone
from hashlib import sha256
from typing import Literal

from minio.error import S3Error
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, HttpUrl, model_validator
from pymysql import ProgrammingError

from .companies import CompanyNotFoundError, MySQLCompanyService
from .dividend.acquisition import SOURCE_URLS, dividend_request
from .documents import DocumentNotFoundError, DocumentOriginalIntegrityError
from .products import company_owned_product_ids
from .tasks import upstream_fingerprint as fingerprint

CATEGORIES = frozenset({
    'legal_entity', 'shareholding', 'institution', 'institution_event',
    'solvency', 'securities_quarterly_report', 'dividend', 'product_catalog',
    'clause', 'prospectus', 'rate_table', 'cash_value_table',
})


class SourceCoverage(BaseModel):
    model_config = ConfigDict(extra='forbid')

    unit: str = Field(min_length=1)
    observed_count: int = Field(ge=0)
    declared_total: int | None = Field(default=None, ge=0)
    status: Literal['observed', 'partial', 'coverage_unknown']


class SourceObservation(BaseModel):
    model_config = ConfigDict(extra='forbid')

    category: str
    source: str = Field(min_length=1, max_length=128)
    source_scope: str = Field(min_length=1, max_length=500)
    record_key: str = Field(default='default', min_length=1, max_length=500)
    report_period: str | None = Field(default=None, max_length=64)
    fetched_at: AwareDatetime
    source_url: HttpUrl
    unit: str = Field(min_length=1, max_length=128)
    coverage: SourceCoverage | None = None
    facts: dict = Field(default_factory=dict)
    ownership: dict = Field(default_factory=dict)
    provenance: dict = Field(default_factory=dict)
    content_type: str | None = Field(default=None, max_length=128, pattern=r'^[a-zA-Z0-9.+_-]+/[a-zA-Z0-9.+_-]+$')
    body: bytes | None = Field(default=None, exclude=True)
    failure: str | None = Field(default=None, min_length=1)

    @model_validator(mode='after')
    def validate_observation(self):
        if self.category not in CATEGORIES:
            raise ValueError('unknown source observation category')
        if self.category in {'solvency', 'securities_quarterly_report', 'dividend'} and not self.report_period:
            raise ValueError('disclosures require a report period')
        if self.failure is None and (not self.body or not self.content_type):
            raise ValueError('a successful observation requires original bytes and content_type')
        if self.failure is not None and (self.body is not None or self.facts):
            raise ValueError('a failed observation cannot publish facts or an original')
        return self


def _object(digest):
    return f'company-upstream/sha256/{digest}'


def _identity(row):
    return fingerprint([row[key] for key in ('category', 'source', 'source_scope', 'report_period', 'record_key')])


def _content(row):
    return fingerprint([row[key] for key in ('sha256', 'facts', 'unit', 'ownership', 'coverage')])


class CompanyUpstream(MySQLCompanyService):
    def __init__(self, product_url, tasks, storage, *, dividends=None):
        super().__init__(product_url)
        self.tasks = tasks
        self.storage = storage
        self.dividends = dividends
        self.refresh = None

    async def _find_company(self, company_id):
        if type(company_id) is not int or company_id <= 0:
            raise ValueError('company_id must be a positive integer')
        companies = await asyncio.to_thread(self.list)
        company = next((row for row in companies if row['id'] == company_id), None)
        if company is None:
            raise CompanyNotFoundError(company_id)
        return company

    async def submit_dividend(self, company_id, *, request_id, names=None, selections=None):
        if not isinstance(request_id, str) or not request_id.strip():
            raise ValueError('request_id must be nonempty')
        company = await self._find_company(company_id)
        request = dividend_request(company, names=names, selections=selections)
        periods = {year for _, year in request.get('selections', [])}
        source_url = SOURCE_URLS[company['name']]
        item = dict(category='dividend', source='official_dividend_rates', source_scope=fingerprint(request),
                    source_url=source_url, report_period=str(next(iter(periods))) if len(periods) == 1 else None,
                    unit='disclosure_cell', fetched_at=None, sha256=None, dividend_request=request)
        key = fingerprint([item, request_id])
        return await self.tasks.create_company_upstream_task(company, {key: item})

    async def submit(self, company_id, observations):
        company = await self._find_company(company_id)
        prepared = {}
        for observation in observations:
            item = observation.model_dump(mode='json')
            item['fetched_at'] = observation.fetched_at.astimezone(timezone.utc).isoformat().replace('+00:00', 'Z')
            item['sha256'] = sha256(observation.body).hexdigest() if observation.body is not None else None
            item['size_bytes'] = len(observation.body) if observation.body is not None else None
            key = fingerprint([_identity(item), _content(item), item['source_url'], item['failure']])
            previous = prepared.get(key)
            if previous is None or item['fetched_at'] < previous[0]['fetched_at']:
                prepared[key] = (item, observation.body)
        if not prepared:
            raise ValueError('select at least one source observation')
        product_ids = set()
        for item, _ in prepared.values():
            claimed = item['ownership'].get('product_ids', [])
            if not isinstance(claimed, list) or any(type(key) is not int or key <= 0 for key in claimed):
                raise ValueError('ownership.product_ids must contain positive local product IDs')
            if item['ownership'].get('company_id', company_id) != company_id:
                raise ValueError('ownership.company_id must match the selected legal entity')
            product_ids.update(claimed)
        if product_ids != await asyncio.to_thread(company_owned_product_ids, self, company_id, product_ids):
            raise ValueError('all referenced product versions must belong to the selected legal entity')
        for item, body in prepared.values():
            if body is not None:
                await self.storage.put_if_absent(_object(item['sha256']), body, item['content_type'])
        return await self.tasks.create_company_upstream_task(
            company, {key: prepared[key][0] for key in sorted(prepared)},
        )

    def _publish(self, company_id, task_id, item):
        fetched_at = datetime.fromisoformat(item['fetched_at']).replace(tzinfo=None)
        with self._connect() as conn, conn.cursor() as cursor:
            cursor.execute(
                'INSERT INTO company_upstream_version '
                '(company_id,identity_sha256,content_sha256,fetched_at,task_id,observation) '
                'VALUES (%s,UNHEX(%s),UNHEX(%s),%s,%s,%s) ON DUPLICATE KEY UPDATE id=LAST_INSERT_ID(id)',
                (company_id, _identity(item), _content(item), fetched_at, task_id,
                 json.dumps(item, ensure_ascii=False, allow_nan=False)),
            )
            return cursor.lastrowid

    def versions(self, company_id):
        with self._connect() as conn, conn.cursor() as cursor:
            try:
                cursor.execute(
                    'SELECT * FROM company_upstream_version WHERE company_id=%s ORDER BY fetched_at,id',
                    (company_id,),
                )
            except ProgrammingError as error:
                if error.args[0] != 1146:
                    raise
                return []
            rows = cursor.fetchall()
        groups = defaultdict(list)
        for row in rows:
            groups[row['identity_sha256']].append(row)
        return [
            dict(json.loads(row['observation']), id=row['id'], task_id=row['task_id'],
                 company_id=company_id, previous_id=versions[index - 1]['id'] if index else None,
                 current=index == len(versions) - 1)
            for versions in groups.values()
            for index, row in enumerate(versions)
        ]

    async def _body(self, item, reference):
        try:
            stored = await self.storage.get(_object(item['sha256']))
        except S3Error as error:
            if error.code != 'NoSuchKey':
                raise
            raise DocumentOriginalIntegrityError(reference) from error
        body = stored['body']
        if len(body) != item['size_bytes'] or sha256(body).hexdigest() != item['sha256']:
            raise DocumentOriginalIntegrityError(reference)
        return {'body': body, 'contentType': item['content_type']}

    async def original(self, company_id, version_id):
        def find():
            with self._connect() as conn, conn.cursor() as cursor:
                try:
                    cursor.execute('SELECT observation FROM company_upstream_version WHERE company_id=%s AND id=%s',
                                   (company_id, version_id))
                except ProgrammingError as error:
                    if error.args[0] != 1146:
                        raise
                    return None
                return cursor.fetchone()

        row = await asyncio.to_thread(find)
        if row is None:
            raise DocumentNotFoundError(version_id)
        return await self._body(json.loads(row['observation']), version_id)

    async def process(self, task_id):
        task = await asyncio.to_thread(self.tasks.get, task_id)
        if task['status'] not in {'queued', 'running'}:
            return
        if not await asyncio.to_thread(self.tasks.start_company_upstream, task_id):
            return
        scope = task['scope']
        for unit in task['units']:
            if unit['state'] == 'completed':
                continue
            key = unit['unitKey']
            if not await asyncio.to_thread(self.tasks.start_company_upstream_unit, task_id, key):
                return
            item = scope['upstreamSources'][key]
            if 'live_refresh' in item:
                await self._process_refresh(task_id, key, scope['company']['id'], item)
                continue
            if 'dividend_request' in item:
                await self._process_dividend(task_id, key, scope['company']['id'], item)
                continue
            error = item['failure']
            result = None
            if error is None:
                try:
                    await self._body(item, key)
                    version_id = await asyncio.to_thread(self._publish, scope['company']['id'], task_id, item)
                    result = dict(version_id=version_id)
                except Exception as failure:
                    logging.getLogger(__name__).exception('公司资料来源读取或保存失败 task=%s source=%s', task_id, key)
                    error = type(failure).__name__
            await asyncio.to_thread(self.tasks.finish_company_upstream_unit, task_id, key, error, result=result)
        await asyncio.to_thread(self.tasks.finish_company_upstream, task_id)

    async def _process_refresh(self, task_id, key, company_id, item):
        versions = []
        snapshots = []

        async def publish(observation):
            row = observation.model_dump(mode='json')
            row['sha256'] = sha256(observation.body).hexdigest()
            row['size_bytes'] = len(observation.body)
            await self.storage.put_if_absent(_object(row['sha256']), observation.body, observation.content_type)
            await self._body(row, key)
            version_id = await asyncio.to_thread(self._publish, company_id, task_id, row)
            versions.append(dict(version_id=version_id, **{field: row[field] for field in
                            ('category', 'source', 'source_scope', 'source_url', 'report_period',
                             'unit', 'fetched_at', 'sha256')}))

        try:
            if self.refresh is None:
                raise ValueError('company_source_refresh_unavailable')
            company = await self._find_company(company_id)
            result = await self.refresh.process(company, item['live_refresh'], publish, item.get('refresh_retry', {}))
            failures = [{key: failure[key] for key in ('stage', 'productName', 'productCode', 'reportYear', 'reason',
                                                       'target', 'report_period', 'candidate', 'issues', 'catalog_key', 'cursor', 'source_url')
                         if key in failure} for failure in result['failures']]
            snapshots = [snapshot['id'] for snapshot in
                         [result.get('catalog'), result.get('years'), *result.get('snapshots', [])] if snapshot]
        except Exception as error:
            logging.getLogger(__name__).exception('公司资料增量更新失败 task=%s', task_id)
            failures = [{'reason': str(error) if isinstance(error, ValueError) else type(error).__name__}]
        state = ('partial_failed' if versions or snapshots else 'failed') if failures else 'completed'
        await asyncio.to_thread(self.tasks.finish_company_upstream_unit, task_id, key,
                                failures[0]['reason'][:255] if failures else None, state=state,
                                result={'versions': versions, 'snapshot_ids': snapshots, 'failures': failures})

    async def _process_dividend(self, task_id, key, company_id, item):
        try:
            result = await self.dividends.process(company_id, **item['dividend_request'])
        except Exception as error:
            logging.getLogger(__name__).exception('红利资料任务失败 task=%s', task_id)
            result = dict(status='failed', failures=[{'reason': type(error).__name__}])
        snapshots = [snapshot['id'] for snapshot in
                     [result.get('catalog'), result.get('years'), *result.get('snapshots', [])] if snapshot]
        failures = [{key: entry[key] for key in ('stage', 'productName', 'productCode', 'reportYear', 'reason')
                     if key in entry} for entry in result['failures']]
        state = 'partial_failed' if result['status'] == 'partial' else result['status']
        await asyncio.to_thread(self.tasks.finish_company_upstream_unit, task_id, key,
                                failures[0]['reason'] if failures else None,
                                state=state, result=dict(snapshot_ids=snapshots, failures=failures))
