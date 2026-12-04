"""Reconcile the two-company UP-05 sample in an isolated Compose project."""

import argparse
import asyncio
from collections import Counter
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
from uuid import uuid4

import httpx

from baoxian_api.company_disclosures import AiaCompanyDisclosures, ChinaLifeCompanyDisclosures
from baoxian_api.company_gateway import CompanyHttpGateway
from baoxian_api.company_material_coverage import CompanyMaterialCoverage
from baoxian_api.dividend.aia import COMPANY as AIA, fetch_public_aia
from baoxian_api.dividend.chinalife import COMPANY as CHINA_LIFE
from baoxian_api.dividend.history import AiaDividendHistoryProcessor, read_dividend_original
from baoxian_api.dividend.history_store import MySQLDividendHistory
from baoxian_api.dividend.history_worker import dividend_worker, enqueue_dividend_history
from baoxian_api.queue import BullMQTaskQueue
from baoxian_api.storage import MinioStorage


PERIOD = '2026-Q3'
AIA_NAMES = [
    '友邦传世经典乐享2024终身寿险（分红型）',
    '友邦传世经典乐享2025终身寿险（分红型）',
    '友邦年年红系列产品',
    '友邦悦享丰盈终身寿险（分红型）',
]
CHINA_LIFE_SELECTION = [('SJJ', 2025), ('SJJ', 2024)]
CNINFO_URL = 'https://static.cninfo.com.cn/finalpage/2026-10-31/1225647445.PDF'


async def _bounded_aia_fetch(url, request):
    await asyncio.sleep(1)
    return await fetch_public_aia(url, request)


async def _empty_identity(company_id):
    return [], None, {}


def _company(store, name, site):
    return next((company for company in store.list() if company['name'] == name), None) or store.create({
        'name': name, 'officialSiteUrl': site,
    })


def _read_json_locator(document, locator):
    value = document
    for key in locator.strip('/').split('/'):
        value = value[int(key)] if isinstance(value, list) else value[key]
    return value


async def _verify_snapshots(store, storage, company_id, receipt):
    references = [receipt['catalog'], *receipt['snapshots']]
    if receipt.get('years'):
        references.append(receipt['years'])
    verified = []
    for reference in references:
        snapshot, = store.read(company_id, snapshot_id=reference['id'])
        source = snapshot['source']
        data = json.loads(await read_dividend_original(storage, source))
        result = {'snapshotId': snapshot['id'], 'version': snapshot['version'], 'queryName': snapshot['productName'],
                  'source': source, 'rowCount': len(snapshot['rows']), 'associations': snapshot['association']}
        cells = []
        for row in snapshot['rows']:
            if isinstance(row, int):
                assert row in data['years']
                continue
            if 'rates' not in row:
                value = _read_json_locator(data, row['locator'])
                if isinstance(value, dict):
                    assert value['insuranceCode'] == row['product_code']
                    value = value['insuranceName']
                assert value == row['product_name']
                continue
            if row['source_field_present']:
                raw = _read_json_locator(data, row['locator'])
                assert all(rate['raw'] == raw for rate in row['rates'].values())
            cells.append({key: row[key] for key in ('locator', 'period_kind', 'report_year',
                                                   'source_field_present', 'rates')})
            for key in ('policy_effective_year', 'period_start_year', 'period_end_year', 'series_members'):
                if key in row:
                    cells[-1][key] = row[key]
        if cells:
            result['cells'] = cells
            result['counts'] = dict(Counter(rate['status'] if cell['source_field_present'] else 'missing_field'
                                            for cell in cells for rate in cell['rates'].values()))
        verified.append(result)
    return verified


async def _solvency(service):
    discovery = await service.discover(kind='solvency', periods=[PERIOD])
    results = [await service.acquire(candidate['candidateId']) for candidate in discovery['candidates']]
    for receipt in [discovery, *results]:
        assert json.loads((service.output_dir / receipt['resultPath']).read_bytes()) == receipt
        for key in ('source', 'article', 'original'):
            if source := receipt.get(key):
                assert sha256((service.output_dir / source['path']).read_bytes()).hexdigest() == source['sha256']
    return {'discovery': discovery, 'reports': results}


def _coverage(store, company_id, year):
    response = CompanyMaterialCoverage(store, None, store).read(company_id, categories=['dividend'], report_year=year)
    return [{key: value for key, value in part.items() if key != 'items'} for part in response['scopes']]


async def _queued_china_life(company_id, database_url, redis_port, client, storage):
    queue_name = f'up05-live-{uuid4().hex[:12]}'
    redis_url = f'redis://:baoxian_redis_dev@127.0.0.1:{redis_port}/1'
    env = {'DATABASE_URL': database_url, 'REDIS_URL': redis_url, 'DIVIDEND_QUEUE_NAME': queue_name}
    queue = BullMQTaskQueue(redis_url, queue_name)
    try:
        async with dividend_worker(env, client=client, storage=storage):
            job = await enqueue_dividend_history(queue, company_id, selections=CHINA_LIFE_SELECTION)
            async with asyncio.timeout(90):
                while await job.getState() not in {'completed', 'failed'}:
                    await asyncio.sleep(.2)
            finished = await queue.queue.getJob(job.id)
            if await finished.getState() == 'failed':
                raise RuntimeError(finished.failedReason)
            return {**finished.returnvalue, 'queue': queue_name, 'jobId': job.id}
    finally:
        await queue.close()


