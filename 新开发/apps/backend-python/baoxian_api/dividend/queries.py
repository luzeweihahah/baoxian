"""Read published dividend facts from the current or explicitly selected snapshot."""

from collections import Counter, defaultdict
from decimal import Decimal, localcontext
from typing import Literal

from pydantic import BaseModel
from pymysql.err import ProgrammingError

from ..companies import CompanyNotFoundError
from ..company_adapter import normalize_text
from ..official_identity import _association_code
from .aia import RATES_URL


DataKind = Literal['public_historical_disclosure']
Scope = Literal['product', 'series']
DATA_KIND = 'public_historical_disclosure'


class DividendHistoryUnavailable(Exception):
    code = 'dividend_history_unavailable'
    message = '历史红利快照服务未就绪。'


def validate_report_year(year):
    if year == 1111:
        raise ValueError('1111 为累计期标记，请提供报告年度')
    return year


def _read(store, company_id, **filters):
    if store is None:
        raise DividendHistoryUnavailable()
    try:
        return store.read(company_id, **filters)
    except ProgrammingError as error:
        if error.args[0] != 1146:
            raise
        raise DividendHistoryUnavailable() from error


class Disclosure(BaseModel):
    snapshot_id: int
    version: int
    current: bool
    query_name: str
    captured_at: str
    source: dict


class DisclosureBlock(Disclosure):
    scope: Scope
    locator: str
    matched_product: dict | None
    rows: list[dict]


class DividendHistory(BaseModel):
    data_kind: DataKind
    status: Literal['available', 'no_verified_product_disclosure', 'no_series_disclosure']
    company_id: int | None
    product_id: int | None = None
    series_name: str | None = None
    report_year: int | None
    snapshot_id: int | None
    disclosures: list[DisclosureBlock]


class SampleEvidence(BaseModel):
    snapshot_id: int
    locator: str
    rate: dict


class DividendSample(BaseModel):
    query_name: str
    status: str
    percent: str | None
    evidence: list[SampleEvidence]


class DividendGroup(BaseModel):
    scope: Scope
    kind: str
    basis: Literal['yearly', 'matrix']
    policy_effective_year: int | None
    account: str | None
    bonus_source: str | None
    observed_count: int
    sample_count: int
    mean_percent: str | None
    exclusions: dict[str, int]
    samples: list[DividendSample]


class DividendSummary(BaseModel):
    data_kind: DataKind
    status: Literal['available', 'no_annual_disclosures']
    company_id: int
    report_year: int
    coverage: Literal['stored_current_snapshots_only']
    sample_unit: Literal['official_query_option_per_classification']
    sources: list[Disclosure]
    groups: list[DividendGroup]


def _source(snapshot):
    public_fields = ('key', 'url', 'page_url', 'company', 'method', 'request', 'sha256', 'bytes',
                     'catalogSnapshotId', 'catalogOptionLocator', 'component_url', 'yearSnapshotId')
    return dict(snapshot_id=snapshot['id'], version=snapshot['version'],
                current=snapshot['current'], query_name=snapshot['productName'], captured_at=snapshot['capturedAt'],
                source={key: snapshot['source'][key] for key in public_fields if key in snapshot['source']})


def _blocks(snapshots, company_id, report_year, *, series_name=None):
    for snapshot in snapshots:
        name = snapshot['productName']
        if (snapshot['companyId'] != company_id or not name or snapshot['source']['url'] != RATES_URL
                or (series_name is not None and name != series_name)):
            continue
        associations = {item['locator']: item for item in snapshot['association']
                        if item['companyId'] == company_id and item['productName'] == name
                        and item['sourceUrl'] == snapshot['source']['url']
                        and item['scope'] in ('series', 'product')}
        rows_by_block = defaultdict(list)
        for row in snapshot['rows']:
            locator, _, _ = row['locator'].partition('/yearAccountList/')
            if (locator in associations and row['product_name'] == name
                    and (report_year is None
                         or (row['period_kind'] == 'annual' and row['report_year'] == report_year))):
                rows_by_block[locator].append(row)
        for locator, rows in rows_by_block.items():
            association = associations[locator]
            if series_name is None or association['scope'] == 'series':
                yield _source(snapshot), association, rows


