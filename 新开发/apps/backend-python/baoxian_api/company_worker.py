import asyncio
import hashlib
import json
from collections import Counter
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from .companies import MySQLCompanyService
from .database_helpers import qualified_database
from .document_ingestion import ProductCompanyChangedError
from .document_status import has_newer_task, write_official_result
from .downloader import PDF_MAX_BYTES
from .material_archive import single_pdf_member
from .official_identity import (
    FORMAL_ATTACHMENT_TYPES, candidate_terms_checks, catalog_gap_marker, catalog_gap_proofs, expand_catalog_products,
    project_catalog_candidate, row_terms_proof,
)
from .product_catalog import ProductCatalog
from .products import MATERIAL_LABELS, company_owned_product_ids, list_company_catalog_products
from .tasks import MySQLTaskService, TaskNotFoundError


class CompanyTaskCancelled(Exception):
    pass


ATTRIBUTION_REASONS = {
    'incomplete_catalog': '官网目录未查全，资料归属待确认',
    'association_filing_conflict': '协会备案证据存在冲突',
    'association_company_conflict': '协会详情法人主体证据存在冲突',
    'filing_evidence_incomplete': '协会或官网备案证据不完整',
    'filing_conflict': '协会与官网备案号不一致',
    'multiple_filing_matches': '有多个候选匹配同一备案号',
}


def unconfirmed_identity_reasons(identities):
    reasons = {}
    for item in identities:
        reason = item['matchEvidence']['reason']
        reasons.setdefault(item['productId'], ATTRIBUTION_REASONS.get(reason, '官网候选资料归属待确认'))
    return reasons


