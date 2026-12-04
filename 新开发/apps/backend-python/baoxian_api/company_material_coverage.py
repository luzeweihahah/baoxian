"""Company coverage from retained records, independent of acquisition and its queues."""

from collections import Counter, defaultdict

from .companies import CompanyNotFoundError
from .company_adapter import normalize_text
from .dividend.aia import CATALOG_URL, RATES_URL
from .dividend.queries import _matched_member, _read, _source, validate_report_year
from .official_identity import _association_code
from .products import MATERIAL_LABELS, ProductNotFoundError


CATEGORIES = frozenset(('product_catalog', 'dividend', *MATERIAL_LABELS))
_OFFICIAL_STATES = {
    'attribution_pending': 'pending_identity',
    'search_failed': 'failed',
    'download_failed': 'failed',
}


def _item(status, *, product_id=None, reason=None, evidence=None, **details):
    return dict(status=status, product_id=product_id, reason=reason, evidence=evidence, **details)


def _scope(source, category, unit, items=(), *, observed_count=None, declared_total=None,
           denominator_status=None, status=None, observed_at=None, report_year=None, **details):
    items = list(items)
    counts = dict(Counter(item['status'] for item in items))
    return dict(source=source, category=category, unit=unit, report_year=report_year,
                observed_count=len(items) if observed_count is None else observed_count,
                declared_total=declared_total, observed_at=observed_at,
                denominator_status=denominator_status or ('unknown' if declared_total is None else 'declared'),
                status=status or ('observed' if items else 'coverage_unknown'),
                counts=counts, items=items, **details)


def _identity_items(identities, selected):
    named = defaultdict(list)
    for identity in identities:
        named[normalize_text(identity['name'])].append(identity)
    filing = {identity['id']: _association_code(identity) for identity in identities}
    for identity in selected:
        product_id = identity['id']
        code, reason = filing[product_id]
        peers = named[normalize_text(identity['name'])]
        codes = {filing[peer['id']][0] for peer in peers}
        if len(peers) > 1 and (None in codes or len(codes) != len(peers)):
            reason = 'same_name_unresolved'
        yield _item('pending_identity' if reason else 'stored', product_id=product_id, reason=reason,
                    evidence=dict(filing_number=code, filing_records=identity.get('filingEvidence', []),
                                  same_name_product_ids=[peer['id'] for peer in peers]),
                    name=identity['name'], sales_status=identity.get('salesStatus'))


def _catalog_scopes(company, reports):
    found = False
    for report in reports:
        if report['binding']['company'] != company['name']:
            raise ValueError('catalog capture company does not match the requested legal entity')
        for entry in report['coverage']:
            found = True
            root = entry['entry']
            gaps = report.get('snapshotGaps', [])
            failures = entry['failures']
            yield _scope(
                'official_catalog', 'product_catalog', 'directory_row',
                observed_count=entry['observed_rows'], declared_total=None if gaps else entry['reported_total'],
                observed_at=report['observedAt'],
                status='failed' if gaps or failures else 'observed' if entry['complete'] else 'partial',
                scope=dict(catalog_key=root['key'], sales_status=root.get('sales_status'), parent=entry['parent']),
                evidence=dict(url=root['url'], manifest=report['manifest'], sha256=report['manifestSha256'],
                              failures=failures, snapshot_gaps=gaps, reported_pages=entry['reported_pages'],
                              observed_pages=entry['observed_pages']),
            )
    if not found:
        yield _scope('official_catalog', 'product_catalog', 'directory_row')


def _association_materials(detail, kind):
    records = detail.get('associationRecords', [])
    if not records:
        yield _item('coverage_unknown', product_id=detail['id'])
    for record in records:
        data = record.get('detailEvidence') or {}
        disclosure = data.get('disclosures', {}).get(kind, {})
        attempt = data.get('latestAttempt') or data.get('detail') or {}
        status = disclosure.get('status')
        if status == 'disclosed':
            state = 'not_acquired'
        elif status == 'not_disclosed':
            state = status
        else:
            state = 'failed' if attempt.get('status') in ('failed', 'blocked', 'invalid') else 'coverage_unknown'
        reference = next(iter(disclosure.get('evidence', [])), {})
        yield _item(state, product_id=detail['id'], reason=disclosure.get('reason') or (
                        attempt.get('reason') if state in ('failed', 'coverage_unknown') else None),
                    evidence=dict(association_record_id=record['associationRecordId'],
                                  url=reference.get('source_url') or record.get('sourceUrl'),
                                  fetched_at=reference.get('fetched_at'), disclosure=disclosure or None,
                                  latest_attempt={key: attempt[key] for key in (
                                      'source_url', 'fetched_at', 'status', 'reason') if key in attempt} or None))


