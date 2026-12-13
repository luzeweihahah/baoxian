"""Read China Post Life's annual dividend realization notices from its static TRS pages."""

import asyncio
from datetime import datetime, timezone
from hashlib import sha256
import re
from urllib.parse import urljoin, urlsplit

import httpx
from bs4 import BeautifulSoup

from ..companies import CompanyNotFoundError
from .notices import MAX_NOTICE_BYTES, percent

COMPANY = '中邮人寿保险股份有限公司'
PAGE_URL = 'https://www.chinapost-life.com/publish/publish4/publish4_5/publish4_5_3/'
CATALOG_KEY = 'post-products'
DETAIL_KEY = 'post-rates'


def _official_url(url):
    parts = urlsplit(url)
    return parts.scheme == 'https' and parts.netloc.lower() in ('www.chinapost-life.com', 'chinapost-life.com')


async def _get(client, url, *, wait=None):
    if not _official_url(url):
        raise ValueError('unexpected_post_source_url')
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
    key = f"dividends/post/{source['sha256']}.html"
    await storage.put_if_absent(key, body, 'text/html; charset=utf-8')
    return {**source, 'storageKey': key}


def parse_post_dividend_index(body, base_url=PAGE_URL):
    soup = BeautifulSoup(body, 'html.parser', from_encoding='utf-8')
    notices = {}
    for anchor in soup.select('a[href]'):
        title = ' '.join(anchor.get_text(' ', strip=True).split())
        match = re.search(r'(20\d{2})\s*年度宣告红利实现率', title)
        if not match:
            continue
        href = urljoin(base_url, anchor['href'])
        if _official_url(href):
            notices.setdefault(int(match[1]), href)
    if not notices:
        raise ValueError('missing_post_dividend_notices')
    return sorted(notices.items(), reverse=True)


def parse_post_dividend_notice(body, report_year):
    html = body.decode('utf-8', errors='replace')
    pattern = re.compile(
        r"if\s*\(\s*name\s*===\s*['\"]([^'\"]+)['\"]\s*\)\s*\{([\s\S]*?)\}",
    )
    by_product = {}
    for index, match in enumerate(pattern.finditer(html)):
        pname = match[1].strip()
        block = match[2]
        td1 = re.search(r"td1\.innerText\s*=\s*['\"]([^'\"]*)['\"]", block)
        td2 = re.search(r"td2\.innerText\s*=\s*['\"]([^'\"]*)['\"]", block)
        td3 = re.search(r"td3\.innerText\s*=\s*['\"]([^'\"]*)['\"]", block)
        if not pname or not td1:
            continue
        rows = [{
            'product_name': pname,
            'scope': 'product_disclosure',
            'layout': 'yearly',
            'locator': f'/year/{report_year}/product/{index}/annual',
            'report_year': report_year,
            'period_kind': 'annual',
            'launch_year': td3[1].strip() if td3 else None,
            'rates': {'cash': percent(td1[1])},
        }]
        if td2 and td2[1].strip() not in {'', '-', '—', '不适用'}:
            rows.append({
                'product_name': pname,
                'scope': 'product_disclosure',
                'layout': 'yearly',
                'locator': f'/year/{report_year}/product/{index}/five_year_avg',
                'report_year': report_year,
                'period_kind': 'five_year_average',
                'launch_year': td3[1].strip() if td3 else None,
                'rates': {'cash': percent(td2[1])},
            })
        by_product.setdefault(pname, []).extend(rows)
    if not by_product:
        raise ValueError('missing_post_dividend_rows')
    return by_product


class PostDividendHistoryProcessor:
    """Persist China Post Life's dividend product catalog and annual notices."""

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
            raise ValueError('dividend_company_not_post')
        receipt = {'companyId': company_id, 'catalog': None, 'snapshots': [], 'failures': []}

        async def fetch(url):
            async def request():
                return await _get(self.client, url, wait=self.wait_for_domain)

            return await self.retry(request) if self.retry else await request()

        try:
            index_body = await fetch(PAGE_URL)
            notices = parse_post_dividend_index(index_body, PAGE_URL)
            latest_year, latest_url = notices[0]
            notice_body = await fetch(latest_url)
            by_product = parse_post_dividend_notice(notice_body, latest_year)
            catalog = [{'product_name': name, 'report_year': latest_year, 'locator': f'/products/{i}'}
                       for i, name in enumerate(by_product)]
            source = {
                'key': CATALOG_KEY, 'url': latest_url, 'page_url': PAGE_URL, 'company': COMPANY,
                'method': 'GET', 'report_year': latest_year,
                'sha256': sha256(notice_body).hexdigest(), 'bytes': len(notice_body),
                'fetchedAt': datetime.now(timezone.utc).isoformat().replace('+00:00', 'Z'),
            }
            saved = await _save_html(self.storage, source, notice_body)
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
                receipt['failures'].append({'productName': product_name, 'reason': 'unknown_post_product'})
                continue
            detail_source = {**saved, 'key': DETAIL_KEY, 'request': {'productName': product_name}}
            published = await asyncio.to_thread(self.store.publish, company_id, product_name, detail_source, rows, [])
            receipt['snapshots'].append({'productName': product_name, **published, 'rowCount': len(rows)})

        status = 'completed' if not receipt['failures'] else 'partial_failed' if receipt['snapshots'] else 'failed'
        return {**receipt, 'status': status}
