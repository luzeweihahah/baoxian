"""Company coverage from retained records, independent of acquisition and its queues."""

from collections import Counter, defaultdict

from .companies import CompanyNotFoundError
from .company_disclosures import PERIOD_ID
from .dividend.chinalife import CATALOG_KEY as CHINALIFE_CATALOG, RATES_KEY as CHINALIFE_RATES
from .dividend.chinalife import YEARS_KEY as CHINALIFE_YEARS
from .dividend.queries import DividendHistoryUnavailable, _source, dividend_blocks, dividend_snapshots, snapshot_kind, validate_report_year
from .official_identity import company_product_identities
from .products import MATERIAL_LABELS, ProductNotFoundError


CATEGORIES = frozenset(('product_catalog', 'dividend', 'solvency', *MATERIAL_LABELS))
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
    filings = company_product_identities(identities)
    for identity in selected:
        product_id = identity['id']
        code, reason, peers = filings[product_id]
        yield _item('pending_identity' if reason else 'stored', product_id=product_id, reason=reason,
                    evidence=dict(filing_number=code, filing_records=identity.get('filingEvidence', []),
                                  same_name_product_ids=peers),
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


def _dividend_inventory(catalog, blocks, years):
    source = _source(catalog)
    china_life = snapshot_kind(catalog) == CHINALIFE_CATALOG
    details = defaultdict(set)
    for detail, association, _, _ in blocks:
        if (snapshot_kind(detail) == CHINALIFE_RATES) == china_life:
            key = association['productName'], association.get('officialProductCode')
            details[key].add(detail['snapshot_id'])
    items = []
    for option in catalog['rows']:
        name, code = option['product_name'], option.get('product_code')
        saved = sorted(details[name, code])
        evidence = {**source, 'locator': option['locator']}
        fields = {}
        if china_life:
            fields['product_code'] = code
            evidence['detail_snapshot_ids'] = saved
        else:
            evidence['detail_snapshot_id'] = saved[0] if saved else None
        items.append(_item('stored' if saved else 'not_acquired', name=name, evidence=evidence, **fields))
    scope = {}
    if china_life:
        scope['scope'] = dict(available_report_years=years['rows'] if years else None,
                              years_evidence=_source(years) if years else None)
    return _scope('official_dividend_catalog', 'dividend', 'disclosure_option', items,
                  declared_total=len(items), denominator_status='enumerated',
                  observed_at=source['captured_at'], evidence=source, **scope)


def _dividend_items(source, association, rows, matched, product, *, official_product=False):
    product_id = product['id'] if product is not None else None
    pending = matched is None if product is not None else association['status'] != 'matched'
    code = association.get('officialProductCode')
    for row in rows:
        field_present = row.get('source_field_present', True)
        evidence = {**source, 'locator': row['locator'], 'association': association, 'matched_product': matched}
        evidence.update({key: row[key] for key in ('denominator', 'period_start_year', 'period_end_year') if key in row})
        for kind, rate in row['rates'].items():
            status = {'published': 'stored', 'not_applicable': 'not_applicable',
                      'not_disclosed': 'not_disclosed'}.get(rate['status'], 'coverage_unknown')
            if not field_present:
                status = 'coverage_unknown'
            if pending and (product is not None or status == 'stored' and association['scope'] == 'product'
                            and not official_product):
                status = 'pending_identity'
            yield (row['period_kind'], row['report_year']), _item(
                status, product_id=product_id, name=source['query_name'], rate_kind=kind,
                identity_status='pending_identity' if pending else 'matched',
                source_field_present=field_present, layout=row.get('layout'), account=row.get('account'),
                policy_effective_year=row.get('policy_effective_year'), bonus_source=row.get('bonus_source'),
                evidence={**evidence, 'rate': None if product is not None and pending else rate},
                **({'product_code': code} if code is not None else {}),
            )


def _dividend_scopes(snapshots, company_id, identities, product, series_name, report_year, start_year, end_year,
                     *, official_product=False):
    blocks = list(dividend_blocks(snapshots, company_id, series_name=series_name, product=product,
                                  identities=company_product_identities(identities)))
    if product is None and series_name is None and not official_product:
        years = next((item for item in snapshots if snapshot_kind(item) == CHINALIFE_YEARS), None)
        catalogs = [item for item in snapshots if snapshot_kind(item) in ('aia-catalog', CHINALIFE_CATALOG)]
        for catalog in catalogs:
            inventory_blocks = blocks
            year_start = start_year if start_year is not None else report_year
            year_end = end_year if end_year is not None else report_year
            if snapshot_kind(catalog) == CHINALIFE_CATALOG and year_start is not None:
                inventory_blocks = [block for block in blocks if any(
                    row['period_kind'] == 'annual' and year_start <= row['report_year'] <= year_end
                    for row in block[2])]
            yield _dividend_inventory(catalog, inventory_blocks, years)
        if years is not None and not any(snapshot_kind(item) == CHINALIFE_CATALOG for item in catalogs):
            source = _source(years)
            yield _scope('official_dividend_years', 'dividend', 'report_year',
                         [_item('stored', report_year=year, evidence=source) for year in years['rows']],
                         declared_total=len(years['rows']), denominator_status='enumerated',
                         observed_at=source['captured_at'], scope=dict(available_report_years=years['rows']))

    periods = defaultdict(list)
    repeated_cumulative = {}
    for source, association, rows, matched in blocks:
        for period, item in _dividend_items(source, association, rows, matched, product,
                                            official_product=official_product):
            period_kind, year = period
            if start_year is not None and period_kind == 'annual' and not start_year <= year <= end_year:
                continue
            if report_year is not None and period != ('annual', report_year):
                continue
            evidence = item['evidence']
            if (period_kind != 'annual' and evidence.get('period_start_year') is not None
                    and item['source_field_present'] and evidence['rate'] is not None):
                key = (item.get('product_code'), tuple(association['productIds']),
                       evidence['period_start_year'], evidence['period_end_year'],
                       evidence['rate']['raw'], tuple(evidence['denominator']['notes']), item['identity_status'])
                if key in repeated_cumulative:
                    repeated_cumulative[key].setdefault('also_observed', []).append(source)
                    continue
                repeated_cumulative[key] = evidence
            periods[period].append(item)
    for (period_kind, year), items in periods.items():
        yield _scope('official_dividend_rates', 'dividend', 'disclosure_cell', items, report_year=year,
                     observed_count=sum(item['source_field_present'] for item in items),
                     observed_at=max(item['evidence']['captured_at'] for item in items),
                     scope=dict(period_kind=period_kind))
    if not periods:
        yield _scope('official_dividend_rates', 'dividend', 'disclosure_cell', report_year=report_year,
                     scope=dict(period_kind='annual' if report_year is not None else None))


def _solvency_scopes(company_id, reports, report_period):
    periods = defaultdict(dict)
    for report in reports:
        candidate = report['candidate']
        if report['companyId'] != company_id or candidate['kind'] != 'solvency':
            raise ValueError('solvency receipt does not match the requested legal entity and category')
        period = candidate['reportPeriod']
        if report_period is None or period == report_period:
            periods[period][report['resultPath']] = report
    for period, versions in periods.items():
        verified = [report for report in versions.values()
                    if report['original'] and all(key in report['facts'] for key in
                                                 ('coreSolvencyRatio', 'comprehensiveSolvencyRatio'))]
        ranks = {'original': 0, 'audited': 1, 'corrected': 2}

        def priority(report):
            candidate = report['candidate']
            return (ranks.get(candidate['version'], -1), candidate['disclosedOn'] or '',
                    report.get('capturedAt', ''))

        current = max(reversed(verified), default=None, key=priority)
        warnings = [
            {'reason': 'preferred_solvency_version_incomplete', 'candidate': report['candidate'],
             'resultPath': report['resultPath'], 'issues': report['issues']}
            for report in versions.values()
            if current is not None and report is not current and priority(report) > priority(current)
            and report['status'] != 'acquired'
        ]
        states = {'acquired': 'stored', 'partial': 'partial', 'acquisition_failed': 'failed'}
        yield _scope('official_solvency_reports', 'solvency', 'report_version', [
            _item(states[report['status']], current=report is current,
                  evidence={**report, 'issues': [*report['issues'], *warnings]}
                  if report is current and warnings else report)
            for report in versions.values()
        ], report_period=period, observed_count=sum(bool(report['original']) for report in versions.values()),
                     observed_at=max((report.get('capturedAt', '') for report in versions.values()), default='') or None)
    if not periods:
        yield _scope('official_solvency_reports', 'solvency', 'report_version', report_period=report_period)


class CompanyMaterialCoverage:
    """Read existing company, product and dividend stores plus optional local catalog reports.

    Catalog reports are keyed by company ID and come from catalog_acceptance.read_catalog_report.
    Unknown denominators remain null. An unavailable dividend store is recorded in its scope.
    """

    def __init__(self, companies, products, dividend_history, *, catalog_reports=None, solvency_reports=None):
        self.companies = companies
        self.products = products
        self.dividend_history = dividend_history
        self.catalog_reports = catalog_reports if catalog_reports is not None else {}
        self.solvency_reports = solvency_reports if solvency_reports is not None else {}

    def read(self, company_id, *, categories=None, product_id=None, series_name=None, report_year=None,
             report_period=None, dividend_snapshot_id=None, start_year=None, end_year=None, load_snapshots=None,
             official_product=False):
        company = next((item for item in self.companies.list() if item['id'] == company_id), None)
        if company is None:
            raise CompanyNotFoundError(company_id)
        validate_report_year(report_year)
        if report_period is not None and (not isinstance(report_period, str) or not PERIOD_ID.fullmatch(report_period)):
            raise ValueError('report_period must be YYYY-Qn')
        if product_id is not None and series_name is not None:
            raise ValueError('product_id and series_name are alternative coverage filters')
        if series_name is not None and not series_name.strip():
            raise ValueError('series_name must not be blank')
        selected_categories = CATEGORIES if categories is None else frozenset(categories)
        if selected_categories - CATEGORIES:
            raise ValueError('unknown material coverage category')
        if series_name is not None or report_year is not None or dividend_snapshot_id is not None:
            selected_categories &= {'dividend'}
        if report_period is not None:
            selected_categories &= {'solvency'}
        if product_id is not None:
            selected_categories -= {'solvency'}

        identities = self.products.list_catalog_products(company_id) if (
            product_id is not None or selected_categories - {'dividend', 'solvency'}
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
            try:
                snapshots = (load_snapshots() if load_snapshots is not None else
                             dividend_snapshots(self.dividend_history, company_id, dividend_snapshot_id,
                                                series_name=series_name))
                scopes.extend(_dividend_scopes(snapshots, company_id, identities,
                                               selected[0] if product_id is not None else None,
                                               series_name, report_year, start_year, end_year,
                                               official_product=official_product))
            except DividendHistoryUnavailable as error:
                scopes.append(_scope('official_dividend_rates', 'dividend', 'disclosure_cell',
                                     report_year=report_year, status='unavailable',
                                     code=error.code, message=error.message))
        if 'solvency' in selected_categories:
            scopes.extend(_solvency_scopes(company_id, self.solvency_reports.get(company_id, ()), report_period))
        return dict(company_id=company_id, company_name=company['name'], product_id=product_id,
                    series_name=series_name, report_year=report_year, report_period=report_period,
                    **({'dividend_snapshot_id': dividend_snapshot_id} if dividend_snapshot_id is not None else {}),
                    scopes=scopes)
