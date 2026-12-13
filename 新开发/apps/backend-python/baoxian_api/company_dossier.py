"""Compose retained company profile and analytics for the company materials view."""

import json
import logging
from functools import lru_cache
from hashlib import sha256
from pathlib import Path

from pypdf.errors import PdfReadError

from .company_disclosure_analytics import CompanyDisclosureAnalytics
from .company_disclosures import PERIOD_ID
from .company_profile import FACT_KINDS, PROFILE_FACT_GROUPS, CompanyProfileUnavailable
from .company_securities_filing import read_securities_filing
from .dividend.queries import DividendHistoryUnavailable
from .documents import DocumentNotFoundError, DocumentOriginalIntegrityError


class RetainedSecuritiesFilings:
    def __init__(self, manifest=''):
        self.manifest = Path(manifest).expanduser().resolve() if manifest else None

    def entries(self, company_id):
        if self.manifest is not None:
            rows = json.loads(self.manifest.read_bytes())
            if not isinstance(rows, list):
                raise ValueError('expected a securities filing list')
            for row in rows:
                if not isinstance(row, dict) or row.get('company_id') != company_id:
                    continue
                period = row.get('period')
                if isinstance(period, str) and PERIOD_ID.fullmatch(period) and not period.startswith('0000'):
                    yield row

    def body(self, entry):
        source = entry['original']
        root = self.manifest.parent
        path = (root / source['path']).resolve()
        if not path.is_relative_to(root):
            raise DocumentOriginalIntegrityError(source['sha256'])
        try:
            body = path.read_bytes()
        except FileNotFoundError as error:
            raise DocumentOriginalIntegrityError(source['sha256']) from error
        if sha256(body).hexdigest() != source['sha256']:
            raise DocumentOriginalIntegrityError(source['sha256'])
        return body

    def filing(self, company, entry):
        path = self.manifest.parent / entry['original']['path']
        stat = path.stat()
        return _retained_filing(self, json.dumps(company, sort_keys=True), json.dumps(entry, sort_keys=True),
                                (stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns))

    def read(self, company_id, digest):
        try:
            for entry in self.entries(company_id):
                if entry['original']['sha256'] == digest:
                    return self.body(entry)
        except (OSError, ValueError, LookupError, TypeError) as error:
            raise DocumentOriginalIntegrityError(digest) from error
        raise DocumentNotFoundError(digest)


@lru_cache(maxsize=64)
def _retained_filing(store, company_json, entry_json, file_signature):
    company, entry = json.loads(company_json), json.loads(entry_json)
    source = {key: value for key, value in entry['original'].items() if key != 'path'}
    return read_securities_filing(company, entry['period'], source, store.body(entry))


def _public_quarter(value):
    if isinstance(value, dict):
        return {key: _public_quarter(item) for key, item in value.items() if key != 'path'}
    if isinstance(value, list):
        return [_public_quarter(item) for item in value]
    return value