def _matched_member(association, product, filing, filing_issue):
    product_id = product['id']
    allowed = ('matched', 'partial') if association['scope'] == 'series' else ('matched',)
    if association['status'] not in allowed or product_id not in association['productIds']:
        return None
    for member in association['members']:
        if member['status'] != 'matched' or member['productIds'] != [product_id]:
            continue
        for candidate in member['candidates']:
            if candidate['productId'] != product_id or candidate['filingNumber'] != filing:
                continue
            if filing is None and (member['reason'] != 'unique_name'
                                   or filing_issue != 'association_filing_missing'
                                   or normalize_text(candidate['name']) != normalize_text(product['name'])):
                continue
            return dict(product_id=product_id, filing_number=filing, reason=member['reason'],
                        filing_evidence=candidate.get('filingEvidence', []),
                        catalog_rows=member.get('catalogRows', []))
    return None


def product_dividends(store, products, product_id, report_year, snapshot_id):
    product = products.get(product_id)
    company_id = product.get('companyId')
    disclosures = []
    if company_id is not None:
        snapshots = _read(store, company_id, product_id=product_id, snapshot_id=snapshot_id)
        if snapshots:
            identities = products.list_catalog_products(company_id, product_id=product_id)
            for identity in identities:
                if identity['id'] != product_id:
                    continue
                filing, issue = _association_code(identity)
                for source, association, rows in _blocks(snapshots, company_id, report_year):
                    member = _matched_member(association, identity, filing, issue)
                    if member is not None:
                        disclosures.append(dict(source, scope=association['scope'], locator=association['locator'],
                                                matched_product=member, rows=rows))
    return dict(data_kind=DATA_KIND, company_id=company_id, product_id=product_id,
                report_year=report_year, snapshot_id=snapshot_id, disclosures=disclosures,
                status='available' if disclosures else 'no_verified_product_disclosure')


def _require_company(companies, company_id):
    if not any(company['id'] == company_id for company in companies.list()):
        raise CompanyNotFoundError(company_id)


def series_dividends(store, companies, company_id, series_name, report_year, snapshot_id):
    _require_company(companies, company_id)
    snapshots = _read(store, company_id, name=series_name, snapshot_id=snapshot_id)
    disclosures = [dict(source, scope='series', locator=association['locator'], matched_product=None, rows=rows)
                   for source, association, rows in _blocks(snapshots, company_id, report_year, series_name=series_name)]
    return dict(data_kind=DATA_KIND, company_id=company_id, series_name=series_name,
                report_year=report_year, snapshot_id=snapshot_id, disclosures=disclosures,
                status='available' if disclosures else 'no_series_disclosure')


def _sample(query_name, evidence):
    values = {Decimal(cell['rate']['percent']) for cell in evidence if cell['rate']['status'] == 'published'}
    states = {cell['rate']['status'] for cell in evidence}
    value = None
    if len(values) > 1 or (values and 'not_applicable' in states):
        status = 'conflicting_disclosure'
    elif values:
        status, value = 'published', next(iter(values))
    else:
        status = next(state for state in ('unrecognized', 'not_applicable', 'not_disclosed') if state in states)
    return dict(query_name=query_name, status=status, percent=_percent(value), evidence=evidence)


def _percent(value):
    return None if value is None else format(value.normalize(), 'f')


def company_dividend_summary(store, companies, company_id, report_year):
    _require_company(companies, company_id)
    sources = {}
    groups = defaultdict(lambda: defaultdict(list))
    snapshots = _read(store, company_id)
    for source, association, rows in _blocks(snapshots, company_id, report_year):
        sources[source['snapshot_id']] = source
        for row in rows:
            for kind, rate in row['rates'].items():
                key = (association['scope'], kind, row['layout'], row['policy_effective_year'],
                       row['account'], row['bonus_source'])
                groups[key][source['query_name']].append(
                    dict(snapshot_id=source['snapshot_id'], locator=row['locator'], rate=rate))
    result = []
    for key, records in groups.items():
        scope, kind, basis, effective_year, account, bonus_source = key
        samples = [_sample(name, cells) for name, cells in records.items()]
        values = [Decimal(sample['percent']) for sample in samples if sample['status'] == 'published']
        with localcontext() as context:
            context.prec = 28
            mean = _percent(sum(values) / len(values)) if values else None
        result.append(dict(scope=scope, kind=kind, basis=basis, policy_effective_year=effective_year,
                           account=account, bonus_source=bonus_source, observed_count=len(samples),
                           sample_count=len(values), mean_percent=mean, samples=samples,
                           exclusions=dict(Counter(s['status'] for s in samples if s['status'] != 'published'))))
    return dict(data_kind=DATA_KIND, company_id=company_id, report_year=report_year,
                status='available' if result else 'no_annual_disclosures', coverage='stored_current_snapshots_only',
                sample_unit='official_query_option_per_classification', sources=list(sources.values()), groups=result)
