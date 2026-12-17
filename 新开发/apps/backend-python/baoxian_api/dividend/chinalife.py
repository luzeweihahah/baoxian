"""Read bounded China Life dividend results from its public query component."""

import asyncio
from datetime import datetime, timezone
from hashlib import sha256
import json
import re
from urllib.parse import urljoin, urlsplit

import httpx
from bs4 import BeautifulSoup

from ..companies import CompanyNotFoundError
from .history import _save_source
from .notices import MAX_NOTICE_BYTES, percent


COMPANY = '中国人寿保险股份有限公司'
PAGE_URL = 'https://www.e-chinalife.com/xxpl/fhxhlsxlpl/'
CATALOG_KEY = 'chinalife-products'
YEARS_KEY = 'chinalife-years'
RATES_KEY = 'chinalife-rates'
PRODUCT_CODE = re.compile(r'[0-9A-Za-z_-]{1,64}')
WINDOW = re.compile(r'([0-9]{4})\s*年\s*[至到]\s*([0-9]{4})\s*年')


def _official_url(url):
    parts = urlsplit(url)
    return parts.scheme == 'https' and parts.netloc.lower() == 'www.e-chinalife.com'


async def _get(client, url, *, params=None, headers=None, wait=None):
    if not _official_url(url):
        raise ValueError('unexpected_chinalife_source_url')
    if wait is not None:
        await wait(urlsplit(url).netloc)
    async with client.stream('GET', url, params=params, headers=headers, follow_redirects=False) as response:
        response.raise_for_status()
        buffer = bytearray()
        async for chunk in response.aiter_bytes():
            buffer.extend(chunk)
            if len(buffer) > MAX_NOTICE_BYTES:
                raise ValueError('notice_size_limit')
    return bytes(buffer)


async def _component(fetch):
    page = BeautifulSoup(await fetch(PAGE_URL), 'html.parser')
    frame = page.select_one('iframe.tl-iframe[src]')
    if frame is None:
        raise ValueError('missing_chinalife_dividend_component')
    frame_url = urljoin(PAGE_URL, frame['src'])
    app = BeautifulSoup(await fetch(frame_url), 'html.parser').select_one('.bonus-public-page[data-service-url]')
    if app is None or app.get('data-query-available') == 'false':
        raise ValueError('chinalife_dividend_component_unavailable')
    headers = {'Referer': frame_url}
    for attribute, header in (('data-active-table-token', 'X-Bonus-Rate-Context'), ('data-public-api-key', 'X-API-Key')):
        if app.get(attribute):
            headers[header] = app[attribute]
    return urljoin(frame_url, app['data-service-url']), frame_url, headers, app.get('data-public-remark-text', '')


def _products(data):
    products = data.get('products')
    if not isinstance(products, list) or not products:
        raise ValueError('missing_chinalife_products')
    seen = set()
    for index, product in enumerate(products):
        if not isinstance(product, dict):
            raise ValueError('invalid_chinalife_product')
        code, name = product.get('insuranceCode'), product.get('insuranceName')
        if not isinstance(code, str) or not PRODUCT_CODE.fullmatch(code) or code in seen:
            raise ValueError('invalid_chinalife_product_code')
        if not isinstance(name, str) or not name.strip():
            raise ValueError('invalid_chinalife_product_name')
        seen.add(code)
        yield {'product_name': name, 'product_code': code, 'sales_status': product.get('sellStatus'),
               'locator': f'/products/{index}'}


def _years(data):
    years = data.get('years')
    if (not isinstance(years, list) or not years or any(type(year) is not int or not 1000 <= year <= 9999 for year in years)
            or len(set(years)) != len(years)):
        raise ValueError('invalid_chinalife_years')
    return years


def _rates(data, option, year, remark, frame_url):
    if (data.get('insuranceCode') != option['product_code'] or data.get('insuranceName') != option['product_name']
            or data.get('year') != year):
        raise ValueError('chinalife_result_identity_mismatch')
    bounds = {tuple(map(int, match.groups())) for match in WINDOW.finditer(remark)}
    start, end = next(iter(bounds)) if len(bounds) == 1 else (None, None)
    if start is not None and start > end:
        start, end = None, None
    rows = []
    for field, report_year, period, first, last in (
        ('rate', year, 'annual', year, year),
        ('cumulativeRate', None, f'since_{start}_cumulative' if start is not None else 'cumulative', start, end),
    ):
        raw = data.get(field)
        if raw is not None and not isinstance(raw, str):
            raise ValueError('invalid_chinalife_rate')
        rows.append({**option, 'scope': 'product_disclosure', 'layout': 'yearly', 'locator': '/' + field,
                     'report_year': report_year, 'period_kind': period, 'period_start_year': first, 'period_end_year': last,
                     'source_field_present': field in data, 'rates': {'dividend': percent(raw)},
                     'denominator': {'status': 'definition_only' if remark else 'unknown',
                                     'notes': [remark] if remark else [], 'source_url': frame_url,
                                     'locator': '.bonus-public-page[data-public-remark-text]'}})
    return rows


