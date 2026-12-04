"""Reconcile the bounded UP-10 sample using the UP-05 isolated store and official reports."""

import argparse
import asyncio
from decimal import Decimal
from hashlib import sha256
import json
from pathlib import Path

import httpx

from baoxian_api.company_disclosure_analytics import CompanyDisclosureAnalytics
from baoxian_api.company_disclosures import AiaCompanyDisclosures, ChinaLifeCompanyDisclosures
from baoxian_api.company_gateway import CompanyHttpGateway
from baoxian_api.company_securities_filing import read_securities_filing
from baoxian_api.dividend.history_store import MySQLDividendHistory


PERIODS = ['2025-Q4', '2026-Q1', '2026-Q2', '2026-Q3']
SERVICES = {'aia': AiaCompanyDisclosures, 'chinalife': ChinaLifeCompanyDisclosures}


def _verify_receipt(root, receipt):
    assert json.loads((root / receipt['resultPath']).read_bytes()) == receipt
    for key in ('source', 'original', 'article'):
        if source := receipt.get(key):
            assert sha256((root / source['path']).read_bytes()).hexdigest() == source['sha256']


def _securities_samples(path, company):
    receipts = json.loads((path / 'receipts.json').read_bytes())
    filings = []
    for period, key in [('2026-Q1', 'cl_q1_sec'), ('2026-Q3', 'cl_q3_sec')]:
        receipt = receipts[key]
        source = {**receipt, 'path': f'{key}.body'}
        filing = read_securities_filing(company, period, source, (path / source['path']).read_bytes())
        filing['artifact_root'] = str(path.resolve())
        filings.append(filing)
    return filings


async def _run(up05, output, mysql_port, up08):
    database_url = f'mysql://baoxian:baoxian_dev@127.0.0.1:{mysql_port}/baoxian_product_test'
    store = MySQLDividendHistory(database_url)
    companies = {company['name']: company for company in store.list()}
    prior = json.loads((up05 / 'reconciliation.json').read_bytes())['results']
    reports, discoveries, filings = {}, {}, {}

    async def wait(host, interval):
        await asyncio.sleep(interval / 1000)

    async with httpx.AsyncClient(timeout=30) as client:
        gateway = CompanyHttpGateway(client, lambda: {
            'retryAttempts': 2, 'domainIntervalMs': 500, 'requestTimeoutMs': 30_000,
        }, wait)
        for label, service_type in SERVICES.items():
            company = companies[service_type.company_name]
            company_id = company['id']
            old = prior[label]['solvency']
            for receipt in [old['discovery'], *old['reports']]:
                _verify_receipt(up05 / label, receipt)
            for report in old['reports']:
                report['artifact_root'] = str((up05 / label).resolve())
            old['discovery']['artifact_root'] = str((up05 / label).resolve())

            service = service_type(company_id, gateway=gateway, output_dir=output / label)
            discovery = await service.discover(kind='solvency', periods=PERIODS[:-1])
            more = [await service.acquire(candidate['candidateId']) for candidate in discovery['candidates']]
            for receipt in [discovery, *more]:
                _verify_receipt(service.output_dir, receipt)
                receipt['artifact_root'] = str(service.output_dir.resolve())
            reports[company_id] = [*old['reports'], *more]
            discoveries[company_id] = [old['discovery'], discovery]
            if up08 and label == 'chinalife':
                filings[company_id] = _securities_samples(up08, company)

    analytics = CompanyDisclosureAnalytics(store, store, solvency_reports=reports,
                                          solvency_discoveries=discoveries, securities_filings=filings)
    result = {}
    for label, service_type in SERVICES.items():
        company_id = companies[service_type.company_name]['id']
        result[label] = {
            'quarters': analytics.read_quarters(company_id, PERIODS[0], PERIODS[-1])['quarters'],
            'dividends': analytics.read_dividends(company_id, 2024, 2025),
        }
        last = result[label]['quarters'][-1]
        current, = [report for report in last['reports'] if report['current']]
        assert [fact['basis'] for fact in current['facts']['netProfit']] == ['quarter', 'year_to_date']
        expected = {'aia': ('225.02', '317.40'), 'chinalife': ('156.29', '197.56')}[label]
        assert tuple(current['facts'][field]['value'] for field in (
            'coreSolvencyRatio', 'comprehensiveSolvencyRatio')) == expected
        for group in result[label]['dividends']['groups']:
            for year in group['years']:
                values = [sample for sample in year['samples'] if sample['included']]
                assert year['sample_count'] == len(values)
                assert year['attaining_count'] == sum(Decimal(sample['percent']) >= 100 for sample in values)
    output.mkdir(parents=True, exist_ok=True)
    (output / 'analytics.json').write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('up05', type=Path, help='UP-05 sample output for the same isolated store')
    parser.add_argument('output', type=Path)
    parser.add_argument('--mysql-port', type=int, required=True)
    parser.add_argument('--up08-samples', type=Path, help='optional retained public securities originals')
    args = parser.parse_args()
    asyncio.run(_run(args.up05, args.output, args.mysql_port, args.up08_samples))


if __name__ == '__main__':
    main()
