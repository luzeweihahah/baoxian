"""Assemble retained company materials for the public insurance business entry points."""

import asyncio
import json
import logging
import os
from datetime import date
from functools import cache, lru_cache
from hashlib import sha256
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from .catalog_acceptance import read_catalog_report
from .companies import CompanyNotFoundError
from .company_disclosure_analytics import _quarter_number
from .company_dossier import CompanyDossier, RetainedSecuritiesFilings
from .company_lookup import find_companies
from .company_material_acquisition import CompanyMaterialAcquisition
from .company_material_coverage import CATEGORIES as NATIVE_CATEGORIES, CompanyMaterialCoverage
from .company_product_archive import CompanyProductArchive
from .company_profile import CompanyProfile
from .company_upstream import CompanyUpstream
from .dividend.history import read_dividend_original
from .dividend.official_products import resolve_official_product
from .dividend.queries import DividendHistoryUnavailable, _read, dividend_snapshots, validate_report_year
from .documents import DocumentNotFoundError, DocumentOriginalIntegrityError
from .identity import ManagementPrincipal
from .official_identity import company_product_identities
from .products import MATERIAL_LABELS, ProductNotFoundError
from .tasks import TaskNotFoundError, UPSTREAM_TASK


MaterialCategory = Literal['product_catalog', 'clause', 'prospectus', 'rate_table', 'cash_value_table',
                           'dividend', 'solvency', 'securities_quarterly_report', 'legal_entity',
                           'shareholding', 'institution', 'institution_event']
PositiveId = Annotated[int, Field(gt=0)]
Quarter = Annotated[str, StringConstraints(pattern=r'^[0-9]{4}-Q[1-4]$')]
Year = Annotated[int, Field(ge=1000, le=9999)]
MATERIALS_PATH = '/api/insurance/companies/{company_id}/materials'
ARCHIVE_CATEGORIES = {'product_catalog', 'clause', 'prospectus', 'rate_table', 'cash_value_table'}


class CompanyMaterialsQuery(BaseModel):
    model_config = ConfigDict(extra='forbid')

    categories: Annotated[list[MaterialCategory], Field(min_length=1, max_length=12)] | None = None
    product_id: PositiveId | None = None
    series_name: Annotated[str, StringConstraints(min_length=1, max_length=255)] | None = None
    official_product_name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255)] | None = Field(
        default=None, description='官网红利披露的产品全名。系列名使用 series_name，本地产品版本使用 product_id。')
    report_year: Year | None = None
    dividend_snapshot_id: PositiveId | None = None
    report_period: Quarter | None = None
    receipt_id: PositiveId | None = None
    view: Literal['materials', 'dossier'] = 'materials'
    as_of: date | None = None
    institution_key: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)] | None = None
    start_period: Quarter | None = None
    end_period: Quarter | None = None
    start_year: Year | None = None
    end_year: Year | None = None
    detail: Literal['current_solvency', 'solvency_history', 'coverage'] | None = None
    offset: Annotated[int, Field(ge=0)] = 0

    @model_validator(mode='after')
    def validate_scope(self):
        validate_report_year(self.report_year)
        if self.view != 'dossier' and any(value is not None for value in (
                self.as_of, self.institution_key, self.start_period, self.end_period, self.start_year, self.end_year)):
            raise ValueError('as_of, institution_key and period ranges require view=dossier')
        for start, end in ((self.start_period, self.end_period), (self.start_year, self.end_year)):
            if (start is None) != (end is None) or start is not None and start > end:
                raise ValueError('provide both range endpoints in chronological order')
        if self.start_period is not None:
            _quarter_number(self.start_period)
            if self.report_period is not None:
                raise ValueError('report_period and the quarterly range are alternative filters')
        if (self.start_year is not None and self.start_year <= 1111 <= self.end_year):
            validate_report_year(1111)
        if self.start_year is not None and self.report_year is not None:
            raise ValueError('report_year and the annual range are alternative filters')
        if self.series_name is not None and not self.series_name.strip():
            raise ValueError('series_name must not be blank')
        if self.series_name is not None and self.product_id is not None:
            raise ValueError('product_id and series_name are alternative filters')
        if self.official_product_name is not None and (self.series_name is not None or self.product_id is not None):
            raise ValueError('official_product_name, product_id and series_name are alternative filters')
        if self.report_period is not None and any(value is not None for value in (
                self.product_id, self.series_name, self.official_product_name, self.report_year, self.dividend_snapshot_id)):
            raise ValueError('report_period is a company financial disclosure filter')
        if self.categories is not None:
            if self.report_period is not None and not {'solvency', 'securities_quarterly_report'}.intersection(self.categories):
                raise ValueError('report_period requires a company financial disclosure category')
            if any(value is not None for value in (self.series_name, self.official_product_name,
                                                    self.report_year, self.dividend_snapshot_id)):
                if 'dividend' not in self.categories:
                    raise ValueError('this year, series or snapshot filter requires the dividend category')
        if self.product_id is not None and set(self.categories or ()) == {'solvency'}:
            raise ValueError('solvency reports belong to the company')
        return self


