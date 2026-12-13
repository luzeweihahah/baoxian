"""Read published dividend facts from the current or explicitly selected snapshot."""

from collections import Counter, defaultdict
from decimal import Decimal, localcontext
import re
from typing import Literal

from pydantic import BaseModel, Field
from pymysql.err import ProgrammingError

from ..companies import CompanyNotFoundError
from ..company_adapter import normalize_text
from ..formula_tree import build_formula_tree
from ..official_identity import company_product_identities
from .aia import CATALOG_URL, RATES_URL
from .chinalife import CATALOG_KEY, RATES_KEY, YEARS_KEY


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


class PreviousEdition(BaseModel):
    product_name: str
    edition_year: int
    product_id: int | None
    disclosures: list[DisclosureBlock]
    formula_comparison: dict | None = None


class DividendHistory(BaseModel):
    data_kind: DataKind
    status: Literal['available', 'no_verified_product_disclosure', 'no_series_disclosure']
    company_id: int | None
    product_id: int | None = None
    series_name: str | None = None
    report_year: int | None
    snapshot_id: int | None
    disclosures: list[DisclosureBlock]
    previous_editions: list[PreviousEdition] = Field(default_factory=list)


class SampleEvidence(BaseModel):
    snapshot_id: int
    locator: str
    rate: dict
    association: dict


class DividendSample(BaseModel):
    query_name: str
    product_code: str | None = None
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


def snapshot_kind(snapshot):
    source = snapshot['source']
    if source.get('key') in ('aia-catalog', 'aia-rates', CATALOG_KEY, YEARS_KEY, RATES_KEY):
        return source['key']
    if not source.get('key'):
        # Retained AIA disclosures may predate the source key.
        return {RATES_URL: 'aia-rates', CATALOG_URL: 'aia-catalog'}.get(source['url'])
    return None


def dividend_snapshots(store, company_id, snapshot_id=None, *, series_name=None):
    filters = {key: value for key, value in dict(snapshot_id=snapshot_id, name=series_name).items()
               if value is not None}
    return [item for item in _read(store, company_id, **filters)
            if item['companyId'] == company_id
            and (item['current'] if snapshot_id is None else item['id'] == snapshot_id)]


def _blocks(snapshots, company_id, report_year, *, series_name=None):
    for snapshot in snapshots:
        name = snapshot['productName']
        kind = snapshot_kind(snapshot)
        if snapshot['companyId'] != company_id or not name or kind not in ('aia-rates', RATES_KEY):
            continue
        for association in snapshot['association']:
            if (association['companyId'] != company_id or association['sourceUrl'] != snapshot['source']['url']
                    or association['scope'] not in ('series', 'product')):
                continue
            option = association['productName']
            if series_name is not None and (association['scope'] != 'series' or option != series_name):
                continue
            if kind == RATES_KEY:
                code = association.get('officialProductCode')
                request = snapshot['source'].get('request', {})
                if not code or association['scope'] != 'product' or request.get('insurance_code', code) != code:
                    continue
                locator = association.get('locator', '/')
                candidates = [row for row in snapshot['rows'] if row.get('product_code') == code]
            else:
                if option != name:
                    continue
                locator = association['locator']
                candidates = [row for row in snapshot['rows']
                              if row['locator'].partition('/yearAccountList/')[0] == locator]
            rows = [row for row in candidates if row['product_name'] == option
                    and (report_year is None
                         or (row['period_kind'] == 'annual' and row['report_year'] == report_year))]
            if rows:
                yield {**_source(snapshot), 'query_name': option}, {**association, 'locator': locator}, rows


def _matched_member(association, product, filing, filing_issue):
    product_id = product['id']
    allowed = ('matched', 'partial') if association['scope'] == 'series' else ('matched',)
    if association['status'] not in allowed or product_id not in association['productIds']:
        return None
    if filing_issue not in (None, 'association_filing_missing'):
        return None
    members = association.get('members', [])
    if (not members and association.get('officialProductCode') and association['scope'] == 'product'
            and association['productIds'] == [product_id]
            and normalize_text(association['productName']) == normalize_text(product['name'])):
        return dict(product_id=product_id, filing_number=filing, reason='recorded_product_binding',
                    filing_evidence=product.get('filingEvidence', []), catalog_rows=[])
    for member in members:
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


def dividend_blocks(snapshots, company_id, report_year=None, *, series_name=None, product=None, identities=None):
    for source, association, rows in _blocks(snapshots, company_id, report_year, series_name=series_name):
        matched = None
        if product is not None:
            product_id = product['id']
            candidates = {candidate['productId'] for member in association.get('members', [])
                          for candidate in member['candidates']}
            if product_id not in association['productIds'] and product_id not in candidates:
                continue
            filing, issue, _ = identities[product_id]
            matched = _matched_member(association, product, filing, issue)
        yield source, association, rows, matched


_EDITION = re.compile(r'(.+?)(20\d{2})([^0-9].*保险[（(]分红型[）)])')
_DIVIDEND = re.compile(r'红利|分红|dividend|bonus', re.IGNORECASE)


def _edition(name):
    return _EDITION.fullmatch(normalize_text(name))


