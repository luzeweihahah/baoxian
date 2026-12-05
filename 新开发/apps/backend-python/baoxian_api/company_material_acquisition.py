"""Submit bounded company material acquisition and read its retained evidence."""

import asyncio
from hashlib import sha256
import json

from .companies import CompanyNotFoundError
from .company_registry import official_host
from .identity import ManagementPrincipal, TenantPrincipal, tenant_owner_key
from .products import MATERIAL_LABELS
from .tasks import CompanySubmission, TaskNotFoundError, UPSTREAM_TASK


def _digest(value):
    return sha256(json.dumps(value, ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()


class CompanyMaterialAcquisition:
    def __init__(self, companies, products, tasks, documents):
        self.companies, self.products, self.tasks, self.documents = companies, products, tasks, documents

    async def submit(self, company_id, *, product_ids, categories, request_id, source='official_documents'):
        if type(company_id) is not int or company_id <= 0:
            raise ValueError('company_id must be a positive integer')
        product_ids = tuple(product_ids)
        if not product_ids or any(type(item) is not int or item <= 0 for item in product_ids):
            raise ValueError('select at least one product version by positive ID')
        categories = tuple(categories)
        if source != 'official_documents' or not categories or any(kind not in MATERIAL_LABELS for kind in categories):
            raise ValueError('select supported categories from the official document source')
        if not isinstance(request_id, str) or not request_id.strip():
            raise ValueError('request_id must be nonempty')
        product_ids, categories = sorted(set(product_ids)), sorted(set(categories))
        submission = CompanySubmission(
            owner_key=_digest('company_material_acquisition'),
            request_key=_digest(['company_material_acquisition', request_id]),
            fingerprint=_digest([company_id, source, categories, product_ids]),
        )
        existing = await self.tasks.replay_company_submission(submission)
        if existing is not None:
            return await self._receipt(existing)
        companies = await asyncio.to_thread(self.companies.list)
        company = next((item for item in companies if item['id'] == company_id), None)
        if company is None:
            raise CompanyNotFoundError(company_id)
        if not official_host(company):
            raise ValueError('company has no official website')
        owned = await asyncio.to_thread(self.products.list, company_id=company_id)
        by_id = {item['id']: item for item in owned}
        if any(item not in by_id for item in product_ids):
            raise ValueError('all selected product versions must belong to the requested company')
        task = await self.tasks.create_company_task(
            company, [by_id[item] for item in product_ids],
            submission=submission, acquisition={'source': source, 'categories': categories},
        )
        return await self._receipt(task)

    async def _task(self, task_id, principal):
        if isinstance(principal, TenantPrincipal):
            task = await asyncio.to_thread(self.tasks.get, task_id, owner_key=tenant_owner_key(principal))
        elif isinstance(principal, ManagementPrincipal):
            task = await asyncio.to_thread(self.tasks.get, task_id)
        else:
            raise TaskNotFoundError(task_id)
        if task['type'] not in {'company_documents', UPSTREAM_TASK} or not task['scope'].get('company'):
            raise TaskNotFoundError(task_id)
        return task

    async def _receipt(self, task):
        task_id = task['id']
        if task['type'] == UPSTREAM_TASK:
            sources = task['scope']['upstreamSources']
            observed, failures = [], []
            for unit in task['units']:
                item = sources[unit['unitKey']]
                reference = {key: item.get(key) for key in (
                    'category', 'source', 'source_scope', 'source_url', 'report_period', 'unit', 'fetched_at', 'sha256',
                )}
                result = task['scope']['upstreamResults'].get(unit['unitKey']) or {}
                if result.get('snapshot_ids'):
                    observed.extend(dict(reference, snapshot_id=snapshot_id) for snapshot_id in result['snapshot_ids'])
                if result.get('version_id') is not None:
                    observed.append(dict(reference, version_id=result['version_id']))
                observed.extend(result.get('versions', ()))
                if unit['state'] in {'failed', 'partial_failed'}:
                    failures.extend({**reference, **failure} for failure in
                                    (result.get('failures') or [{'reason': unit['lastError']}]))
            return {**task, 'taskId': task_id, 'sources': observed, 'failures': failures}
        sources, failures = await asyncio.gather(
            self.documents.list_task_material_sources(task_id),
            self.documents.list_failures(task_id=task_id, limit=None),
        )
        return {**task, 'taskId': task_id, 'sources': sources, 'failures': failures}

    async def read(self, task_id, *, company_id=None, product_id=None, principal=ManagementPrincipal()):
        task = await self._task(task_id, principal)
        scope = task['scope']
        if (company_id is not None and scope['company']['id'] != company_id
                or product_id is not None and not any(item['id'] == product_id for item in scope.get('products', ()))):
            raise TaskNotFoundError(task_id)
        return await self._receipt(task)

    async def retry_failed(self, task_id):
        await self._task(task_id, ManagementPrincipal())
        return await self._receipt(await self.tasks.retry_failed(task_id))

    async def read_original(self, task_id, source_id):
        await self._task(task_id, ManagementPrincipal())
        return await self.documents.get_task_material_original(task_id, source_id)