class CompanyMaterialsInput(BaseModel):
    model_config = ConfigDict(extra='forbid')

    company_id: PositiveId
    query: CompanyMaterialsQuery = Field(default_factory=CompanyMaterialsQuery)


class MaterialScope(BaseModel):
    model_config = ConfigDict(extra='allow')

    source: str
    category: MaterialCategory
    unit: str
    observed_count: int
    declared_total: int | None
    denominator_status: str
    status: str
    items: list[dict]


class OfficialProductCandidate(BaseModel):
    official_product_name: str
    product_code: str | None
    evidence: list[dict]


class OfficialProductMatch(BaseModel):
    official_product_name: str
    status: Literal['matched', 'ambiguous', 'unmatched', 'unavailable']
    has_retained_result: bool
    candidates: list[OfficialProductCandidate]


class CoverageResult(BaseModel):
    model_config = ConfigDict(extra='allow')

    scopes: list[MaterialScope]
    official_product_match: OfficialProductMatch | None = None


class ProductArchive(BaseModel):
    series: list[dict]
    pending_attachments: list[dict]
    originals: dict[str, dict]


class MaterialReceipt(BaseModel):
    task_id: int
    company_id: int
    status: str
    product_ids: list[int]
    source: str
    categories: list[str]
    sources: list[dict]
    failures: list[dict]
    units: list[dict]


class CompanyMaterialsResult(BaseModel):
    company: dict
    coverage: CoverageResult
    product_archive: ProductArchive | None
    receipt: MaterialReceipt | None
    citations: list[dict]
    profile: dict | None = None
    quarters: list[dict] | None = None
    dividend_statistics: dict | None = None
    dossier_coverage: dict | None = None
    upstream_versions: list[dict] | None = None
    upstream_reviews: list[dict] | None = None


@lru_cache(maxsize=32)
def _catalog_capture(root, file_signatures):
    return read_catalog_report(root)


def _catalog_signatures(root):
    if not root.is_dir():
        raise FileNotFoundError(root)
    signatures = []
    for path in sorted(root.rglob('*')):
        stat = path.stat()
        signatures.append((str(path.relative_to(root)), stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns))
    return tuple(signatures)


def _unique_citations(company_id, citations):
    unique = {}
    for item in citations:
        category = 'dividend' if item['category'] == 'dividend_statistics' else item['category']
        key = (category, item.get('original_url') or item['receipt_url'])
        citation = dict(item, company_id=company_id)
        previous = unique.get(key)
        if previous is None or citation.get('current') and not previous.get('current'):
            unique[key] = citation
    return list(unique.values())


def _runtime_catalog_scopes(captures):
    seen = set()
    observations = [(task_id, entry) for task_id, entries in captures for entry in entries]
    for task_id, entry in sorted(observations, key=lambda item: (item[1].get('observedAt', ''), item[0]), reverse=True):
        if all(key in entry for key in ('sourceUrl', 'unit', 'observedAt', 'complete')):
            parent = entry.get('parent')
            key = (entry['catalogKey'], entry['sourceUrl'], json.dumps(parent, sort_keys=True), entry['targeted'])
            if key in seen:
                continue
            seen.add(key)
            total = None if entry['targeted'] else entry['declaredTotal']
            yield dict(source='official_catalog', category='product_catalog', unit=entry['unit'],
                       observed_count=entry['observedCount'], declared_total=total, observed_at=entry['observedAt'],
                       denominator_status='unknown' if total is None else 'declared',
                       status='failed' if entry.get('failures') and not entry['observedPages']
                       else 'observed' if entry['complete'] else 'partial', items=[],
                       scope=dict(catalog_key=entry['catalogKey'], sales_status=entry['salesStatus'],
                                  parent=parent, targeted=entry['targeted']),
                       evidence=dict(url=entry['sourceUrl'], task_id=task_id, failures=entry.get('failures', []),
                                     reported_pages=entry['reportedPages'], observed_pages=entry['observedPages']))