def _official_materials(detail, kind):
    current = [item for item in detail.get('sources', []) if item['type'] == kind]
    historical = [item for item in detail.get('history', []) if item['type'] == kind]
    material = next((item for item in detail.get('materials', []) if item['type'] == kind), {})
    check = material.get('officialResult', {})
    product_id = detail['id']
    for is_current, documents in ((True, current), (False, historical)):
        for document in documents:
            yield _item('stored', product_id=product_id, evidence=document, current=is_current)
    state = _OFFICIAL_STATES.get(check.get('status'))
    if state or not current:
        # A catalog miss or a missing local receipt is still an acquisition gap.
        yield _item(state or 'not_acquired', product_id=product_id, reason=check.get('reason'),
                    evidence={'taskId': check['taskId']} if check.get('taskId') is not None else None)


def _material_scopes(details, kind):
    association = [item for detail in details for item in _association_materials(detail, kind)]
    official = [item for detail in details for item in _official_materials(detail, kind)]
    yield _scope('association_detail', kind, 'association_record', association,
                 observed_count=sum(item['evidence'] is not None for item in association))
    yield _scope('official_documents', kind, 'original', official,
                 observed_count=sum(item['status'] == 'stored' for item in official))


def _dividend_inventory(catalog, details):
    source = _source(catalog)
    options = catalog['rows']
    items = []
    for option in options:
        name = option['product_name']
        saved = details.get(name)
        items.append(_item('stored' if saved else 'not_acquired', name=name,
                           evidence={**source, 'locator': option['locator'],
                                     'detail_snapshot_id': saved['id'] if saved else None}))
    return _scope('official_dividend_catalog', 'dividend', 'disclosure_option', items,
                  declared_total=len(options), denominator_status='enumerated',
                  observed_at=source['captured_at'], evidence=source)


def _candidate_ids(association):
    return set(association['productIds']).union(
        candidate['productId'] for member in association['members'] for candidate in member['candidates']
    )


def _dividend_items(snapshot, identities, product_id, series_name, report_year):
    source = _source(snapshot)
    name = source['query_name']
    associations = {item['locator']: item for item in snapshot['association']
                    if item['companyId'] == snapshot['companyId'] and item['productName'] == name
                    and item['sourceUrl'] == RATES_URL and item['scope'] in ('product', 'series')}
    for row in snapshot['rows']:
        period = row['period_kind'], row['report_year']
        if row['product_name'] != name or (report_year is not None and period != ('annual', report_year)):
            continue
        locator = row['locator'].partition('/yearAccountList/')[0]
        association = associations.get(locator)
        if series_name is not None and (association is None or association['scope'] != 'series'):
            continue
        matched = None
        if product_id is not None:
            if association is None or product_id not in _candidate_ids(association):
                continue
            identity = identities[product_id]
            matched = _matched_member(association, identity, *_association_code(identity))
            if matched and matched['reason'] == 'unique_name':
                peers = [item for item in identities.values()
                         if normalize_text(item['name']) == normalize_text(identity['name'])]
                if len(peers) != 1:
                    matched = None
        pending = (matched is None if product_id is not None else
                   association is None or association['status'] != 'matched')
        evidence = {**source, 'locator': row['locator'], 'association': association, 'matched_product': matched}
        field_present = row.get('source_field_present', True)
        for kind, rate in row['rates'].items():
            status = {'published': 'stored', 'not_applicable': 'not_applicable',
                      'not_disclosed': 'not_disclosed'}.get(rate['status'], 'coverage_unknown')
            if not field_present:
                status = 'coverage_unknown'
            if pending and (product_id is not None or status == 'stored'
                            and (association is None or association['scope'] == 'product')):
                status = 'pending_identity'
            yield period, _item(status, product_id=product_id, name=name, rate_kind=kind,
                                identity_status='pending_identity' if pending else 'matched',
                                source_field_present=field_present, layout=row.get('layout'), account=row.get('account'),
                                policy_effective_year=row.get('policy_effective_year'),
                                bonus_source=row.get('bonus_source'),
                                evidence={**evidence, 'rate': None if product_id is not None and pending else rate})


