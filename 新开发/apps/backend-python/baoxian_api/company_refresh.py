"""Discover bounded public company materials and use the existing upstream task queue."""

import asyncio
from dataclasses import asdict
from datetime import datetime, timezone, date
from hashlib import sha256
from io import BytesIO
import json
import re
from tempfile import TemporaryDirectory
from pathlib import Path
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup
from pypdf import PdfReader
from pypdf.errors import PdfReadError

from .company_disclosures import (
    AiaCompanyDisclosures, ChinaLifeCompanyDisclosures, AXACompanyDisclosures,
    CpicCompanyDisclosures, NciCompanyDisclosures, PingAnCompanyDisclosures,
    PiccCompanyDisclosures, PostCompanyDisclosures, TaikangCompanyDisclosures,
    SunCompanyDisclosures, china_listing, china_pdf_url, nci_institution_pdf_facts,
)
from .company_registry import CompanyRegistry, REGISTRATIONS, domain_matches, official_host
from .company_securities_filing import TITLE, filing_period, read_securities_filing
from .company_upstream import SourceObservation
from .company_upstream_reviews import REASONS
from .dividend.acquisition import SOURCE_URLS
from .official_catalog import CatalogReader
from .tasks import upstream_fingerprint


REFRESH_JOB = 'company_source_refresh'
SOURCES = {
    'legal_entity': 7 * 1440,
    'institution_event': 1440,
    'solvency': 1440,
    'securities_quarterly_report': 1440,
    'dividend': 7 * 1440,
    'product_catalog': 7 * 1440,
}
SOLVENCY = {adapter.company_name: adapter for adapter in (
    AiaCompanyDisclosures, ChinaLifeCompanyDisclosures, AXACompanyDisclosures,
    CpicCompanyDisclosures, NciCompanyDisclosures, PingAnCompanyDisclosures,
    PiccCompanyDisclosures, PostCompanyDisclosures, TaikangCompanyDisclosures,
    SunCompanyDisclosures,
)}
CHINA = ChinaLifeCompanyDisclosures.company_name
AXA = AXACompanyDisclosures.company_name
CPIC = CpicCompanyDisclosures.company_name
NCI = NciCompanyDisclosures.company_name
PINGAN = PingAnCompanyDisclosures.company_name
PICC = PiccCompanyDisclosures.company_name
POST = PostCompanyDisclosures.company_name
TAIKANG = TaikangCompanyDisclosures.company_name
SUN = SunCompanyDisclosures.company_name
NFRA = 'https://www.nfra.gov.cn'
NFRA_DETAIL = NFRA + '/cbircweb/DocInfo/SelectByDocId?docId='
NFRA_LIST = NFRA + '/cbircweb/DocInfo/SelectDocByItemIdAndChild?itemId=863&pageSize=50&pageIndex=1'
AXA_ROOT = 'https://www.icbc-axa.com'
AXA_NOTICES = AXA_ROOT + '/information/license_notice/knowledge.jsp'
AXA_DIVIDENDS = AXA_ROOT + '/public/special_infor_temp/special_infor_6/publicIndex.jsp'
NCI_REPORTS = 'https://www.newchinalife.com/node/398'
NCI_NOTICES = 'https://www.newchinalife.com/node/2720'
CPIC_ANNUAL_REPORTS = 'https://www.cpic.com.cn/xrsbx/gkxxpl/ndxx/?subMenu=2&inSub=1'
PINGAN_ANNUAL_REPORTS = (
    'https://life.pingan.com/ilife-home/docAttachment/queryDocumentAttachmentList'
    '?pageId=200c389bb2d2463c8e90dbcfb7965bb2'
)
PICC_ANNUAL_REPORTS = 'https://www.picclife.com/picclifewebsite/webfile/ComprehensiveInformation/index.html'
POST_ANNUAL_REPORTS = 'https://www.chinapost-life.com/publish/publish2/'
TAIKANG_ANNUAL_REPORTS = 'https://www.taikanglife.com/publicinfonew/annualinfonew/list_402_1.html'
CHINA_REPORTS = (
    'https://www.e-chinalife.com/tzzgx/tzzgx/dqbg/nbbnb/',
    'https://www.e-chinalife.com/tzzgx/tzzgx/dqbg/jb/',
)
REGISTRY = {row.legal_name: row.domains for row in REGISTRATIONS}
INVALID_PDF = {'format', 'empty', 'archive_pdf_unconfirmed', 'unconfirmed_source_pdf'}


