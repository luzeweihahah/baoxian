"""Read bounded Ping An Life dividend disclosures from its public JSON API."""

import asyncio
from datetime import datetime, timezone
from hashlib import sha256
import json
import re
from urllib.parse import urlsplit

import httpx

from ..companies import CompanyNotFoundError
from .notices import MAX_NOTICE_BYTES, percent

COMPANY = '中国平安人寿保险股份有限公司'
PAGE_URL = 'https://life.pingan.com/p/#/profit-percent'
API_BASE = 'https://life.pingan.com/ilife-home/div/ful'
CATALOG_KEY = 'pingan-products'
DETAIL_KEY = 'pingan-rates'


def _official_url(url):
    parts = urlsplit(url)
    return parts.scheme == 'https' and parts.netloc.lower() == 'life.pingan.com'


async def _post_json(client, url, payload, *, wait=None):
    if not _official_url(url):
        raise ValueError('unexpected_pingan_source_url')
    if wait is not None:
        await wait(urlsplit(url).netloc)
    async with client.stream(
        'POST', url, json=payload,
        headers={'Content-Type': 'application/json'}, follow_redirects=False,
    ) as response:
        response.raise_for_status()
        buffer = bytearray()
        async for chunk in response.aiter_bytes():
            buffer.extend(chunk)
            if len(buffer) > MAX_NOTICE_BYTES:
                raise ValueError('notice_size_limit')
    body = bytes(buffer)
    try:
        parsed = json.loads(body)
    except ValueError as error:
        raise ValueError('invalid_pingan_json') from error
    if not isinstance(parsed, dict) or parsed.get('CODE') != '00':
        raise ValueError('pingan_api_error')
    return body, parsed


async def _save_json(storage, source, body):
    if len(body) != source['bytes'] or sha256(body).hexdigest() != source['sha256']:
        raise ValueError('dividend_source_hash_mismatch')
    key = f"dividends/pingan/{source['sha256']}.json"
    await storage.put_if_absent(key, body, 'application/json')
    return {**source, 'storageKey': key}


def parse_pingan_catalog(payload):
    items = payload.get('DATA')
    if not isinstance(items, list) or not items:
        raise ValueError('missing_pingan_dividend_products')
    options = []
    for index, item in enumerate(items):
        if not isinstance(item, dict):
            continue
        name = (item.get('productName') or '').strip()
        periods = [p for p in (item.get('period') or []) if isinstance(p, str) and p.strip()]
        accounts = [a for a in (item.get('accountName') or []) if isinstance(a, str) and a.strip()]
        if not name or not periods:
            continue
        options.append({
            'product_name': name,
            'currency': item.get('currency'),
            'periods': periods,
            'accounts': accounts,
            'locator': f'/DATA/{index}',
        })
    if not options:
        raise ValueError('missing_pingan_dividend_products')
    return options


def parse_pingan_rates(payload, *, product_name, period, account_name=None):
    data = payload.get('DATA')
    ratios = data.get('divFulRatios') if isinstance(data, dict) else None
    if not isinstance(ratios, list) or not ratios:
        raise ValueError('missing_pingan_div_ful_ratios')
    rows = []
    for idx, entry in enumerate(ratios):
        if not isinstance(entry, dict):
            continue
        div_period = str(entry.get('divPeriod') or '').strip()
        year_match = re.search(r'(\d{4})', div_period)
        year = int(year_match[1]) if year_match else None
        rows.append({
            'product_name': (data.get('productName') or product_name).strip(),
            'currency': data.get('currency'),
            'effective_period': period,
            'account': account_name or entry.get('accountName'),
            'div_period': div_period,
            'scope': 'product_disclosure',
            'layout': 'yearly',
            'locator': f'/period/{period}' + (f'/account/{account_name}' if account_name else '') + f'/{idx}',
            'report_year': year,
            'period_kind': 'annual',
            'rates': {'cash': percent(str(entry.get('fulfillmentRatio') or ''))},
        })
    if not rows:
        raise ValueError('missing_pingan_div_ful_ratios')
    return rows


class PingAnDividendHistoryProcessor:
    """Persist Ping An Life's dividend catalog and selected product histories."""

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
            raise ValueError('dividend_company_not_pingan')
        receipt = {'companyId': company_id, 'catalog': None, 'snapshots': [], 'failures': []}

        async def post(endpoint, body_obj):
            url = f'{API_BASE}/{endpoint}'

            async def request():
                return await _post_json(self.client, url, body_obj, wait=self.wait_for_domain)

            return await self.retry(request) if self.retry else await request()

        try:
            catalog_body, catalog_payload = await post('getRatio', {})
            options = parse_pingan_catalog(catalog_payload)
            catalog_source = {
                'key': CATALOG_KEY, 'url': f'{API_BASE}/getRatio', 'page_url': PAGE_URL,
                'company': COMPANY, 'method': 'POST', 'request': {},
                'sha256': sha256(catalog_body).hexdigest(), 'bytes': len(catalog_body),
                'fetchedAt': datetime.now(timezone.utc).isoformat().replace('+00:00', 'Z'),
            }
            saved_catalog = await _save_json(self.storage, catalog_source, catalog_body)
            receipt['catalog'] = await asyncio.to_thread(self.store.publish, company_id, '', saved_catalog, options, [])
        except (httpx.HTTPError, ValueError) as error:
            receipt['failures'].append({'stage': 'catalog', 'reason': str(error) or type(error).__name__})
            return {**receipt, 'status': 'failed'}

        if discover and names is None:
            return {**receipt, 'status': 'completed'}

        by_name = {item['product_name']: item for item in options}
        selected = list(dict.fromkeys(names)) if names is not None else list(by_name)
        for product_name in selected:
            entry = by_name.get(product_name)
            if entry is None:
                receipt['failures'].append({'productName': product_name, 'reason': 'unknown_pingan_product'})
                continue
            try:
                rows, raw_responses = [], []
                accounts = entry['accounts'] or [None]
                for period in entry['periods']:
                    for account in accounts:
                        req = {'productName': product_name, 'period': period}
                        if account is not None:
                            req['accountName'] = account
                        _, rpayload = await post('getDivFulRatios', req)
                        raw_responses.append({'request': req, 'response': rpayload})
                        rows.extend(parse_pingan_rates(
                            rpayload, product_name=product_name, period=period, account_name=account,
                        ))
                if not rows:
                    raise ValueError('no_pingan_dividend_rows')
                detail_body = json.dumps(raw_responses, ensure_ascii=False).encode('utf-8')
                detail_source = {
                    'key': DETAIL_KEY, 'url': f'{API_BASE}/getDivFulRatios', 'page_url': PAGE_URL,
                    'company': COMPANY, 'method': 'POST', 'request': {'productName': product_name},
                    'sha256': sha256(detail_body).hexdigest(), 'bytes': len(detail_body),
                    'fetchedAt': datetime.now(timezone.utc).isoformat().replace('+00:00', 'Z'),
                }
                saved_detail = await _save_json(self.storage, detail_source, detail_body)
                published = await asyncio.to_thread(self.store.publish, company_id, product_name, saved_detail, rows, [])
                receipt['snapshots'].append({'productName': product_name, **published, 'rowCount': len(rows)})
            except (httpx.HTTPError, ValueError) as error:
                receipt['failures'].append({'productName': product_name, 'reason': str(error) or type(error).__name__})

        status = 'completed' if not receipt['failures'] else 'partial_failed' if receipt['snapshots'] else 'failed'
        return {**receipt, 'status': status}
