"""Read Taikang Life's embedded dividend realization rates from its official disclosure page."""

import asyncio
from datetime import datetime, timezone
from hashlib import sha256
import json
import re
from urllib.parse import urlsplit

import httpx

from ..companies import CompanyNotFoundError
from .notices import MAX_NOTICE_BYTES, percent

COMPANY = '泰康人寿保险有限责任公司'
PAGE_URL = 'https://www.taikanglife.com/publicinfonew/specialinfo/dividendRealization/dividendRealization.html'
CATALOG_KEY = 'taikang-products'
DETAIL_KEY = 'taikang-rates'


def _official_url(url):
    parts = urlsplit(url)
    return parts.scheme == 'https' and parts.netloc.lower() in ('www.taikanglife.com', 'taikanglife.com')


async def _get(client, url, *, wait=None):
    if not _official_url(url):
        raise ValueError('unexpected_taikang_source_url')
    if wait is not None:
        await wait(urlsplit(url).netloc)
    async with client.stream('GET', url, follow_redirects=False) as response:
        response.raise_for_status()
        buffer = bytearray()
        async for chunk in response.aiter_bytes():
            buffer.extend(chunk)
            if len(buffer) > MAX_NOTICE_BYTES:
                raise ValueError('notice_size_limit')
    return bytes(buffer)


async def _save_html(storage, source, body):
    if len(body) != source['bytes'] or sha256(body).hexdigest() != source['sha256']:
        raise ValueError('dividend_source_hash_mismatch')
    key = f"dividends/taikang/{source['sha256']}.html"
    await storage.put_if_absent(key, body, 'text/html; charset=utf-8')
    return {**source, 'storageKey': key}


def parse_taikang_embedded_dividends(body):
    html = body.decode('utf-8', errors='replace')
    match = re.search(r'productArray\s*=\s*JSON\.parse\(\s*([\'"])([\s\S]*?)\1\s*\)', html)
    if not match:
        raise ValueError('missing_taikang_dividend_payload')
    raw = match[2].replace('\\"', '"').replace("\\'", "'").replace('\\\\', '\\')
    try:
        data = json.loads(raw)
    except ValueError as error:
        raise ValueError('invalid_taikang_dividend_json') from error
    if not isinstance(data, dict) or not data:
        raise ValueError('missing_taikang_dividend_products')

    catalog, by_product = [], {}
    for index, (product_name, accounts) in enumerate(data.items()):
        if not isinstance(product_name, str) or not product_name.strip() or not isinstance(accounts, dict):
            continue
        pname = product_name.strip()
        catalog.append({'product_name': pname, 'accounts': list(accounts.keys()), 'locator': f'/productArray/{index}'})
        rows = []
        for account_key, metrics in accounts.items():
            if not isinstance(metrics, dict):
                continue
            for period_label, raw_val in metrics.items():
                label = str(period_label).strip()
                val = str(raw_val or '').strip()
                if not label or val in {'', '—', '-'}:
                    continue
                is_year = bool(re.fullmatch(r'\d{4}', label))
                rows.append({
                    'product_name': pname,
                    'account': account_key,
                    'scope': 'product_disclosure',
                    'layout': 'yearly',
                    'locator': f'/productArray/{pname}/{account_key}/{label}',
                    'report_year': int(label) if is_year else None,
                    'period_kind': 'annual' if is_year else 'historical_average',
                    'period_label': label,
                    'rates': {'cash': percent(val)},
                })
        if rows:
            by_product[pname] = rows
    if not catalog:
        raise ValueError('missing_taikang_dividend_products')
    return catalog, by_product


class TaikangDividendHistoryProcessor:
    """Persist Taikang Life's dividend catalog and selected product histories."""

    def __init__(self, store, storage, client, *, wait_for_domain=None, retry=None):
        self.store, self.storage, self.client = store, storage, client
        self.wait_for_domain = wait_for_domain
        self.retry = retry

    async def process(self, company_id, names=None, *, discover=False):
        if type(company_id) is not int or company_id <= 0:
            raise ValueError('company_id must be a positive local company ID')
        company = next((row for row in await asyncio.to_thread(self.store.list) if row['id'] == company_id), None)
        if company is None:
            raise CompanyNotFoundError(company_id)
        if company['name'] != COMPANY:
            raise ValueError('dividend_company_not_taikang')
        receipt = {'companyId': company_id, 'catalog': None, 'snapshots': [], 'failures': []}

        async def fetch():
            async def request():
                return await _get(self.client, PAGE_URL, wait=self.wait_for_domain)

            return await self.retry(request) if self.retry else await request()

        try:
            body = await fetch()
            catalog, by_product = parse_taikang_embedded_dividends(body)
            source = {
                'key': CATALOG_KEY, 'url': PAGE_URL, 'company': COMPANY, 'method': 'GET',
                'sha256': sha256(body).hexdigest(), 'bytes': len(body),
                'fetchedAt': datetime.now(timezone.utc).isoformat().replace('+00:00', 'Z'),
            }
            saved = await _save_html(self.storage, source, body)
            receipt['catalog'] = await asyncio.to_thread(self.store.publish, company_id, '', saved, catalog, [])
        except (httpx.HTTPError, ValueError) as error:
            receipt['failures'].append({'stage': 'catalog', 'reason': str(error) or type(error).__name__})
            return {**receipt, 'status': 'failed'}

        if discover and names is None:
            return {**receipt, 'status': 'completed'}

        selected = list(dict.fromkeys(names)) if names is not None else list(by_product)
        for product_name in selected:
            rows = by_product.get(product_name)
            if not rows:
                receipt['failures'].append({'productName': product_name, 'reason': 'unknown_taikang_product'})
                continue
            detail_source = {**saved, 'key': DETAIL_KEY, 'request': {'productName': product_name}}
            published = await asyncio.to_thread(self.store.publish, company_id, product_name, detail_source, rows, [])
            receipt['snapshots'].append({'productName': product_name, **published, 'rowCount': len(rows)})

        status = 'completed' if not receipt['failures'] else 'partial_failed' if receipt['snapshots'] else 'failed'
        return {**receipt, 'status': status}
