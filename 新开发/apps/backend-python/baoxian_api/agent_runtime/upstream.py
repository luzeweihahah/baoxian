"""Task-scoped acquisition tools for the Hermes host."""

import asyncio
import json
from concurrent.futures import CancelledError
from dataclasses import dataclass, replace
from hashlib import sha256
from pathlib import Path
from threading import Event
from urllib.parse import urlsplit
from uuid import uuid4

from ..aia_adapter import AiaAdapter, DOCUMENTS, STATUS_QUERIES, _page_failure
from ..aia_identity import expand_catalog_products, project_catalog_candidate
from ..association import AssociationAdapter, SourceUnavailableError
from ..companies import MySQLCompanyService
from ..company_disclosures import AiaCompanyDisclosures, PERIOD_ID
from ..company_gateway import CompanyHttpGateway
from ..company_registry import domain_matches
from ..company_worker import CompanyDocumentProcessor, CompanyTaskCancelled, unconfirmed_identity_reasons
from ..documents import DocumentService, NUMERIC_LAYOUT_TYPES
from ..ingestion import normalize_product_name
from ..official_identity import catalog_gap_marker, catalog_gap_proofs, row_terms_proof
from ..products import MATERIAL_LABELS, MySQLProductService, ProductNotFoundError
from .hermes_host import run_hermes


@dataclass(frozen=True)
class ProductScope:
    company: dict
    product_ids: tuple[int, ...]
    association_categories: tuple[str, ...] = ()
    crawl_task_id: int | None = None


@dataclass(frozen=True)
class ProductServices:
    products: MySQLProductService
    association: AssociationAdapter
    catalog: AiaAdapter
    processor: CompanyDocumentProcessor
    documents: DocumentService


@dataclass(frozen=True)
class DisclosureScope:
    company_id: int
    periods: tuple[str, ...]


def _json_bytes(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True, indent=2).encode('utf-8')


def _write_manifest(directory, name, value):
    temporary = directory / (name + '.tmp')
    temporary.write_bytes(_json_bytes(value))
    temporary.replace(directory / name)


def _tool(handler, description, properties=None, *, required=()):
    return {
        'schema': {'name': handler.__name__, 'description': description, 'parameters': {
            'type': 'object', 'properties': properties or {}, 'required': list(required),
            'additionalProperties': False,
        }},
        'handler': handler,
    }


_STRING = {'type': 'string'}
_CANDIDATE = {'candidate_id': _STRING}


async def _verified_aia_company(company_id, company_service):
    if type(company_id) is not int or company_id < 1 or company_service is None:
        raise ValueError('verified_aia_company_required')
    companies = await asyncio.to_thread(company_service.list)
    company = next((row for row in companies if row['id'] == company_id), None)
    if company and company['name'] == '友邦人寿保险有限公司':
        try:
            site = urlsplit(company.get('officialSiteUrl') or '')
            if site.scheme in ('http', 'https') and domain_matches(site.hostname or '', 'aia.com.cn'):
                return company
        except ValueError:
            pass
    raise ValueError('verified_aia_company_required')


