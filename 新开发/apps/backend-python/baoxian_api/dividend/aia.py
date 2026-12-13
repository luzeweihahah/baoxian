"""Read the public AIA dividend query component without persisting results."""

from hashlib import sha256
import json
import re

import httpx

from .notices import MAX_NOTICE_BYTES, percent


COMPANY = '友邦人寿保险有限公司'
DISCLOSURE_URL = (
    'https://www.aia.com.cn/zh-cn/gongkaixinxipilou/zhuanxiangxinxi/xinxingchanpin/fenhongbaoxian'
)
API_ROOT = 'https://cws.aia.com.cn/mypage/productbonus'
CATALOG_URL = f'{API_ROOT}/productDropList'
RATES_URL = f'{API_ROOT}/productBonusRate'
LAYOUTS = {'1': 'yearly', '2': 'matrix'}
DISTRIBUTIONS = {'现金红利': 'cash', '增额红利': 'increased'}
DENOMINATOR_NOTES = {
    'cash': '现金红利实现率以红利利益演示的现金红利金额为分母。',
    'increased': '增额红利实现率以红利利益演示的红利保额为分母。',
}
YEAR = r'[1-9][0-9]{3}'
CUMULATIVE_YEAR = '1111'


async def fetch_public_aia(url, payload):
    headers = {'Origin': 'https://www.aia.com.cn', 'Referer': DISCLOSURE_URL}
    async with httpx.AsyncClient(timeout=12, follow_redirects=False) as client:
        async with client.stream('POST', url, json=payload, headers=headers) as response:
            response.raise_for_status()
            media_type = response.headers.get('content-type', '').split(';', 1)[0].strip().lower()
            if media_type != 'application/json':
                raise ValueError('unexpected_aia_content_type')
            body = bytearray()
            async for chunk in response.aiter_bytes():
                body.extend(chunk)
                if len(body) > MAX_NOTICE_BYTES:
                    raise ValueError('notice_size_limit')
            return bytes(body)


def _options(data):
    if not isinstance(data, dict):
        raise ValueError('unexpected_aia_catalog_shape')
    if data.get('success') != 'true' and data.get('success') is not True:
        raise ValueError('aia_catalog_rejected')
    items = data.get('productList')
    if not isinstance(items, list):
        raise ValueError('unexpected_aia_catalog_shape')
    options = []
    for index, item in enumerate(items):
        name = item.get('productName') if isinstance(item, dict) else None
        if not isinstance(name, str) or not name.strip():
            raise ValueError('invalid_aia_query_option')
        options.append({'product_name': name, 'scope': 'query_option',
                        'locator': f'/productList/{index}/productName'})
    return options


def _series_members(notes, block_locator):
    members = []
    for index, note in enumerate(notes):
        match = re.search(r'系列(?:产品)?(?:包括|包含|指)\s*[：:]?\s*([^。；;]+)', note)
        if not match:
            continue
        names = [name.strip() for name in re.split(r'[，,、]|(?<=[）)])(?:以及|和|及)', match[1])]
        # A remark is evidence only when it explicitly lists complete product names.
        if all(re.fullmatch(r'[^：:，,、\r\n]+保险[（(]分红型[）)]', name) for name in names):
            members.extend({'product_name': name, 'locator': f'{block_locator}/specialRemarks/{index}',
                            'raw': note} for name in names)
    return members


def _year_rows(block):
    years = block.get('yearAccountList')
    if not isinstance(years, list):
        raise ValueError('invalid_aia_year_rows')
    seen = set()
    for year_row in years:
        raw_year = year_row.get('accountYear') if isinstance(year_row, dict) else None
        year = str(raw_year)
        if not re.fullmatch(YEAR, year):
            raise ValueError('invalid_aia_account_year')
        if year in seen:
            raise ValueError('duplicate_aia_account_year')
        seen.add(year)
        yield year, year_row


def _matrix_years(year_rows):
    columns = set()
    has_annual_rows = False
    for year, row in year_rows:
        if year == CUMULATIVE_YEAR:
            continue
        has_annual_rows = True
        for field in row:
            match = re.fullmatch(rf'bonusRate({YEAR})', field)
            if match and match[1] != CUMULATIVE_YEAR:
                columns.add(int(match[1]))
    if has_annual_rows and not columns:
        raise ValueError('missing_aia_matrix_columns')
    return sorted(columns, reverse=True)


def _rate_cell(raw):
    if isinstance(raw, str) or raw is None:
        return {**percent(raw), 'raw': raw}
    if type(raw) in (int, float):
        # The source normally includes the percent sign. Numeric zero is unit-independent.
        cell = percent('0%' if raw == 0 else str(raw))
        return {**cell, 'raw': raw}
    raise ValueError('invalid_aia_rate')


