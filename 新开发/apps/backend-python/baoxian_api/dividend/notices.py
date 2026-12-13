"""Parse bounded official HTML disclosures and replay their original bytes."""

import asyncio
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
import re
from urllib.parse import urlencode

from bs4 import BeautifulSoup
import httpx


KINDS = {'现金': 'cash', '增额': 'increased', '终了': 'terminal'}
AXA = '工银安盛人寿保险有限公司'
NCI = '新华人寿保险股份有限公司'
AXA_ROOT = 'https://www.icbc-axa.com/public/public_other'
NCI_NAME = '吉祥如意C款两全保险（分红型）'
MAX_NOTICE_BYTES = 2_000_000
DATE = r'(\d{4})年(\d{1,2})月(\d{1,2})日'


@dataclass(frozen=True)
class Notice:
    key: str
    company: str
    url: str
    shape: str
    period: str = 'annual'


NOTICES = {
    n.key: n for n in (
        *(Notice(f'axa-{y}', AXA, f'{AXA_ROOT}/dividend{y}/publicIndex.jsp', 'product_blocks')
          for y in (2024, 2025, 2026)),
        Notice('axa-average', AXA, f'{AXA_ROOT}/dividendlspjhlsxl/mobile/publicIndex.jsp',
               'product_blocks', 'historical_average'),
        Notice('nci', NCI, 'https://www.newchinalife.com/node/2360?' + urlencode({'productName': NCI_NAME}),
               'year_rows'),
    )
}


def compact(text):
    return re.sub(r'\s+', '', text)


def chinese_date(groups):
    return date(*(int(part) for part in groups))


def parse_qualifier(label):
    """Keep every qualifier, including ones that cannot be matched automatically."""
    plain, _, suffix = label.partition('【')
    qualifier = suffix.removesuffix('】') or None
    if qualifier is None:
        return plain, None, None, None
    cutoff = re.fullmatch(rf'(投保单签署日)?{DATE}[（(](含|不含)[）)](前|后)(生效)?', compact(qualifier))
    if cutoff and bool(cutoff[1]) != bool(cutoff[7]):
        batch = {'basis': 'signed_on' if cutoff[1] else 'effective_on',
                 'date': chinese_date(cutoff.groups()[1:4]).isoformat(),
                 'operator': {('前', '含'): 'le', ('前', '不含'): 'lt',
                              ('后', '含'): 'ge', ('后', '不含'): 'gt'}[cutoff[6], cutoff[5]]}
        return plain, qualifier, batch, None
    account = re.fullmatch(r'(?:分红)?账户[:：](.+)', qualifier)
    return plain, qualifier, None, account[1].strip() if account else None


def percent(text):
    raw = text or ''
    canonical = compact(raw).replace('％', '%')
    if re.fullmatch(r'\d{1,6}(?:\.\d{1,6})?%', canonical):
        return {'status': 'published', 'percent': str(Decimal(canonical[:-1])), 'raw': raw}
    if canonical == '不适用':
        status = 'not_applicable'
    elif canonical in ('', '-', '—', '--', '未披露', '暂无数据'):
        status = 'not_disclosed'
    else:
        status = 'unrecognized'
    return {'status': status, 'percent': None, 'raw': raw}


def columns(headers, values):
    cells = {kind: percent(None) for kind in KINDS.values()}
    seen = set()
    for label, value in zip(headers, values, strict=True):
        match = re.fullmatch(r'(现金|增额|终了)红利实现率', compact(label))
        if match:
            kind = KINDS[match[1]]
            if kind in seen:
                raise ValueError('duplicate_rate_column')
            seen.add(kind)
            cells[kind] = percent(value)
    if not seen:
        raise ValueError('no_rate_columns')
    return cells


def texts(row, names):
    return [cell.get_text(' ', strip=True) for cell in row.find_all(names, recursive=False)]


def block_rows(soup):
    for block in soup.select('.product-content[id]'):
        title = block.select_one('.product-detail-title, .product-detail-title1')
        table = block.find('table')
        if title is None or table is None:
            continue
        rows = table.find_all('tr')
        if len(rows) != 2:
            raise ValueError('unexpected_product_table_shape')
        heads, values = texts(rows[0], 'th'), texts(rows[1], 'td')
        notes = [p.get_text(' ', strip=True) for p in block.select('.product-detail-desc p')]
        yield block['id'], title.get_text(' ', strip=True), None, columns(heads, values), notes


def yearly_rows(soup):
    notes = [p.get_text(' ', strip=True) for p in soup.select('.note p')]
    for index, table in enumerate(soup.select('.presentationList table'), 1):
        header = table.select_one('thead tr')
        if header is None:
            continue
        heads = texts(header, 'th')
        if heads[:2] != ['产品名称', '分红年度']:
            continue
        span = 0
        for row in table.select('tbody tr'):
            values = texts(row, 'td')
            if len(values) == len(heads):
                product = values.pop(0)
                span = int(row.find('td').get('rowspan', 1))
            if span < 1 or len(values) != len(heads) - 1 or not re.fullmatch(r'\d{4}', values[0]):
                raise ValueError('unexpected_year_row')
            span -= 1
            yield f'table-{index}-year-{values[0]}', product, int(values[0]), columns(heads[2:], values[1:]), notes


