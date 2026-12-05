"""Assemble retained company materials for the public insurance business entry points."""

import asyncio
import json
import os
from datetime import date
from functools import cache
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
from .company_material_coverage import CompanyMaterialCoverage
from .company_product_archive import CompanyProductArchive
from .company_profile import CompanyProfile
from .dividend.history import read_dividend_original
from .dividend.queries import _read, dividend_snapshots, validate_report_year
from .documents import DocumentNotFoundError, DocumentOriginalIntegrityError
from .identity import ManagementPrincipal
from .official_identity import company_product_identities
from .products import MATERIAL_LABELS, ProductNotFoundError
from .tasks import TaskNotFoundError


MaterialCategory = Literal['product_catalog', 'clause', 'prospectus', 'rate_table', 'cash_value_table',
                           'dividend', 'solvency']
PositiveId = Annotated[int, Field(gt=0)]
Quarter = Annotated[str, StringConstraints(pattern=r'^[0-9]{4}-Q[1-4]$')]
Year = Annotated[int, Field(ge=1000, le=9999)]
MATERIALS_PATH = '/api/insurance/companies/{company_id}/materials'
ARCHIVE_CATEGORIES = {'product_catalog', 'clause', 'prospectus', 'rate_table', 'cash_value_table'}


class CompanyMaterialsQuery(BaseModel):
    model_config = ConfigDict(extra='forbid')

    categories: Annotated[list[MaterialCategory], Field(min_length=1, max_length=7)] | None = None
    product_id: PositiveId | None = None
    series_name: Annotated[str, StringConstraints(min_length=1, max_length=255)] | None = None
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
        if self.report_period is not None and any(value is not None for value in (
                self.product_id, self.series_name, self.report_year, self.dividend_snapshot_id)):
            raise ValueError('report_period is a company solvency filter')
        category = ('solvency' if self.report_period is not None else 'dividend'
                    if any(value is not None for value in (
                        self.series_name, self.report_year, self.dividend_snapshot_id)) else None)
        if category and self.categories is not None and category not in self.categories:
            raise ValueError(f'this period, series or snapshot filter requires the {category} category')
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


class CoverageResult(BaseModel):
    model_config = ConfigDict(extra='allow')

    scopes: list[MaterialScope]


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


class RetainedSolvencyReports:
    """Read UP-05 receipt directories configured by the operator."""

    def __init__(self, roots=()):
        self.roots = tuple(Path(root).expanduser().resolve() for root in roots)

    def read(self, company_id):
        for root in self.roots:
            if not root.is_dir():
                raise FileNotFoundError(root)
            paths = sorted((root / 'a').glob('*.json'))
            for path in paths:
                report = json.loads(path.read_bytes())
                if report['companyId'] == company_id and report['candidate']['kind'] == 'solvency':
                    yield root, report

    def discoveries(self, company_id):
        for root in self.roots:
            if not root.is_dir():
                raise FileNotFoundError(root)
            for path in sorted((root / 'd').glob('*.json')):
                report = json.loads(path.read_bytes())
                if report['companyId'] == company_id and report['kind'] == 'solvency':
                    yield report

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
    return source


