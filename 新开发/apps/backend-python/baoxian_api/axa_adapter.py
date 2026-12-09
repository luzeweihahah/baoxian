"""工银安盛人寿公开产品基本信息目录。"""

from collections import Counter, defaultdict
from hashlib import sha256
from json import dumps
import re
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup

from .company_gateway import CompanyHttpError
from .official_catalog import Attachment, CatalogEntry, CatalogFailure, CatalogPage, CatalogRow, CatalogSource, RowRef


DIRECTORY_URL = 'https://www.icbc-axa.com/public/public_base/public_base_3/publicIndex.jsp'
MATERIALS = '产品披露/公示材料'
HISTORY = '历史版本'
STOP_SALE = '停售日期'
KINDS = {
    '产品条款': 'clause',
    '产品费率表': 'rate_table',
    '产品说明': 'prospectus',
    '产品说明书': 'prospectus',
    '产品说明/产品说明书': 'prospectus',
    '产品现金价值表': 'cash_value_table',
}
DISCONTINUED_DATE = re.compile(r'[（(](\d{4}年\d{1,2}月\d{1,2}日)停用[）)]$')


def _official_url(url):
    try:
        parts = urlsplit(url)
        return (parts.scheme in ('https', 'http')
                and parts.hostname in ('www.icbc-axa.com', 'icbc-axa.com')
                and parts.username is None and parts.port in (None, 80, 443))
    except ValueError:
        return False


def _attachment_url(base, href):
    if not href or href.startswith(('#', '?')):
        return None
    try:
        target = urljoin(base, href)
    except ValueError:
        return None
    if _official_url(target) and urlsplit(target).path != urlsplit(base).path:
        return target
    return None


def _options(cell, base):
    seen = Counter()
    for link in cell.find_all('a'):
        label = link.get_text(' ', strip=True)
        kind = KINDS.get(re.split(r'[（(]', label, maxsplit=1)[0].strip(), 'other_material')
        href = link.get('href', '').strip()
        field = label or '未标注资料'
        seen[field, href] += 1
        item_key = f'{sha256(href.encode()).hexdigest()}:{seen[field, href]}'
        url = _attachment_url(base, href)
        yield Attachment(field, item_key, kind, 'available' if url else 'invalid', href, url, label)


def _row(entry, name, source, index, status, evidence, attachments, parent=None):
    options = [{'label': item.field, 'kind': item.kind, 'href': item.raw, 'status': item.status}
               for item in attachments]
    signature = [status, evidence.get('stopSaleDate'), sorted((a.field, a.item_key) for a in attachments)]
    version = sha256(dumps(signature, ensure_ascii=False).encode()).hexdigest()
    return CatalogRow(RowRef(entry.key, name, version), name, source, attachments, status, evidence,
                      parent, index, {'name': name, **evidence, 'versionStatus': status, 'options': options})


def _product_versions(entry, source, index, columns, note):
    name = columns['产品名称'].get_text(' ', strip=True)
    evidence = {'directory': entry.label, 'disclosureNote': note}
    if STOP_SALE in columns:
        evidence['stopSaleDate'] = columns[STOP_SALE].get_text(' ', strip=True)
    current = _row(entry, name, source, index, 'current', evidence,
                   tuple(_options(columns[MATERIALS], source.url)))
    yield current

    dated = defaultdict(list)
    for attachment in _options(columns[HISTORY], source.url):
        match = DISCONTINUED_DATE.search(attachment.field)
        if match:
            dated[match[1]].append(attachment)
        else:
            # An undated option does not establish a shared version with another file.
            yield _row(entry, name, source, index, 'historical', evidence, (attachment,), current.ref)
    for date, options in dated.items():
        yield _row(entry, name, source, index, 'historical', {**evidence, 'discontinuedMaterialDate': date},
                   tuple(options), current.ref)


class IcbcAxaLifeAdapter:
    key = 'icbc_axa_life'

    def __init__(self, gateway):
        self.gateway = gateway

    def list_catalogs(self):
        return (CatalogEntry('on_sale', '在售保险产品', DIRECTORY_URL, sales_status='在售'),
                CatalogEntry('off_sale_changes', '停售及变更产品', DIRECTORY_URL))

    async def read_page(self, query):
        entry = query.entry
        if entry not in self.list_catalogs() or query.cursor is not None or query.parent is not None:
            raise ValueError('工银安盛产品目录仅支持两张单页根目录')
        try:
            response = await self.gateway.fetch_page(entry.url)
        except Exception as error:
            details = {'httpStatus': error.status} if isinstance(error, CompanyHttpError) else {'errorType': type(error).__name__}
            return CatalogPage(CatalogSource(entry.url), requested_url=entry.url, failures=(
                CatalogFailure('request_error', str(error) or type(error).__name__, details=details),
            ))

        source = CatalogSource(response['url'], response['html'], 'html')
        page = {'requested_url': entry.url, 'content_type': response.get('contentType')}
        if not _official_url(source.url):
            return CatalogPage(source, **page, failures=(CatalogFailure('invalid_response', '目录跳转至非工银安盛官网'),))
        soup = BeautifulSoup(source.snapshot, 'html.parser')
        section_titles = [node for node in soup.select('.product-detail > .product-detail-title')
                          if node.get_text(strip=True) == entry.label]
        block = section_titles[0].find_next_sibling() if len(section_titles) == 1 else None
        if block is None or 'product-detail-block' not in block.get('class', []):
            return CatalogPage(source, **page, failures=(CatalogFailure('invalid_response', '未找到对应的产品披露区'),))
        if (block.select_one('a[rel~="next"], .pagination, iframe')
                or any(link.get_text(strip=True) == '下一页' for link in block.select('a'))):
            return CatalogPage(source, **page, failures=(CatalogFailure('unsupported_pagination', '产品披露区出现未验证的续页入口'),))

        tables = block.select(':scope > table.salesOnlineTable')
        table = tables[0] if len(tables) == 1 else None
        note = block.find_next_sibling()
        note_text = note.get_text(' ', strip=True) if note and note.name == 'p' else ''
        headings = ['产品名称', MATERIALS, HISTORY] if entry.sales_status else ['产品名称', MATERIALS, STOP_SALE, HISTORY]
        columns = [cell.get_text(' ', strip=True) for cell in table.select('thead th')] if table else []
        body = table.find('tbody', recursive=False) if table else None
        if columns != headings or body is None or '历史版本展示' not in note_text:
            return CatalogPage(source, **page, failures=(CatalogFailure('invalid_response', '产品披露表结构或范围说明发生变化'),))

        source_rows = [row for row in body.find_all('tr', recursive=False)
                       if row.find('td', recursive=False) or 'salesOnlineContent' in row.get('class', [])]
        rows, failures = [], []
        for index, row in enumerate(source_rows):
            cells = row.find_all('td', recursive=False)
            if (len(cells) != len(headings) or not cells[0].get_text(strip=True)
                    or cells[1].select_one('.chooseSalesOption') is None):
                failures.append(CatalogFailure('invalid_row', '产品名称、资料选项或列结构异常', details={'rowIndex': index}))
                continue
            rows.extend(_product_versions(entry, source, index, dict(zip(headings, cells)), note_text))
        if not source_rows:
            failures.append(CatalogFailure('invalid_response', '产品披露表未返回产品行'))
        # Both sections are fully rendered by the same JSP, with no reported totals or cursors.
        return CatalogPage(source, tuple(rows), observed_count=len(source_rows), failures=tuple(failures), **page)
