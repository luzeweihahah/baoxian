"""Pacific Life's eight public disclosure tables (never the group's P&C catalog)."""

from hashlib import sha256
import json
import re
from urllib.parse import unquote, urljoin, urlsplit

from bs4 import BeautifulSoup

from .official_catalog import (
    Attachment, CatalogEntry, CatalogFailure, CatalogPage, CatalogQuery, CatalogRow,
    CatalogSource, ChildCatalogRef, RowRef,
)

ORIGIN = 'https://www.cpic.com.cn'
DIRECTORY = ORIGIN + '/xrsbx/gkxxpl/jbxx/gsgk/jydbxcpmljtk/'
CONTENT_PAGE = re.compile(r'/c/[\d-]+/\d+\.shtml')
FIELDS = (('产品名称及条款', 'clause'), ('费率表', 'rate_table'),
          ('产品现金价值表', 'cash_value_table'), ('产品说明/产品说明书', 'prospectus'))


def _file_url(base, href):
    target = urljoin(base, href)
    if urlsplit(target).path == '/mpdfjs/pdf.html':
        # file may itself contain an unescaped ?oldName=; preserve that query.
        match = re.search(r'(?:\?|&)file=([^#]+)', target)
        if not match:
            return None
        target = urljoin(base, unquote(match[1]))
    # cpSearch.js repairs old uploads whose filename parameter starts with &.
    target = target.replace('OldName=', 'oldName=')
    target = re.sub(r'(\.pdf)&oldName=', r'\1?oldName=', target, count=1)
    parts = urlsplit(target)
    if parts.scheme in ('http', 'https') and parts.hostname == 'www.cpic.com.cn':
        return target
    return None