def _allowed(url, hosts):
    parts = urlsplit(url)
    return (parts.scheme == 'https' and not parts.username and parts.port in (None, 443)
            and any(domain_matches(parts.hostname or '', host) for host in hosts))


def _body(page):
    return page.get('body', page['html'].encode('utf-8'))


def _periods(today):
    completed = today.year * 4 + (today.month - 1) // 3 - 1
    return [f'{index // 4}-Q{index % 4 + 1}' for index in range(completed - 3, completed + 1)]


def _observation(category, source, url, key, body, mime, facts, *, coverage=None, period=None, provenance=None):
    return SourceObservation(category=category, source=source, source_scope=source, record_key=key,
                             report_period=period, fetched_at=datetime.now(timezone.utc), source_url=url,
                             unit=coverage['unit'] if coverage else 'record', body=body, content_type=mime,
                             coverage=coverage, facts=facts, provenance=provenance or {},
                             ownership={'basis': 'public_legal_entity_disclosure'})


class CompanyRefresh:
    def __init__(self, gateway, upstream, product_url, *, enabled):
        self.gateway, self.upstream, self.enabled = gateway, upstream, enabled

    async def schedule(self, queue):
        for category, minutes in SOURCES.items():
            scheduler = f'company-refresh-{category}'
            if self.enabled:
                await queue.upsertJobScheduler(scheduler, {'every': minutes * 60_000},
                    job_name=REFRESH_JOB, job_data={'category': category},
                    opts={'removeOnComplete': 25, 'removeOnFail': 100})
            else:
                await queue.removeJobScheduler(scheduler)

    def plans(self, company):
        name, host = company['name'], official_host(company)
        domains = REGISTRY.get(name, ())
        if not host or not any(domain_matches(host, domain) for domain in domains):
            return {}
        result = {'legal_entity': NFRA_LIST, 'product_catalog': company['officialSiteUrl']}
        if name in SOLVENCY:
            result['solvency'] = SOLVENCY[name].sources['solvency']
        if name in SOURCE_URLS:
            result['dividend'] = SOURCE_URLS[name]
        if name == CHINA:
            result['securities_quarterly_report'] = CHINA_REPORTS[0]
        if name == NCI:
            result.update(securities_quarterly_report=NCI_REPORTS, institution_event=NCI_NOTICES)
        if name == CPIC:
            result['securities_quarterly_report'] = CPIC_ANNUAL_REPORTS
        if name == PINGAN:
            result['securities_quarterly_report'] = PINGAN_ANNUAL_REPORTS
        if name == PICC:
            result['securities_quarterly_report'] = PICC_ANNUAL_REPORTS
        if name == POST:
            result['securities_quarterly_report'] = POST_ANNUAL_REPORTS
        if name == TAIKANG:
            result['securities_quarterly_report'] = TAIKANG_ANNUAL_REPORTS
        if name == AXA:
            result.update(dividend=AXA_DIVIDENDS, institution_event=AXA_NOTICES)
        return result

    async def enqueue(self, category, tick):
        if not self.enabled:
            return
        if category not in SOURCES:
            raise ValueError('unknown company source refresh category')
        for company in await asyncio.to_thread(self.upstream.list):
            url = self.plans(company).get(category)
            if url is None:
                continue
            previous = await asyncio.to_thread(self.upstream.tasks.latest_source_refresh, company['id'], category)
            if previous and previous['status'] in {'queued', 'running'}:
                continue
            if (previous and previous['status'] in {'failed', 'partial_failed'} and
                    not previous['parent_task_id'] and not previous.get('review_only')):
                await self.upstream.tasks.retry_failed(previous['id'])
                continue
            source = dict(category=category, source='scheduled_company_source', source_scope=category,
                          source_url=url, report_period=None, live_refresh=category)
            key = upstream_fingerprint([source, str(tick)])
            await self.upstream.tasks.create_company_upstream_task(company, {key: source})

    async def _page(self, url, hosts):
        if not _allowed(url, hosts):
            raise ValueError('unconfirmed_source_host')
        page = await self.gateway.fetch_page(url, {'followRedirects': False})
        if not _allowed(page['url'], hosts):
            raise ValueError('unconfirmed_source_host')
        return page

    async def _pdf(self, url, hosts):
        if not _allowed(url, hosts):
            raise ValueError('unconfirmed_source_host')
        result = await self.gateway.fetch_pdf(url)
        if not result['ok'] or result.get('contentType') != 'application/pdf':
            raise ValueError(result.get('reason', 'unconfirmed_source_pdf'))
        if not _allowed(result['finalUrl'], hosts):
            raise ValueError('unconfirmed_source_host')
        return result['finalUrl'], result['body']

    async def process(self, company, category, publish, retry):
        if category not in self.plans(company):
            raise ValueError('unconfirmed_company_source')
        if category == 'dividend' and company['name'] != AXA:
            discover_only = company['name'] in {
                CHINA, CPIC, NCI, PINGAN, POST, TAIKANG,
            } and not retry
            return await self.upstream.dividends.process(
                company['id'], discover=discover_only, **retry,
            )
        handler = {
            'legal_entity': self.legal_entities, 'institution_event': self.institutions,
            'solvency': self.solvency, 'securities_quarterly_report': self.securities,
            'dividend': self.axa_dividends, 'product_catalog': self.catalog,
        }[category]
        failures = []
        candidates = set(retry.get('targets', ()))
        handled = set()
        if category in {'solvency', 'securities_quarterly_report', 'institution_event', 'dividend'}:
            observations = handler(company, candidates, handled)
        else:
            observations = handler(company)
        async for observation in observations:
            if isinstance(observation, str):
                failures.append({'reason': observation})
            elif isinstance(observation, dict):
                failures.append(observation)
            else:
                await publish(observation)
        failures.extend({'reason': 'failed_candidate_no_longer_listed', 'target': target}
                        for target in sorted(candidates - handled))
        return {'failures': failures}

    async def solvency(self, company, targets=(), handled=None):
        factory = SOLVENCY[company['name']]
        with TemporaryDirectory(prefix='company-source-') as folder:
            adapter = factory(company['id'], gateway=self.gateway, output_dir=folder)
            discovery = await adapter.discover(kind='solvency', periods=_periods(date.today()))
            if discovery['issues']:
                yield discovery['issues'][0]['reason']
            for candidate in discovery['candidates']:
                target = candidate['url']
                if targets and target not in targets:
                    continue
                if handled is not None:
                    handled.add(target)
                try:
                    report = await adapter.acquire(candidate['candidateId'])
                except Exception as error:
                    yield {'reason': type(error).__name__, 'target': target,
                           'report_period': candidate['reportPeriod'], 'candidate': candidate}
                    continue
                original = report['original']
                if not original:
                    kind = next((REASONS[issue['reason']] for issue in report['issues']
                                 if issue['reason'] in REASONS), None)
                    if any(issue['reason'] in INVALID_PDF for issue in report['issues']):
                        kind = 'original_integrity'
                    yield {'reason': 'solvency_report_unavailable', 'target': target,
                           'report_period': candidate['reportPeriod'], 'candidate': candidate,
                           'record_key': candidate['version'], 'issues': report['issues'], 'review_kind': kind,
                           'source': original}
                    continue
                body = Path(folder, original['path']).read_bytes()
                receipt = {key: report[key] for key in ('companyId', 'status', 'issues', 'facts')}
                # Temporary capture paths and volatile pagination query strings do not identify a report version.
                receipt['candidate'] = {key: candidate[key] for key in (
                    'kind', 'url', 'title', 'reportPeriod', 'version', 'disclosedOn',
                )}
                receipt['original'] = {key: original[key] for key in ('url', 'finalUrl', 'sha256', 'sizeBytes')}
                shareholders = report['facts'].pop('shareholders', [])
                if shareholders and not report['issues']:
                    try:
                        yield await self._profile(company, 'shareholding', 'official_solvency_shareholders',
                                                  original['finalUrl'], candidate['version'] + ':' + candidate['reportPeriod'],
                                                  body, 'application/pdf', shareholders, published=candidate['disclosedOn'])
                    except Exception as error:
                        yield {'reason': f'shareholder_publication:{error}', 'target': target}
                for fact in report['facts'].values():
                    for cell in fact if isinstance(fact, list) else [fact]:
                        cell['evidence'].pop('path', None)
                yield _observation('solvency', 'official_solvency_reports', original['finalUrl'],
                                   candidate['version'], body, 'application/pdf', {'solvency_receipt': receipt},
                                   period=candidate['reportPeriod'],
                                   provenance={'disclosed_on': candidate['disclosedOn'],
                                               'listing_url': candidate['disclosure']['url'], 'discovery_target': target,
                                               'solvency_candidate': dict(receipt['candidate'], candidateId=candidate['candidateId'])})

    async def securities(self, company, targets=(), handled=None):
        name = company['name']
        hosts = REGISTRY[name]
        today = date.today()
        allowed_periods = set(_periods(today)) | {f'{today.year - 1}-Q4'}
        if name == NCI:
            async for item in self._nci_securities(company, allowed_periods, targets, handled):
                yield item
            return
        if name == CPIC:
            async for item in self._cpic_annual_reports(company, allowed_periods, targets, handled):
                yield item
            return
        if name == PINGAN:
            async for item in self._pingan_annual_reports(company, allowed_periods, targets, handled):
                yield item
            return
        if name in {PICC, POST, TAIKANG}:
            listing = {PICC: PICC_ANNUAL_REPORTS, POST: POST_ANNUAL_REPORTS, TAIKANG: TAIKANG_ANNUAL_REPORTS}[name]
            async for item in self._static_annual_reports(company, listing, hosts, allowed_periods, targets, handled):
                yield item
            return
        for listing_url in CHINA_REPORTS:
            try:
                page = await self._page(listing_url, hosts)
                section = china_listing(BeautifulSoup(page['html'], 'html.parser').find_all('script', string=True),
                                        page['url'])
                if section is None:
                    raise ValueError('missing_securities_listing')
            except Exception as error:
                yield f'securities_listing:{listing_url}:{error}'
                continue
            for row in section['catalogList']:
                title = row.get('title', '').strip()
                match = TITLE.fullmatch(title)
                if not match or filing_period(match) not in allowed_periods:
                    continue
                period = filing_period(match)
                target = urljoin(page['url'], row['url'])
                if targets and target not in targets:
                    continue
                if handled is not None:
                    handled.add(target)
                url = target
                source = {}
                try:
                    if not urlsplit(url).path.lower().endswith('.pdf'):
                        article = await self._page(url, hosts)
                        url = china_pdf_url(article)
                    final, body = await self._pdf(url, hosts)
                    source = {'url': final, 'sha256': sha256(body).hexdigest(), 'sizeBytes': len(body)}
                    issuer = dict(company, securitiesCode='601628')
                    report = await asyncio.to_thread(read_securities_filing, issuer, period, source, body)
                except Exception as error:
                    kind = REASONS.get(str(error))
                    if isinstance(error, PdfReadError) or str(error) in INVALID_PDF:
                        kind = 'original_integrity'
                    yield {'reason': f'securities_report:{error}', 'target': target, 'report_period': period,
                           'record_key': 'full_report', 'review_kind': kind, 'source': source}
                    continue
                if report['shareholders'] and not report['issues'] and not report['missing_fields']:
                    try:
                        yield await self._profile(company, 'shareholding', 'issuer_shareholders', final, period,
                                                  body, 'application/pdf', report['shareholders'], published=row['date'])
                    except Exception as error:
                        yield {'reason': f'shareholder_publication:{error}', 'target': target}
                yield _observation('securities_quarterly_report', 'official_securities_filings', final,
                                   'full_report', body, 'application/pdf', {'securities_filing': report},
                                   period=period, provenance={'listing_url': listing_url, 'disclosed_on': row['date'],
                                                              'discovery_target': target})

    async def _nci_securities(self, company, allowed_periods, targets, handled):
        hosts = ('www.newchinalife.com', 'static-cdn.newchinalife.com')
        try:
            page = await self._page(NCI_REPORTS, hosts)
        except Exception as error:
            yield f'securities_listing:{NCI_REPORTS}:{error}'
            return
        soup = BeautifulSoup(page['html'], 'html.parser')
        for anchor in soup.select('a[href]'):
            href = anchor['href']
            if not urlsplit(href).path.lower().endswith('.pdf'):
                continue
            raw = ' '.join(anchor.get_text(' ', strip=True).split())
            date_match = re.search(r'(\d{4}-\d{2}-\d{2})', raw)
            title = raw[:date_match.start()].strip() if date_match else raw
            match = TITLE.search(title)
            if not match or not title.startswith(NCI):
                continue
            period = filing_period(match)
            if period not in allowed_periods:
                continue
            target = urljoin(page['url'], href)
            if targets and target not in targets:
                continue
            if handled is not None:
                handled.add(target)
            disclosed_on = date_match[1] if date_match else None
            async for obs in self._publish_securities_pdf(
                company, target, period, hosts, NCI_REPORTS, disclosed_on, securities_code='601336',
            ):
                yield obs

    async def _cpic_annual_reports(self, company, allowed_periods, targets, handled):
        hosts = ('www.cpic.com.cn',)
        try:
            page = await self._page(CPIC_ANNUAL_REPORTS, hosts)
        except Exception as error:
            yield f'securities_listing:{CPIC_ANNUAL_REPORTS}:{error}'
            return
        soup = BeautifulSoup(page['html'], 'html.parser')
        seen = set()
        for anchor in soup.select('a[href]'):
            href = anchor['href']
            if not urlsplit(href).path.lower().endswith('.pdf'):
                continue
            title = ' '.join(anchor.get_text(' ', strip=True).split())
            match = TITLE.search(title)
            if not match or '年度信息披露报告' not in title:
                continue
            period = filing_period(match)
            if period not in allowed_periods:
                continue
            target = urljoin(page['url'], href)
            if target in seen:
                continue
            seen.add(target)
            if targets and target not in targets:
                continue
            if handled is not None:
                handled.add(target)
            date_match = re.search(r'/(\d{4})/(\d{2})/(\d{2})/', urlsplit(target).path)
            disclosed_on = f'{date_match[1]}-{date_match[2]}-{date_match[3]}' if date_match else None
            async for obs in self._publish_securities_pdf(
                company, target, period, hosts, CPIC_ANNUAL_REPORTS, disclosed_on,
                report_scope='annual_disclosure_report',
            ):
                yield obs

    async def _pingan_annual_reports(self, company, allowed_periods, targets, handled):
        hosts = ('life.pingan.com', 'cdn.life.pingan.com')
        try:
            page = await self.gateway.fetch_page(PINGAN_ANNUAL_REPORTS, {'method': 'POST', 'followRedirects': False})
            payload = json.loads(page['html'])
            rows = payload.get('DATA') if isinstance(payload, dict) and payload.get('CODE') == '00' else None
            if not isinstance(rows, list):
                raise ValueError('missing_pingan_annual_listing')
        except Exception as error:
            yield f'securities_listing:{PINGAN_ANNUAL_REPORTS}:{error}'
            return
        for row in rows:
            if not isinstance(row, dict):
                continue
            title = (row.get('attachmentName') or '').strip()
            match = TITLE.search(title)
            if not match or '年度信息披露报告' not in title:
                continue
            period = filing_period(match)
            if period not in allowed_periods:
                continue
            target = urljoin(page['url'], (row.get('attachmentDmzUrl') or '').strip())
            if not urlsplit(target).path.lower().endswith('.pdf'):
                continue
            if targets and target not in targets:
                continue
            if handled is not None:
                handled.add(target)
            disclosed_on = (row.get('showTime') or '').strip()[:10] or None
            async for obs in self._publish_securities_pdf(
                company, target, period, hosts, PINGAN_ANNUAL_REPORTS, disclosed_on,
                report_scope='annual_disclosure_report',
            ):
                yield obs

    async def _static_annual_reports(self, company, listing_url, hosts, allowed_periods, targets, handled):
        try:
            page = await self._page(listing_url, hosts)
        except Exception as error:
            yield f'securities_listing:{listing_url}:{error}'
            return
        soup = BeautifulSoup(page['html'], 'html.parser')
        seen = set()
        for anchor in soup.select('a[href]'):
            href = anchor['href']
            if not urlsplit(href).path.lower().endswith('.pdf'):
                continue
            raw = ' '.join(anchor.get_text(' ', strip=True).split())
            date_match = re.search(r'(\d{4}-\d{2}-\d{2})', raw)
            title = raw[:date_match.start()].strip() if date_match else raw
            match = TITLE.search(title)
            if not match or '年度信息披露报告' not in title:
                continue
            period = filing_period(match)
            if period not in allowed_periods:
                continue
            target = urljoin(page['url'], href.replace('//upload/', '/upload/'))
            if target in seen:
                continue
            seen.add(target)
            if targets and target not in targets:
                continue
            if handled is not None:
                handled.add(target)
            disclosed_on = date_match[1] if date_match else None
            if disclosed_on is None:
                path_date = re.search(r'/(\d{4})/(\d{2})[-/](\d{2})/', urlsplit(target).path)
                if path_date:
                    disclosed_on = f'{path_date[1]}-{path_date[2]}-{path_date[3]}'
            async for obs in self._publish_securities_pdf(
                company, target, period, hosts, listing_url, disclosed_on,
                report_scope='annual_disclosure_report',
            ):
                yield obs

    async def _publish_securities_pdf(self, company, target, period, hosts, listing_url, disclosed_on, *,
                                      securities_code=None, report_scope='issuer_periodic_report'):
        source = {}
        try:
            final, body = await self._pdf(target, hosts)
            source = {'url': final, 'sha256': sha256(body).hexdigest(), 'sizeBytes': len(body)}
            issuer = dict(company, securitiesCode=securities_code) if securities_code else dict(company)
            report = await asyncio.to_thread(read_securities_filing, issuer, period, source, body)
        except Exception as error:
            kind = REASONS.get(str(error))
            if isinstance(error, PdfReadError) or str(error) in INVALID_PDF:
                kind = 'original_integrity'
            yield {'reason': f'securities_report:{error}', 'target': target, 'report_period': period,
                   'record_key': 'full_report', 'review_kind': kind, 'source': source}
            return
        if report['shareholders'] and not report['issues'] and not report['missing_fields']:
            try:
                yield await self._profile(company, 'shareholding', 'issuer_shareholders', final, period,
                                          body, 'application/pdf', report['shareholders'], published=disclosed_on)
            except Exception as error:
                yield {'reason': f'shareholder_publication:{error}', 'target': target}
        yield _observation('securities_quarterly_report', 'official_securities_filings', final,
                           'full_report', body, 'application/pdf', {'securities_filing': report},
                           period=period, provenance={'listing_url': listing_url, 'disclosed_on': disclosed_on,
                                                      'discovery_target': target, 'report_scope': report_scope})

    async def catalog(self, company):
        adapter = CompanyRegistry(self.gateway).catalog_for(company, [])
        catalog = await CatalogReader(adapter).walk(page_size=50)
        for scope in catalog.coverage:
            for failure in scope.failures:
                yield dict(reason=f'catalog_incomplete:{failure.code}', source_url=failure.url,
                           catalog_key=scope.entry.key, cursor=failure.cursor)
            parent = scope.parent.identity_key() if scope.parent else ''
            for query, page in scope.pages:
                if not page.source.text:
                    continue
                facts = {'rows': [{'name': row.name, 'ref': asdict(row.ref), 'sales_status': row.sales_status,
                                  'version_status': row.version_status,
                                  'attachments': [asdict(item) for item in row.attachments]} for row in page.rows]}
                coverage = {'unit': 'directory_row', 'observed_count': scope.observed_rows,
                            'declared_total': scope.reported_total,
                            'status': ('partial' if not scope.complete else
                                       'coverage_unknown' if scope.reported_total is None else 'observed')}
                mime = 'text/html' if page.source.text.lstrip().startswith('<') else 'application/json'
                yield _observation('product_catalog', 'official_product_directory', page.source.url,
                                   upstream_fingerprint([scope.entry.key, parent, query.cursor]),
                                   page.source.text.encode('utf-8'), mime, facts,
                                   coverage=coverage if query.cursor == scope.entry.first_cursor else None,
                                   provenance={'catalog_key': scope.entry.key, 'cursor': query.cursor, 'parent': parent})

    async def _profile(self, company, category, source, url, key, body, mime, facts, *, published=None):
        observation = _observation(category, source, url, key, body, mime, {'profile_facts': facts})
        evidence = dict(kind='regulator' if source.startswith('nfra_') else 'insurer', url=url,
                        capturedAt=observation.fetched_at.isoformat(), sha256=sha256(body).hexdigest(),
                        contentType=mime, publishedOn=published)
        observation.provenance['profile_evidence'] = evidence
        return observation

    async def legal_entities(self, company):
        page = await self._page(NFRA_LIST, ('www.nfra.gov.cn',))
        listing = json.loads(page['html']).get('data')
        rows = listing.get('rows') if isinstance(listing, dict) else listing
        if not isinstance(rows, list):
            raise ValueError('unconfirmed_nfra_listing')
        ids = [str(row['docId']) for row in rows
               if re.fullmatch(r'保险机构法人名单[（(].+[）)]', row.get('docSubtitle') or row.get('docTitle') or '')]
        if not ids:
            raise ValueError('nfra_legal_entity_notice_not_found')
        for doc_id in ids:
            target = NFRA_DETAIL + doc_id
            try:
                detail = await self._page(target, ('www.nfra.gov.cn',))
                data = json.loads(detail['html'])['data']
                links = [item['urlOtherName'] for item in data['attachmentInfoVOList']
                         if '保险机构法人名单' in item['title'] and item['title'].lower().endswith('.pdf')]
                if len(links) != 1:
                    yield {'reason': 'nfra_legal_entity_attachment_unconfirmed', 'target': target, 'record_key': doc_id}
                    continue
                target = urljoin(NFRA, links[0])
                url, body = await self._pdf(target, ('www.nfra.gov.cn',))
                facts = await asyncio.to_thread(nfra_facts, body, company['name'])
            except Exception as error:
                kind = REASONS.get(str(error))
                if isinstance(error, PdfReadError) or str(error) in INVALID_PDF:
                    kind = 'original_integrity'
                yield {'reason': str(error) if isinstance(error, ValueError) else type(error).__name__,
                       'target': target, 'record_key': doc_id, 'review_kind': kind}
                continue
            if not facts:
                yield {'reason': 'nfra_legal_entity_row_unconfirmed', 'target': url, 'record_key': doc_id,
                       'source': {'sha256': sha256(body).hexdigest()}}
                continue
            yield await self._profile(company, 'legal_entity', 'nfra_legal_entities', url, doc_id, body,
                                      'application/pdf', facts, published=data['publishDate'][:10])

    async def institutions(self, company, targets=(), handled=None):
        if company['name'] == NCI:
            async for item in self._nci_institutions(company, targets, handled):
                yield item
            return
        index = await self._page(AXA_NOTICES, REGISTRY[AXA])
        soup = BeautifulSoup(index['html'], 'html.parser')
        urls = list(dict.fromkeys(urljoin(index['url'], tag['href']) for tag in soup.find_all('a', href=True)
                    if re.search(r'/information/license_notice/\d+\.jsp$', tag['href'])))
        if not urls:
            yield 'institution_notice_listing_unconfirmed'
        for url in urls[:10]:
            if targets and url not in targets:
                continue
            if handled is not None:
                handled.add(url)
            try:
                page = await self._page(url, REGISTRY[AXA])
                facts = institution_facts(page['html'], company['name'])
                if not facts:
                    yield {'reason': 'institution_notice_unresolved', 'target': url,
                           'record_key': urlsplit(url).path, 'source': {'sha256': sha256(_body(page)).hexdigest()}}
                    continue
                yield await self._profile(company, 'institution_event', 'official_license_notices', page['url'],
                                          urlsplit(url).path, _body(page), 'text/html', facts)
            except Exception as error:
                yield {'reason': f'institution_notice:{error}', 'target': url}

    async def _nci_institutions(self, company, targets, handled):
        hosts = ('www.newchinalife.com', 'static-cdn.newchinalife.com')
        index = await self._page(NCI_NOTICES, hosts)
        soup = BeautifulSoup(index['html'], 'html.parser')
        urls = list(dict.fromkeys(
            urljoin(index['url'], tag['href']) for tag in soup.select('a[href]')
            if urlsplit(tag['href']).path.lower().endswith('.pdf')
            and ('保险许可证' in tag.get_text(' ', strip=True) or '变更营业场所' in tag.get_text(' ', strip=True))
        ))
        if not urls:
            yield 'institution_notice_listing_unconfirmed'
        for url in urls[:10]:
            if targets and url not in targets:
                continue
            if handled is not None:
                handled.add(url)
            try:
                final, body = await self._pdf(url, hosts)
                facts = await asyncio.to_thread(nci_institution_pdf_facts, body, company['name'])
                if not facts:
                    yield {'reason': 'institution_notice_unresolved', 'target': url,
                           'record_key': urlsplit(url).path, 'source': {'sha256': sha256(body).hexdigest()}}
                    continue
                yield await self._profile(company, 'institution_event', 'official_license_notices', final,
                                          urlsplit(final).path, body, 'application/pdf', facts)
            except Exception as error:
                yield {'reason': f'institution_notice:{error}', 'target': url}

    async def axa_dividends(self, company, targets=(), handled=None):
        index = await self._page(AXA_DIVIDENDS, REGISTRY[AXA])
        soup = BeautifulSoup(index['html'], 'html.parser')
        reports = {m[1]: urljoin(index['url'], tag['href']) for tag in soup.find_all('a', href=True)
                   if (m := re.search(r'/dividend(20\d{2})/publicIndex\.jsp$', tag['href']))}
        if not reports:
            yield 'dividend_directory_unconfirmed'
        for period, url in sorted(reports.items(), reverse=True)[:2]:
            if targets and url not in targets:
                continue
            if handled is not None:
                handled.add(url)
            try:
                page = await self._page(url, REGISTRY[AXA])
                cells, window = axa_dividend_rows(page['html'])
                if not cells:
                    raise ValueError('dividend_table_unconfirmed')
                yield _observation('dividend', 'official_dividend_rates', page['url'], 'anniversary_disclosure',
                                   _body(page), 'text/html', {'rates': cells, 'anniversary_window': window}, period=period,
                                   coverage={'unit': 'disclosure_row', 'observed_count': len(cells),
                                             'declared_total': None, 'status': 'coverage_unknown'})
            except Exception as error:
                yield {'reason': f'dividend_report:{error}', 'target': url, 'report_period': period,
                       'record_key': 'anniversary_disclosure', 'review_kind': REASONS.get(str(error))}