def parse_notice(notice, body):
    soup = BeautifulSoup(body, 'html.parser', from_encoding='utf-8')
    paragraph = next((p.get_text(' ', strip=True) for p in soup.find_all('p')
                      if '实现率适用于保单周年日' in compact(p.get_text())), None)
    period = None
    report_year = None
    if notice.shape == 'product_blocks' and notice.period == 'annual':
        plain = compact(paragraph or '')
        matched = re.search(rf'保单周年日在{DATE}至{DATE}', plain)
        year = re.search(r'(\d{4})年度红利实现率', plain)
        if not matched or not year:
            raise ValueError('anniversary_period_missing')
        first, last = chinese_date(matched.groups()[:3]), chinese_date(matched.groups()[3:])
        if first > last:
            raise ValueError('anniversary_period_reversed')
        period = {'from': first.isoformat(), 'through': last.isoformat(), 'evidence': paragraph}
        report_year = int(year[1])
        if notice.key.removeprefix('axa-') != str(report_year):
            raise ValueError('report_year_mismatch')
    extract = yearly_rows if notice.shape == 'year_rows' else block_rows
    output = []
    for anchor, title, year, rates, notes in extract(soup):
        product, qualifier, batch, account = parse_qualifier(title)
        basis = [note for note in notes if '实际派发' in note and '演示' in note]
        output.append({
            'group_id': f'{notice.key}:{anchor}', 'locator': anchor, 'product_name': product, 'label': title,
            'qualifier': qualifier, 'batch': batch, 'account': account, 'period_kind': notice.period,
            'report_year': year or report_year, 'anniversary_period': period, 'rates': rates,
            'denominator': {'status': 'definition_only' if basis else 'not_stated', 'notes': basis},
            'notes': notes, 'scope': 'product_disclosure',
        })
    if not output:
        raise ValueError('no_disclosure_rows')
    if len({row['group_id'] for row in output}) != len(output):
        raise ValueError('duplicate_disclosure_group')
    return output


async def fetch_public_notice(notice):
    async with httpx.AsyncClient(timeout=12, follow_redirects=False) as client:
        async with client.stream('GET', notice.url) as response:
            response.raise_for_status()
            if 'text/html' not in response.headers.get('content-type', '').lower():
                raise ValueError('unexpected_notice_content_type')
            body = bytearray()
            async for chunk in response.aiter_bytes():
                body.extend(chunk)
                if len(body) > MAX_NOTICE_BYTES:
                    raise ValueError('notice_size_limit')
            return bytes(body)


class PublishedNotices:
    """Serving never fetches HTML or runs the disclosure parser."""
    def __init__(self, directory=None):
        self.directory = directory

    async def read(self, key, mode):
        import json
        notice = NOTICES[key]
        if self.directory is not None and mode != 'live':
            try:
                body = await asyncio.to_thread((self.directory / f'{key}.json').read_bytes)
                data = json.loads(body)
                if (data['source']['key'] == key and data['source']['url'] == notice.url
                        and isinstance(data['rows'], list)):
                    return data, None
            except (OSError, ValueError, TypeError, KeyError):
                pass
        return None, {'key':key, 'url':notice.url, 'company':notice.company,
                      'status':'snapshot_unavailable', 'reason':'external_publication_required'}


class NoticeReader:
    def __init__(self, snapshots: Path | None = None, fetch=fetch_public_notice):
        self.snapshots = snapshots
        self.fetch = fetch

    async def read(self, key, mode):
        notice = NOTICES[key]
        receipt = {'key': key, 'url': notice.url, 'company': notice.company}
        live_failure = None
        if mode != 'snapshot':
            try:
                return self._parse(notice, await self.fetch(notice), receipt, 'live'), None
            except (ValueError, httpx.HTTPError) as error:
                live_failure = (f'http_{error.response.status_code}' if isinstance(error, httpx.HTTPStatusError)
                                else type(error).__name__ if isinstance(error, httpx.HTTPError) else str(error))
                if mode == 'live':
                    return None, {**receipt, 'status': 'live_unavailable', 'reason': live_failure}
        if self.snapshots is not None:
            path = self.snapshots / f'{key}.html'
            try:
                def read_snapshot():
                    with path.open('rb') as file:
                        return file.read(MAX_NOTICE_BYTES + 1)
                data = self._parse(notice, await asyncio.to_thread(read_snapshot), receipt, 'snapshot')
                data['source']['live_failure'] = live_failure
                return data, None
            except (ValueError, OSError) as error:
                failure = str(error) if isinstance(error, ValueError) else type(error).__name__
        else:
            failure = 'snapshot_directory_unconfigured'
        return None, {**receipt, 'status': 'snapshot_unavailable', 'reason': failure, 'live_failure': live_failure}

    @staticmethod
    def _parse(notice, body, receipt, mode):
        if len(body) > MAX_NOTICE_BYTES:
            raise ValueError('notice_size_limit')
        rows = parse_notice(notice, body)
        return {'source': {**receipt, 'sha256': sha256(body).hexdigest(), 'bytes': len(body), 'mode': mode},
                'rows': rows}