class _ProductTask:
    def __init__(self, scope, services, output):
        self.scope, self.services, self.output = scope, services, output
        self.products = None
        self.catalog_products = None
        self.resolved_catalog = {}
        self.catalog_pages = {}
        self.row_checks = {}
        self.gap_proofs = {}
        self.invalidated_row_proofs = set()
        self.gap_run_marker = uuid4().hex if scope.crawl_task_id is None else None
        self.attachment_failures = {}
        self.out_of_scope_ids = set()
        self.candidates = {}
        self.catalog_queries = []
        self.acquisitions = {}
        self.download_failures = []
        self.handoffs = {}

    async def _load_products(self):
        if self.products is None:
            items = []
            for product_id in dict.fromkeys(self.scope.product_ids):
                items.extend(await asyncio.to_thread(
                    self.services.products.list, company_id=self.scope.company['id'], product_id=product_id,
                ))
            self.products = items
        return self.products

    async def lookup_product_index(self):
        products = []
        for product_id in dict.fromkeys(self.scope.product_ids):
            try:
                detail = await asyncio.to_thread(self.services.products.get, product_id)
            except ProductNotFoundError:
                continue
            if detail['companyId'] == self.scope.company['id']:
                products.append(detail)
        found = {product['id'] for product in products}
        return {'status': 'searched', 'companyId': self.scope.company['id'], 'products': products,
                'missingProductIds': [product_id for product_id in self.scope.product_ids if product_id not in found]}

    async def _validate_crawl_task(self):
        if self.scope.crawl_task_id is not None:
            await self.services.processor.validate_acquisition_scope(
                self.scope.company['id'], self.scope.product_ids, task_id=self.scope.crawl_task_id,
            )

    async def _refresh_catalog_products(self):
        products = [{'id': product_id} for product_id in dict.fromkeys(self.scope.product_ids)]
        current = await expand_catalog_products(
            products, lambda: self.services.products.list_catalog_products(self.scope.company['id']),
        )
        if current != self.catalog_products:
            self.catalog_products = current
            self.catalog_pages.clear()
            self.resolved_catalog.clear()
        writable_ids = {product['id'] for product in current}.intersection(self.scope.product_ids)
        self.out_of_scope_ids = set(self.scope.product_ids) - writable_ids
        return writable_ids

    def _record_attachment_failures(self, failures, writable_ids):
        scoped = [project_catalog_candidate(failure, writable_ids) for failure in failures]
        for failure in scoped:
            if failure['productIds']:
                self.attachment_failures[(failure['sourceRef']['rowKey'], failure['type'])] = failure
        return [failure for failure in scoped if failure['productIds']]

    def _catalog_failure_outcomes(self, page_failures, attachment_failures, writable_ids):
        outcomes = {
            (product_id, kind): ('search_failed', f"{failure['url']}: {failure['message']}")
            for failure in page_failures for product_id in writable_ids.intersection(failure['productIds'])
            for kind in MATERIAL_LABELS
        }
        outcomes.update({
            (product_id, failure['type']): ('search_failed', f"{failure['url']}: {failure['message']}")
            for failure in attachment_failures for product_id in failure['productIds']
        })
        return outcomes

    async def _catalog_absences(self, query):
        scope = query['queryScope']
        if query['failure'] or scope['keyword']:
            return {}, {}
        page_size = scope['pageSize']
        for status in STATUS_QUERIES:
            total = self.catalog_pages.get((status, 0, page_size), {}).get('totalPages')
            if total is None:
                return {}, {}
            for index in range(max(1, total)):
                receipt = self.catalog_pages.get((status, index, page_size))
                if not receipt or receipt['failure'] or receipt['totalPages'] != total:
                    return {}, {}
        resolved, _ = await self._resolve_catalog(page_size)
        query['unconfirmedOfficialIdentities'] = [
            item for item in resolved['unconfirmedOfficialIdentities'] if item['productId'] in scope['productIds']
        ]
        outcomes = self._catalog_gap_outcomes(resolved, scope['productIds'])
        proofs = catalog_gap_proofs(resolved['candidates'], (
            key for key, (status, _) in outcomes.items() if status == 'not_found'
        ))
        for key, proof in proofs.items():
            if proof in self.invalidated_row_proofs:
                del outcomes[key]
            else:
                outcomes[key] = ('not_found', catalog_gap_marker(proof, self.gap_run_marker))
        return outcomes, proofs

    async def _write_catalog_outcomes(self, outcomes, proofs=None):
        if not outcomes:
            return
        await self.services.processor.record_catalog_outcomes(
            self.scope.company['id'], outcomes, task_id=self.scope.crawl_task_id,
        )
        for key, (status, _) in outcomes.items():
            if status == 'not_found' and proofs and key in proofs:
                self.gap_proofs[key] = proofs[key]
            else:
                self.gap_proofs.pop(key, None)

    def _catalog_gap_outcomes(self, result, product_ids, *, pending_only=False):
        present = {
            (product_id, item['type']) for item in (*result['candidates'], *result['attachmentFailures'])
            for product_id in item['productIds']
        }
        pending = unconfirmed_identity_reasons(result['unconfirmedOfficialIdentities'])
        return {
            (product_id, kind): ('attribution_pending', pending[product_id]) if product_id in pending
            else ('not_found', None)
            for product_id in product_ids if not pending_only or product_id in pending
            for kind in MATERIAL_LABELS if (product_id, kind) not in present
        }

    async def _read_source(self, query, *args, **kwargs):
        await self._validate_crawl_task()
        operation = query(*args, **kwargs)
        if self.scope.crawl_task_id is None:
            return await operation
        return await self.services.processor._await_with_cancellation(self.scope.crawl_task_id, operation)

    async def read_association_index(self, category, cursor=None):
        if category not in self.scope.association_categories:
            raise ValueError('category_outside_task_scope')
        if cursor is not None and (not isinstance(cursor, str) or not cursor.isascii()
                                   or not cursor.isdecimal() or int(cursor) < 1):
            raise ValueError('cursor_must_be_a_positive_page_string')
        scope = {'companyId': self.scope.company['id'], 'category': category, 'cursor': cursor or '1'}
        association = self.services.association
        source_url = getattr(association.gateway, 'site_url', None)
        try:
            result = await self._read_source(association.read_page, category, cursor)
        except SourceUnavailableError as error:
            return {'status': 'failed', 'queryScope': scope, 'sourceUrl': source_url,
                    'failure': {'code': error.code, 'message': str(error), 'cause': str(error.__cause__)}}
        names = {normalize_product_name(product['name']) for product in await self._load_products()}
        names.update(normalize_product_name(product['confirmedName']) for product in self.products
                     if product.get('confirmedName'))
        company_name = normalize_product_name(self.scope.company['name'])
        records = result['products']
        products = [record for record in records if normalize_product_name(record['companyName']) == company_name
                    and normalize_product_name(record['productName']) in names]
        return {**result, 'products': products, 'sourceUrl': records[0]['sourceUrl'] if records else source_url,
                'status': 'page_read', 'queryScope': scope, 'pageRecordCount': len(records)}

    async def query_product_catalog(self, sales_status, page_index=0, page_size=20, keyword=''):
        await self._validate_crawl_task()
        writable_ids = await self._refresh_catalog_products()
        result = await self._read_source(
            self.services.catalog.query_catalog, self.scope.company, self.catalog_products, sales_status=sales_status,
            page_index=page_index, page_size=page_size, keyword=keyword, cross_directory=True,
        )
        if not keyword:
            key = sales_status, page_index, page_size
            if result['status'] in ('complete', 'partial'):
                self.catalog_pages[key] = result
            else:
                self.catalog_pages.pop(key, None)
            self.resolved_catalog.clear()
        identity_rows = {row['rowKey']: row['nameKey'] for row in result.get('identityRows', [])}
        result = {key: value for key, value in result.items() if key != 'identityRows'}
        for field in ('matchedProductIds', 'notFoundProductIds', 'unsearchedProductIds'):
            result[field] = [product_id for product_id in result[field] if product_id in writable_ids]
        query_scope = {**result['queryScope'], 'productIds': [
            product_id for product_id in result['queryScope']['productIds'] if product_id in writable_ids
        ]}
        result['queryScope'] = query_scope
        if result['failure']:
            result['failure'] = {**result['failure'], 'productIds': query_scope['productIds'], 'queryScope': query_scope}
        candidates = []
        for candidate in result['candidates']:
            candidate = project_catalog_candidate(candidate, writable_ids)
            if candidate['productIds']:
                candidate = {**candidate, 'matchStatus': 'provisional',
                             'identityName': identity_rows[candidate['sourceRef']['rowKey']]}
            candidate_id = sha256(_json_bytes(candidate)).hexdigest()
            self.candidates[candidate_id] = candidate
            candidates.append(self._candidate_receipt(candidate_id))
        result = {**result, 'candidates': candidates, 'attachmentFailures': self._record_attachment_failures(
            result.get('attachmentFailures', []), writable_ids,
        ), 'outOfScopeProductIds': [pid for pid in self.scope.product_ids if pid not in writable_ids]}
        self.catalog_queries.append(result)
        outcomes, proofs = await self._catalog_absences(result)
        outcomes.update(self._catalog_failure_outcomes(
            [result['failure']] if result['failure'] else [], result['attachmentFailures'], writable_ids,
        ))
        await self._write_catalog_outcomes(outcomes, proofs)
        return result

    def _candidate_receipt(self, candidate_id, candidate=None):
        candidate = candidate if candidate is not None else self.candidates[candidate_id]
        return {'candidateId': candidate_id, **{key: value for key, value in candidate.items()
                                               if key != 'snapshotHtml'}}

    async def _resolve_catalog(self, page_size, name_key=None, *, writable_ids=None):
        cache_key = page_size, name_key
        if cache_key not in self.resolved_catalog:
            result = await self._read_source(
                self.services.catalog.discover_documents, self.scope.company, self.catalog_products, page_size=page_size,
                page_reader=self._read_catalog_page, name_key=name_key,
            )
            decisions = {(item['sourceRef']['rowKey'], item['type']): item for item in result['candidates']}
            if writable_ids is not None:
                failures = self._record_attachment_failures(result['attachmentFailures'], writable_ids)
                outcomes = self._catalog_gap_outcomes(result, writable_ids, pending_only=True)
                outcomes.update(self._catalog_failure_outcomes(result['pageFailures'], failures, writable_ids))
                await self._write_catalog_outcomes(outcomes)
            self.resolved_catalog[cache_key] = result, decisions
        return self.resolved_catalog[cache_key]

    async def _resolve_candidate(self, candidate, writable_ids):
        source_ref = candidate['sourceRef']
        page_size = source_ref['pageSize']
        resolved = self.resolved_catalog.get((page_size, None))
        if resolved is None:
            resolved = await self._resolve_catalog(
                page_size, candidate['identityName'], writable_ids=writable_ids,
            )
        result, decisions = resolved
        decision = decisions.get((source_ref['rowKey'], candidate['type']))
        if decision is None:
            return {**candidate, 'matchStatus': 'ambiguous', 'matchEvidence': {
                'reason': 'catalog_row_unconfirmed', 'rowKey': source_ref['rowKey'],
                'catalogFailures': result['pageFailures'],
            }}
        resolved_candidate = {**candidate, 'productIds': decision['productIds'],
                              'matchStatus': decision['matchStatus'], 'matchEvidence': decision['matchEvidence']}
        resolved_candidate.pop('identityCandidateProductIds', None)
        for field in ('rowTerms', 'expectedSha256'):
            if field in decision:
                resolved_candidate[field] = decision[field]
        return project_catalog_candidate(resolved_candidate, writable_ids)

    async def _read_catalog_page(self, company, products, *, sales_status, page_index, page_size, cross_directory):
        key = sales_status, page_index, page_size
        if key not in self.catalog_pages:
            receipt = await self.services.catalog.query_catalog(
                company, products, sales_status=sales_status, page_index=page_index,
                page_size=page_size, cross_directory=cross_directory,
            )
            if receipt['status'] not in ('complete', 'partial'):
                return receipt
            self.catalog_pages[key] = receipt
        return self.catalog_pages[key]

    async def acquire_product_document(self, candidate_id):
        if not isinstance(candidate_id, str) or candidate_id not in self.candidates:
            raise ValueError('candidate_must_come_from_task_catalog')
        await self._validate_crawl_task()
        candidate = self.candidates[candidate_id]
        if candidate['matchStatus'] != 'provisional':
            raise ValueError('candidate_has_no_task_product')
        writable_ids = await self._refresh_catalog_products()
        candidate = project_catalog_candidate(candidate, writable_ids)
        if candidate['productIds']:
            candidate = await self._resolve_candidate(candidate, writable_ids)
        if not candidate['productIds']:
            return {'status': 'out_of_scope', 'candidate': self._candidate_receipt(candidate_id, candidate)}
        result = await self.services.processor.acquire_candidate(
            self.scope.company['id'], candidate, task_id=self.scope.crawl_task_id, row_checks=self.row_checks,
            gap_proofs=self.gap_proofs, run_marker=self.gap_run_marker,
        )
        if result.get('reason') == 'identity_changed':
            self.invalidated_row_proofs.add(row_terms_proof(candidate))
        if result.get('matchEvidence'):
            candidate = {**candidate, 'matchStatus': 'ambiguous', 'matchEvidence': result['matchEvidence']}
        result = {**result, 'candidate': self._candidate_receipt(candidate_id, candidate)}
        if result['status'] == 'failed':
            self.download_failures.append(result)
        else:
            self.acquisitions[candidate_id] = result
        return result

    async def prepare_numeric_handoff(self, candidate_id):
        if not isinstance(candidate_id, str) or candidate_id not in self.acquisitions:
            raise ValueError('candidate_must_be_acquired_in_this_task')
        result = self.acquisitions[candidate_id]
        candidate = result['candidate']
        kind = NUMERIC_LAYOUT_TYPES.get(candidate['type'])
        if result['status'] != 'stored' or result['attributionStatus'] != 'linked' or kind is None:
            raise ValueError('handoff_requires_a_linked_numeric_document')
        document_id, digest = result['documentId'], result['sha256']
        pdf = (await self.services.documents.get_file(document_id))['body']
        layout = await self.services.documents.get_numeric_layout(document_id)
        if (sha256(pdf).hexdigest() != digest or layout.get('source_sha256') != digest
                or layout.get('schema') != 'mapping-input-v1' or layout.get('document_type') != kind
                or not layout.get('document_version_id')):
            raise ValueError('handoff_pdf_or_layout_identity_mismatch')

        # Separate document IDs and hashes so a later candidate version has its own files.
        directory = self.output / 'n' / f'{document_id}-{digest[:16]}'
        directory.mkdir(parents=True, exist_ok=True)
        pdf_path, layout_path = directory / 'source.pdf', directory / 'layout.json'
        layout_bytes = _json_bytes(layout)
        pdf_path.write_bytes(pdf)
        layout_path.write_bytes(layout_bytes)
        handoff = {
            'status': 'ready', 'documentId': document_id, 'sourceId': result['sourceId'],
            'productIds': result['linkedProductIds'], 'sha256': digest, 'versionStatus': result['versionStatus'],
            'documentVersionId': layout['document_version_id'], 'layoutSha256': sha256(layout_bytes).hexdigest(),
            'pdfPath': pdf_path.relative_to(self.output).as_posix(),
            'layoutPath': layout_path.relative_to(self.output).as_posix(), 'candidate': candidate,
        }
        self.handoffs[candidate_id] = handoff
        return handoff

    def tools(self):
        return [
            _tool(self.lookup_product_index, 'Read approved local products, current sources and latest official results.'),
            _tool(self.read_association_index, 'Read one association index page and return task matches and the next cursor.',
                  {'category': _STRING, 'cursor': _STRING}, required=('category',)),
            _tool(self.query_product_catalog, 'Read one official AIA catalog page. Name candidates are provisional. Use the same keyword and page size when following nextPageIndex.', {
                'sales_status': {'type': 'string', 'enum': list(STATUS_QUERIES)},
                'page_index': {'type': 'integer', 'minimum': 0},
                'page_size': {'type': 'integer', 'minimum': 1, 'maximum': 100}, 'keyword': _STRING,
            }, required=('sales_status',)),
            _tool(self.acquire_product_document, 'Resolve a catalog candidateId against both directories and association filing evidence before acquiring its original. Read the decision and source in the receipt.',
                  _CANDIDATE, required=('candidate_id',)),
            _tool(self.prepare_numeric_handoff, 'Read back a linked cash-value or premium-rate PDF and export its same-source mapping-input-v1 layout.',
                  _CANDIDATE, required=('candidate_id',)),
        ]

    def _catalog_gaps(self):
        # Keep the reported totals across retries. Use the latest receipt per page for coverage.
        groups = {}
        for query in self.catalog_queries:
            scope = query['queryScope']
            key = (scope['salesStatus'], scope['keyword'], scope['pageSize'], tuple(scope['productIds']))
            groups.setdefault(key, []).append(query)
        searched, failed, matched = set(), set(), set()
        complete = {status: set() for status in STATUS_QUERIES}
        conflicts = []
        for (sales_status, _, _, ids), queries in groups.items():
            covered_ids = set(ids)
            pages = {query['queryScope']['pageIndex']: query for query in queries}
            total = pages.get(0, {}).get('totalPages')
            if any(page['failure'] for page in pages.values()):
                failed.update(ids)
            good_pages = {index: page for index, page in pages.items() if page['status'] in ('complete', 'partial')}
            if good_pages:
                searched.update(ids)
            for page in queries:
                matched.update(covered_ids.intersection(page['matchedProductIds']))

            reported = [page for page in queries if page['totalPages'] is not None]
            if reported:
                reference = pages[0] if total is not None else reported[0]
                expected = reference['totalPages']
                reference_index = reference['queryScope']['pageIndex']
                mismatches = [page for page in reported if page['totalPages'] != expected]
                if mismatches:
                    failed.update(ids)
                    for page in mismatches:
                        actual = page['totalPages']
                        conflicts.append(_page_failure(
                            page, 'pagination_mismatch', f'第 {reference_index + 1} 页报告 {expected} 页，当页报告 {actual} 页',
                            referencePageIndex=reference_index, expectedTotalPages=expected, actualTotalPages=actual,
                        ))
                    continue
            if total is not None and len(good_pages) >= max(1, total) and all(
                index in good_pages for index in range(max(1, total))
            ):
                complete[sales_status].update(covered_ids)
        complete_ids = set.intersection(*complete.values())
        gaps = [{'productId': product_id, 'status': (
            'out_of_scope' if product_id in self.out_of_scope_ids else
            'not_found' if product_id in complete_ids else 'query_failed' if product_id in failed
            else 'partial' if product_id in searched else 'unsearched'
        )} for product_id in self.scope.product_ids if product_id not in matched or product_id in self.out_of_scope_ids]
        return gaps, conflicts

    def delivery(self):
        materials = list(self.acquisitions.values())
        linked = {(product_id, item['candidate']['type']) for item in materials
                  if item.get('attributionStatus') == 'linked' for product_id in item['linkedProductIds']}
        gaps, conflicts = self._catalog_gaps()
        return {
            'catalogQueries': self.catalog_queries, 'catalogGaps': gaps, 'catalogPaginationConflicts': conflicts,
            'acquisitions': materials,
            'pendingAttribution': [item for item in [*materials, *self.download_failures]
                                   if item.get('attributionStatus') == 'pending'],
            'downloadFailures': self.download_failures,
            'attachmentFailures': list(self.attachment_failures.values()),
            'materialGaps': [{'productId': product_id, 'types': [kind for _, kind in DOCUMENTS
                              if (product_id, kind) not in linked]}
                             for product_id in self.scope.product_ids if any(
                                 (product_id, kind) not in linked for _, kind in DOCUMENTS)],
            'numericHandoffs': list(self.handoffs.values()),
        }


