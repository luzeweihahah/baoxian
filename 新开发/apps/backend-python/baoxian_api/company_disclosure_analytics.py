"""Read financial and dividend trends from retained company disclosures."""

from .companies import CompanyNotFoundError
from .company_disclosures import OPERATING_LABELS, PERIOD_ID, RATIO_LABELS
from .company_material_coverage import _solvency_scopes
from .dividend.analytics import annual_dividend_analytics


QUARTER_FIELDS = (*RATIO_LABELS, *OPERATING_LABELS)


def _quarter_number(period):
    if not isinstance(period, str) or not PERIOD_ID.fullmatch(period) or period.startswith('0000'):
        raise ValueError('expected YYYY-Qn')
    return int(period[:4]) * 4 + int(period[-1]) - 1


def _quarter_range(start, end):
    first, last = _quarter_number(start), _quarter_number(end)
    if first > last:
        raise ValueError('start_period must precede or equal end_period')
    for number in range(first, last + 1):
        year, quarter = divmod(number, 4)
        yield f'{year:04d}-Q{quarter + 1}'


def _report_fact(field, fact):
    if field in RATIO_LABELS:
        return {**fact, 'basis': 'period_end', 'currency': None}
    if field in OPERATING_LABELS:
        return {**fact, 'currency': fact.get('currency') or ('CNY' if fact['unit'].startswith('人民币') else None)}
    return fact


def _report_version(company, item):
    receipt = item['evidence']
    facts = {}
    for field, value in receipt['facts'].items():
        facts[field] = ([_report_fact(field, fact) for fact in value] if isinstance(value, list)
                        else _report_fact(field, value))
    return {
        **receipt,
        'facts': facts,
        'current': item['current'],
        'report_type': 'solvency_summary',
        'subject_scope': {'company_id': company['id'], 'name': company['name'], 'basis': 'disclosing_legal_entity'},
    }


class CompanyDisclosureAnalytics:
    def __init__(self, companies, dividend_history, *, solvency_reports=None, solvency_discoveries=None,
                 securities_filings=None):
        self.companies = companies
        self.dividend_history = dividend_history
        self.solvency_reports = solvency_reports if solvency_reports is not None else {}
        self.solvency_discoveries = solvency_discoveries if solvency_discoveries is not None else {}
        self.securities_filings = securities_filings if securities_filings is not None else {}

    def _company(self, company_id):
        company = next((item for item in self.companies.list() if item['id'] == company_id), None)
        if company is None:
            raise CompanyNotFoundError(company_id)
        return company

    def read_quarters(self, company_id, start_period, end_period):
        company = self._company(company_id)
        periods = list(_quarter_range(start_period, end_period))
        scopes = {scope['report_period']: scope['items']
                  for scope in _solvency_scopes(company_id, self.solvency_reports.get(company_id, ()), None)}
        discoveries = self.solvency_discoveries.get(company_id, ())
        filings = self.securities_filings.get(company_id, ())
        if any(filing['company_id'] != company_id or filing['company_name'] != company['name'] for filing in filings):
            raise ValueError('securities filing does not match the requested legal entity')
        quarters = []
        for period in periods:
            reports = [_report_version(company, item) for item in scopes.get(period, ())]
            current = next((report for report in reports if report['current']), None)
            checked = [receipt for receipt in discoveries
                       if receipt['companyId'] == company_id and receipt['kind'] == 'solvency'
                       and period in receipt['periods']]
            candidates = {candidate['candidateId'] for receipt in checked for candidate in receipt['candidates']
                          if candidate['reportPeriod'] == period}
            attempted = {report['candidate'].get('candidateId') for report in reports}
            missing = [field for field in QUARTER_FIELDS if current is None or not current['facts'].get(field)]
            if current:
                status = ('partial' if missing or current['issues'] or candidates - attempted
                          or any(report['status'] != 'acquired' for report in reports) else 'available')
            elif any(report['original'] for report in reports):
                status = 'partial'
            elif reports or any(receipt['status'] == 'query_failed' for receipt in checked):
                status = 'failed'
            elif candidates:
                status = 'not_acquired'
            else:
                status = 'coverage_unknown'
            quarters.append({'period': period, 'status': status, 'missing_fields': missing,
                             'reports': reports, 'discoveries': checked,
                             'securities_filings': [filing for filing in filings if filing['period'] == period]})
        return {'company_id': company_id, 'company_name': company['name'], 'quarters': quarters}


    def read_dividends(self, company_id, start_year, end_year, **filters):
        self._company(company_id)
        return annual_dividend_analytics(self.dividend_history, company_id, start_year, end_year, **filters)
