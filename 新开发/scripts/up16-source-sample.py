"""Sample public sources without connecting to MySQL, Redis or MinIO."""

import argparse
import asyncio
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx

from baoxian_api.company_gateway import CompanyHttpGateway
from baoxian_api.company_refresh import AXA, AXA_ROOT, CHINA, SOLVENCY, CompanyRefresh, institution_facts
from baoxian_api.company_registry import CompanyRegistry
from baoxian_api.dividend.aia import COMPANY as AIA
from baoxian_api.dividend.history import AiaDividendHistoryProcessor
from baoxian_api.dividend.chinalife import ChinaLifeDividendHistoryProcessor
from baoxian_api.official_catalog import CatalogQuery, CatalogReader


COMPANIES = [dict(id=index, name=name, officialSiteUrl=url) for index, (name, url) in enumerate([
    (AIA, 'https://www.aia.com.cn'), (CHINA, 'https://www.e-chinalife.com'), (AXA, AXA_ROOT)
], 1)]


class RecordedDividends:
    def __init__(self):
        self.snapshots = []

    def list(self):
        return COMPANIES

    def publish(self, company_id, name, source, rows, association):
        self.snapshots.append(dict(source=source['url'], sha256=source['sha256'], row_count=len(rows)))
        return {'id': len(self.snapshots)}


async def capture(refresh, company, handler, path):
    sources = []
    try:
        async for item in handler(company):
            if isinstance(item, str):
                sources.append({'reason': item})
            elif isinstance(item, dict):
                sources.append(item)
            else:
                digest = sha256(item.body).hexdigest()
                (path / digest).write_bytes(item.body)
                sources.append(dict(category=item.category, source_url=str(item.source_url), sha256=digest,
                                    period=item.report_period, coverage=item.coverage.model_dump() if item.coverage else None,
                                    facts=item.facts))
    except (ValueError, httpx.HTTPError, RuntimeError, TimeoutError) as error:
        sources.append({'reason': str(error)})
    return sources


async def sample(path):
    path.mkdir(parents=True, exist_ok=True)
    summary = {}
    domain_locks = {}

    async def wait(host, ms):
        async with domain_locks.setdefault(host, asyncio.Lock()):
            await asyncio.sleep(ms / 1000)

    async with httpx.AsyncClient() as client:
        gateway = CompanyHttpGateway(client, lambda: {
            'retryAttempts': 1, 'requestTimeoutMs': 15000, 'domainIntervalMs': 500,
        }, wait)
        refresh = CompanyRefresh(gateway, SimpleNamespace(storage=None), 'mysql://localhost/unused', enabled=False)
        refresh.profile = SimpleNamespace(publish=AsyncMock())
        for company in COMPANIES:
            issuer = company['name']
            summary[issuer] = {}
            report = summary[issuer]
            for handler in (refresh.legal_entities, refresh.solvency):
                report[handler.__name__] = await capture(refresh, company, handler, path)
            adapter = CompanyRegistry(gateway).catalog_for(company, [])
            catalog = adapter.list_catalogs()[0]
            page = await CatalogReader(adapter).read_page(CatalogQuery(catalog, catalog.first_cursor, 20))
            report['catalog_sample'] = dict(observed_rows=len(page.rows), declared_total=page.reported_total,
                                            source_url=page.source.url, issues=[item.code for item in page.failures])
            if issuer == CHINA:
                report['securities'] = await capture(refresh, company, refresh.securities, path)
                with TemporaryDirectory() as folder:
                    result = await SOLVENCY[issuer](company['id'], gateway=gateway, output_dir=folder).discover(
                        kind='solvency', periods=['2023-Q3', '2026-Q3'])
                report['historical_listing'] = {key: result[key] for key in (
                    'status', 'listingScope', 'unmatchedPeriods', 'issues')}
            elif issuer == AXA:
                report['dividends'] = await capture(refresh, company, refresh.axa_dividends, path)
                notice = await gateway.fetch_page(AXA_ROOT + '/information/license_notice/18387.jsp')
                body = notice['body']
                digest = sha256(body).hexdigest()
                (path / digest).write_bytes(body)
                report['institution_sample'] = dict(source_url=notice['url'], sha256=digest,
                                                    facts=institution_facts(notice['html'], issuer))
        async def save(key, body, content_type):
            (path / sha256(body).hexdigest()).write_bytes(body)
        dividend_store = RecordedDividends()
        processor = ChinaLifeDividendHistoryProcessor(dividend_store, SimpleNamespace(put_if_absent=save), client)
        dividend_receipt = await processor.process(2, [('SJJ', 2025)])
        summary[CHINA]['dividend_sample'] = dict(status=dividend_receipt['status'], snapshots=dividend_store.snapshots,
                                                 failures=dividend_receipt['failures'])
        aia_store = RecordedDividends()
        async def identity(company_id):
            return [], None, {}

        aia = AiaDividendHistoryProcessor(aia_store.publish, SimpleNamespace(put_if_absent=save), identity)
        aia_receipt = await aia.process(1, ['友邦传世经典乐享2024终身寿险（分红型）'])
        summary[AIA]['dividend_sample'] = dict(status=aia_receipt['status'], snapshots=aia_store.snapshots,
                                               failures=aia_receipt['failures'])
    (path / 'report.json').write_text(json.dumps(summary, ensure_ascii=False, indent=2, default=str), encoding='utf-8')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path)
    asyncio.run(sample(parser.parse_args().output))