@dataclass
class _RowCheck:
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    downloaded: dict | None = None
    digest: str | None = None
    failure: dict | None = None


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
                if running.done() and not running.cancelled() and running.exception() is not None:
                    # Keep the source error even if the task was cancelled while the request was in flight.
                    return await running
                await self._check_cancelled(task_id)
            return await running
        finally:
            if not running.done():
                running.cancel()
                await asyncio.gather(running, return_exceptions=True)

    async def _owned_product_ids(self, company_id, ids):
        return await asyncio.to_thread(company_owned_product_ids, self.ingestion.product, company_id, ids)

    async def record_catalog_outcomes(self, company_id, outcomes, *, task_id):
        if not outcomes:
            return
        product_ids = {product_id for product_id, _ in outcomes}
        await self.validate_acquisition_scope(company_id, product_ids, task_id=task_id)
        owned = await self._owned_product_ids(company_id, product_ids)
        for (product_id, kind), (status, reason) in outcomes.items():
            if product_id in owned:
                if status == 'not_found':
                    if reason is None:
                        await self.ingestion.mark_not_found(product_id, kind, task_id, company_id=company_id)
                    else:
                        await self.ingestion.mark_not_found(product_id, kind, task_id, catalog_proof=reason,
                                                            company_id=company_id)
                elif status == 'attribution_pending':
                    await self.ingestion.mark_attribution_pending(product_id, kind, task_id, reason, company_id=company_id)
                else:
                    await self.ingestion.mark_search_failed(product_id, kind, task_id, reason, company_id=company_id)

    async def _wait_for_download(self, url, task_id, interval_ms):
        if self.rate_limiter is not None:
            await self._await_with_cancellation(
                task_id, self.rate_limiter.wait(urlsplit(url).netloc, interval_ms),
            )

    async def _verify_row_terms(self, row_checks, company_id, candidate, task_id, interval_ms, download_config):
        target_terms = None
        for identity in candidate_terms_checks(candidate):
            key = (company_id, identity['url'], identity['sha256'])
            check = row_checks.setdefault(key, _RowCheck())
            async with check.lock:
                if check.failure is None and check.downloaded is None:
                    await self._wait_for_download(identity['url'], task_id, interval_ms)
                    downloaded = await self._await_with_cancellation(
                        task_id, self.ingestion.download_candidate(identity['url'], **download_config),
                    )
                    if not downloaded['ok']:
                        check.failure = {'reason': 'row_terms_unverified', 'message': '无法复核官网同行条款',
                                         'termsFailure': downloaded['reason']}
                    elif downloaded.get('format') == 'zip':
                        member = await asyncio.to_thread(single_pdf_member, downloaded['body'], PDF_MAX_BYTES)
                        if member is None:
                            check.failure = {'reason': 'row_terms_unverified', 'message': '压缩包未能确认唯一的条款 PDF',
                                             'termsFailure': 'archive_pdf_unconfirmed'}
                        else:
                            check.downloaded, check.digest = downloaded, member.sha256
                    else:
                        check.downloaded = downloaded
                        check.digest = hashlib.sha256(downloaded['body']).hexdigest()
                if check.failure is None and check.digest != identity['sha256']:
                    check.failure = {'reason': 'identity_changed', 'message': '下载条款的哈希与归属核验时不同',
                                     'actualSha256': check.digest}
                    check.downloaded = None
                if check.failure:
                    return None, {**check.failure, 'termsUrl': identity['url'],
                                  'expectedSha256': identity['sha256']}
                if identity['url'] == candidate['downloadUrl']:
                    target_terms = check.downloaded
        return target_terms, None

    def _record_changed_row(self, company_id, candidate, task_id, evidence, gaps, *, worker, run_marker):
        product_database = qualified_database(self, self.ingestion.product)
        proof = row_terms_proof(candidate)
        marker = catalog_gap_marker(proof, run_marker) if proof else None
        invalidated = []
        with self._connect() as connection, connection.cursor() as cursor:
            connection.begin()
            if task_id is not None:
                cursor.execute('SELECT status,scope FROM crawl_task WHERE id=%s FOR UPDATE', (task_id,))
                task = cursor.fetchone()
                if not task or task['status'] == 'cancelled':
                    raise CompanyTaskCancelled()
            for product_id in sorted(candidate['productIds']):
                cursor.execute(
                    f'SELECT company_id,integration_last_task_id FROM {product_database}.product '
                    'WHERE id=%s FOR UPDATE', (product_id,),
                )
                product = cursor.fetchone()
                if not product or product['company_id'] != company_id:
                    raise ProductCompanyChangedError()
                types = [kind for kind in MATERIAL_LABELS if proof and gaps.get((product_id, kind)) == proof]
                if types:
                    invalidated.append({'productId': product_id, 'types': types, 'matchEvidence': evidence})
                latest_task = product['integration_last_task_id']
                if has_newer_task(latest_task, task_id):
                    continue
                for kind in sorted({candidate['type'], *types}):
                    cursor.execute('SELECT status,reason,task_id FROM product_document_status '
                                   'WHERE product_id=%s AND type=%s FOR UPDATE', (product_id, kind))
                    previous = cursor.fetchone()
                    previous_task = previous['task_id'] if previous else None
                    if task_id is None and previous_task is not None:
                        continue
                    if kind in types:
                        published_gap = (previous and previous_task == task_id
                                         and previous['status'] == 'not_found' and previous['reason'] == marker)
                        older_result = worker and (not previous or previous_task != task_id)
                        if not (published_gap or older_result):
                            continue
                    write_official_result(cursor, product_id, kind, 'attribution_pending', task_id, evidence['message'],
                                          integration_task_id=latest_task)
            if worker and invalidated:
                # Retain the conflict in the task receipt if review recording or a later download aborts.
                scope = json.loads(task['scope']) if isinstance(task['scope'], str) else task['scope']
                affected_ids = {gap['productId'] for gap in invalidated}
                identities = [item for item in scope.get('unconfirmedOfficialIdentities', [])
                              if item['productId'] not in affected_ids]
                cursor.execute("UPDATE crawl_task SET scope=JSON_SET(scope, '$.unconfirmedOfficialIdentities', "
                               'CAST(%s AS JSON)) WHERE id=%s',
                               (json.dumps([*identities, *invalidated], ensure_ascii=False), task_id))
            connection.commit()
        return invalidated

    async def _pending_row_failure(self, company_id, candidate, ids, task_id, failure, gaps, *, worker, run_marker):
        evidence = {**candidate['matchEvidence'], **failure,
                    'expectedSha256': (failure.get('expectedSha256') or
                                       (candidate.get('rowTerms') or {}).get('sha256') or candidate['expectedSha256'])}
        invalidated = []
        if failure['reason'] == 'identity_changed' and candidate.get('rowTerms'):
            invalidated = await asyncio.to_thread(
                self._record_changed_row, company_id, candidate, task_id, evidence, gaps,
                worker=worker, run_marker=run_marker,
            )
        else:
            for affected_id in ids:
                await self.ingestion.mark_attribution_pending(
                    affected_id, candidate['type'], task_id, failure['message'], company_id=company_id,
                )
        candidate = {**candidate, 'matchStatus': 'ambiguous', 'matchEvidence': evidence}
        receipt = {**failure, 'status': 'failed', 'attributionStatus': 'pending',
                   'invalidatedCatalogGaps': invalidated, 'matchEvidence': evidence}
        try:
            item = await asyncio.to_thread(self.review.record_document_attribution, task_id, candidate)
        except Exception as error:
            if worker or not invalidated:
                raise
            # Hermes still needs the committed gap correction and an explicit review failure.
            return {**receipt, 'reviewError': {'reason': type(error).__name__, 'message': str(error)}}
        return {**receipt, 'reviewItemId': item['id']}

    async def acquire_candidate(self, company_id, candidate, *, task_id, config=None, row_checks=None,
                                gap_proofs=None, worker=False, run_marker=None):
        """Persist one discovered candidate and its evidence, leaving task aggregation to the caller."""
        if candidate.get('matchStatus') == 'provisional':
            raise ValueError('candidate_identity_has_not_been_resolved')
        ids = candidate['productIds']
        task = await self.validate_acquisition_scope(company_id, ids, task_id=task_id)
        acquisition = task['scope'].get('acquisition') if task is not None else None
        if acquisition and (not ids or candidate['type'] not in acquisition['categories']):
            raise ValueError('acquisition_candidate_outside_task_scope')
        if config is None and task is not None:
            config = task.get('config')
        config = config or {}
        download_config = {'retry_attempts': config.get('retryAttempts', 1),
                           'request_timeout_ms': config.get('requestTimeoutMs', 30000)}
        interval_ms = config.get('domainIntervalMs', 0)

        scope_failure = {'status': 'failed', 'reason': 'product_company_changed',
                         'message': '产品当前不属于任务保司'}
        if ids and await self._owned_product_ids(company_id, ids) != set(ids):
            return scope_failure
        downloaded = None
        if candidate_terms_checks(candidate):
            downloaded_terms, failure = await self._verify_row_terms(
                row_checks if row_checks is not None else {}, company_id, candidate, task_id, interval_ms,
                download_config,
            )
            if failure:
                if await self._owned_product_ids(company_id, ids) != set(ids):
                    return scope_failure
                try:
                    return await self._pending_row_failure(
                        company_id, candidate, ids, task_id, failure, gap_proofs or {},
                        worker=worker, run_marker=run_marker,
                    )
                except ProductCompanyChangedError:
                    return scope_failure
            if candidate['type'] == 'clause':
                downloaded = downloaded_terms
        if downloaded is None:
            await self._wait_for_download(candidate['downloadUrl'], task_id, interval_ms)

        ambiguous = candidate.get('matchStatus') == 'ambiguous'
        match_reason = (candidate.get('matchEvidence') or {}).get('reason')
        attribution_reason = ATTRIBUTION_REASONS.get(match_reason, '官网候选资料归属待确认')
        if ambiguous and candidate.get('shared'):
            candidate = {**candidate, 'shared': False}
        product_id = ids[0] if len(ids) == 1 and not ambiguous else None
        shared = candidate.get('shared') is True and len(ids) > 1
        persist_candidate = {**candidate, 'verifiedCompanyId': company_id} if ids else candidate
        try:
            result = await self._await_with_cancellation(
                task_id,
                self.ingestion.ingest_candidate(
                    company_id, persist_candidate, product_id=product_id, task_id=task_id, downloaded=downloaded,
                    **download_config,
                ),
            )
        except ProductCompanyChangedError:
            return scope_failure
        if result['status'] == 'failed':
            if result['reason'] == 'identity_changed':
                return await self._pending_row_failure(
                    company_id, candidate, ids, task_id, result, gap_proofs or {}, worker=worker, run_marker=run_marker,
                )
            if ambiguous and candidate.get('matchEvidence') and result['reason'] != 'cancelled':
                item = await asyncio.to_thread(self.review.record_document_attribution, task_id, candidate)
                result = {**result, 'attributionStatus': 'pending', 'reviewItemId': item['id']}
                for affected_id in ids:
                    await self.ingestion.mark_attribution_pending(
                        affected_id, candidate['type'], task_id, f"{attribution_reason}。候选附件下载失败：{result['message']}",
                        company_id=company_id,
                    )
            elif product_id is None and result['reason'] != 'cancelled':
                for affected_id in ids:
                    await self.ingestion.mark_download_failed(
                        affected_id, candidate['type'], task_id, f"{result['reason']}: {result['message']}",
                        company_id=company_id,
                    )
            return result

        if result.get('archiveOnly'):
            if candidate['type'] in FORMAL_ATTACHMENT_TYPES:
                for pending_id in ids:
                    await self.ingestion.mark_attribution_pending(
                        pending_id, candidate['type'], task_id, '压缩包成员类型或归属待确认', company_id=company_id,
                    )
            return {**result, 'attributionStatus': 'pending'}

        version = 'historical' if candidate.get('versionStatus') == 'historical' else 'current'
        if shared:
            for shared_id in ids:
                try:
                    linked_version = await self.ingestion.link_to_product(
                        shared_id, result['documentId'], result['sourceId'], persist_candidate, task_id=task_id,
                    )
                except ProductCompanyChangedError:
                    return scope_failure
                if shared_id == ids[0]:
                    version = linked_version
        if product_id is not None or shared:
            return {**result, 'attributionStatus': 'linked', 'linkedProductIds': ids,
                    'versionStatus': result.get('versionStatus') or version}

        for pending_id in ids:
            await self.ingestion.mark_attribution_pending(pending_id, candidate['type'], task_id, attribution_reason,
                                                         company_id=company_id)
        item = await asyncio.to_thread(
            self.review.record_document_attribution, task_id, candidate, result['documentId'], result['sourceId'],
        )
        return {
            **result, 'attributionStatus': 'pending', 'reviewItemId': item['id'],
            'reviewSourceId': item['payload']['sourceId'], 'versionStatus': version,
        }

    async def _discover_documents(self, company, products):
        if not (hasattr(type(self.adapter), 'catalog_for') or hasattr(type(self.adapter), 'list_catalogs')):
            return await self.adapter.discover_documents(company, products)

        catalog_products = await expand_catalog_products(
            products, lambda: list_company_catalog_products(self.ingestion.product, company['id']),
        )
        writable_ids = {product['id'] for product in products} & {product['id'] for product in catalog_products}
        if not writable_ids:
            return {'candidates': [], 'searchedPages': [], 'searchedProductIds': [],
                    'unsearchedProductIds': [product['id'] for product in products]}
        return await ProductCatalog(self.adapter, company, catalog_products).resolve(writable_ids=writable_ids)

    def _finish_scoped_task(self, task_id, company_id, failed_errors, candidate_count, coverage):
        with self._connect() as conn, conn.cursor() as cursor:
            conn.begin()
            try:
                cursor.execute('SELECT status FROM crawl_task WHERE id=%s FOR UPDATE', (task_id,))
                if cursor.fetchone()['status'] == 'cancelled':
                    conn.rollback()
                    return
                for product_id, error in failed_errors.items():
                    cursor.execute(
                        "UPDATE crawl_task_unit SET state='failed',last_error=%s,updated_at=UTC_TIMESTAMP() "
                        'WHERE task_id=%s AND unit_key=%s',
                        (error, task_id, f'company:{company_id}:product:{product_id}'),
                    )
                cursor.execute(
                    "UPDATE crawl_task_unit SET state='completed',last_error=NULL,updated_at=UTC_TIMESTAMP() "
                    "WHERE task_id=%s AND state IN ('pending','running')", (task_id,),
                )
                status = 'completed'
                if failed_errors:
                    cursor.execute(
                        "SELECT EXISTS(SELECT 1 FROM crawl_task_unit WHERE task_id=%s AND state='completed') "
                        'OR EXISTS(SELECT 1 FROM document_snapshot WHERE task_id=%s) AS has_success',
                        (task_id, task_id),
                    )
                    status = ('partial_failed' if cursor.fetchone()['has_success']
                              or any(error.startswith('归属待核') for error in failed_errors.values()) else 'failed')
                cursor.execute(
                    "UPDATE crawl_task SET status=%s,read_count=%s,unique_count=%s,finished_at=UTC_TIMESTAMP(),"
                    "updated_at=UTC_TIMESTAMP(),scope=JSON_SET(scope,'$.catalogCoverage',CAST(%s AS JSON)) WHERE id=%s",
                    (status, candidate_count, candidate_count, json.dumps(coverage, ensure_ascii=False), task_id),
                )
                conn.commit()
            except BaseException:
                conn.rollback()
                raise

    def _finish_aborted(self, task_id, company_id, previous_statuses, reason, *, directory_failed,
                        scoped=False):
        # Hold ownership and the integration claim while writing the result across both databases.
        product_database = qualified_database(self, self.ingestion.product)
        with self._connect() as connection, connection.cursor() as cursor:
            connection.begin()
            try:
                cursor.execute('SELECT status FROM crawl_task WHERE id=%s FOR UPDATE', (task_id,))
                task = cursor.fetchone()
                cancelled = task is None or task['status'] == 'cancelled'
                for product_id, previous in sorted(previous_statuses.items()):
                    if previous is None:
                        continue
                    cursor.execute(
                        f"SELECT company_id FROM {product_database}.product WHERE id=%s "
                        "AND integration_status='running' AND integration_last_task_id=%s FOR UPDATE",
                        (product_id, task_id),
                    )
                    current = cursor.fetchone()
                    if current is None:
                        continue
                    if cancelled or current['company_id'] != company_id:
                        state = (previous['integration_status'], previous['integration_status_reason'],
                                 previous['integration_last_task_id'], previous['integration_status_updated_at'])
                        timestamp = '%s'
                    else:
                        state = ('failed', reason, task_id)
                        timestamp = 'UTC_TIMESTAMP()'
                        if directory_failed:
                            for kind in MATERIAL_LABELS:
                                write_official_result(cursor, product_id, kind, 'search_failed', task_id, reason,
                                                      integration_task_id=task_id)
                    cursor.execute(
                        f'UPDATE {product_database}.product SET integration_status=%s,integration_status_reason=%s,'
                        f'integration_last_task_id=%s,integration_status_updated_at={timestamp},'
                        'updated_at=UTC_TIMESTAMP() WHERE id=%s',
                        (*state, product_id),
                    )
                if task is not None:
                    unfinished = " AND state<>'completed'" if scoped else ''
                    cursor.execute(
                        "UPDATE crawl_task_unit SET state=IF(%s,state,'failed'),last_error=%s,"
                        'updated_at=UTC_TIMESTAMP() WHERE task_id=%s' + unfinished, (cancelled, reason, task_id),
                    )
                    if not cancelled:
                        cursor.execute(
                            "UPDATE crawl_task SET status=IF(%s AND EXISTS(SELECT 1 FROM crawl_task_unit "
                            "WHERE task_id=%s AND state='completed'),'partial_failed','failed'),finished_at=UTC_TIMESTAMP(),"
                            'updated_at=UTC_TIMESTAMP() WHERE id=%s', (scoped, task_id, task_id),
                        )
                connection.commit()
                return cancelled
            except BaseException:
                connection.rollback()
                raise

    async def process(self, task_id):
        task = await asyncio.to_thread(self.tasks.get, task_id)
        if task['status'] in ('completed', 'cancelled'):
            return
        company = task['scope'].get('company')
        task_products = task['scope'].get('products', [])
        if not company:
            raise ValueError('公司资料任务缺少公司范围')
        acquisition = task['scope'].get('acquisition')
        material_types = set(acquisition['categories']) if acquisition else MATERIAL_LABELS
        if acquisition:
            if task['status'] in ('failed', 'partial_failed'):
                return
            completed_keys = {unit['unitKey'] for unit in task['units'] if unit['state'] == 'completed'}
            task_products = [product for product in task_products
                             if f"company:{company['id']}:product:{product['id']}" not in completed_keys]
        task_product_ids = {product['id'] for product in task_products}
        products = []
        previous_statuses = {}
        directory_failed = False

        async def restore_previous():
            for product_id, previous in previous_statuses.items():
                if previous is not None:
                    await self.ingestion.restore_product_integration(product_id, task_id, previous)

        try:
            owned_ids = await self._owned_product_ids(company['id'], task_product_ids)
            stale_ids = task_product_ids - owned_ids
            products = [product for product in task_products if product['id'] in owned_ids]
            for product in products:
                await self._check_cancelled(task_id)
                if acquisition:
                    continue
                previous_statuses[product['id']] = await self.ingestion.begin_product_integration(
                    product['id'], task_id, company_id=company['id'],
                )
            changed = await asyncio.to_thread(self._execute, "UPDATE crawl_task SET status='running',started_at=COALESCE(started_at,UTC_TIMESTAMP()),updated_at=UTC_TIMESTAMP() WHERE id=%s AND status NOT IN ('completed','cancelled')", (task_id,))
            if not changed:
                await restore_previous()
                return
            try:
                result = {'candidates': [], 'searchedPages': []}
                if products:
                    result = await self._await_with_cancellation(task_id, self._discover_documents(company, products))
            except CompanyTaskCancelled:
                raise
            except Exception:
                directory_failed = True
                raise
            await asyncio.to_thread(
                self._execute,
                "UPDATE crawl_task SET scope=JSON_SET(scope,'$.catalogCoverage',CAST(%s AS JSON)) WHERE id=%s",
                (json.dumps(result.get('catalogCoverage', []), ensure_ascii=False), task_id),
            )
            owned_ids = await self._owned_product_ids(company['id'], owned_ids)
            stale_ids.update(task_product_ids - owned_ids)
            if acquisition:
                candidates = [candidate for candidate in result['candidates']
                              if candidate['type'] in material_types and owned_ids.intersection(candidate['productIds'])]
            else:
                candidates = result['candidates']
            failed_count = 0
            failed_ids, failed_errors, downloaded_ids, pending_ids = set(), {}, set(), set()
            checked_materials = set()
            unsearched_ids = set(result.get('unsearchedProductIds') or []) & owned_ids
            unsearched_products = [
                {'id': product['id'], 'name': product['name'], 'reason': '本轮未搜索该产品销售状态'}
                for product in products if product['id'] in unsearched_ids
            ]
            page_failures = result.get('pageFailures') or []
            searched_ids = set(result.get('searchedProductIds', owned_ids - unsearched_ids)) & owned_ids
            search_errors = {}
            for failure in page_failures:
                for product_id in owned_ids.intersection(failure.get('productIds', searched_ids)):
                    search_errors.setdefault(product_id, f"{failure['url']}: {failure['message']}")
            attachment_failures = [
                projected for failure in result.get('attachmentFailures', [])
                if (not acquisition or failure['type'] in material_types)
                and (projected := project_catalog_candidate(failure, owned_ids))['productIds']
            ]
            attachment_errors = {(product_id, failure['type']): f"{failure['url']}: {failure['message']}"
                                 for failure in attachment_failures for product_id in failure['productIds']}
            historical_failures = result.get('historicalAttachmentFailures', [])
            if acquisition:
                historical_failures = [item for item in historical_failures if item['type'] in material_types]
            historical_pending = result.get('historicalUnconfirmed', [])
            unconfirmed = [item for item in result.get('unconfirmedOfficialIdentities', [])
                           if item['productId'] in owned_ids]
            pending_reasons = unconfirmed_identity_reasons(unconfirmed)
            pending_ids.update(pending_reasons)
            present = {(product_id, candidate['type']) for candidate in result['candidates']
                       for product_id in candidate['productIds']}
            gap_proofs = catalog_gap_proofs(result['candidates'], (
                (product_id, kind) for product_id in searched_ids - unsearched_ids
                if product_id not in search_errors and product_id not in pending_reasons
                       for kind in material_types if (product_id, kind) not in present and (product_id, kind) not in attachment_errors
            ))
            invalidated_gaps = {}
            row_checks = {}
            active_row = None

            async def check_product(product):
                await self._check_cancelled(task_id)
                product_id = product['id']
                if product_id in stale_ids:
                    previous = previous_statuses.get(product_id)
                    if previous is not None:
                        await self.ingestion.restore_product_integration(product_id, task_id, previous)
                    return
                for kind in material_types:
                    if kind in invalidated_gaps.get(product_id, {}).get('types', ()):
                        continue
                    if (product_id, kind) in attachment_errors:
                        await self.ingestion.mark_search_failed(product_id, kind, task_id, attachment_errors[product_id, kind],
                                                                company_id=company['id'])
                        continue
                    if (product_id, kind) in checked_materials:
                        continue
                    if product_id in search_errors:
                        await self.ingestion.mark_search_failed(product_id, kind, task_id, search_errors[product_id],
                                                                company_id=company['id'])
                    elif product_id in pending_reasons:
                        await self.ingestion.mark_attribution_pending(product_id, kind, task_id, pending_reasons[product_id],
                                                                      company_id=company['id'])
                    elif product_id in searched_ids and product_id not in unsearched_ids:
                        proof = gap_proofs.get((product_id, kind))
                        if proof:
                            await self.ingestion.mark_not_found(
                                product_id, kind, task_id, catalog_proof=catalog_gap_marker(proof), company_id=company['id'],
                            )
                        else:
                            await self.ingestion.mark_not_found(product_id, kind, task_id, company_id=company['id'])

            scoped_errors = dict(search_errors)
            if acquisition:
                for (product_id, _), error in attachment_errors.items():
                    scoped_errors.setdefault(product_id, error)
                for failure in historical_failures:
                    for product_id in owned_ids.intersection(failure['productIds']):
                        scoped_errors.setdefault(product_id, f"{failure['url']}: {failure['message']}")
                for product_id in unsearched_ids:
                    scoped_errors.setdefault(product_id, '本轮未搜索该产品销售状态')

            remaining = Counter(product_id for candidate in candidates for product_id in candidate['productIds'])
            by_id = {product['id']: product for product in products}
            finished_products = set()

            async def finish_product(product_id):
                await check_product(by_id[product_id])
                error = scoped_errors.get(product_id) or failed_errors.get(product_id)
                if product_id in pending_ids or product_id in invalidated_gaps:
                    error = '归属待核: ' + (pending_reasons.get(product_id) or error or '官网资料归属待确认')
                if product_id in stale_ids:
                    error = '产品当前不属于任务保司'
                if error:
                    failed_errors[product_id] = error
                await asyncio.to_thread(
                    self._execute,
                    'UPDATE crawl_task_unit u JOIN crawl_task t ON t.id=u.task_id '
                    "SET u.state=%s,u.last_error=%s,u.updated_at=UTC_TIMESTAMP() "
                    "WHERE t.id=%s AND t.status<>'cancelled' AND u.unit_key=%s",
                    ('failed' if error else 'completed', error, task_id, f"company:{company['id']}:product:{product_id}"),
                )
                finished_products.add(product_id)

            if acquisition:
                for product_id in by_id:
                    if not remaining[product_id]:
                        await finish_product(product_id)

            for candidate in candidates:
                if stale_ids.intersection(candidate['productIds']):
                    for product_id in candidate['productIds']:
                        if product_id in by_id:
                            scoped_errors.setdefault(product_id, '候选资料涉及已变更归属的产品')
                    continue
                row = (candidate.get('matchEvidence') or {}).get('rowKey')
                if row != active_row:
                    row_checks.clear()
                    active_row = row
                ingested = await self.acquire_candidate(
                    company['id'], candidate, task_id=task_id, config=task.get('config'), row_checks=row_checks,
                    gap_proofs=gap_proofs, worker=True,
                )
                for gap in ingested.get('invalidatedCatalogGaps', []):
                    invalidated_gaps[gap['productId']] = gap
                if ingested.get('reason') == 'product_company_changed':
                    actual = await self._owned_product_ids(company['id'], candidate['productIds'])
                    stale_ids.update(set(candidate['productIds']) - actual)
                checked_materials.update((product_id, candidate['type']) for product_id in candidate['productIds'])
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
                if acquisition:
                    for product_id in candidate['productIds']:
                        remaining[product_id] -= 1
                        if product_id in by_id and not remaining[product_id] and product_id not in finished_products:
                            await finish_product(product_id)
            stale_ids.update(task_product_ids - await self._owned_product_ids(company['id'], owned_ids))
            await asyncio.to_thread(self._execute, "UPDATE crawl_task SET scope=JSON_SET(scope, '$.searchedPages', CAST(%s AS JSON), '$.searchedSalesStatuses', CAST(%s AS JSON), '$.searchedProductIds', CAST(%s AS JSON), '$.notFoundProductIds', CAST(%s AS JSON), '$.unsearchedProducts', CAST(%s AS JSON), '$.outOfScopeProductIds', CAST(%s AS JSON), '$.attachmentFailures', CAST(%s AS JSON), '$.unconfirmedOfficialIdentities', CAST(%s AS JSON), '$.historicalAttachmentFailures', CAST(%s AS JSON), '$.historicalUnconfirmed', CAST(%s AS JSON), '$.catalogPageFailures', CAST(%s AS JSON)),updated_at=UTC_TIMESTAMP() WHERE id=%s", (
                json.dumps(result['searchedPages'], ensure_ascii=False),
                json.dumps(result.get('searchedSalesStatuses') or [], ensure_ascii=False),
                json.dumps([pid for pid in result.get('searchedProductIds', []) if pid not in stale_ids]),
                json.dumps([pid for pid in result.get('notFoundProductIds', []) if pid not in stale_ids]),
                json.dumps([product for product in unsearched_products if product['id'] not in stale_ids], ensure_ascii=False),
                json.dumps(sorted(stale_ids)),
                json.dumps(attachment_failures, ensure_ascii=False),
                json.dumps([item for item in [*unconfirmed, *invalidated_gaps.values()]
                            if item['productId'] not in stale_ids], ensure_ascii=False),
                json.dumps([project_catalog_candidate(item, owned_ids - stale_ids) for item in historical_failures
                            if set(item['productIds']) & (owned_ids - stale_ids)], ensure_ascii=False),
                json.dumps([item for item in historical_pending if item['productId'] in owned_ids - stale_ids], ensure_ascii=False),
                json.dumps(page_failures, ensure_ascii=False),
                task_id,
            ))
            for product in products:
                product_id = product['id']
                if acquisition:
                    if product_id not in finished_products:
                        await finish_product(product_id)
                else:
                    await check_product(product)
            await self._check_cancelled(task_id)
            failed_ids.update(search_errors)
            failed_errors.update(search_errors)
            for (product_id, _), error in attachment_errors.items():
                failed_ids.add(product_id)
                failed_errors.setdefault(product_id, error)
            for product_id in stale_ids:
                failed_ids.add(product_id)
                failed_errors[product_id] = '产品当前不属于任务保司'
            if acquisition:
                for failure in historical_failures:
                    for product_id in owned_ids.intersection(failure['productIds']):
                        failed_errors.setdefault(product_id, f"{failure['url']}: {failure['message']}")
                for product_id in unsearched_ids:
                    failed_errors.setdefault(product_id, '本轮未搜索该产品销售状态')
                await asyncio.to_thread(self._finish_scoped_task, task_id, company['id'], failed_errors,
                                        len(candidates), result.get('catalogCoverage', []))
                return
            await asyncio.to_thread(self._execute, "UPDATE crawl_task_unit SET state='completed',updated_at=UTC_TIMESTAMP() WHERE task_id=%s", (task_id,))
            for failed_id in failed_ids:
                await asyncio.to_thread(self._execute, "UPDATE crawl_task_unit SET state='failed',last_error=%s,updated_at=UTC_TIMESTAMP() WHERE task_id=%s AND unit_key=%s", (failed_errors.get(failed_id, '候选文件下载失败'), task_id, f"company:{company['id']}:product:{failed_id}"))
            final_status = 'partial_failed' if page_failures or attachment_failures or unsearched_ids or stale_ids else 'completed' if failed_count == 0 else 'failed' if failed_count >= len(candidates) else 'partial_failed'
            await asyncio.to_thread(self._execute, "UPDATE crawl_task SET status=%s,read_count=%s,unique_count=%s,finished_at=UTC_TIMESTAMP(),updated_at=UTC_TIMESTAMP() WHERE id=%s AND status<>'cancelled'", (final_status, len(candidates), len(candidates), task_id))
            final_task = await asyncio.to_thread(self.tasks.get, task_id)
            if final_task['status'] != final_status:
                await restore_previous()
                return
            for product in products:
                product_id = product['id']
                if product_id in stale_ids:
                    continue
                if product_id in unsearched_ids and product_id not in search_errors:
                    previous = previous_statuses.get(product_id)
                    if previous is not None:
                        await self.ingestion.restore_product_integration(product_id, task_id, previous)
                    continue
                search_failed = product_id in search_errors or any((product_id, kind) in attachment_errors for kind in MATERIAL_LABELS)
                status = 'partial_failed' if search_failed else 'completed' if product_id in downloaded_ids else 'partial_failed' if product_id in pending_ids else 'failed' if product_id in failed_ids else 'not_found'
                reason = ('部分官网页面读取失败' if product_id in search_errors else
                          failed_errors[product_id] if search_failed else
                          '存在归属待确认资料' if status == 'partial_failed' else
                          '本轮已搜索范围未找到资料' if status == 'not_found' else None)
                await self.ingestion.set_product_integration_status(
                    product_id, status, task_id, reason, company_id=company['id'],
                )
        except (CompanyTaskCancelled, asyncio.CancelledError) as error:
            await restore_previous()
            if isinstance(error, asyncio.CancelledError):
                raise
        except Exception as error:
            cancelled = await asyncio.to_thread(
                self._finish_aborted, task_id, company['id'], previous_statuses, str(error) or type(error).__name__,
                directory_failed=directory_failed, scoped=bool(acquisition),
            )
            if not cancelled:
                raise