class CpicLifeAdapter:
    key = 'cpic_life'

    def __init__(self, gateway):
        self.gateway = gateway

    def list_catalogs(self):
        return tuple(CatalogEntry(f'{status}_{category}', f'{label}·{name}',
                                  f'{DIRECTORY}{status}/{category}/', first_cursor=1,
                                  sales_status=sales)
                     for status, label, sales in [('zbcp', '在办', '在售'), ('tbcp', '停办', '停售')]
                     for category, name in [('sx', '寿险'), ('nj', '年金'), ('ywx', '意外险'), ('jkx', '健康险')])

    async def _attachments(self, cell, kind, source, failures):
        links = cell.select('a[href]')
        if not links:
            raw = cell.get_text(' ', strip=True)
            return (Attachment(kind, '0', kind, 'empty' if raw in ('', '--', '—') else 'invalid', raw),)
        items = []
        for index, link in enumerate(links):
            raw = link['href']
            target = _file_url(source.url, raw)
            status = 'available' if target else 'invalid'
            if target and not urlsplit(target).path.lower().endswith('.pdf'):
                try:
                    if not CONTENT_PAGE.fullmatch(urlsplit(target).path):
                        raise ValueError('资料地址不属于已核实的文件中转路径')
                    response = await self.gateway.fetch_page(target, {'followRedirects': False})
                    detail = response['html']
                    raw = {'href': raw, 'detailUrl': response['url'], 'snapshot': detail}
                    title = BeautifulSoup(detail, 'html.parser').title
                    if title is None or title.get_text(strip=True) != '文件详情模板':
                        raise ValueError('资料中转页不符合官网文件详情模板')
                    # Desktop and mobile script branches must refer to one file.
                    redirects = re.findall(r'window\.location\.href\s*=\s*[\'"]([^\'"]+)', detail)
                    targets = {_file_url(response['url'], href) for href in redirects}
                    if len(targets) != 1:
                        raise ValueError('资料中转页没有唯一的 PDF 跳转')
                    direct, = targets
                    if not direct or not urlsplit(direct).path.lower().endswith('.pdf'):
                        raise ValueError('资料中转页未披露官方 PDF 跳转')
                    target = direct
                    # Retain redirect evidence without replacing the original cell href.
                except Exception as error:
                    status = 'invalid'
                    diagnostic = {'code': 'attachment_resolution_error', 'message': str(error), 'url': target}
                    raw = {**(raw if isinstance(raw, dict) else {'href': raw, 'detailUrl': target}),
                           'diagnostic': diagnostic}
                    failures.append(CatalogFailure(diagnostic['code'], diagnostic['message'], url=target,
                                                   details={'kind': kind, 'itemKey': str(index)}))
                    target = None
            items.append(Attachment(kind, str(index), kind, status, raw, target,
                                    cell.get_text(' ', strip=True)))
        return tuple(items)

    async def read_page(self, query: CatalogQuery):
        entry = query.entry
        historical = query.parent is not None
        cursor = query.cursor if query.cursor is not None else entry.first_cursor
        if type(cursor) is not int or cursor < 1:
            raise ValueError('太保目录页码必须为正整数')
        url = entry.url if cursor == 1 else urljoin(entry.url, f'index_{cursor}.shtml')
        try:
            response = await self.gateway.fetch_page(url)
        except Exception as error:
            return CatalogPage(CatalogSource(url), failures=(CatalogFailure('request_error', str(error), url=url),))
        source = CatalogSource(response['url'], response['html'], 'html')
        soup = BeautifulSoup(source.snapshot, 'html.parser')
        table = soup.select_one('table#example')
        if table is None:
            return CatalogPage(source, failures=(CatalogFailure('invalid_response', '未找到太保寿险产品表'),))
        headers = [cell.get_text(' ', strip=True) for cell in table.select('thead th')]
        required = [name for name, _ in FIELDS]
        if not all(name in headers for name in required):
            return CatalogPage(source, failures=(CatalogFailure('invalid_response', '产品表列与公开协议不符'),))
        rows, children, failures = [], [], []
        raw_rows = table.select('tbody tr')
        for index, tr in enumerate(raw_rows):
            cells = tr.find_all('td', recursive=False)
            if len(cells) != len(headers):
                failures.append(CatalogFailure('invalid_row', '产品行列数不符', details={'rowIndex': index}))
                continue
            columns = dict(zip(headers, cells))
            clause = columns[required[0]].select_one('a[href]')
            name = ''
            if clause:
                text = clause.get_text(' ', strip=True)
                name = (clause.get('title') or text) if text.endswith(('...', '…')) else text
                name = name.strip()
            if not name:
                failures.append(CatalogFailure('invalid_row', '产品名称或条款链接缺失', details={'rowIndex': index}))
                continue
            attachments, resolution_failures = [], []
            for heading, kind in FIELDS:
                attachments.extend(await self._attachments(columns[heading], kind, source, resolution_failures))
            # A broken ancillary file does not make an otherwise read catalog
            # incomplete. Invalid fields still project to attachmentFailures.
            # Without a usable clause link, retain the conservative page failure.
            has_clause = any(a.kind == 'clause' and a.status == 'available' and a.url for a in attachments)
            failures.extend(f for f in resolution_failures if not has_clause or f.details['kind'] == 'clause')
            evidence = {heading: cell.get_text(' ', strip=True) for heading, cell in columns.items()
                        if heading not in required and heading != '序号'}
            evidence['directory'] = entry.label
            # Keep versions with changed files/dates separate; duplicate navigation does not create rows.
            content = json.dumps([query.parent.identity_key() if query.parent else None,
                                  name, [(a.kind, a.url, a.status) for a in attachments], evidence],
                                 ensure_ascii=False, sort_keys=True)
            version = sha256(content.encode()).hexdigest()
            key = _file_url(source.url, clause['href']) or clause['href']
            ref = RowRef(entry.key, key, version)
            rows.append(CatalogRow(ref, name, source, tuple(attachments),
                                   'historical' if historical else 'current', evidence, query.parent, index,
                                   {'name': name, 'columns': evidence, 'clauseHref': clause['href']}))
            if not historical and '历史版本' in columns:
                for link in columns['历史版本'].select('a[href]'):
                    child_url = _file_url(source.url, link['href'])
                    if child_url and CONTENT_PAGE.fullmatch(urlsplit(child_url).path):
                        children.append(ChildCatalogRef(CatalogEntry(
                            entry.key + '_history', '历史停用材料', child_url, first_cursor=1,
                            sales_status=entry.sales_status), ref))
                    else:
                        failures.append(CatalogFailure('invalid_history_link', '历史版本链接无效'))
        page_text = soup.get_text(' ', strip=True)
        count = re.search(r'/\s*(\d+)\s*页', page_text)
        total_pages = int(count[1]) if count else (1 if historical else None)
        next_link = next((a for a in soup.select('a[href]') if a.get_text(strip=True) == '下一页'
                          and re.fullmatch(r'index_\d+\.shtml', a['href'])), None)
        next_cursor = int(re.search(r'index_(\d+)', next_link['href'])[1]) if next_link else None
        if total_pages is None and not historical:
            failures.append(CatalogFailure('pagination_unproven', '未找到公开目录页数'))
        if historical and not rows:
            failures.append(CatalogFailure('empty_child_catalog', '历史入口未返回材料行'))
        return CatalogPage(source, tuple(rows), tuple(children), next_cursor,
                           reported_pages=total_pages, failures=tuple(failures), observed_count=len(raw_rows),
                           requested_url=url, content_type=response.get('contentType'))