def _coverage_citations(coverage, base):
    citations = {}
    for scope in coverage['scopes']:
        for item in scope['items']:
            evidence = item['evidence'] or {}
            if scope['category'] == 'dividend' and 'snapshot_id' in evidence:
                snapshot_id = evidence['snapshot_id']
                source = evidence['source']
                key = ('dividend', snapshot_id)
                citation = citations.setdefault(key, dict(kind='company_materials', category='dividend',
                    snapshot_id=snapshot_id, version=evidence['version'], current=evidence['current'],
                    sha256=source.get('sha256'), source_url=source.get('url'), fetched_at=evidence['captured_at'],
                    original_url=f'{base}/dividend-originals/{snapshot_id}'))
                evidence['original_url'] = citation['original_url']
            if scope['category'] == 'solvency' and evidence.get('original'):
                source = evidence['original']
                key = ('solvency', evidence['resultPath'])
                original_url = f"{base}/solvency-originals/{source['sha256']}"
                evidence['original'] = {**source, 'original_url': original_url}
                citations[key] = dict(kind='company_materials', category='solvency',
                    report_period=scope['report_period'], version=evidence['candidate']['version'],
                    current=item['current'], sha256=source['sha256'], source_url=source['url'],
                    fetched_at=evidence.get('capturedAt'), original_url=original_url)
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
                 profile=None, securities=None):
        self.companies = companies
        self.products = products
        self.documents = documents
        self.dividend_history = dividend_history
        self.solvency = solvency or RetainedSolvencyReports()
        self.dossier = CompanyDossier(companies, dividend_history, self.solvency, profile, securities)
        self.catalog_roots = tuple(Path(root).expanduser() for root in catalog_roots)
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
                   securities=RetainedSecuritiesFilings(env.get('BAOXIAN_SECURITIES_FILINGS_MANIFEST', '').strip()))

    async def find_companies(self, query):
        return await asyncio.to_thread(find_companies, self.companies, self.dossier.profile, query)

    def _read_coverage(self, company_id, query, load_snapshots):
        categories = query.categories
        has_dividend_filter = any(value is not None for value in (
            query.series_name, query.report_year, query.dividend_snapshot_id))
        if has_dividend_filter:
            categories = ['dividend']
        if query.report_period is not None:
            categories = ['solvency']
        if query.view == 'dossier' and categories is None:
            categories = ['product_catalog', 'clause', 'prospectus', 'rate_table', 'cash_value_table']
        catalogs = []
        if query.product_id is None and (categories is None or 'product_catalog' in categories) and self.catalog_roots:
            company = next((row for row in self.companies.list() if row['id'] == company_id), None)
            if company is None:
                raise CompanyNotFoundError(company_id)
            for root in self.catalog_roots:
                report = read_catalog_report(root)
                if report['binding']['company'] == company['name']:
                    catalogs.append(report)
        reports = ([report for _, report in self.solvency.read(company_id)]
                   if (categories is None or 'solvency' in categories) and query.product_id is None else [])
        coverage = CompanyMaterialCoverage(self.companies, self.products, self.dividend_history,
                                           catalog_reports={company_id: catalogs},
                                           solvency_reports={company_id: reports})
        return coverage.read(company_id, categories=categories, product_id=query.product_id,
                             series_name=query.series_name, report_year=query.report_year,
                             report_period=query.report_period, dividend_snapshot_id=query.dividend_snapshot_id,
                             start_year=query.start_year, end_year=query.end_year, load_snapshots=load_snapshots)

    def _read_dossier(self, company, query, base, load_snapshots):
        product, identities = None, None
        if query.product_id is not None:
            records = self.products.list_catalog_products(company['id'])
            product = next((item for item in records if item['id'] == query.product_id), None)
            if product is None:
                raise ProductNotFoundError(query.product_id)
            identities = company_product_identities(records)
        return self.dossier.read(company, query, base, load_snapshots=load_snapshots,
                                 product=product, identities=identities)

    async def read(self, company_id, query, *, principal=ManagementPrincipal()):
        saved = None
        if query.receipt_id is not None:
            if self.acquisition is None:
                raise TaskNotFoundError(query.receipt_id)
            saved = await self.acquisition.read(query.receipt_id, company_id=company_id, product_id=query.product_id,
                                                principal=principal)
        @cache
        def load_snapshots():
            return dividend_snapshots(self.dividend_history, company_id, query.dividend_snapshot_id,
                                      series_name=query.series_name)

        coverage = await asyncio.to_thread(self._read_coverage, company_id, query, load_snapshots)
        base = MATERIALS_PATH.format(company_id=company_id)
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
            receipt = dict(task_id=saved['taskId'], company_id=company_id, status=saved['status'],
                           product_ids=[item['id'] for item in scope['products']],
                           source=acquisition['source'], categories=acquisition['categories'],
                           sources=[_public_source(row, base) for row in saved['sources']], failures=saved['failures'],
                           units=saved.get('units', []))
            citations.append(dict(kind='company_materials', category='acquisition', company_id=company_id,
                                  task_id=receipt['task_id'], status=receipt['status'],
                                  receipt_url=f"{base}?receipt_id={receipt['task_id']}"))
        dossier = {}
        if query.view == 'dossier':
            dossier, sources = await asyncio.to_thread(self._read_dossier, company, query, base, load_snapshots)
            citations.extend(sources)
        return CompanyMaterialsResult(company=company, coverage=coverage, product_archive=archive, receipt=receipt,
                                      citations=citations, **dossier).model_dump(mode='json', exclude_unset=True)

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
