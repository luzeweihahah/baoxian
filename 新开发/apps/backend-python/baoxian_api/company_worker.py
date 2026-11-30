import asyncio
import json
from urllib.parse import urlsplit

from .aia_adapter import AiaAdapter
from .aia_identity import catalog_product, expand_catalog_products, project_catalog_candidate
from .company_registry import CompanyRegistry, domain_matches
from .companies import MySQLCompanyService
from .products import MATERIAL_LABELS, list_company_catalog_products
from .tasks import MySQLTaskService, TaskNotFoundError


class CompanyTaskCancelled(Exception):
    pass


ATTRIBUTION_REASONS = {
    'incomplete_catalog': '官网目录未查全，资料归属待确认',
    'association_filing_conflict': '协会备案证据存在冲突',
    'filing_evidence_incomplete': '协会或官网备案证据不完整',
    'filing_conflict': '协会与官网备案号不一致',
    'multiple_filing_matches': '有多个候选匹配同一备案号',
}


class CompanyDocumentProcessor(MySQLCompanyService):
    def __init__(self, crawl_database_url, adapter, ingestion, review, rate_limiter=None):
        super().__init__(crawl_database_url)
        self.tasks = MySQLTaskService(crawl_database_url)
        self.adapter = adapter
        self.ingestion = ingestion
        self.review = review
        self.rate_limiter = rate_limiter

    def _execute(self, sql, args):
        with self._connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute(sql, args)
                return cursor.rowcount

    async def _check_cancelled(self, task_id):
        try:
            task = await asyncio.to_thread(self.tasks.get, task_id)
        except TaskNotFoundError:
            raise CompanyTaskCancelled() from None
        if task['status'] == 'cancelled':
            raise CompanyTaskCancelled()
        return task

    async def validate_acquisition_scope(self, company_id, product_ids, *, task_id):
        """Return the bound task after validation, or None for an independent call."""
        if task_id is None:
            return None
        task = await self._check_cancelled(task_id)
        if task['type'] != 'company_documents':
            raise ValueError('acquisition_requires_company_documents_task')
        scope = task['scope']
        if (scope.get('company') or {}).get('id') != company_id:
            raise ValueError('acquisition_company_outside_task_scope')
        if not {product['id'] for product in scope.get('products', [])}.issuperset(product_ids):
            raise ValueError('acquisition_products_outside_task_scope')
        return task

    async def _await_with_cancellation(self, task_id, operation):
        if task_id is None:
            return await operation
        running = asyncio.create_task(operation)
        try:
            while not running.done():
                await asyncio.wait({running}, timeout=.5)
                await self._check_cancelled(task_id)
            return await running
        finally:
            if not running.done():
                running.cancel()
                await asyncio.gather(running, return_exceptions=True)

    async def acquire_candidate(self, company_id, candidate, *, task_id, config=None):
        """Persist one discovered candidate and its evidence, leaving task aggregation to the caller."""
        if candidate.get('matchStatus') == 'provisional':
            raise ValueError('candidate_identity_has_not_been_resolved')
        ids = candidate['productIds']
        task = await self.validate_acquisition_scope(company_id, ids, task_id=task_id)
        if config is None and task is not None:
            config = task.get('config')
        config = config or {}
        if self.rate_limiter is not None:
            await self._await_with_cancellation(
                task_id, self.rate_limiter.wait(urlsplit(candidate['downloadUrl']).netloc, config.get('domainIntervalMs', 0)),
            )

        ambiguous = candidate.get('matchStatus') == 'ambiguous'
        match_reason = (candidate.get('matchEvidence') or {}).get('reason')
        attribution_reason = ATTRIBUTION_REASONS.get(match_reason, '官网候选资料归属待确认')
        if ambiguous and candidate.get('shared'):
            candidate = {**candidate, 'shared': False}
        product_id = ids[0] if len(ids) == 1 and not ambiguous else None
        shared = candidate.get('shared') is True and len(ids) > 1
        result = await self._await_with_cancellation(
            task_id,
            self.ingestion.ingest_candidate(
                company_id, candidate, product_id=product_id, task_id=task_id,
                retry_attempts=config.get('retryAttempts', 1),
                request_timeout_ms=config.get('requestTimeoutMs', 30000),
            ),
        )
        if result['status'] == 'failed':
            if result['reason'] == 'identity_changed':
                evidence = {**candidate['matchEvidence'], 'reason': 'identity_changed',
                            'expectedSha256': candidate['expectedSha256'], 'actualSha256': result['actualSha256']}
                candidate = {**candidate, 'matchStatus': 'ambiguous', 'matchEvidence': evidence}
                for affected_id in ids:
                    await self.ingestion.mark_attribution_pending(affected_id, candidate['type'], task_id, result['message'])
                item = await asyncio.to_thread(self.review.record_document_attribution, task_id, candidate)
                return {**result, 'attributionStatus': 'pending', 'reviewItemId': item['id'], 'matchEvidence': evidence}
            if ambiguous and candidate.get('matchEvidence') and result['reason'] != 'cancelled':
                item = await asyncio.to_thread(self.review.record_document_attribution, task_id, candidate)
                result = {**result, 'attributionStatus': 'pending', 'reviewItemId': item['id']}
                for affected_id in ids:
                    await self.ingestion.mark_attribution_pending(
                        affected_id, candidate['type'], task_id, f"{attribution_reason}。候选附件下载失败：{result['message']}",
                    )
            elif product_id is None and result['reason'] != 'cancelled':
                for affected_id in ids:
                    await self.ingestion.mark_download_failed(
                        affected_id, candidate['type'], task_id, f"{result['reason']}: {result['message']}",
                    )
            return result

        version = 'historical' if candidate.get('versionStatus') == 'historical' else 'current'
        if shared:
            for shared_id in ids:
                linked_version = await self.ingestion.link_to_product(
                    shared_id, result['documentId'], result['sourceId'], candidate, task_id=task_id,
                )
                if shared_id == ids[0]:
                    version = linked_version
        if product_id is not None or shared:
            return {**result, 'attributionStatus': 'linked', 'linkedProductIds': ids,
                    'versionStatus': result.get('versionStatus') or version}

        for pending_id in ids:
            await self.ingestion.mark_attribution_pending(pending_id, candidate['type'], task_id, attribution_reason)
        item = await asyncio.to_thread(
            self.review.record_document_attribution, task_id, candidate, result['documentId'], result['sourceId'],
        )
        return {
            **result, 'attributionStatus': 'pending', 'reviewItemId': item['id'],
            'reviewSourceId': item['payload']['sourceId'], 'versionStatus': version,
        }

    async def _discover_documents(self, company, products):
        is_aia = isinstance(self.adapter, AiaAdapter)
        if isinstance(self.adapter, CompanyRegistry):
            host = urlsplit(company.get('officialSiteUrl') or '').hostname or ''
            is_aia = domain_matches(host, 'aia.com.cn')
        if not is_aia:
            return await self.adapter.discover_documents(company, products)

        catalog_products = await expand_catalog_products(
            [catalog_product(product) for product in products],
            lambda: list_company_catalog_products(self.ingestion.product, company['id']),
        )
        result = await self.adapter.discover_documents(company, catalog_products)
        writable_ids = {product['id'] for product in products}

        def writable(product_ids):
            return [product_id for product_id in product_ids if product_id in writable_ids]

        for field in ('searchedProductIds', 'notFoundProductIds', 'unsearchedProductIds'):
            result[field] = writable(result[field])
        for failure in result['pageFailures']:
            failure['productIds'] = writable(failure['productIds'])
            failure['queryScope']['productIds'] = failure['productIds']
        projected = [project_catalog_candidate(candidate, writable_ids) for candidate in result['candidates']]
        result['candidates'] = [candidate for candidate in projected if candidate['productIds']]
        return result

    async def process(self, task_id):
        task = await asyncio.to_thread(self.tasks.get, task_id)
        if task['status'] in ('completed', 'cancelled'):
            return
        company = task['scope'].get('company')
        products = task['scope'].get('products', [])
        if not company:
            raise ValueError('公司资料任务缺少公司范围')
        previous_statuses = {}
        async def restore_previous():
            for product_id, previous in previous_statuses.items():
                if previous is not None:
                    await self.ingestion.restore_product_integration(product_id, task_id, previous)

        try:
            for product in products:
                await self._check_cancelled(task_id)
                previous_statuses[product['id']] = await self.ingestion.begin_product_integration(product['id'], task_id)
            changed = await asyncio.to_thread(self._execute, "UPDATE crawl_task SET status='running',started_at=COALESCE(started_at,UTC_TIMESTAMP()),updated_at=UTC_TIMESTAMP() WHERE id=%s AND status NOT IN ('completed','cancelled')", (task_id,))
            if not changed:
                await restore_previous()
                return
            try:
                result = await self._await_with_cancellation(task_id, self._discover_documents(company, products))
            except CompanyTaskCancelled:
                raise
            except Exception as error:
                await self._check_cancelled(task_id)
                for product in products:
                    for kind in MATERIAL_LABELS:
                        await self.ingestion.mark_search_failed(product['id'], kind, task_id, str(error))
                raise
            failed_count = 0
            failed_ids, failed_errors, downloaded_ids, pending_ids = set(), {}, set(), set()
            unresolved_materials = set()
            unsearched_ids = set(result.get('unsearchedProductIds') or [])
            unsearched_products = [
                {'id': product['id'], 'name': product['name'], 'reason': '本轮未搜索该产品销售状态'}
                for product in products if product['id'] in unsearched_ids
            ]
            page_failures = result.get('pageFailures') or []
            searched_ids = set(result.get('searchedProductIds', [product['id'] for product in products if product['id'] not in unsearched_ids]))
            search_errors = {}
            for failure in page_failures:
                for product_id in failure.get('productIds', searched_ids):
                    search_errors.setdefault(product_id, f"{failure['url']}: {failure['message']}")
            for candidate in result['candidates']:
                ingested = await self.acquire_candidate(company['id'], candidate, task_id=task_id, config=task.get('config'))
                if ingested['status'] == 'failed' or ingested['attributionStatus'] == 'pending':
                    unresolved_materials.update((product_id, candidate['type']) for product_id in candidate['productIds'])
                if ingested['status'] == 'failed':
                    if ingested.get('attributionStatus') == 'pending':
                        pending_ids.update(candidate['productIds'])
                    failed_count += 1
                    for failed_id in candidate['productIds']:
                        failed_ids.add(failed_id)
                        failed_errors[failed_id] = f"{ingested['message']} · {candidate['downloadUrl']}"
                elif ingested['attributionStatus'] == 'pending':
                    pending_ids.update(candidate['productIds'])
                elif candidate.get('versionStatus') != 'historical':
                    # A successful download still counts for this task if a newer version is already current.
                    downloaded_ids.update(ingested['linkedProductIds'])
            await asyncio.to_thread(self._execute, "UPDATE crawl_task SET scope=JSON_SET(scope, '$.searchedPages', CAST(%s AS JSON), '$.searchedSalesStatuses', CAST(%s AS JSON), '$.searchedProductIds', CAST(%s AS JSON), '$.notFoundProductIds', CAST(%s AS JSON), '$.unsearchedProducts', CAST(%s AS JSON)),updated_at=UTC_TIMESTAMP() WHERE id=%s", (
                json.dumps(result['searchedPages'], ensure_ascii=False),
                json.dumps(result.get('searchedSalesStatuses') or [], ensure_ascii=False),
                json.dumps(result.get('searchedProductIds') or []),
                json.dumps(result.get('notFoundProductIds') or []),
                json.dumps(unsearched_products, ensure_ascii=False),
                task_id,
            ))
            for product in products:
                await self._check_cancelled(task_id)
                product_id = product['id']
                for kind in MATERIAL_LABELS:
                    if (product_id, kind) in unresolved_materials:
                        continue
                    if product_id in search_errors:
                        await self.ingestion.mark_search_failed(product_id, kind, task_id, search_errors[product_id])
                    elif product_id in searched_ids and product_id not in unsearched_ids:
                        await self.ingestion.mark_not_found(product_id, kind, task_id)
            await self._check_cancelled(task_id)
            await asyncio.to_thread(self._execute, "UPDATE crawl_task_unit SET state='completed',updated_at=UTC_TIMESTAMP() WHERE task_id=%s", (task_id,))
            failed_ids.update(search_errors)
            failed_errors.update(search_errors)
            for failed_id in failed_ids:
                await asyncio.to_thread(self._execute, "UPDATE crawl_task_unit SET state='failed',last_error=%s,updated_at=UTC_TIMESTAMP() WHERE task_id=%s AND unit_key=%s", (failed_errors.get(failed_id, '候选文件下载失败'), task_id, f"company:{company['id']}:product:{failed_id}"))
            final_status = 'partial_failed' if page_failures or unsearched_ids else 'completed' if failed_count == 0 else 'failed' if failed_count >= len(result['candidates']) else 'partial_failed'
            await asyncio.to_thread(self._execute, "UPDATE crawl_task SET status=%s,read_count=%s,unique_count=%s,finished_at=UTC_TIMESTAMP(),updated_at=UTC_TIMESTAMP() WHERE id=%s AND status<>'cancelled'", (final_status, len(result['candidates']), len(result['candidates']), task_id))
            final_task = await asyncio.to_thread(self.tasks.get, task_id)
            if final_task['status'] != final_status:
                return
            for product in products:
                product_id = product['id']
                if product_id in unsearched_ids and product_id not in search_errors:
                    previous = previous_statuses.get(product_id)
                    if previous is not None:
                        await self.ingestion.restore_product_integration(product_id, task_id, previous)
                    continue
                status = 'partial_failed' if product_id in search_errors else 'completed' if product_id in downloaded_ids else 'partial_failed' if product_id in pending_ids else 'failed' if product_id in failed_ids else 'not_found'
                reason = '部分官网页面读取失败' if product_id in search_errors else '存在归属待确认资料' if status == 'partial_failed' else '本轮已搜索范围未找到资料' if status == 'not_found' else None
                await self.ingestion.set_product_integration_status(product_id, status, task_id, reason)
        except CompanyTaskCancelled:
            await restore_previous()
            return
        except Exception as error:
            try:
                await self._check_cancelled(task_id)
            except CompanyTaskCancelled:
                await restore_previous()
                return
            for product in products:
                await self.ingestion.set_product_integration_status(product['id'], 'failed', task_id, str(error))
            await asyncio.to_thread(self._execute, "UPDATE crawl_task_unit SET state='failed',last_error=%s,updated_at=UTC_TIMESTAMP() WHERE task_id=%s", (str(error), task_id))
            await asyncio.to_thread(self._execute, "UPDATE crawl_task SET status='failed',finished_at=UTC_TIMESTAMP(),updated_at=UTC_TIMESTAMP() WHERE id=%s AND status<>'cancelled'", (task_id,))
            raise