def _matches_upstream(version, query):
    if query.official_product_name is not None:
        # Name resolution uses the company-scoped dividend catalog and rate associations.
        return False
    category, period = version['category'], version['report_period']
    if query.categories is not None and category not in query.categories:
        return False
    if query.report_period is not None and period != query.report_period:
        return False
    if query.start_period is not None and category in {'solvency', 'securities_quarterly_report'}:
        if period is None or not query.start_period <= period <= query.end_period:
            return False
    ownership = version.get('ownership', {})
    if query.product_id is not None and query.product_id not in ownership.get('product_ids', []):
        return False
    if query.series_name is not None and query.series_name != ownership.get('series_name'):
        return False
    if query.dividend_snapshot_id is not None and query.dividend_snapshot_id != ownership.get('snapshot_id'):
        return False
    if query.institution_key is not None and category in {'institution', 'institution_event'}:
        return query.institution_key == ownership.get('institution_key')
    if query.report_year is not None:
        return category == 'dividend' and period == str(query.report_year)
    if query.start_year is not None and category == 'dividend':
        return period is not None and str(query.start_year) <= period <= str(query.end_year)
    return True


def _upstream_scopes(versions):
    for row in versions:
        if not row['current'] or not row['coverage']:
            continue
        coverage = row['coverage']
        yield dict(**coverage, source=row['source'], category=row['category'], observed_at=row['fetched_at'],
                   denominator_status='unknown' if coverage['declared_total'] is None else 'declared',
                   scope=dict(source_scope=row['source_scope'], report_period=row['report_period'],
                              record_key=row['record_key']),
                   items=[], evidence=dict(version_id=row['id'], sha256=row['sha256'],
                                           source_url=row['source_url'], original_url=row['original_url']))


def _merge_solvency(retained, versions, gaps=()):
    def identity(report):
        source = report['original']
        return (report['candidate'].get('candidateId'), report['candidate']['version'],
                source['url'] if source else None, source['sha256'] if source else None)

    reports = {identity(report): report for report in retained}
    for row in versions:
        receipt = row['facts'].get('solvency_receipt') if row['category'] == 'solvency' else None
        if receipt is not None:
            report = dict(receipt, resultPath=f"upstream:{row['id']}", capturedAt=row['fetched_at'],
                          original=dict(receipt['original'], original_url=row['original_url']))
            reports[identity(report)] = report
    for gap in gaps:
        if gap['category'] != 'solvency' or not gap.get('candidate'):
            continue
        candidate = gap['candidate']
        report = dict(companyId=gap['company_id'], candidate=candidate, status='acquisition_failed',
                      capturedAt=gap['fetched_at'], original=None, facts={}, issues=gap.get('issues', []),
                      resultPath=f"upstream-failure:{gap['task_id']}:{candidate['candidateId']}")
        reports[identity(report)] = report
    return list(reports.values())


