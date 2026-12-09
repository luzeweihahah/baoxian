"""PICC Life's public HTML catalogs; no group health/property dispatch here."""

from hashlib import sha256
import json
import re
from urllib.parse import parse_qs, urljoin, urlsplit

from bs4 import BeautifulSoup

from .company_adapter import detect_type, normalize_text
from .company_gateway import CompanyHttpError
from .official_catalog import (
    Attachment, CatalogEntry, CatalogFailure, CatalogPage, CatalogRow, CatalogSource,
    ChildCatalogRef, RowRef,
)


BASE = 'https://www.picclife.com/picclifewebsite/webfile/'
HISTORY_PATH = '/picclifewebsite/picclife/channel/history_productPayment.html'
LATEST_VERSION_NOTICE = '说明：本页面产品材料为最新版本的材料'
KINDS = {'1': 'clause', '2': 'prospectus', '3': 'prospectus',
         '4': 'rate_table', '5': 'cash_value_table'}
PRODUCT = re.compile(r"^\s*product\(\s*(['\"])([1-5])\1\s*,\s*(['\"])(.*?)\3\s*\)\s*;?\s*$")


def _official_url(raw, source):
    url = urljoin(source, raw)
    parsed = urlsplit(url)
    if (parsed.scheme in ('http', 'https') and parsed.hostname in ('www.picclife.com', 'picclife.com')
            and not parsed.username and not parsed.password and parsed.port in (None, 80, 443)
            and not any(ord(c) < 32 for c in url)):
        return url
    return None


def _history_url(raw, source):
    url = _official_url(raw, source)
    if not url:
        return None
    parts = urlsplit(url)
    params = parse_qs(parts.query, keep_blank_values=True)
    if (parts.path == HISTORY_PATH and set(params) == {'id', 'contentId'}
            and all(len(values) == 1 and re.fullmatch(r'[0-9a-fA-F]{32}', values[0])
                    for values in params.values())):
        return url
    return None


def _attachments(cell, source):
    attachments = []
    for link in cell.select('a[onclick], a[href]'):
        label = link.get_text(' ', strip=True)
        raw = link.get('onclick') or link.get('href')
        match = PRODUCT.fullmatch(link.get('onclick', ''))
        kind = KINDS[match[2]] if match else detect_type(label)
        if not kind:
            continue
        target = match[4] if match else link.get('href', '')
        url = _official_url(target, source) if target and not target.startswith(('#', 'javascript:')) else None
        attachments.append(Attachment(kind, str(len(attachments)), kind,
                                      'available' if url else 'invalid', raw, url, label))
    return tuple(attachments)


