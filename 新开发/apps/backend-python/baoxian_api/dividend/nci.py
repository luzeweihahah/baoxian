"""Read bounded New China Life dividend disclosures from its public query page."""

import asyncio
from datetime import datetime, timezone
from hashlib import sha256
from urllib.parse import urlencode, urlsplit

import httpx
from bs4 import BeautifulSoup

from ..companies import CompanyNotFoundError
from .notices import MAX_NOTICE_BYTES, yearly_rows

COMPANY = '新华人寿保险股份有限公司'
PAGE_URL = 'https://www.newchinalife.com/node/2360'
CATALOG_KEY = 'nci-products'
DETAIL_KEY = 'nci-product-detail'


def _official_url(url):
    parts = urlsplit(url)
    return parts.scheme == 'https' and parts.netloc.lower() == 'www.newchinalife.com'


async def _get(client, url, *, params=None, wait=None):
    if not _official_url(url):
        raise ValueError('unexpected_nci_source_url')
    if wait is not None:
        await wait(urlsplit(url).netloc)
    async with client.stream('GET', url, params=params, follow_redirects=False) as response:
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
    key = f"dividends/nci/{source['sha256']}.html"
    await storage.put_if_absent(key, body, 'text/html; charset=utf-8')
    return {**source, 'storageKey': key}


def parse_nci_catalog(body):
    soup = BeautifulSoup(body, 'html.parser', from_encoding='utf-8')
    options, seen = [], set()
    for index, option in enumerate(soup.select('option')):
        name = ' '.join(option.get_text(' ', strip=True).split())
        if not name or name in {'请选择', '请选择产品', '全部'} or name in seen:
            continue
        seen.add(name)
        options.append({'product_name': name, 'locator': f'/options/{index}'})
    if not options:
        raise ValueError('missing_nci_dividend_products')
    return options


def parse_nci_product_rows(body, product_name):
    soup = BeautifulSoup(body, 'html.parser', from_encoding='utf-8')
    rows = []
    for anchor, title, year, rates, notes in yearly_rows(soup):
        rows.append({
            'product_name': title or product_name,
            'query_name': product_name,
            'scope': 'product_disclosure',
            'layout': 'yearly',
            'locator': anchor,
            'report_year': year,
            'period_kind': 'annual',
            'rates': rates,
            'notes': notes,
        })
    if not rows:
        raise ValueError('no_nci_dividend_rows')
    return rows


class NciDividendHistoryProcessor:
    """Persist NCI's dividend catalog options and selected product histories."""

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
            raise ValueError('dividend_company_not_nci')
        receipt = {'companyId': company_id, 'catalog': None, 'snapshots': [], 'failures': []}

        async def fetch(url, **options):
            async def request():
                return await _get(self.client, url, wait=self.wait_for_domain, **options)

            return await self.retry(request) if self.retry else await request()

        try:
            body = await fetch(PAGE_URL)
            options = parse_nci_catalog(body)
            source = {
                'key': CATALOG_KEY, 'url': PAGE_URL, 'company': COMPANY, 'method': 'GET',
                'sha256': sha256(body).hexdigest(), 'bytes': len(body),
                'fetchedAt': datetime.now(timezone.utc).isoformat().replace('+00:00', 'Z'),
            }
            saved_catalog = await _save_html(self.storage, source, body)
            receipt['catalog'] = await asyncio.to_thread(self.store.publish, company_id, '', saved_catalog, options, [])
        except (httpx.HTTPError, ValueError) as error:
            receipt['failures'].append({'stage': 'catalog', 'reason': str(error) or type(error).__name__})
            return {**receipt, 'status': 'failed'}

        if discover and names is None:
            return {**receipt, 'status': 'completed'}

        known = {item['product_name'] for item in options}
        selected = list(dict.fromkeys(names)) if names is not None else [item['product_name'] for item in options]
        for product_name in selected:
            if product_name not in known:
                receipt['failures'].append({'productName': product_name, 'reason': 'unknown_nci_product'})
                continue
            try:
                query_url = f'{PAGE_URL}?{urlencode({"productName": product_name})}'
                detail_body = await fetch(PAGE_URL, params={'productName': product_name})
                rows = parse_nci_product_rows(detail_body, product_name)
                detail_source = {
                    'key': DETAIL_KEY, 'url': query_url, 'page_url': PAGE_URL, 'company': COMPANY,
                    'method': 'GET', 'request': {'productName': product_name},
                    'sha256': sha256(detail_body).hexdigest(), 'bytes': len(detail_body),
                    'fetchedAt': datetime.now(timezone.utc).isoformat().replace('+00:00', 'Z'),
                }
                saved_detail = await _save_html(self.storage, detail_source, detail_body)
                published = await asyncio.to_thread(self.store.publish, company_id, product_name, saved_detail, rows, [])
                receipt['snapshots'].append({'productName': product_name, **published, 'rowCount': len(rows)})
            except (httpx.HTTPError, ValueError) as error:
                receipt['failures'].append({'productName': product_name, 'reason': str(error) or type(error).__name__})

        status = 'completed' if not receipt['failures'] else 'partial_failed' if receipt['snapshots'] else 'failed'
        return {**receipt, 'status': status}