class RetainedSolvencyReports:
    """Read UP-05 receipt directories configured by the operator."""

    def __init__(self, roots=()):
        self.roots = tuple(Path(root).expanduser().resolve() for root in roots)

    def scan(self, company_id, *, discoveries=False):
        records, failures = [], []
        for index, root in enumerate(self.roots, 1):
            if not root.is_dir():
                failures.append(dict(retained_source=index, code='solvency_directory_unavailable'))
                continue
            paths = sorted((root / ('d' if discoveries else 'a')).glob('*.json'))
            for path in paths:
                try:
                    report = json.loads(path.read_bytes())
                    if report['companyId'] != company_id:
                        continue
                    kind = report['kind'] if discoveries else report['candidate']['kind']
                    if kind == 'solvency':
                        records.append((root, report))
                except (OSError, ValueError, LookupError, TypeError) as error:
                    logging.getLogger(__name__).warning('偿付留存回执不可读 %s: %s', path, error)
                    failures.append(dict(retained_source=index, code='solvency_receipt_unavailable'))
        return records, failures

    def read(self, company_id):
        return iter(self.scan(company_id)[0])

    def discoveries(self, company_id):
        return (report for _, report in self.scan(company_id, discoveries=True)[0])

    def original(self, company_id, digest):
        for root, report in self.read(company_id):
            source = report['original']
            if source and source['sha256'] == digest:
                path = (root / source['path']).resolve()
                if not path.is_relative_to(root / 's'):
                    raise DocumentOriginalIntegrityError(digest)
                try:
                    body = path.read_bytes()
                except FileNotFoundError as error:
                    raise DocumentOriginalIntegrityError(digest) from error
                if sha256(body).hexdigest() != digest or len(body) != source['sizeBytes']:
                    raise DocumentOriginalIntegrityError(digest)
                return body
        raise DocumentNotFoundError(digest)


def _public_source(row, base):
    source = {key: value for key, value in row.items() if key not in {'storageKey', 'snapshotKey'}}
    if row.get('sha256') and row.get('documentId') is not None:
        source['original_url'] = f"{base}/originals/{row['documentId']}"
    if row.get('snapshot_id') is not None:
        source['original_url'] = f"{base}/dividend-originals/{row['snapshot_id']}"
    if row.get('version_id') is not None:
        source['original_url'] = f"{base}/upstream-originals/{row['version_id']}"
    return source


def _coverage_citations(coverage, base):
    citations = {}

    def cite_dividend(evidence):
        snapshot_id = evidence['snapshot_id']
        source = evidence['source']
        key = ('dividend', snapshot_id)
        citation = citations.setdefault(key, dict(kind='company_materials', category='dividend',
            snapshot_id=snapshot_id, version=evidence['version'], current=evidence['current'],
            sha256=source.get('sha256'), source_url=source.get('url'), fetched_at=evidence['captured_at'],
            original_url=f'{base}/dividend-originals/{snapshot_id}'))
        evidence['original_url'] = citation['original_url']

    for scope in coverage['scopes']:
        for item in scope['items']:
            evidence = item['evidence'] or {}
            if scope['category'] == 'dividend' and 'snapshot_id' in evidence:
                cite_dividend(evidence)
            if scope['category'] == 'solvency' and evidence.get('original'):
                source = evidence['original']
                key = ('solvency', evidence['resultPath'])
                original_url = source.get('original_url') or f"{base}/solvency-originals/{source['sha256']}"
                evidence['original'] = {**source, 'original_url': original_url}
                citations[key] = dict(kind='company_materials', category='solvency',
                    report_period=scope['report_period'], version=evidence['candidate']['version'],
                    current=item['current'], sha256=source['sha256'], source_url=source['url'],
                    fetched_at=evidence.get('capturedAt'), original_url=original_url)
    for candidate in coverage.get('official_product_match', {}).get('candidates', []):
        for evidence in candidate['evidence']:
            cite_dividend(evidence)
    return list(citations.values())


def _archive_citations(archive, base, categories):
    originals = {}
    citations = []
    for series in archive['series']:
        for version in series['versions']:
            if 'product_catalog' not in categories:
                version['attachments'] = [item for item in version['attachments'] if item['type'] in categories]
            for attachment in version['attachments']:
                for original in attachment['originals']:
                    original_url = f"{base}/originals/{original['document_id']}"
                    original['original_url'] = original_url
                    for source in original['sources']:
                        source.pop('snapshot_key', None)
                    digest = original['sha256']
                    originals[digest] = {key: value for key, value in archive['originals'][digest].items()
                                         if key != 'storage_key'}
                    citations.append(dict(kind='company_materials', category=attachment['type'],
                        product_id=version['product_id'], filing_number=version['filing_number'],
                        document_id=original['document_id'], version_status=original['status'], sha256=digest,
                        sources=original['sources'], original_url=original_url))
    if 'product_catalog' not in categories:
        archive['pending_attachments'] = [item for item in archive['pending_attachments']
                                           if item['type'] in categories]
    for original in archive['pending_attachments']:
        digest = original['sha256']
        original['original_url'] = f"{base}/originals/{original['document_id']}"
        for source in original['sources']:
            source.pop('snapshot_key', None)
        originals[digest] = {key: value for key, value in archive['originals'][digest].items() if key != 'storage_key'}
    archive['originals'] = originals
    return citations