class ChinaLifeDividendHistoryProcessor:
    """Persist the official options and only the caller's selected (product code, year) details."""

    def __init__(self, store, storage, client, *, wait_for_domain=None, retry=None):
        self.store, self.storage, self.client = store, storage, client
        self.wait_for_domain = wait_for_domain
        self.retry = retry

    async def process(self, company_id, selections, *, discover=False):
        if type(company_id) is not int or company_id <= 0:
            raise ValueError('company_id must be a positive local company ID')
        company = next((row for row in await asyncio.to_thread(self.store.list) if row['id'] == company_id), None)
        if company is None:
            raise CompanyNotFoundError(company_id)
        if company['name'] != COMPANY:
            raise ValueError('dividend_company_not_chinalife')
        selected = list(selections)
        if (not selected and not discover) or any(not isinstance(code, str) or not PRODUCT_CODE.fullmatch(code)
                               or type(year) is not int or not 1000 <= year <= 9999 for code, year in selected):
            raise ValueError('select at least one official product code and four-digit year')
        receipt = {'companyId': company_id, 'catalog': None, 'years': None, 'snapshots': [], 'failures': []}

        async def fetch(url, **options):
            async def request():
                return await _get(self.client, url, wait=self.wait_for_domain, **options)

            return await self.retry(request) if self.retry else await request()

        try:
            url, frame, headers, remark = await _component(fetch)
        except (httpx.HTTPError, ValueError) as error:
            receipt['failures'].append({'stage': 'component', 'reason': _failure(error)})
            return {**receipt, 'status': 'failed'}

        async def capture(key, action, **params):
            request = {'action': action, **params}
            body = await fetch(url, params=request, headers=headers)
            source = {'key': key, 'url': url, 'page_url': PAGE_URL, 'component_url': frame, 'company': COMPANY,
                      'method': 'GET', 'request': request, 'sha256': sha256(body).hexdigest(), 'bytes': len(body),
                      'fetchedAt': datetime.now(timezone.utc).isoformat().replace('+00:00', 'Z')}
            return body, await _save_source(self.storage, source, body, namespace='chinalife')

        try:
            body, catalog = await capture(CATALOG_KEY, 'products')
            options = list(_products(_object(body)))
            receipt['catalog'] = await asyncio.to_thread(self.store.publish, company_id, '', catalog, options, [])
            body, source = await capture(YEARS_KEY, 'years')
            years = _years(_object(body))
            receipt['years'] = await asyncio.to_thread(self.store.publish, company_id, YEARS_KEY, source, years, [])
        except (httpx.HTTPError, ValueError) as error:
            receipt['failures'].append({'stage': 'catalog', 'reason': _failure(error)})
            return {**receipt, 'status': 'failed'}

        by_code = {option['product_code']: option for option in options}
        if discover:
            selected = [(code, max(years)) for code in by_code]
        for code, year in dict.fromkeys(tuple(pair) for pair in selected):
            scope = {'productCode': code, 'reportYear': year}
            if code not in by_code or year not in years:
                receipt['failures'].append({**scope, 'reason': 'query_option_or_year_missing'})
                continue
            source = {}
            try:
                body, source = await capture(RATES_KEY, 'search', insurance_code=code, year=year)
                option = by_code[code]
                rows = _rates(_object(body), option, year, remark, frame)
                source = {**source, 'catalogSnapshotId': receipt['catalog']['id'],
                          'catalogOptionLocator': option['locator'], 'yearSnapshotId': receipt['years']['id']}
                # The disclosure proves the issuer's exact query option. It carries no filing number
                # linking that option to a local product version.
                association = [{'scope': 'product', 'companyId': company_id, 'productName': option['product_name'],
                                'sourceUrl': url, 'productIds': [], 'status': 'unmatched', 'members': [],
                                'reason': 'local_version_unconfirmed', 'officialProductCode': code,
                                'catalogOption': option, 'denominator': rows[0]['denominator']}]
                saved = await asyncio.to_thread(self.store.publish, company_id, f'{RATES_KEY}:{code}:{year}', source,
                                                rows, association)
                receipt['snapshots'].append({**scope, **saved})
            except Exception as error:
                reason = _failure(error)
                receipt['failures'].append({**scope, 'reason': reason, **({'source': source} if source else {})})
        status = 'completed' if not receipt['failures'] else 'partial' if receipt['snapshots'] else 'failed'
        return {**receipt, 'status': status}


def _object(body):
    data = json.loads(body)
    if not isinstance(data, dict):
        raise ValueError('invalid_chinalife_response')
    return data


def _failure(error):
    if isinstance(error, httpx.HTTPStatusError):
        return f'http_{error.response.status_code}'
    if isinstance(error, (json.JSONDecodeError, UnicodeError)):
        return 'invalid_chinalife_json'
    return str(error) if isinstance(error, ValueError) else type(error).__name__
