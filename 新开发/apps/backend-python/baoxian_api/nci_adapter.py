"""New China Life's public product directory and version subdirectories."""
import re
from hashlib import sha256
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup

from .official_catalog import (Attachment, CatalogEntry, CatalogFailure, CatalogPage,
                               CatalogRow, CatalogSource, ChildCatalogRef, RowRef)

ORIGIN = 'https://www.newchinalife.com'
DIRECTORY = ORIGIN + '/node/372'
KINDS = {'条款': 'clause', '费率表': 'rate_table', '现金价值表': 'cash_value_table',
         '产品说明书': 'prospectus', '产品说明': 'prospectus'}


class NciAdapter:
    key = 'nci'

    def __init__(self, gateway):
        self.gateway = gateway

    def list_catalogs(self):
        return (CatalogEntry('all', '全部产品（含在售与停售）', DIRECTORY, first_cursor=1),)

    async def read_page(self, query):
        cursor = query.cursor or query.entry.first_cursor or 1
        if type(cursor) is not int or cursor < 1:
            raise ValueError('新华目录页码必须为正整数')
        base = query.entry.url
        parts = urlsplit(base)
        url = base if cursor == 1 else urljoin(base, parts.path + '_' + str(cursor)) + ('?' + parts.query if parts.query else '')
        try:
            response = await self.gateway.fetch_page(url)
        except Exception as error:
            return CatalogPage(CatalogSource(url), failures=(CatalogFailure('request_error', str(error), url=url),))
        source = CatalogSource(response['url'], response['html'], 'html')
        soup = BeautifulSoup(response['html'], 'html.parser')
        table = soup.select_one('.basicInfo-productList table') if query.parent is None else soup.select_one('.insuranceTable table')
        if table is None:
            return CatalogPage(source, failures=(CatalogFailure('invalid_response', '未找到新华产品目录表'),))
        rows, children, failures = [], [], []
        for index, tr in enumerate(table.select('tbody tr')):
            cells = tr.find_all('td', recursive=False)
            if len(cells) < (5 if query.parent is None else 2):
                failures.append(CatalogFailure('invalid_row', '目录行字段不足', details={'rowIndex': index}))
                continue
            name = cells[1].get_text(' ', strip=True) or query.entry.params.get('productName', '')
            raw = [cell.get_text(' ', strip=True) for cell in cells]
            sales_status = raw[3] if query.parent is None else query.entry.params.get('salesStatus')
            if sales_status not in ('在售', '停售'):
                sales_status = None
            key = sha256(str(tr).encode()).hexdigest()
            ref = RowRef(query.entry.key, key, key)
            attachments = []
            for position, a in enumerate((cells[4] if query.parent is None else cells[1]).select('a[href]')):
                label = a.get_text(' ', strip=True)
                target = urljoin(source.url, a['href'])
                kind = KINDS.get(label, query.entry.params.get('kind', 'other_material'))
                path = urlsplit(target).path
                if path in ('/node/670', '/node/2430'):
                    child = CatalogEntry('detail-' + sha256(target.encode()).hexdigest(), label, target,
                                         first_cursor=1, params={'kind': kind, 'productName': name,
                                                                 'salesStatus': sales_status})
                    children.append(ChildCatalogRef(child, ref))
                else:
                    valid = urlsplit(target).scheme in ('http', 'https')
                    attachments.append(Attachment(kind, str(position), kind, 'available' if valid else 'invalid',
                                                  a['href'], target if valid else None, label))
            if query.parent is None and not attachments and '暂无披露材料' in raw[4]:
                attachments.extend(Attachment(kind, '0', kind, 'empty', raw[4])
                                   for kind in dict.fromkeys(KINDS.values()))
            # Version subdirectories label the third column "停用时间".
            version = ('historical' if raw[2] else 'current') if query.parent is not None and len(raw) > 2 else 'unknown'
            rows.append(CatalogRow(ref, name, source, tuple(attachments), version,
                                   {'columns': raw}, query.parent, index, {'columns': raw},
                                   identity_role='material' if version == 'current' else 'product',
                                   sales_status=sales_status))
        match = re.search(r'共\s*(\d+)\s*页[，,]\s*(\d+)\s*条', soup.get_text())
        pages, total = map(int, match.groups()) if match else (None, None)
        selected = soup.select_one('.selectPage')
        observed = int(selected.get_text(strip=True)) if selected and selected.get_text(strip=True).isdigit() else cursor
        return CatalogPage(source, tuple(rows), tuple(children),
                           next_cursor=cursor + 1 if pages and cursor < pages else None,
                           reported_total=total, reported_pages=pages, observed_count=len(rows),
                           observed_cursor=observed, failures=tuple(failures))
