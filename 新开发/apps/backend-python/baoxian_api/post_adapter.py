"""China Post Life's static TRS disclosure lists and product detail attachments."""
import re
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup

from .official_catalog import (
    Attachment, CatalogEntry, CatalogFailure, CatalogPage, CatalogQuery, CatalogRow,
    CatalogSource, ChildCatalogRef, RowRef,
)

ORIGIN = 'https://www.chinapost-life.com'
BASE = ORIGIN + '/publish/publish1/publish1_3/'
KINDS = (('现金价值', 'cash_value_table'), ('费率', 'rate_table'),
         ('说明书', 'prospectus'), ('产品说明', 'prospectus'), ('条款', 'clause'))
PAGE = re.compile(r'createPageHTML\(\s*(\d+)\s*,\s*(\d+)\s*,\s*[\'"]index[\'"]\s*,\s*[\'"]html[\'"]')


def _official(url):
    parts = urlsplit(url)
    return parts.scheme in ('http', 'https') and parts.hostname in ('www.chinapost-life.com', 'chinapost-life.com')


class PostLifeAdapter:
    key = 'post'

    def __init__(self, gateway):
        self.gateway = gateway

    def list_catalogs(self) -> tuple[CatalogEntry, ...]:
        return tuple(CatalogEntry(key, label + '产品', BASE + path + '/', first_cursor=0,
                                  sales_status=label, sequential_pages=False)
                     for key, label, path in (('on_sale', '在售', 'publish1_3_1'),
                                               ('off_sale', '停售', 'publish1_3_2')))

    async def read_page(self, query: CatalogQuery) -> CatalogPage:
        entry = query.entry
        detail = entry.params.get('detail', False)
        cursor = query.cursor if query.cursor is not None else entry.first_cursor
        if not _official(entry.url):
            raise ValueError('中邮目录地址须为官方站点')
        if not detail and (type(cursor) is not int or cursor < 0):
            raise ValueError('中邮目录文件游标必须为非负整数')
        url = entry.url if detail or cursor == 0 else urljoin(entry.url, f'index_{cursor}.html')
        try:
            response = await self.gateway.fetch_page(url)
        except Exception as error:
            return CatalogPage(CatalogSource(url), failures=(CatalogFailure('request_error', str(error), url=url),))
        source = CatalogSource(response['url'], response['html'], 'html')
        soup = BeautifulSoup(response['html'], 'html.parser')
        if not _official(source.url):
            return CatalogPage(source, failures=(CatalogFailure('invalid_response', '官网响应跳转至站点之外'),))
        if detail:
            return self._detail(query, source, soup, url, response.get('contentType'))
        container = soup.select_one('.side02 .list')
        pagination = PAGE.search(response['html'])
        if container is None or pagination is None:
            return CatalogPage(source, failures=(CatalogFailure('invalid_response', '中邮目录结构或分页标记缺失'),))
        pages, observed_cursor = map(int, pagination.groups())
        rows, children, failures = [], [], []
        items = container.select('li')
        for index, item in enumerate(items):
            anchor = item.select_one('a[href]')
            heading = item.select_one('h3')
            target = urljoin(source.url, anchor['href']) if anchor else ''
            name = heading.get_text(' ', strip=True) if heading else ''
            if not name or not _official(target) or not urlsplit(target).path.endswith('.html'):
                failures.append(CatalogFailure('invalid_row', '中邮目录行缺少产品名或官方详情链接', details={'rowIndex': index}))
                continue
            ref = RowRef(entry.key, target, target)
            rows.append(CatalogRow(ref, name, source, row_index=index,
                                   raw={'detailUrl': target, 'salesStatus': entry.sales_status},
                                   identity_role='navigation'))
            child = CatalogEntry(entry.key + ':detail', name, target, sales_status=entry.sales_status,
                                 params={'detail': True, 'name': name})
            children.append(ChildCatalogRef(child, ref))
        if pages < 1 or cursor >= pages or observed_cursor >= pages:
            failures.append(CatalogFailure('invalid_response', '中邮分页值无效'))
        if not items:
            failures.append(CatalogFailure('empty_catalog', '中邮目录为空，无法确认公开终点'))
        next_cursor = (pages - 1 if cursor == 0 else cursor - 1) if pages > 1 and cursor != 1 else None
        return CatalogPage(source, tuple(rows), tuple(children), next_cursor,
                           reported_pages=pages, failures=tuple(failures), observed_count=len(items),
                           observed_cursor=observed_cursor, requested_url=url, content_type=response.get('contentType'))

    def _detail(self, query, source, soup, requested_url, content_type):
        heading = soup.select_one('.side02 h1')
        body = soup.select_one('.side02 .txt')
        if heading is None or body is None or not heading.get_text(strip=True):
            return CatalogPage(source, failures=(CatalogFailure('invalid_response', '中邮详情正文或产品名缺失'),))
        attachments = []
        for index, anchor in enumerate(body.select('a[href]')):
            label = anchor.get_text(' ', strip=True) or anchor.get('title', '')
            raw = anchor['href'].strip()
            kind = next((kind for token, kind in KINDS if token in label), 'other_material')
            target = urljoin(source.url, raw)
            status = 'available' if raw and _official(target) and not raw.startswith('#') else 'invalid'
            attachments.append(Attachment(kind, str(index), kind, status,
                                          {'href': raw, 'label': label},
                                          target if status == 'available' else None, label))
        for _, kind in KINDS:
            if not any(a.kind == kind for a in attachments):
                attachments.append(Attachment(kind, 'missing', kind, 'missing'))
        # A detail identifies the published page, not a proven latest or historical version.
        ref = RowRef(query.entry.key, source.url, source.url)
        row = CatalogRow(ref, heading.get_text(' ', strip=True), source, tuple(attachments),
                         parent=query.parent, raw={'salesStatus': query.entry.sales_status})
        return CatalogPage(source, (row,), observed_count=1, requested_url=requested_url, content_type=content_type)