def _dividend_scopes(store, company_id, identities, product_id, series_name, report_year):
    snapshots = [item for item in _read(store, company_id, **({'name': series_name} if series_name else {}))
                 if item['companyId'] == company_id and item['current']]
    details = {item['productName']: item for item in snapshots
               if item['productName'] and item['source']['url'] == RATES_URL}
    if product_id is None and series_name is None:
        catalog = next((item for item in snapshots if item['productName'] is None
                        and item['source']['url'] == CATALOG_URL), None)
        if catalog is not None:
            yield _dividend_inventory(catalog, details)
    periods = defaultdict(list)
    by_id = {item['id']: item for item in identities}
    for name, snapshot in details.items():
        if series_name is None or name == series_name:
            for period, item in _dividend_items(snapshot, by_id, product_id, series_name, report_year):
                periods[period].append(item)
    for (period_kind, year), items in periods.items():
        yield _scope('official_dividend_rates', 'dividend', 'disclosure_cell', items, report_year=year,
                     observed_count=sum(item['source_field_present'] for item in items),
                     observed_at=max(item['evidence']['captured_at'] for item in items),
                     scope=dict(period_kind=period_kind))
    if not periods:
        yield _scope('official_dividend_rates', 'dividend', 'disclosure_cell', report_year=report_year,
                     scope=dict(period_kind='annual' if report_year is not None else None))


class CompanyMaterialCoverage:
    """Read existing company, product and dividend stores plus optional local catalog reports.

    Catalog reports are keyed by company ID and come from catalog_acceptance.read_catalog_report.
    Unknown denominators remain null. Source storage errors propagate to the caller.
    """

    def __init__(self, companies, products, dividend_history, *, catalog_reports=None):
        self.companies = companies
        self.products = products
        self.dividend_history = dividend_history
        self.catalog_reports = catalog_reports if catalog_reports is not None else {}

    def read(self, company_id, *, categories=None, product_id=None, series_name=None, report_year=None):
        company = next((item for item in self.companies.list() if item['id'] == company_id), None)
        if company is None:
            raise CompanyNotFoundError(company_id)
        validate_report_year(report_year)
        if product_id is not None and series_name is not None:
            raise ValueError('product_id and series_name are alternative coverage filters')
        if series_name is not None and not series_name.strip():
            raise ValueError('series_name must not be blank')
        selected_categories = CATEGORIES if categories is None else frozenset(categories)
        if selected_categories - CATEGORIES:
            raise ValueError('unknown material coverage category')
        if series_name is not None or report_year is not None:
            selected_categories &= {'dividend'}

        identities = self.products.list_catalog_products(company_id) if (
            product_id is not None or selected_categories - {'dividend'}
        ) else []
        selected = [item for item in identities if product_id is None or item['id'] == product_id]
        if product_id is not None and not selected:
            raise ProductNotFoundError(product_id)

        scopes = []
        if 'product_catalog' in selected_categories:
            scopes.append(_scope('product_master', 'product_catalog', 'local_product_identity',
                                 _identity_items(identities, selected)))
            if product_id is None:
                scopes.extend(_catalog_scopes(company, self.catalog_reports.get(company_id, ())))
        if selected_categories.intersection(MATERIAL_LABELS):
            details = [self.products.get(item['id']) for item in selected]
            if any(item['companyId'] != company_id for item in details):
                raise ValueError('product no longer belongs to the requested legal entity')
            for kind in MATERIAL_LABELS:
                if kind in selected_categories:
                    scopes.extend(_material_scopes(details, kind))
        if 'dividend' in selected_categories:
            scopes.extend(_dividend_scopes(self.dividend_history, company_id, identities, product_id,
                                           series_name, report_year))
        return dict(company_id=company_id, company_name=company['name'], product_id=product_id,
                    series_name=series_name, report_year=report_year, scopes=scopes)