def _previous_editions(store, company_id, product_name, report_year):
    requested = _edition(product_name)
    if not requested:
        return []
    matches = {}
    for source, association, rows in _blocks(dividend_snapshots(store, company_id), company_id, report_year):
        edition = _edition(source['query_name'])
        if (association['scope'] != 'product' or not edition or edition[2] >= requested[2]
                or (edition[1], edition[3]) != (requested[1], requested[3])):
            continue
        entry = matches.setdefault(source['query_name'], dict(product_name=source['query_name'],
                                   edition_year=int(edition[2]), disclosures=[], product_ids=set()))
        if association['status'] == 'matched':
            entry['product_ids'].update(association['productIds'])
        entry['disclosures'].append(dict(source, scope='product', locator=association['locator'],
                                         matched_product=None, rows=rows))
    for entry in matches.values():
        ids = entry.pop('product_ids')
        entry['product_id'] = next(iter(ids)) if len(ids) == 1 else None
    return sorted(matches.values(), key=lambda entry: (-entry['edition_year'], entry['product_name']))


def _dividend_rules(product_id, snapshot):
    rules = snapshot if isinstance(snapshot, list) else snapshot['formulas']
    tree = build_formula_tree(product_id, rules)
    source = {row['id']: row for row in rules}
    result = []
    for node in tree['nodes']:
        definition = node['definition']
        labels = (node['title'], definition.get('result_key'), source[node['formula_id']].get('topic'),
                  definition.get('expression'))
        if not any(_DIVIDEND.search(label or '') for label in labels):
            continue
        result.append(dict(formula_id=node['formula_id'], document_id=node['document_id'],
                           title=node['title'], definition=definition, issues=node['issues'],
                           citations=source[node['formula_id']].get('evidence', [])))
    return result


def _compare_formula_fields(current, previous):
    paired = defaultdict(lambda: ([], []))
    for side, rules in enumerate((current, previous)):
        for rule in rules:
            key = rule['definition'].get('result_key')
            if key and not rule['issues']:
                paired[key][side].append(rule)
    compared, changes = [], []
    for key, (new, old) in sorted(paired.items()):
        if len(new) != 1 or len(old) != 1:
            continue
        compared.append(key)
        fields = [field for field in ('expression', 'formula_id', 'formula_version', 'variant', 'parameters',
                                      'conditions', 'branches', 'timing', 'unit', 'dependencies', 'variables',
                                      'exceptions', 'lookups', 'common_formula_bindings')
                  if new[0]['definition'].get(field) != old[0]['definition'].get(field)]
        if fields:
            changes.append(dict(result_key=key, changed_fields=fields, current_formula_id=new[0]['formula_id'],
                                previous_formula_id=old[0]['formula_id']))
    return compared, changes


async def add_edition_formula_evidence(result, reader):
    if reader is None or not result['previous_editions']:
        return result
    current_id = result['product_id']
    current = _dividend_rules(current_id, await reader(current_id))
    for edition in result['previous_editions']:
        previous_id = edition['product_id']
        previous = _dividend_rules(previous_id, await reader(previous_id)) if previous_id else []
        if current and previous:
            status = 'review_required' if any(rule['issues'] for rule in current + previous) else 'evidence_available'
        else:
            status = 'insufficient_formula_evidence'
        compared, changes = _compare_formula_fields(current, previous)
        edition['formula_comparison'] = dict(status=status, current_rules=current, previous_rules=previous,
                                             compared_result_keys=compared, changes=changes)
    return result


def product_dividends(store, products, product_id, report_year, snapshot_id):
    product = products.get(product_id)
    company_id = product.get('companyId')
    disclosures = []
    if company_id is not None:
        snapshots = dividend_snapshots(store, company_id, snapshot_id)
        if snapshots:
            identities = products.list_catalog_products(company_id)
            identity = next((item for item in identities if item['id'] == product_id), None)
            if identity is not None:
                for source, association, rows, member in dividend_blocks(
                        snapshots, company_id, report_year, product=identity,
                        identities=company_product_identities(identities)):
                    if member is not None:
                        disclosures.append(dict(source, scope=association['scope'], locator=association['locator'],
                                                matched_product=member, rows=rows))
    references = (_previous_editions(store, company_id, product.get('confirmedName') or product['name'], report_year)
                  if company_id is not None and snapshot_id is None else [])
    return dict(data_kind=DATA_KIND, company_id=company_id, product_id=product_id,
                report_year=report_year, snapshot_id=snapshot_id, disclosures=disclosures,
                previous_editions=references,
                status='available' if disclosures else 'no_verified_product_disclosure')


def _require_company(companies, company_id):
    if not any(company['id'] == company_id for company in companies.list()):
        raise CompanyNotFoundError(company_id)


def series_dividends(store, companies, company_id, series_name, report_year, snapshot_id):
    _require_company(companies, company_id)
    snapshots = dividend_snapshots(store, company_id, snapshot_id, series_name=series_name)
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
    snapshots = dividend_snapshots(store, company_id)
    for source, association, rows in _blocks(snapshots, company_id, report_year):
        sources[source['snapshot_id']] = source
        for row in rows:
            for kind, rate in row['rates'].items():
                key = (association['scope'], kind, row['layout'], row.get('policy_effective_year'),
                       row.get('account'), row.get('bonus_source'))
                option = source['query_name'], association.get('officialProductCode')
                groups[key][option].append(dict(snapshot_id=source['snapshot_id'], locator=row['locator'],
                                                rate=rate, association=association))
    result = []
    for key, records in groups.items():
        scope, kind, basis, effective_year, account, bonus_source = key
        samples = [dict(_sample(name, cells), product_code=code) for (name, code), cells in records.items()]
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