async def _run(output, mysql_port, minio_port, redis_port):
    # Use only the disposable Compose project named in the acceptance instructions.
    database_url = f'mysql://baoxian:baoxian_dev@127.0.0.1:{mysql_port}/baoxian_product_test'
    store = MySQLDividendHistory(database_url)
    storage = MinioStorage('127.0.0.1', minio_port, False, 'baoxian', 'baoxian_minio_dev', 'up05-disclosure-sample')
    aia = _company(store, AIA, 'https://www.aia.com.cn')['id']
    china_life = _company(store, CHINA_LIFE, 'https://www.e-chinalife.com')['id']

    async def throttle(host, interval):
        await asyncio.sleep(interval / 1000)

    async with httpx.AsyncClient(timeout=30) as client:
        gateway = CompanyHttpGateway(client, lambda: {
            'retryAttempts': 2, 'domainIntervalMs': 500, 'requestTimeoutMs': 30_000,
        }, throttle)
        aia_processor = AiaDividendHistoryProcessor(store.publish, storage, _empty_identity, fetch=_bounded_aia_fetch)
        receipts = {
            aia: await aia_processor.process(aia, AIA_NAMES),
            china_life: await _queued_china_life(china_life, database_url, redis_port, client, storage),
        }
        results = {}
        for company_id, label, service in [
            (aia, 'aia', AiaCompanyDisclosures), (china_life, 'chinalife', ChinaLifeCompanyDisclosures),
        ]:
            receipt = receipts[company_id]
            disclosure = await _solvency(service(company_id, gateway=gateway, output_dir=output / label))
            coverage = CompanyMaterialCoverage(store, None, store, solvency_reports={company_id: disclosure['reports']})
            disclosure['coverage'] = coverage.read(company_id, categories=['solvency'], report_period=PERIOD)['scopes']
            results[label] = {
                'dividend': receipt, 'solvency': disclosure,
                'coverage': _coverage(store, company_id, 2025), 'coverageAll': _coverage(store, company_id, None),
                'snapshots': await _verify_snapshots(store, storage, company_id, receipt),
            }
        issuer = await client.get(CNINFO_URL)
        issuer.raise_for_status()
        issuer_hash = sha256(issuer.content).hexdigest()
        results['chinalife']['solvency']['issuerCrossCheck'] = {'url': CNINFO_URL, 'sha256': issuer_hash}
        output.joinpath('reconciliation.json').write_text(json.dumps({
            'checkedAt': datetime.now(timezone.utc).isoformat(), 'results': results,
        }, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')

    aia, china_life = results['aia'], results['chinalife']
    assert aia['dividend']['status'] == china_life['dividend']['status'] == 'completed'
    for result in (aia, china_life):
        inventory, rates = result['coverage']
        assert inventory['declared_total'] == inventory['observed_count'] == result['snapshots'][0]['rowCount']
        assert rates['declared_total'] is None
        assert rates['observed_count'] == sum(cell['report_year'] == 2025 and cell['source_field_present']
                                              for sample in result['snapshots'] for cell in sample.get('cells', []))
    for result, ratios in [(aia, ('225.02', '317.40')), (china_life, ('156.29', '197.56'))]:
        assert result['solvency']['reports']
        assert all(item['status'] == 'acquired' for item in result['solvency']['reports'])
        assert all((item['facts']['coreSolvencyRatio']['value'], item['facts']['comprehensiveSolvencyRatio']['value'])
                   == ratios for item in result['solvency']['reports'])
    reports = aia['solvency']['reports']
    assert {item['candidate']['version'] for item in reports} == {'original', 'corrected'}
    assert len({item['original']['sha256'] for item in reports}) == 2
    current, = [item for item in aia['solvency']['coverage'][0]['items'] if item['current']]
    assert current['evidence']['candidate']['version'] == 'corrected'
    assert china_life['solvency']['reports'][0]['original']['sha256'] == issuer_hash


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path)
    parser.add_argument('--mysql-port', type=int, required=True)
    parser.add_argument('--minio-port', type=int, required=True)
    parser.add_argument('--redis-port', type=int, required=True)
    args = parser.parse_args()
    if min(args.mysql_port, args.minio_port, args.redis_port) < 40000:
        parser.error('pass the dedicated high ports of the isolated Compose project')
    args.output.mkdir(parents=True, exist_ok=True)
    asyncio.run(_run(args.output, args.mysql_port, args.minio_port, args.redis_port))


if __name__ == '__main__':
    main()