def nfra_facts(body, name):
    pages = [page.extract_text() or '' for page in PdfReader(BytesIO(body)).pages]
    title = re.search(r'保险机构法人名单\s*截至\s*(\d{4})年\s*(\d{1,2})月\s*(\d{1,2})日', pages[0])
    if title is None:
        return []
    observed = date(*map(int, title.groups())).isoformat()
    for page, text in enumerate(pages, 1):
        lines = text.splitlines()
        for index, line in enumerate(lines):
            if name not in line:
                continue
            match = re.search(rf'{re.escape(name)}\s+[a-zA-Z][a-zA-Z ,.&()\-]+\s+(\d{{6}})\b', line)
            if match:
                locator = f'第{page}页第{index + 1}行 法人名称及机构编码'
                return [dict(kind='legal_entity', locator=locator, observedOn=observed, value={'name': name}),
                        dict(kind='identifier', locator=locator, observedOn=observed,
                             value={'namespace': 'nfra_legal_entity', 'code': match[1]})]
    return []


def institution_facts(html, company):
    paragraphs = BeautifulSoup(html, 'html.parser').find_all('p')
    labels = {}
    for paragraph in paragraphs:
        label, sep, value = paragraph.get_text(' ', strip=True).strip().partition('：')
        if sep and value.strip():
            labels[label] = value.strip()
    old, new, code = (labels.get(key, '') for key in ('原机构名称', '现机构名称', '机构编码'))
    if not (old.startswith(company) and new.startswith(company) and re.fullmatch(r'\d{15}', code)):
        return []
    previous = {'name': old, 'address': labels.get('原机构住所')}
    current = {'name': new, 'address': labels.get('现机构住所')}
    facts = []
    for event, label, before, after in (
        ('rename', '原机构名称、现机构名称', old, new),
        ('relocation', '原机构住所、现机构住所', previous['address'], current['address']),
    ):
        if before and after and before != after:
            facts.append(dict(kind='institution_event', locator='换证公告：' + label,
                              value=dict(institutionKey=code, event=event, previous=previous, current=current)))
    if (serial := labels.get('许可证流水号')) and (issued := labels.get('发证日期')):
        match = re.fullmatch(r'(\d{4})年(\d{1,2})月(\d{1,2})日', issued)
        if match:
            observed = date(*map(int, match.groups())).isoformat()
            facts.append(dict(kind='institution_event', locator='换证公告：许可证流水号、发证日期',
                              dates={'issuedOn': observed}, value=dict(institutionKey=code, event='license_reissued',
                              previous=previous, current=dict(current, licenseSerial=serial))))
    return facts


def axa_dividend_rows(html):
    result = []
    soup = BeautifulSoup(html, 'html.parser')
    text = soup.get_text(' ', strip=True)
    day = r'(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日'
    span = re.search(r'保单周年日(?:在|为)\s*' + day + r'\s*(?:至|到)\s*' + day, text)
    window = [date(*map(int, span.groups()[i:i + 3])).isoformat() for i in (0, 3)] if span else None
    for item in soup.select('.product-content[id]'):
        title = item.select_one('.product-detail-title')
        for table_number, table in enumerate(item.find_all('table'), 1):
            rows = table.find_all('tr')
            labels = [cell.get_text(' ', strip=True) for cell in rows[0].find_all('th')] if rows else []
            for row_number, row in enumerate(rows[1:], 2):
                cells = [cell.get_text(' ', strip=True) for cell in row.find_all('td')]
                if title and len(cells) == len(labels) and any(
                        re.fullmatch(r'\d+(?:\.\d+)?[%％]', cell) for cell in cells):
                    result.append({'name': title.get_text(' ', strip=True),
                                   'values': dict(zip(labels, cells)),
                                   'locator': f"#{item['id']} table:nth-of-type({table_number}) tr:nth-of-type({row_number})"})
    return result, window
