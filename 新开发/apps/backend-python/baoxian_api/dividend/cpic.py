"""Read bounded Pacific Life (CPIC) dividend disclosures from its public JSON API."""

import asyncio
from datetime import datetime, timezone
from hashlib import sha256
import json
import re
from urllib.parse import urlsplit

import httpx

from ..companies import CompanyNotFoundError
from .notices import KINDS, MAX_NOTICE_BYTES, compact, percent

COMPANY = '中国太平洋人寿保险股份有限公司'
PAGE_URL = 'https://www.cpic.com.cn/xrsbx/jggg/fhx/hlsxlcx/?subMenu=3&inSub=2'
API_BASE = 'https://service.cpic.com.cn/hongli'
BONUS_TYPES = (('1', '现金分红'), ('2', '保额分红'))
CATALOG_KEY = 'cpic-products'
DETAIL_KEY = 'cpic-rates'


def _official_url(url):
    parts = urlsplit(url)
    return parts.scheme == 'https' and parts.netloc.lower() == 'service.cpic.com.cn'


async def _get_json(client, url, *, params=None, wait=None):
    if not _official_url(url):
        raise ValueError('unexpected_cpic_source_url')
    if wait is not None:
        await wait(urlsplit(url).netloc)
    async with client.stream('GET', url, params=params, follow_redirects=False) as response:
        response.raise_for_status()
        buffer = bytearray()
        async for chunk in response.aiter_bytes():
            buffer.extend(chunk)
            if len(buffer) > MAX_NOTICE_BYTES:
                raise ValueError('notice_size_limit')
    body = bytes(buffer)
    try:
        payload = json.loads(body)
    except ValueError as error:
        raise ValueError('invalid_cpic_json') from error
    if not isinstance(payload, dict) or str(payload.get('resCode')) != '1':
        raise ValueError('cpic_api_error')
    return body, payload


async def _save_json(storage, source, body):
    if len(body) != source['bytes'] or sha256(body).hexdigest() != source['sha256']:
        raise ValueError('dividend_source_hash_mismatch')
    key = f"dividends/cpic/{source['sha256']}.json"
    await storage.put_if_absent(key, body, 'application/json')
    return {**source, 'storageKey': key}


def parse_cpic_rates(payload, *, bonus_type, product_name, period, effective_date=None):
    items = payload.get('realizationRates')
    if not isinstance(items, list) or not items:
        raise ValueError('missing_cpic_realization_rates')
    rates = {kind: percent(None) for kind in KINDS.values()}
    matched_any = False
    meta = {}
    for item in items:
        if not isinstance(item, dict):
            continue
        indicator = compact(str(item.get('indicatorName') or ''))
        match = re.fullmatch(r'(现金|增额|终了)红利实现率', indicator)
        if not match:
            continue
        rates[KINDS[match[1]]] = percent(str(item.get('realizationRate') or ''))
        matched_any = True
        if item.get('updateTime'):
            meta['update_time'] = item['updateTime']
        if item.get('version') is not None:
            meta['source_version'] = item['version']
    if not matched_any:
        raise ValueError('unrecognized_cpic_indicator')
    year = int(period) if re.fullmatch(r'\d{4}', str(period)) else None
    locator = f'/type/{bonus_type}/period/{period}' + (f'/effective/{effective_date}' if effective_date else '')
    return {
        'product_name': product_name,
        'bonus_type': bonus_type,
        'scope': 'product_disclosure',
        'layout': 'yearly',
        'locator': locator,
        'report_year': year,
        'period_kind': 'annual',
        'effective_date': effective_date,
        'rates': rates,
        **meta,
    }


class CpicDividendHistoryProcessor:
    """Persist CPIC's dividend product catalog and selected product histories."""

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
            raise ValueError('dividend_company_not_cpic')
        receipt = {'companyId': company_id, 'catalog': None, 'snapshots': [], 'failures': []}

        async def fetch(path, params):
            url = f'{API_BASE}/{path}'

            async def request():
                return await _get_json(self.client, url, params=params, wait=self.wait_for_domain)

            return await self.retry(request) if self.retry else await request()

        try:
            options, catalog_pages = [], []
            for type_code, type_label in BONUS_TYPES:
                page_no, total_pages = 1, 1
                while page_no <= total_pages:
                    _, data = await fetch('productNames', {'type': type_code, 'pageNo': page_no})
                    total_pages = max(1, int(data.get('totalPage') or 1))
                    page_names = data.get('productNames') or []
                    catalog_pages.append({'type': type_code, 'pageNo': page_no, 'data': data})
                    for idx, pname in enumerate(page_names):
                        if isinstance(pname, str) and pname.strip():
                            options.append({
                                'product_name': pname.strip(),
                                'bonus_type': type_code,
                                'bonus_type_label': type_label,
                                'locator': f'/type/{type_code}/page/{page_no}/{idx}',
                            })
                    page_no += 1
            if not options:
                raise ValueError('missing_cpic_dividend_products')
            catalog_body = json.dumps(catalog_pages, ensure_ascii=False).encode('utf-8')
            catalog_source = {
                'key': CATALOG_KEY, 'url': f'{API_BASE}/productNames', 'page_url': PAGE_URL,
                'company': COMPANY, 'method': 'GET',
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

        by_name = {}
        for item in options:
            by_name.setdefault(item['product_name'], []).append(item['bonus_type'])

        selected = list(dict.fromkeys(names)) if names is not None else list(by_name)
        for product_name in selected:
            types = by_name.get(product_name)
            if not types:
                receipt['failures'].append({'productName': product_name, 'reason': 'unknown_cpic_product'})
                continue
            try:
                rows, raw_responses = [], []
                for bonus_type in types:
                    _, pdata = await fetch('periods', {'type': bonus_type, 'productName': product_name})
                    periods = pdata.get('periods') or []
                    for period in periods:
                        _, edata = await fetch('effectiveDates', {
                            'type': bonus_type, 'productName': product_name, 'period': period,
                        })
                        eff_dates = edata.get('effectiveDates') or [None]
                        for eff in eff_dates:
                            params = {'type': bonus_type, 'productName': product_name, 'period': period}
                            if eff is not None:
                                params['effectiveDate'] = eff
                            _, rdata = await fetch('realizationRates', params)
                            raw_responses.append({'request': params, 'response': rdata})
                            rows.append(parse_cpic_rates(
                                rdata, bonus_type=bonus_type, product_name=product_name,
                                period=period, effective_date=eff,
                            ))
                if not rows:
                    raise ValueError('no_cpic_dividend_rows')
                detail_body = json.dumps(raw_responses, ensure_ascii=False).encode('utf-8')
                detail_source = {
                    'key': DETAIL_KEY, 'url': f'{API_BASE}/realizationRates', 'page_url': PAGE_URL,
                    'company': COMPANY, 'method': 'GET', 'request': {'productName': product_name},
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