def _block_rows(block, product_name, index):
    if not isinstance(block, dict):
        raise ValueError('unexpected_aia_rates_block')
    if block.get('productName') != product_name:
        raise ValueError('aia_product_name_mismatch')
    display_type = block.get('displayType')
    layout = LAYOUTS.get(str(display_type))
    if layout is None:
        raise ValueError('unknown_aia_display_type')
    distribution = block.get('distribution')
    kind = DISTRIBUTIONS.get(distribution) if isinstance(distribution, str) else None
    if kind is None:
        raise ValueError('unknown_aia_distribution')
    notes = block.get('specialRemarks')
    if notes is None:
        notes = []
    if not isinstance(notes, list) or any(not isinstance(note, str) for note in notes):
        raise ValueError('invalid_aia_remarks')
    bonus_source = block.get('bonusSource')
    if bonus_source is not None and not isinstance(bonus_source, str):
        raise ValueError('invalid_aia_bonus_source')

    block_locator = f'/{index}'
    common = {
        'product_name': product_name, 'label': product_name, 'scope': 'product_disclosure',
        'layout': layout, 'display_type_raw': display_type, 'distribution': distribution,
        'bonus_source': bonus_source, 'account': None, 'anniversary_period': None,
        'notes': notes, 'series_members': _series_members(notes, block_locator),
        'denominator': {'status': 'definition_only', 'notes': [DENOMINATOR_NOTES[kind]],
                        'source_url': DISCLOSURE_URL},
    }
    year_rows = list(_year_rows(block))
    matrix_years = _matrix_years(year_rows) if layout == 'matrix' else []
    for row_index, (year, year_row) in enumerate(year_rows):
        cumulative = year == CUMULATIVE_YEAR
        if cumulative:
            fields = [(None, 'bonusRate')]
        elif layout == 'yearly':
            fields = [(int(year), 'bonusRate')]
        else:
            fields = [(report_year, f'bonusRate{report_year}') for report_year in matrix_years]
        for report_year, field in fields:
            locator = f'{block_locator}/yearAccountList/{row_index}/{field}'
            yield {
                **common, 'group_id': f'aia-rates:{product_name}:{locator}', 'locator': locator,
                'period_kind': 'five_year_cumulative' if cumulative else 'annual',
                'period_years': 5 if cumulative else 1, 'account_year_raw': year_row['accountYear'],
                'report_year': report_year,
                'policy_effective_year': int(year) if layout == 'matrix' and not cumulative else None,
                'source_field_present': field in year_row, 'rates': {kind: _rate_cell(year_row.get(field))},
            }


def _disclosures(data, product_name):
    if not isinstance(data, list):
        raise ValueError('unexpected_aia_rates_shape')
    return [row for index, block in enumerate(data) for row in _block_rows(block, product_name, index)]


class AiaDividendReader:
    """The injected async fetch accepts a public endpoint and JSON payload and returns bytes."""

    def __init__(self, fetch=fetch_public_aia):
        self.fetch = fetch

    async def read_catalog(self):
        """Return (result, failure) with the exact names accepted by the detail request."""
        return await self._read('aia-catalog', CATALOG_URL, {}, 'options', _options)

    async def read_rates(self, product_name):
        """Read a single official query option and return (result, failure)."""
        if not isinstance(product_name, str) or not product_name.strip():
            raise ValueError('invalid_aia_query_name')
        return await self._read('aia-rates', RATES_URL, {'productName': product_name}, 'rows',
                                lambda data: _disclosures(data, product_name))

    async def _read(self, key, url, payload, result_key, parse):
        receipt = {'key': key, 'url': url, 'page_url': DISCLOSURE_URL, 'company': COMPANY,
                   'method': 'POST', 'request': payload}
        try:
            body = await self.fetch(url, dict(payload))
            if len(body) > MAX_NOTICE_BYTES:
                raise ValueError('notice_size_limit')
            receipt.update(sha256=sha256(body).hexdigest(), bytes=len(body), mode='live')
            rows = parse(json.loads(body))
        except (ValueError, httpx.HTTPError) as error:
            if isinstance(error, httpx.HTTPStatusError):
                reason = f'http_{error.response.status_code}'
            elif isinstance(error, httpx.HTTPError):
                reason = type(error).__name__
            elif isinstance(error, (json.JSONDecodeError, UnicodeDecodeError)):
                reason = 'invalid_aia_json'
            else:
                reason = str(error)
            return None, {**receipt, 'status': 'live_unavailable', 'reason': reason}
        return {'source': receipt, result_key: rows}, None