class CompanyMaterials:
    def __init__(self, companies, products, documents, tasks, dividend_history, *, solvency=None, catalog_roots=(),
                 profile=None, securities=None, upstream=None):
        self.companies = companies
        self.products = products
        self.documents = documents
        self.dividend_history = dividend_history
        self.solvency = solvency or RetainedSolvencyReports()
        self.dossier = CompanyDossier(companies, dividend_history, self.solvency, profile, securities)
        self.catalog_roots = tuple(Path(root).expanduser() for root in catalog_roots)
        self.upstream = upstream
        self.archive = CompanyProductArchive(companies, products, documents)
        self.acquisition = CompanyMaterialAcquisition(companies, products, tasks, documents) if tasks is not None else None

    @classmethod
    def from_env(cls, env, companies, products, documents, tasks, dividend_history):
        def roots(setting):
            return [part.strip() for part in env.get(setting, '').split(os.pathsep) if part.strip()]

        return cls(companies, products, documents, tasks, dividend_history,
                   solvency=RetainedSolvencyReports(roots('BAOXIAN_SOLVENCY_RECEIPT_DIRS')),
                   catalog_roots=roots('BAOXIAN_CATALOG_RECEIPT_DIRS'),
                   profile=CompanyProfile(env['DATABASE_URL'], documents.storage),
                   securities=RetainedSecuritiesFilings(env.get('BAOXIAN_SECURITIES_FILINGS_MANIFEST', '').strip()),
                   upstream=CompanyUpstream(env['DATABASE_URL'], tasks, documents.storage))

    async def find_companies(self, query):
        return await asyncio.to_thread(find_companies, self.companies, self.dossier.profile, query)

    def _read_coverage(self, company_id, query, load_snapshots, versions, gaps):
        categories = None if query.categories is None else [kind for kind in query.categories if kind in NATIVE_CATEGORIES]
        has_dividend_filter = any(value is not None for value in (
            query.series_name, query.official_product_name, query.report_year, query.dividend_snapshot_id))
        if has_dividend_filter:
            categories = ['dividend']
        if query.report_period is not None and (categories is None or 'solvency' in categories):
            categories = ['solvency']
        if query.view == 'dossier' and categories is None:
            categories = ['product_catalog', 'clause', 'prospectus', 'rate_table', 'cash_value_table']
        catalogs = []
        catalog_failures = []
        if query.product_id is None and (categories is None or 'product_catalog' in categories) and self.catalog_roots:
            company = next((row for row in self.companies.list() if row['id'] == company_id), None)
            if company is None:
                raise CompanyNotFoundError(company_id)
            for index, root in enumerate(self.catalog_roots, 1):
                try:
                    report = _catalog_capture(root, _catalog_signatures(root))
                except (OSError, ValueError, LookupError, TypeError) as error:
                    logging.getLogger(__name__).warning('目录留存不可读 %s: %s', root, error)
                    catalog_failures.append(dict(source='official_catalog', category='product_catalog',
                        unit='directory_row', observed_count=0, declared_total=None, denominator_status='unknown',
                        status='failed', items=[], evidence=dict(retained_source=index, code='catalog_unavailable')))
                    continue
                if report['binding']['company'] == company['name']:
                    catalogs.append(report)
        reports, solvency_failures = [], []
        if (categories is None or 'solvency' in categories) and query.product_id is None:
            records, solvency_failures = self.solvency.scan(company_id)
            reports = _merge_solvency((report for _, report in records), versions, gaps)
        coverage = CompanyMaterialCoverage(self.companies, self.products, self.dividend_history,
                                           catalog_reports={company_id: catalogs},
                                           solvency_reports={company_id: reports})
        result = coverage.read(company_id, categories=categories, product_id=query.product_id,
                             series_name=query.series_name, report_year=query.report_year,
                             report_period=query.report_period, dividend_snapshot_id=query.dividend_snapshot_id,
                             start_year=query.start_year, end_year=query.end_year, load_snapshots=load_snapshots,
                             official_product=query.official_product_name is not None)
        captures = []
        if (query.product_id is None and (categories is None or 'product_catalog' in categories)
                and self.upstream is not None and self.upstream.tasks is not None):
            captures = list(_runtime_catalog_scopes(self.upstream.tasks.company_catalog_captures(company_id)))
        if captures or catalog_failures:
            result['scopes'] = [scope for scope in result['scopes'] if
                                (scope['source'], scope['status']) != ('official_catalog', 'coverage_unknown')]
            result['scopes'].extend(captures + catalog_failures)
        if solvency_failures:
            result['scopes'].append(dict(source='official_solvency_reports', category='solvency',
                unit='report_version', observed_count=0, declared_total=None, denominator_status='unknown',
                status='failed', items=[], evidence=dict(failures=solvency_failures)))
        return result

    def _read_dossier(self, company, query, base, load_snapshots, versions, gaps):
        product, identities = None, None
        if query.product_id is not None:
            records = self.products.list_catalog_products(company['id'])
            product = next((item for item in records if item['id'] == query.product_id), None)
            if product is None:
                raise ProductNotFoundError(query.product_id)
            identities = company_product_identities(records)
        retained, failures = self.solvency.scan(company['id'])
        reports = _merge_solvency((report for _, report in retained), versions, gaps)
        filings = []
        for row in versions:
            filing = row['facts'].get('securities_filing') if row['category'] == 'securities_quarterly_report' else None
            if filing and row['current']:
                filings.append(dict(filing, original=dict(filing['original'], original_url=row['original_url'])))
        return self.dossier.read(company, query, base, load_snapshots=load_snapshots,
                                 product=product, identities=identities, reports=reports, solvency_failures=failures,
                                 upstream_filings=filings)

    async def read(self, company_id, query, *, principal=ManagementPrincipal()):
        saved = None
        if query.receipt_id is not None:
            if self.acquisition is None:
                raise TaskNotFoundError(query.receipt_id)
            saved = await self.acquisition.read(query.receipt_id, company_id=company_id, product_id=query.product_id,
                                                principal=principal)
        @cache
        def load_official_product():
            return resolve_official_product(self.dividend_history, company_id, query.official_product_name,
                                            query.dividend_snapshot_id)

        @cache
        def load_snapshots():
            if query.official_product_name is not None:
                return load_official_product()[1]
            return dividend_snapshots(self.dividend_history, company_id, query.dividend_snapshot_id,
                                      series_name=query.series_name)

        base = MATERIALS_PATH.format(company_id=company_id)
        versions = []
        if self.upstream is not None:
            versions = await asyncio.to_thread(self.upstream.versions, company_id)
            versions = [version for version in versions if _matches_upstream(version, query)]
            for version in versions:
                version['original_url'] = f"{base}/upstream-originals/{version['id']}"
        gaps, reviews = [], []
        if self.upstream is not None and self.upstream.reviews is not None:
            reviews = await asyncio.to_thread(self.upstream.reviews.list, company_id)
        resolved = {review['id'] for review in reviews if review['status'] == 'resolved'}
        if self.upstream is not None and self.upstream.tasks is not None:
            failures = await asyncio.to_thread(self.upstream.tasks.company_upstream_gaps, company_id)
            gaps = [dict(gap, company_id=company_id) for gap in failures
                    if gap.get('review_id') not in resolved and _matches_upstream(gap, query)]
        coverage = await asyncio.to_thread(self._read_coverage, company_id, query, load_snapshots, versions, gaps)
        if query.official_product_name is not None:
            if any(scope['status'] == 'unavailable' for scope in coverage['scopes']):
                match = dict(official_product_name=query.official_product_name, status='unavailable', candidates=[])
            else:
                match, _ = load_official_product()
            coverage['official_product_match'] = dict(match, has_retained_result=any(
                scope['items'] for scope in coverage['scopes'] if scope['source'] == 'official_dividend_rates'))
        citations = _coverage_citations(coverage, base)
        company = dict(id=company_id, name=coverage['company_name'])
        categories = {scope['category'] for scope in coverage['scopes']}
        archive, receipt = None, None
        if categories & ARCHIVE_CATEGORIES or query.product_id is not None:
            archive = await self.archive.read(company_id, product_id=query.product_id)
            archive.pop('company')
            citations.extend(_archive_citations(archive, base, categories))
        if saved is not None:
            scope = saved['scope']
            acquisition = scope.get('acquisition', {'source': 'official_documents', 'categories': list(MATERIAL_LABELS)})
            if saved['type'] == UPSTREAM_TASK:
                acquisition = dict(source=UPSTREAM_TASK, categories=sorted({
                    scope['upstreamSources'][unit['unitKey']]['category'] for unit in saved['units']
                }))
            receipt = dict(task_id=saved['taskId'], company_id=company_id, status=saved['status'],
                           product_ids=[item['id'] for item in scope.get('products', ())],
                           source=acquisition['source'], categories=acquisition['categories'],
                           sources=[_public_source(row, base) for row in saved['sources']], failures=saved['failures'],
                           units=saved.get('units', []))
            citations.append(dict(kind='company_materials', category='acquisition', company_id=company_id,
                                  task_id=receipt['task_id'], status=receipt['status'],
                                  receipt_url=f"{base}?receipt_id={receipt['task_id']}"))
        dossier = {}
        if query.view == 'dossier':
            dossier, sources = await asyncio.to_thread(self._read_dossier, company, query, base, load_snapshots, versions, gaps)
            citations.extend(sources)
        upstream = {}
        if self.upstream is not None:
            for version in versions:
                citations.append(dict(kind='company_materials', version_id=version['id'], **{
                    key: version[key] for key in ('category', 'sha256', 'source_url', 'fetched_at', 'original_url', 'current')
                }))
            coverage['scopes'].extend(_upstream_scopes(versions))
            coverage['scopes'].extend(
                dict(source=gap['source'], category=gap['category'], unit='source_record', observed_count=0,
                     declared_total=None, denominator_status='unknown', observed_at=gap.get('fetched_at'),
                     status='partial' if gap['state'] == 'partial_failed' else 'failed', items=[],
                     scope=dict(source_scope=gap['source_scope'], report_period=gap['report_period']),
                     evidence=dict(task_id=gap['task_id'], source_url=gap.get('target') or gap['source_url'],
                                   reason=gap['reason'], **({'review_id': gap['review_id']} if gap.get('review_id') else {})))
                for gap in gaps if not gap.get('candidate')
            )
            upstream['upstream_versions'] = versions
            if self.upstream.reviews is not None:
                upstream['upstream_reviews'] = [
                    dict({key: review[key] for key in ('id', 'status', 'task_id', 'kind', 'scope')},
                         evidence={key: review['evidence'][key] for key in ('reason', 'sha256', 'fetched_at', 'fields')
                                   if key in review['evidence']})
                    for review in reviews if _matches_upstream(review['scope'], query)
                    and (saved is None or review['task_id'] == saved['taskId']
                         or any(failure.get('review_id') == review['id'] for failure in saved['failures']))
                ]
        return CompanyMaterialsResult(company=company, coverage=coverage, product_archive=archive, receipt=receipt,
                                      citations=_unique_citations(company_id, citations), **dossier,
                                      **upstream).model_dump(mode='json', exclude_unset=True)

    async def read_upstream_original(self, company_id, version_id):
        if self.upstream is None:
            raise DocumentNotFoundError(version_id)
        return await self.upstream.original(company_id, version_id)

    async def read_product_original(self, company_id, document_id):
        return await self.archive.read_original(company_id, document_id)

    async def read_dividend_original(self, company_id, snapshot_id):
        snapshots = await asyncio.to_thread(_read, self.dividend_history, company_id, snapshot_id=snapshot_id)
        source = next((row['source'] for row in snapshots if row['companyId'] == company_id and row['id'] == snapshot_id),
                      None)
        if source is None or 'storageKey' not in source:
            raise DocumentNotFoundError(snapshot_id)
        try:
            return await read_dividend_original(self.documents.storage, source)
        except ValueError as error:
            raise DocumentOriginalIntegrityError(snapshot_id) from error

    async def read_solvency_original(self, company_id, digest):
        return await asyncio.to_thread(self.solvency.original, company_id, digest)