class CompanyDossier:
    def __init__(self, companies, dividend_history, solvency, profile=None, securities=None):
        self.companies = companies
        self.dividend_history = dividend_history
        self.solvency = solvency
        self.profile = profile
        self.securities = securities if securities is not None else RetainedSecuritiesFilings()

    def _read_profile(self, company_id, as_of, institution_key, base, cite):
        if self.profile is None:
            kinds = FACT_KINDS if institution_key is None else ('institution', 'institution_event')
            return {'asOf': as_of, **{group: [] for group in PROFILE_FACT_GROUPS},
                    'coverage': {kind: {'status': 'unknown', 'retainedCount': 0} for kind in kinds}}
        try:
            profile = self.profile.read(company_id, as_of=as_of, institution_key=institution_key)
        except CompanyProfileUnavailable as error:
            return dict(status='unavailable', code=error.code, message=error.message, asOf=as_of)
        profile.pop('company')
        for group in PROFILE_FACT_GROUPS:
            for fact in profile.get(group, []):
                source = {key: value for key, value in fact['source'].items() if key != 'objectKey'}
                source['original_url'] = f"{base}/profile-originals/{fact['id']}"
                fact['source'] = source
                cite(fact['kind'], fact_id=fact['id'], sha256=source['sha256'], source_url=source['url'],
                     fetched_at=source['capturedAt'], original_url=source['original_url'],
                     locator=fact.get('locator'), temporal_status=fact['temporalStatus'])
        return profile

    def _read_quarters(self, company, query, base, cite, reports, solvency_failures, upstream_filings):
        company_id = company['id']
        if reports is None:
            retained, solvency_failures = self.solvency.scan(company_id)
            reports = [report for _, report in retained]
        retained_discoveries, discovery_failures = self.solvency.scan(company_id, discoveries=True)
        discoveries = [report for _, report in retained_discoveries]
        failures = solvency_failures + discovery_failures
        manifest_failed = False
        try:
            entries = list(self.securities.entries(company_id))
        except (OSError, ValueError, LookupError, TypeError) as error:
            logging.getLogger(__name__).warning('证券报告留存清单不可读: %s', error)
            entries = []
            manifest_failed = True
        periods = ([row['candidate']['reportPeriod'] for row in reports]
                   + [period for row in discoveries for period in row['periods']]
                   + [row['period'] for row in [*entries, *upstream_filings]])
        start = query.start_period or query.report_period or min(periods, default=None)
        end = query.end_period or query.report_period or max(periods, default=None)
        if start is None:
            return [], manifest_failed, failures
        filings = list(upstream_filings)
        failed_filings = {}
        for entry in entries:
            if start <= entry['period'] <= end:
                try:
                    filing = self.securities.filing(company, entry)
                    if all(item['original']['sha256'] != filing['original']['sha256'] for item in filings):
                        filings.append(filing)
                except (OSError, ValueError, LookupError, TypeError, PdfReadError, DocumentOriginalIntegrityError) as error:
                    logging.getLogger(__name__).warning('证券报告不可读 %s %s: %s', company_id, entry['period'], error)
                    failed_filings.setdefault(entry['period'], []).append(
                        {'source_url': entry.get('original', {}).get('url'), 'code': 'securities_filing_unavailable'},
                    )
        analytics = CompanyDisclosureAnalytics(self.companies, self.dividend_history,
                                               solvency_reports={company_id: reports},
                                               solvency_discoveries={company_id: discoveries},
                                               securities_filings={company_id: filings})
        quarters = _public_quarter(analytics.read_quarters(company_id, start, end)['quarters'])
        for quarter in quarters:
            for report in quarter['reports']:
                if source := report['original']:
                    source.setdefault('original_url', f"{base}/solvency-originals/{source['sha256']}")
                    cite('solvency', report_period=quarter['period'], version=report['candidate']['version'],
                         current=report['current'], sha256=source['sha256'], source_url=source['url'],
                         fetched_at=report.get('capturedAt'), original_url=source['original_url'])
            for filing in quarter['securities_filings']:
                source = filing['original']
                source.setdefault('original_url', f"{base}/securities-originals/{source['sha256']}")
                cite('securities_quarterly_report', report_period=quarter['period'], sha256=source['sha256'],
                     source_url=source['url'], original_url=source['original_url'])
            failures = failed_filings.get(quarter['period'], [])
            if failures:
                quarter['securities_failures'] = failures
            stored = quarter['securities_filings']
            quarter['securities_status'] = (
                'partial' if stored and (failures or any(row['missing_fields'] or row.get('issues') for row in stored))
                else 'available' if stored else 'failed' if failures else 'coverage_unknown'
            )
        return quarters, manifest_failed, failures

    def read(self, company, query, base, *, load_snapshots=None, product=None, identities=None,
             reports=None, solvency_failures=(), upstream_filings=()):
        company_id = company['id']
        citations = []

        def cite(category, **source):
            citations.append(dict(kind='company_materials', category=category, company_id=company_id, **source))

        profile = self._read_profile(company_id, query.as_of, query.institution_key, base, cite)
        quarters, manifest_failed, solvency_failures = self._read_quarters(company, query, base, cite, reports,
                                                                         list(solvency_failures), upstream_filings)
        analytics = CompanyDisclosureAnalytics(self.companies, self.dividend_history)
        try:
            dividends = analytics.read_dividends(company_id, query.start_year or query.report_year,
                                                 query.end_year or query.report_year,
                                                 snapshot_id=query.dividend_snapshot_id, series_name=query.series_name,
                                                 product=product, identities=identities, load_snapshots=load_snapshots)
        except DividendHistoryUnavailable as error:
            dividends = dict(status='unavailable', code=error.code, message=error.message)
            dividend_coverage = 'unavailable'
        else:
            dividend_coverage = ('retained_annual_observations' if dividends['groups'] else
                                 'retained_cumulative_observations' if dividends['cumulative_disclosures'] else
                                 'coverage_unknown')
            for source in (*dividends['catalogs'], *dividends['year_catalogs'], *dividends['sources']):
                source['original_url'] = f"{base}/dividend-originals/{source['snapshot_id']}"
                evidence = source['source']
                cite('dividend_statistics', snapshot_id=source['snapshot_id'], version=source['version'],
                     sha256=evidence.get('sha256'), source_url=evidence.get('url'), fetched_at=source['captured_at'],
                     current=source['current'],
                     original_url=source['original_url'])
        coverage = {
            'quarters': ('retained_evidence' if any(row['reports'] or row['discoveries'] or row['securities_filings']
                                                    for row in quarters) else 'coverage_unknown'),
            'dividend_statistics': dividend_coverage,
        }
        if manifest_failed:
            coverage['securities_manifest'] = 'failed'
        if solvency_failures:
            coverage['solvency_source_failures'] = solvency_failures
        return dict(profile=profile, quarters=quarters, dividend_statistics=dividends, dossier_coverage=coverage), citations

    async def read_profile_original(self, company_id, fact_id):
        if self.profile is None:
            raise DocumentNotFoundError(fact_id)
        try:
            return await self.profile.read_original(company_id, fact_id)
        except LookupError as error:
            raise DocumentNotFoundError(fact_id) from error
        except ValueError as error:
            raise DocumentOriginalIntegrityError(fact_id) from error