class PiccLifeCatalogAdapter:
    key = 'picc_life'

    def __init__(self, gateway):
        self.gateway = gateway

    def list_catalogs(self):
        return tuple(CatalogEntry(key, label, BASE + directory + '/index.html', first_cursor=1,
                                  sales_status=label)
                     for key, label, directory in (('picc_on_sale', '在售', 'productInformations'),
                                                   ('picc_stopped', '停售', 'stopProducts')))

    async def read_page(self, query):
        entry = query.entry
        roots = {e.key: e for e in self.list_catalogs()}
        if query.parent is None:
            if entry != roots.get(entry.key):
                raise ValueError('unknown_picc_catalog')
        elif (query.parent.catalog_key not in roots or not _history_url(entry.url, BASE)
              or not entry.params.get('historical')):
            raise ValueError('unknown_picc_history_catalog')
        index = entry.first_cursor if query.cursor is None else query.cursor
        if type(index) is not int or index < 1 or (query.parent is not None and index != 1):
            raise ValueError('invalid_picc_page')
        url = entry.url if index == 1 else entry.url.removesuffix('.html') + f'_{index}.html'
        try:
            response = await self.gateway.fetch_page(url)
        except CompanyHttpError as error:
            return CatalogPage(CatalogSource(url), failures=(CatalogFailure(
                'http_error', str(error), details={'httpStatus': error.status}),), requested_url=url)
        source = CatalogSource(response['url'], response['html'], 'html')
        soup = BeautifulSoup(response['html'], 'html.parser')
        latest = query.parent is None and normalize_text(LATEST_VERSION_NOTICE) in normalize_text(soup.get_text())
        table = soup.select_one('#ttable')
        pagination = soup.select_one('#fye')
        failures, rows, children = [], [], []
        if not table:
            return CatalogPage(source, failures=(CatalogFailure('invalid_response', '未找到人保寿险产品资料表'),),
                               requested_url=url, content_type=response.get('contentType'))
        headers = [th.get_text(strip=True) for th in table.select('thead th')]
        history_index = next((i for i, label in enumerate(headers) if '历史版本' in label), None)
        counts = re.search(r'共\s*(\d+)\s*页', pagination.get_text(' ', strip=True) if pagination else '')
        pages = int(counts[1]) if counts else None
        # The linked historical document renders a complete finite table, with
        # its product heading and a 停用时间 column, and has no pagination UI.
        single_history = (query.parent is not None and entry.params.get('historical')
                          and soup.select_one('#productName') is not None
                          and '停用时间' in headers and pagination is None)
        if single_history:
            pages = 1
        if pages is None or pages < 1:
            failures.append(CatalogFailure('invalid_pagination', '未取得公开总页数，无法证明目录终点'))
        selected = pagination.select_one('a.selected') if pagination else None
        observed = int(selected.get_text(strip=True)) if selected and selected.get_text(strip=True).isdigit() else None
        if single_history:
            observed = 1
        if observed is None:
            failures.append(CatalogFailure('invalid_pagination', '未取得当前页标记'))
        raw_rows = table.select('tbody#dataTable > tr')
        for row_index, tr in enumerate(raw_rows):
            cells = tr.find_all('td', recursive=False)
            if len(cells) < 3 or not cells[1].get_text(strip=True):
                failures.append(CatalogFailure('invalid_row', '产品行缺少名称或材料列', details={'rowIndex': row_index}))
                continue
            name = cells[1].get_text(' ', strip=True)
            attachments = _attachments(cells[2], source.url)
            history = cells[history_index] if history_index is not None and history_index < len(cells) else None
            identity = [normalize_text(name), [(a.kind, a.raw, a.url) for a in attachments],
                        [(a.get('onclick'), a.get('href')) for a in history.select('a')] if history else [],
                        [c.get_text(' ', strip=True) for c in cells[3:history_index]]]
            key = sha256(json.dumps(identity, ensure_ascii=False).encode()).hexdigest()
            historical = bool(entry.params.get('historical'))
            ref = RowRef(entry.key, key, 'historical' if historical else 'unspecified')
            raw = {'name': name, 'serial': cells[0].get_text(strip=True),
                   'cells': [c.get_text(' ', strip=True) for c in cells]}
            version_evidence = None
            if historical and len(cells) > 3:
                version_evidence = {'sourcePageUrl': source.url,
                                    'sourceText': '停用时间：' + cells[3].get_text(' ', strip=True)}
            elif latest:
                version_evidence = {'sourcePageUrl': entry.url, 'sourceText': LATEST_VERSION_NOTICE}
            rows.append(CatalogRow(ref, name, source, attachments,
                                   version_status='historical' if historical else 'current' if latest else 'unknown',
                                   version_evidence=version_evidence,
                                   parent=query.parent, row_index=row_index, raw=raw))
            if history_index is not None and history_index < len(cells):
                history = cells[history_index]
                old = _attachments(history, source.url)
                if old:
                    rows.append(CatalogRow(RowRef(entry.key, key, 'historical'), name, source, old,
                                           version_status='historical', parent=ref, row_index=row_index,
                                           version_evidence={'sourcePageUrl': source.url, 'sourceText': '历史版本'}))
                for link in history.select('a[href]'):
                    href = link.get('href', '')
                    target = _history_url(href, source.url)
                    if target:
                        child = CatalogEntry('picc_history_' + sha256(target.encode()).hexdigest(),
                                             name + ' 历史版本', target, first_cursor=1,
                                             sales_status=entry.sales_status, sequential_pages=False,
                                             params={'historical': True})
                        children.append(ChildCatalogRef(child, ref))
                    elif not old:
                        failures.append(CatalogFailure('unresolved_history', '历史版本入口无法解析', details={'raw': str(link)}))
                if history.get_text(strip=True) not in ('', '-') and not old and not history.select('a[href]'):
                    failures.append(CatalogFailure('unresolved_history', '历史版本列存在未解析内容', details={'raw': str(history)}))
        if not raw_rows:
            failures.append(CatalogFailure('incomplete_page', '产品资料表无产品行'))
        return CatalogPage(source, tuple(rows), tuple(children), next_cursor=index + 1 if pages and index < pages else None,
                           reported_pages=pages, failures=tuple(failures), observed_count=len(raw_rows),
                           observed_cursor=observed, requested_url=url, content_type=response.get('contentType'))