class _DisclosureTask:
    _receipt_rank = {'acquisition_failed': 0, 'partial': 1, 'acquired': 2}

    def __init__(self, scope, gateway, output):
        self.scope = scope
        self.disclosures = AiaCompanyDisclosures(scope.company_id, gateway=gateway, output_dir=output / 'd')
        self.queries = []
        self.acquisitions = {}
        self.acquisition_attempts = []

    async def query_company_disclosures(self, kind, periods=None):
        if periods is None:
            periods = self.scope.periods if kind == 'solvency' else ()
        if not isinstance(periods, (list, tuple)) or any(period not in self.scope.periods for period in periods):
            raise ValueError('period_outside_task_scope')
        receipt = await self.disclosures.discover(kind=kind, periods=periods)
        result = {**receipt, 'taskResultPath': 'd/' + receipt['resultPath']}
        self.queries.append(result)
        return result

    async def acquire_company_disclosure(self, candidate_id):
        receipt = await self.disclosures.acquire(candidate_id)
        result = {**receipt, 'taskResultPath': 'd/' + receipt['resultPath']}
        self.acquisition_attempts.append(result)
        previous = self.acquisitions.get(candidate_id)
        if previous is None or self._receipt_rank[result['status']] >= self._receipt_rank[previous['status']]:
            self.acquisitions[candidate_id] = result
        return result

    def tools(self):
        return [
            _tool(self.query_company_disclosures, 'Query the AIA company profile or solvency reports. Solvency defaults to the task periods.',
                  {'kind': {'type': 'string', 'enum': ['profile', 'solvency']},
                   'periods': {'type': 'array', 'items': _STRING}}, required=('kind',)),
            _tool(self.acquire_company_disclosure, 'Acquire official evidence for a candidateId returned by disclosure discovery.',
                  _CANDIDATE, required=('candidate_id',)),
        ]

    def delivery(self):
        acquired = list(self.acquisitions.values())
        coverage = [{'kind': 'profile', 'status': self._coverage('profile', None)}]
        coverage.extend({'kind': 'solvency', 'period': period, 'status': self._coverage('solvency', period)}
                        for period in dict.fromkeys(self.scope.periods))
        return {'queries': self.queries, 'acquisitions': acquired,
                'acquisitionAttempts': self.acquisition_attempts, 'coverage': coverage}

    def _coverage(self, kind, period):
        queries = [query for query in self.queries if query['kind'] == kind
                   and (period is None or period in query['periods'])]
        candidate_ids = {candidate['candidateId'] for query in queries for candidate in query['candidates']
                         if candidate.get('reportPeriod') == period}
        if candidate_ids:
            receipts = [self.acquisitions[key] for key in candidate_ids if key in self.acquisitions]
            if not receipts:
                return 'discovered'
            if len(receipts) == len(candidate_ids) and all(receipt['status'] == 'acquired' for receipt in receipts):
                return 'acquired'
            if all(receipt['status'] == 'acquisition_failed' for receipt in receipts):
                return 'acquisition_failed'
            return 'partial'
        if any(query['status'] == 'searched' for query in queries):
            return 'not_found'
        if any(query['status'] == 'partial' for query in queries):
            return 'partial'
        return 'query_failed' if queries else 'unsearched'


