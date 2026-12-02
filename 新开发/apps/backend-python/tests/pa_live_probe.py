"""Bounded, read-only PA evidence probe. Run from backend root; no services or DB."""
import asyncio
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
import sys

import httpx

from baoxian_api.catalog_acceptance import (
    _manifest, _json_bytes, _write, _acquire, _report, _load_manifest, _load_receipt, _verified,
)
from baoxian_api.company_gateway import CompanyHttpGateway
from baoxian_api.official_catalog import CatalogReader
from baoxian_api.pa_adapter import PingAnLifeAdapter


def read_pilot(directory):
    from pypdfium2 import PdfDocument
    manifest = _load_manifest(directory)
    candidates = json.loads((directory / 'pilot-candidates.json').read_text(encoding='utf-8'))
    references = {ref['id']: ref for ref in manifest['references']}
    responses = json.loads((directory / 'http.json').read_text(encoding='utf-8'))
    checked, results = {}, []
    for ref in candidates:
        assert references[ref['id']] == ref
        receipt = _load_receipt(directory, ref)
        assert receipt and receipt['sources'] == ref['sources']
        value = {'id': ref['id'], 'reference': ref['reference'], 'url': ref['attachment']['url'],
                 'kind': ref['attachment']['kind'], 'status': receipt['status']}
        if receipt['status'] == 'verified':
            original = receipt['original']
            assert _verified(directory, original, checked)
            with PdfDocument((directory / original['path']).read_bytes()) as pdf:
                assert len(pdf) > 0
                value.update(sha256=original['sha256'], pages=len(pdf))
        else:
            value['reason'] = receipt.get('reason')
            response = next((r for r in reversed(responses) if r['url'] == value['url']), None)
            if response:
                body = (directory / response['path']).read_bytes()
                assert sha256(body).hexdigest() == response['sha256']
                value['rawResponse'] = {k: response[k] for k in ('url', 'status', 'sha256', 'path')}
                value['rawResponse'].update(sizeBytes=len(body), contentType=response['headers'].get('content-type'))
        results.append(value)
    report = {'snapshotsValid': not _report(directory, manifest)['snapshotGaps'],
              'results': results, 'counts': dict(Counter(r['status'] for r in results))}
    _write(directory / 'pilot-readback.json', _json_bytes(report))
    return report


async def main():
    directory = Path(sys.argv[1]).resolve()
    directory.mkdir(parents=True, exist_ok=True)
    settings = {'domainIntervalMs': 1000, 'requestTimeoutMs': 40000, 'retryAttempts': 2}
    next_time = {}
    requests = json.loads((directory / 'http.json').read_text(encoding='utf-8')) if '--resume-pilot' in sys.argv else []

    async def wait(host, interval):
        loop = asyncio.get_running_loop()
        await asyncio.sleep(max(0, next_time.get(host, 0) - loop.time()))
        next_time[host] = loop.time() + interval / 1000

    async def response_hook(response):
        try:
            async with asyncio.timeout(40):
                await response.aread()
        except TimeoutError as error:
            raise httpx.ReadTimeout('试点响应体读取超过 40 秒总时限', request=response.request) from error
        digest = sha256(response.content).hexdigest()
        _write(directory / 'http' / digest, response.content)
        requests.append({'url': str(response.request.url), 'method': response.request.method,
                         'requestBody': response.request.content.decode('utf-8', errors='replace'),
                         'status': response.status_code, 'headers': dict(response.headers),
                         'sha256': digest, 'path': 'http/' + digest})
        _write(directory / 'http.json', _json_bytes(requests))

    async with httpx.AsyncClient(event_hooks={'response': [response_hook]}) as client:
        gateway = CompanyHttpGateway(client, lambda: settings, wait)
        if '--resume-pilot' in sys.argv:
            manifest = _load_manifest(directory)
            chosen = json.loads((directory / 'pilot-candidates.json').read_text(encoding='utf-8'))
        else:
            result = await CatalogReader(PingAnLifeAdapter(gateway)).walk()
            manifest = _manifest(result, {'company': '中国平安人寿保险股份有限公司',
                                         'adapter': 'baoxian_api.pa_adapter:PingAnLifeAdapter', 'pageSize': 100}, directory)
            _write(directory / 'manifest.json', _json_bytes(manifest))
            # Balance current on/off-sale and historical references across four common kinds.
            groups = {}
            for ref in manifest['references']:
                a = ref['attachment']
                if a['status'] != 'available' or a['kind'] not in ('clause', 'rate_table', 'prospectus', 'cash_value_table'):
                    continue
                key = ref['reference']['row']['catalog_key']
                scope = 'history' if key.startswith('history_') else ('off_sale' if key.endswith('_N') else 'on_sale')
                groups.setdefault((scope, a['kind']), []).append(ref)
            chosen, urls = [], set()
            while len(chosen) < 20:
                changed = False
                for bucket in groups.values():
                    while bucket and bucket[0]['attachment']['url'] in urls:
                        bucket.pop(0)
                    if bucket and len(chosen) < 20:
                        ref = bucket.pop(0)
                        chosen.append(ref)
                        urls.add(ref['attachment']['url'])
                        changed = True
                if not changed:
                    break
            _write(directory / 'pilot-candidates.json', _json_bytes(chosen))
        pending = [ref for ref in chosen if _load_receipt(directory, ref) is None]
        await _acquire(directory, {**manifest, 'references': pending}, gateway, settings)
    report = _report(directory, manifest)
    _write(directory / 'report.json', _json_bytes(report))
    receipts = [json.loads((directory / 'receipts' / (r['id'] + '.json')).read_text(encoding='utf-8')) for r in chosen]
    summary = {'catalogComplete': manifest['catalogComplete'], 'catalogs': len(manifest['coverage']), 'rows': sum(c['observed_rows'] for c in manifest['coverage']),
               'references': len(manifest['references']), 'failures': [f for c in manifest['coverage'] for f in c['failures']],
               'pilotCount': len(chosen), 'pilotReceipts': dict(Counter(r['status'] for r in receipts))}
    _write(directory / 'summary.json', _json_bytes(summary))
    read_pilot(directory)
    print(json.dumps(summary, ensure_ascii=True))


if __name__ == '__main__':
    if '--read-pilot' in sys.argv:
        print(json.dumps(read_pilot(Path(sys.argv[1]).resolve()), ensure_ascii=True))
    else:
        asyncio.run(main())