async def run_upstream(goal, *, scope, task_id, provider_config, output_dir,
                       company_service: MySQLCompanyService | None = None,
                       product_services=None, disclosure_gateway: CompanyHttpGateway | None = None):
    """Run Hermes in the caller's isolated Hermes environment and save its delivery manifest.

    Inject live resources on the calling loop. The caller owns those resources,
    including their closing. Resolve the local AIA company ID through the trusted
    product company registry. Use a fresh per-task output directory. Product
    acquisition uses the optional existing crawl task context without driving its
    Worker lifecycle. Business deliveries and Hermes exit status are recorded separately.
    """
    output = Path(output_dir)
    if isinstance(scope, ProductScope) and product_services is not None:
        if not scope.product_ids or any(type(product_id) is not int or product_id < 1 for product_id in scope.product_ids):
            raise ValueError('positive_product_ids_required')
        company = await _verified_aia_company(scope.company.get('id'), company_service)
        scope = replace(scope, company=company)
        task = _ProductTask(scope, product_services, output)
        context = {'company': {key: scope.company.get(key) for key in ('id', 'name', 'officialSiteUrl')},
                   'productIds': scope.product_ids, 'associationCategories': scope.association_categories,
                   'crawlTaskId': scope.crawl_task_id}
    elif isinstance(scope, DisclosureScope) and disclosure_gateway is not None:
        if len(scope.periods) > 8 or any(not isinstance(period, str) or not PERIOD_ID.fullmatch(period) for period in scope.periods):
            raise ValueError('invalid_disclosure_periods')
        await _verified_aia_company(scope.company_id, company_service)
        task = _DisclosureTask(scope, disclosure_gateway, output)
        context = {'companyId': scope.company_id, 'periods': scope.periods}
    else:
        raise ValueError('scope_and_matching_services_required')
    output.mkdir(parents=True, exist_ok=False)
    task_message = f'{goal}\n\nTask scope: {json.dumps(context, ensure_ascii=False)}'
    system_message = ('Use the business tools and their receipts to select the next action. '
                      'Deliver obtained materials with source and version references. Report partial scope, '
                      'missing materials, failures and unresolved attribution with their evidence.')

    loop, lock, stopped = asyncio.get_running_loop(), asyncio.Lock(), Event()

    async def execute(handler, arguments):
        async with lock:
            if stopped.is_set():
                return {'status': 'cancelled', 'reason': 'upstream_task_cancelled'}
            try:
                return await handler(**arguments)
            except CompanyTaskCancelled:
                return {'status': 'cancelled', 'reason': 'crawl_task_cancelled'}
            except Exception as error:
                return {'status': 'failed', 'reason': type(error).__name__, 'message': str(error)}

    def bridge(handler):
        def call(arguments):
            try:
                return asyncio.run_coroutine_threadsafe(execute(handler, arguments), loop).result()
            except CancelledError:
                return {'status': 'cancelled', 'reason': 'upstream_task_cancelled'}
        return call

    tools = [{**tool, 'handler': bridge(tool['handler'])} for tool in task.tools()]
    turn = asyncio.create_task(asyncio.to_thread(run_hermes, task_message, system_message, provider_config, task_id, tools))
    try:
        hermes = await asyncio.shield(turn)
    except asyncio.CancelledError:
        stopped.set()
        await turn  # Keep supplied services open until the host releases the task handlers.
        raise
    result = {'taskId': task_id, 'scope': json.loads(_json_bytes(context)), 'hermes': hermes,
              'tools': [tool['schema']['name'] for tool in tools], 'delivery': task.delivery(),
              'manifestPath': 'manifest.json'}
    await asyncio.to_thread(_write_manifest, output, result['manifestPath'], result)
    return result
